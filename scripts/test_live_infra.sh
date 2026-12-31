#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FILE="${ROOT_DIR}/deploy/docker-compose.yml"
VENV_PYTHON="${ROOT_DIR}/services/knowledge-engine/.venv/bin/python"

if [[ ! -x "${VENV_PYTHON}" ]]; then
  echo "[LIVE-E2E] Missing Python venv at ${VENV_PYTHON}." >&2
  echo "[LIVE-E2E] Create it first with: cd services/knowledge-engine && uv venv --python python3 .venv && uv pip install --python .venv/bin/python -e '.[infra,dev]'" >&2
  exit 1
fi

echo "[LIVE-E2E] Checking Docker daemon availability..."
if ! docker info >/dev/null 2>&1; then
  if [[ "$(uname -s)" == "Darwin" ]]; then
    echo "[LIVE-E2E] Docker daemon not reachable; launching Docker Desktop..."
    open -a Docker || {
      echo "[LIVE-E2E] BLOCKER: Unable to launch Docker Desktop (open -a Docker failed)." >&2
      exit 2
    }
    READY=0
    for i in $(seq 1 45); do
      if docker info >/dev/null 2>&1; then
        READY=1
        break
      fi
      sleep 2
    done
    if [[ "${READY}" -ne 1 ]]; then
      echo "[LIVE-E2E] BLOCKER: Docker Desktop did not become ready within 90 seconds." >&2
      exit 2
    fi
  else
    echo "[LIVE-E2E] BLOCKER: Docker daemon is not running and automatic launch is macOS-only." >&2
    exit 2
  fi
fi
echo "[LIVE-E2E] Docker daemon is ready."

echo "[LIVE-E2E] Starting Kafka, etcd, MinIO, Milvus Standalone, and Neo4j via Docker Compose..."
docker compose -f "${COMPOSE_FILE}" up -d kafka kafka-init etcd minio milvus neo4j

wait_for_healthy() {
  local svc="$1"
  local max_wait="${2:-180}"
  local container="know-ai-${svc}"
  local elapsed=0
  while [[ "${elapsed}" -lt "${max_wait}" ]]; do
    local status
    status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "${container}" 2>/dev/null || echo "missing")"
    if [[ "${status}" == "healthy" ]]; then
      echo "[LIVE-E2E] Container ${container} is healthy (${elapsed}s)."
      return 0
    fi
    if [[ "${status}" == "exited" || "${status}" == "dead" ]]; then
      echo "[LIVE-E2E] BLOCKER: Container ${container} exited unexpectedly." >&2
      docker logs --tail 40 "${container}" >&2 || true
      return 3
    fi
    sleep 3
    elapsed=$((elapsed + 3))
  done
  echo "[LIVE-E2E] BLOCKER: Timed out waiting for ${container} to become healthy after ${max_wait}s (last status=${status:-unknown})." >&2
  docker logs --tail 40 "${container}" >&2 || true
  return 3
}

for svc in kafka etcd minio milvus neo4j; do
  wait_for_healthy "${svc}" 180
done

# Ensure topics exist even if kafka-init ran on a previous boot
docker exec know-ai-kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:29092 --create --if-not-exists --topic "${KAFKA_TOPIC_SYNC:-knowai.docs.sync}" --partitions 1 --replication-factor 1 >/dev/null
docker exec know-ai-kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:29092 --create --if-not-exists --topic "${KAFKA_TOPIC_DLQ:-knowai.docs.dlq}" --partitions 1 --replication-factor 1 >/dev/null

echo "[LIVE-E2E] Running live Kafka + Milvus + Neo4j end-to-end verification..."
exec "${VENV_PYTHON}" "${ROOT_DIR}/scripts/live_infra_e2e.py" "$@"
