#!/usr/bin/env bash
# Start the portable stack and wait for the Docker health check and HMI endpoint.
set -euo pipefail
cd "$(dirname "$0")/.."

APP_PORT="${APP_PORT:-8080}"
CONTAINER_NAME="pallet-tilt"

docker compose up -d "$@"

healthy=0
for _ in $(seq 1 60); do
  http_ok=0
  if curl -fsS "http://127.0.0.1:${APP_PORT}/health" >/dev/null 2>&1; then
    http_ok=1
  fi
  health_status=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$CONTAINER_NAME" 2>/dev/null || echo missing)
  if [ "$http_ok" -eq 1 ] && [ "$health_status" = "healthy" ]; then
    healthy=1
    break
  fi
  sleep 1
done

docker compose ps
if [ "$healthy" -ne 1 ]; then
  echo "[run] health check failed at http://127.0.0.1:${APP_PORT}/health (status=${health_status:-unknown})" >&2
  echo "[run] inspect logs with: docker compose logs --tail=100 pallet-tilt" >&2
  exit 1
fi

echo "[run] health:"
curl -fsS "http://127.0.0.1:${APP_PORT}/health"
echo
