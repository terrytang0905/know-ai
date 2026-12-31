"""Grounded LLM answer synthesis (OpenAI-compatible / DeepSeek Flash) and strict citation verifier."""

from __future__ import annotations

from abc import ABC, abstractmethod
import json
import os
import re
from typing import Any
from urllib import error as urlerror
from urllib import request as urlrequest

from know_ai.models import QueryRequest, RetrievedChunk

DEFAULT_LLM_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_LLM_MODEL = "deepseek-flash"
DEFAULT_LLM_TIMEOUT_SEC = 15.0

_CITATION_TAG_RE = re.compile(r"\[([^\[\]@]+?)@([^\[\]]+?)\]")
_SECRET_TOKEN_RE = re.compile(r"(?:sk-[A-Za-z0-9_\-]{8,}|Bearer\s+[A-Za-z0-9._\-]{8,})", re.IGNORECASE)


def sanitize_secret_text(text: str, secret: str = "") -> str:
    """Ensure API keys or bearer credentials can never appear in errors, logs, or fallback reasons."""
    cleaned = str(text or "")
    if secret and len(secret) >= 4:
        cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = _SECRET_TOKEN_RE.sub("[REDACTED]", cleaned)
    return cleaned[:240]


def extract_cited_doc_ids(text: str) -> list[str]:
    """Extract ordered, deduplicated doc_ids from inline [doc_id@version ...] citations."""
    seen: set[str] = set()
    doc_ids: list[str] = []
    for match in _CITATION_TAG_RE.finditer(text or ""):
        doc_id = match.group(1).strip()
        if doc_id and doc_id not in seen:
            seen.add(doc_id)
            doc_ids.append(doc_id)
    return doc_ids


def verify_grounded_synthesis(
    text: str,
    authorized_chunks: list[RetrievedChunk],
) -> tuple[bool, str | None, list[str]]:
    """Verify LLM output has >=1 inline citation and 0 fabricated or unauthorized doc citations."""
    cleaned = (text or "").strip()
    if not cleaned:
        return False, "empty_llm_output", []

    cited_doc_ids = extract_cited_doc_ids(cleaned)
    if not cited_doc_ids:
        return False, "missing_citations", []

    authorized_ids = {rc.chunk.doc_id for rc in authorized_chunks}
    for doc_id in cited_doc_ids:
        if doc_id not in authorized_ids:
            return False, f"unauthorized_or_fabricated_citation:{doc_id}", []

    return True, None, cited_doc_ids


class AnswerSynthesizer(ABC):
    """Abstract answer synthesizer interface (extractive default or OpenAI-compatible LLM)."""

    @property
    @abstractmethod
    def is_llm(self) -> bool:
        ...

    @property
    @abstractmethod
    def model_name(self) -> str:
        ...

    @abstractmethod
    def synthesize(
        self,
        req: QueryRequest,
        selected: list[RetrievedChunk],
        conflict_warnings: list[str],
    ) -> str:
        ...

    @abstractmethod
    def backend_info(self) -> dict[str, Any]:
        ...


class ExtractiveSynthesizer(AnswerSynthesizer):
    """Deterministic zero-dependency extractive synthesizer (Phase 1 default)."""

    @property
    def is_llm(self) -> bool:
        return False

    @property
    def model_name(self) -> str:
        return "deterministic-extractive-v1"

    def synthesize(
        self,
        req: QueryRequest,
        selected: list[RetrievedChunk],
        conflict_warnings: list[str],
    ) -> str:
        raise NotImplementedError("ExtractiveSynthesizer is handled directly by GroundedAnswerBuilder")

    def backend_info(self) -> dict[str, Any]:
        return {
            "backend": "extractive",
            "model": self.model_name,
            "status": "ok",
        }


class OpenAICompatibleSynthesizer(AnswerSynthesizer):
    """Zero-dependency stdlib OpenAI-compatible chat completions synthesizer (e.g. DeepSeek Flash)."""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_LLM_BASE_URL,
        api_key: str = "",
        model: str = DEFAULT_LLM_MODEL,
        timeout_sec: float = DEFAULT_LLM_TIMEOUT_SEC,
        temperature: float = 0.0,
        max_tokens: int = 512,
    ) -> None:
        self.base_url = (base_url or DEFAULT_LLM_BASE_URL).strip().rstrip("/")
        if not self.base_url:
            raise ValueError("LLM_BASE_URL must not be empty")
        self._api_key = (api_key or "").strip()
        self.model = (model or DEFAULT_LLM_MODEL).strip()
        if not self.model:
            raise ValueError("LLM_MODEL must not be empty")
        self.timeout_sec = max(1.0, float(timeout_sec))
        self.temperature = float(temperature)
        self.max_tokens = max(64, int(max_tokens))

    @property
    def is_llm(self) -> bool:
        return True

    @property
    def model_name(self) -> str:
        return self.model

    def _endpoint_url(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return f"{self.base_url}/chat/completions"

    @staticmethod
    def build_messages(
        req: QueryRequest,
        selected: list[RetrievedChunk],
        conflict_warnings: list[str],
    ) -> list[dict[str, str]]:
        system_prompt = (
            "You are Know AI's grounded enterprise knowledge synthesizer. "
            "Answer the user's question concisely and accurately using ONLY the authorized evidence chunks provided below. "
            "Respond in the same language as the user's question (Chinese for Chinese questions, English for English questions). "
            "Preserve exact numbers, versions, durations, quorum counts, and technical identifiers verbatim. "
            "Every factual statement MUST include an inline citation copied verbatim from the provided chunk tags in the exact format "
            "[doc_id@version §section_path]. "
            "NEVER invent facts, NEVER rely on outside knowledge, and NEVER cite any document ID not present in the provided chunks. "
            "If active policy conflicts are listed, explicitly mention both conflicting policies and their citation tags."
        )

        context_blocks: list[str] = []
        for idx, rc in enumerate(selected, start=1):
            ch = rc.chunk
            graph_note = f"\nGraph paths: {'; '.join(rc.graph_paths[:3])}" if rc.graph_paths else ""
            context_blocks.append(
                f"Evidence {idx} {ch.citation_tag} (lifecycle={ch.lifecycle_status}):{graph_note}\n{ch.text}"
            )

        conflict_block = ""
        if conflict_warnings:
            conflict_block = "\n\nActive Policy Conflicts:\n" + "\n".join(f"- {w}" for w in conflict_warnings)

        user_prompt = (
            "Authorized Evidence:\n"
            + "\n\n".join(context_blocks)
            + conflict_block
            + f"\n\nQuestion: {req.query}\n\n"
            "Provide a concise grounded answer with exact inline citations:"
        )
        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

    def synthesize(
        self,
        req: QueryRequest,
        selected: list[RetrievedChunk],
        conflict_warnings: list[str],
    ) -> str:
        if not self._api_key:
            raise RuntimeError("llm_api_key_missing")

        payload = {
            "model": self.model,
            "messages": self.build_messages(req, selected, conflict_warnings),
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        http_req = urlrequest.Request(
            self._endpoint_url(),
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._api_key}",
            },
        )
        try:
            with urlrequest.urlopen(http_req, timeout=self.timeout_sec) as resp:
                raw = resp.read().decode("utf-8")
        except urlerror.HTTPError as exc:
            raise RuntimeError(f"llm_http_{exc.code}") from None
        except TimeoutError:
            raise RuntimeError("llm_timeout") from None
        except urlerror.URLError as exc:
            reason_str = sanitize_secret_text(str(exc.reason), self._api_key)
            if "timed out" in reason_str.lower():
                raise RuntimeError("llm_timeout") from None
            raise RuntimeError(f"llm_network_error:{reason_str}") from None
        except Exception as exc:
            raise RuntimeError(
                f"llm_request_error:{sanitize_secret_text(type(exc).__name__, self._api_key)}"
            ) from None

        try:
            parsed = json.loads(raw)
            choices = parsed.get("choices") or []
            if not choices:
                return ""
            message = choices[0].get("message") or {}
            return str(message.get("content") or "").strip()
        except Exception:
            raise RuntimeError("llm_invalid_response_json") from None

    def backend_info(self) -> dict[str, Any]:
        # Never expose api_key or any substring of it!
        return {
            "backend": "openai-compatible",
            "model": self.model,
            "base_url": self.base_url,
            "timeout_sec": self.timeout_sec,
            "api_key_configured": bool(self._api_key),
            "status": "ok" if self._api_key else "degraded: api_key_missing",
        }


def parse_llm_timeout_from_env(default: float = DEFAULT_LLM_TIMEOUT_SEC) -> float:
    raw = os.environ.get("LLM_TIMEOUT_SEC", "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid LLM_TIMEOUT_SEC {raw!r}: must be a positive float") from exc
    if val <= 0.0:
        raise ValueError(f"Invalid LLM_TIMEOUT_SEC {raw!r}: must be > 0")
    return val
