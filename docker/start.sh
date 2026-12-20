#!/usr/bin/env bash
set -uo pipefail

APP_CONFIG="${APP_CONFIG:-/app/configs/default.yaml}"
APP_PORT="${APP_PORT:-8080}"
HMI_CPU="${HMI_CPU:-0-1}"
RT_CPUS="${RT_CPU_CAPTURE:-2},${RT_CPU_GEOMETRY:-3}"
RT_RESTART_DELAY="${RT_RESTART_DELAY:-2}"

echo "[start] pallet-tilt: RT rt_app + HMI uvicorn port ${APP_PORT} (HMI cpu ${HMI_CPU}, RT cpu ${RT_CPUS})"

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
  taskset -c "${RT_CPUS}" python -m pallet_tilt.rt_app "${args[@]}" &
  RT_PID=$!
}

# HMI lebih dulu: core 0-1, nice; RT: core 2-3, prioritas diatur rt_app per thread.
taskset -c "${HMI_CPU}" nice -n 10 uvicorn pallet_tilt.hmi:app --host 0.0.0.0 --port "${APP_PORT}" --workers 1 &
HMI_PID=$!

start_rt

while true; do
  if ! kill -0 "${HMI_PID}" 2>/dev/null; then
    echo "[start] HMI berhenti; container keluar"
    wait "${HMI_PID}" 2>/dev/null || true
    cleanup
    exit 1
  fi
  if ! kill -0 "${RT_PID}" 2>/dev/null; then
    rc=0
    wait "${RT_PID}" || rc=$?
    echo "[start] rt_app berhenti (status ${rc}); restart dalam ${RT_RESTART_DELAY}s"
    sleep "${RT_RESTART_DELAY}"
    if ! kill -0 "${HMI_PID}" 2>/dev/null; then
      cleanup
      exit 1
    fi
    start_rt
  fi
  sleep 0.5
done
