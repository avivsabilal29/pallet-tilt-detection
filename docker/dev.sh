#!/usr/bin/env bash
set -euo pipefail

APP_CONFIG="${APP_CONFIG:-/app/configs/default.yaml}"
APP_PORT="${APP_PORT:-8080}"

echo "[dev] pallet-tilt dev mode: HMI --reload + RT loop (source /app/src, config ${APP_CONFIG})"

python -m pallet_tilt.main rt --config "${APP_CONFIG}" &
RT_PID=$!

uvicorn pallet_tilt.hmi:app --host 0.0.0.0 --port "${APP_PORT}" --reload &
HMI_PID=$!

cleanup() {
  kill -TERM "${RT_PID}" "${HMI_PID}" 2>/dev/null || true
  wait "${RT_PID}" "${HMI_PID}" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

set +e
wait -n "${RT_PID}" "${HMI_PID}"
STATUS=$?
set -e
echo "[dev] proses berhenti (status ${STATUS})"
exit "${STATUS}"
