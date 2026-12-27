"""CJK + English + code/identifier-aware tokenization utilities."""

from __future__ import annotations

import re

EN_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "being",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "may",
        "me",
        "must",
        "my",
        "of",
        "on",
        "or",
        "our",
        "should",
        "so",
        "that",
        "the",
        "their",
        "them",
        "there",
        "these",
        "they",
        "this",
        "to",
        "us",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)

ZH_STOPWORDS = frozenset(
    {
        "的",
        "了",
        "在",
        "是",
        "我",
        "有",
        "和",
        "就",
        "不",
        "都",
        "一",
        "一个",
        "上",
        "也",
        "很",
        "到",
        "说",
        "要",
        "去",
        "你",
        "会",
        "着",
        "没有",
        "看",
        "好",
        "自己",
        "这",
        "那",
        "什么",
        "如何",
        "请问",
        "怎么",
        "哪些",
        "哪个",
        "以及",
        "或者",
        "是否",
        "多少",
        "可以",
    }
)

# Match code/technical identifiers (e.g., ERR_SYNC_409, KAI-POL-001, v2.1, p95, Qdrant, 99.95%)
_CODE_OR_WORD_RE = re.compile(
    r"[A-Za-z0-9]+(?:[._:/-][A-Za-z0-9]+)*%?|[\u4e00-\u9fff]+"
)
_SPLIT_SUB_RE = re.compile(r"[._:/-]+")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_CJK_RE = re.compile(r"^[\u4e00-\u9fff]+$")


def _stem_en(tok: str) -> str:
    """Minimal deterministic English suffix normalization without external deps."""
    if len(tok) <= 4 or any(c.isdigit() for c in tok) or "_" in tok or "-" in tok:
        return tok
    if tok.endswith("ies") and len(tok) > 5:
        return tok[:-3] + "y"
    if tok.endswith("ing") and len(tok) > 6:
        return tok[:-3]
    if tok.endswith("ed") and len(tok) > 5:
        return tok[:-2]
    if tok.endswith("s") and not tok.endswith("ss") and len(tok) > 4:
        return tok[:-1]
    return tok


def tokenize(text: str, *, keep_stopwords: bool = False, include_subtokens: bool = True) -> list[str]:
    """Tokenize mixed CJK, English prose, and code/error-code identifiers."""
    if not text:
        return []
    tokens: list[str] = []
    for raw in _CODE_OR_WORD_RE.findall(text):
        if _CJK_RE.match(raw):
            n = len(raw)
            if n == 1:
                if keep_stopwords or raw not in ZH_STOPWORDS:
                    tokens.append(raw)
            else:
                # CJK bigrams capture compound phrases cleanly (e.g. 数据保留 -> 数据, 据保, 保留)
                for i in range(n - 1):
                    bg = raw[i : i + 2]
                    if keep_stopwords or bg not in ZH_STOPWORDS:
                        tokens.append(bg)
                # Also emit trigrams for 3+ char technical phrases (e.g. 知识图谱, 密钥轮换)
                if n >= 3:
                    for i in range(n - 2):
                        tokens.append(raw[i : i + 3])
        else:
            low = raw.lower()
            if not keep_stopwords and low in EN_STOPWORDS:
                continue
            tokens.append(low)
            stemmed = _stem_en(low)
            if stemmed != low:
                tokens.append(stemmed)
            if include_subtokens and ("_" in raw or "-" in raw or "/" in raw or "." in raw or _CAMEL_RE.search(raw)):
                parts = _SPLIT_SUB_RE.split(_CAMEL_RE.sub(" ", raw).lower())
                for part in parts:
                    for sub in part.split():
                        if len(sub) >= 2 and (keep_stopwords or sub not in EN_STOPWORDS):
                            if sub != low:
                                tokens.append(sub)
    return tokens


def extract_code_identifiers(text: str) -> list[str]:
    """Extract high-signal technical codes (e.g. ERR_SYNC_409, POL-SEC-01, HTTP-503)."""
    if not text:
        return []
    pattern = re.compile(r"\b(?:[A-Z]{2,}[_-][A-Z0-9_-]{2,}|[A-Za-z]+_[A-Za-z0-9_]+|[A-Z]{2,}-\d{2,})\b")
    seen: list[str] = []
    for m in pattern.findall(text):
        low = m.lower()
        if low not in seen:
            seen.append(low)
    return seen


def normalize_entity_key(name: str) -> str:
    """Canonical lowercase key for entity/alias matching."""
    cleaned = re.sub(r"[\s_-]+", " ", (name or "").strip().lower())
    return cleaned
