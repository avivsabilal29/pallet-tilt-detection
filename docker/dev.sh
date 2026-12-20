#!/usr/bin/env bash
set -uo pipefail

APP_CONFIG="${APP_CONFIG:-/app/configs/default.yaml}"
APP_PORT="${APP_PORT:-8080}"
RT_RESTART_DELAY="${RT_RESTART_DELAY:-2}"

echo "[dev] pallet-tilt dev mode: HMI --reload + RT rt_app (source /app/src, config ${APP_CONFIG})"

RT_PID=""
HMI_PID=""

cleanup() {
  trap - EXIT INT TERM
  if [ -n "${RT_PID}" ]; then kill -TERM "${RT_PID}" 2>/dev/null || true; fi
  if [ -n "${HMI_PID}" ]; then kill -TERM "${HMI_PID}" 2>/dev/null || true; fi
  wait "${RT_PID}" 2>/dev/null || true
  wait "${HMI_PID}" 2>/dev/null || true
}
trap 'cleanup; exit 0' INT TERM
trap cleanup EXIT

start_rt() {
  local args=(--config "${APP_CONFIG}")
  if [ -n "${RT_FAULT_CONTROL_FILE:-}" ]; then
    args+=(--fault-control-file "${RT_FAULT_CONTROL_FILE}")
  fi
  python -m pallet_tilt.rt_app "${args[@]}" &
  RT_PID=$!
}

uvicorn pallet_tilt.hmi:app --host 0.0.0.0 --port "${APP_PORT}" --reload &
HMI_PID=$!

start_rt

while true; do
  if ! kill -0 "${HMI_PID}" 2>/dev/null; then
    echo "[dev] HMI berhenti; keluar"
    wait "${HMI_PID}" 2>/dev/null || true
    cleanup
    exit 1
  fi
  if ! kill -0 "${RT_PID}" 2>/dev/null; then
    rc=0
    wait "${RT_PID}" || rc=$?
    echo "[dev] rt_app berhenti (status ${rc}); restart dalam ${RT_RESTART_DELAY}s (tanpa auto-reload)"
    sleep "${RT_RESTART_DELAY}"
    if ! kill -0 "${HMI_PID}" 2>/dev/null; then
      cleanup
      exit 1
    fi
    start_rt
  fi
  sleep 0.5
done
