#!/usr/bin/env bash
set -uo pipefail

APP_CONFIG="${APP_CONFIG:-/app/configs/default.yaml}"
APP_PORT="${APP_PORT:-8080}"
HMI_CPU="${HMI_CPU:-0-1}"
RT_CPUS="${RT_CPU_CAPTURE:-2},${RT_CPU_GEOMETRY:-3}"
RT_RESTART_DELAY="${RT_RESTART_DELAY:-2}"
RT_BIN="${RT_BIN:-/app/bin/rt-core}"

if [ -x "${RT_BIN}" ]; then
  RT_MODE="rt-core C++ ${RT_BIN}"
else
  RT_MODE="fallback Python rt_app"
fi
echo "[start] pallet-tilt: RT ${RT_MODE} + HMI uvicorn port ${APP_PORT} (HMI cpu ${HMI_CPU}, RT cpu ${RT_CPUS})"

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
  if [ -x "${RT_BIN}" ]; then
    local cmd=("${RT_BIN}" "${args[@]}")
    if [ -n "${RT_VERBOSE:-}" ]; then
      echo "[start] exec: ${cmd[*]}"
    fi
    taskset -c "${RT_CPUS}" "${cmd[@]}" &
  else
    echo "[start] ${RT_BIN} tidak ada; fallback ke Python rt_app"
    taskset -c "${RT_CPUS}" python -m pallet_tilt.rt_app "${args[@]}" &
  fi
  RT_PID=$!
}

# HMI lebih dulu: core 0-1, nice; RT: core 2-3, prioritas diatur rt-core per thread.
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
    echo "[start] RT berhenti (status ${rc}); restart dalam ${RT_RESTART_DELAY}s"
    sleep "${RT_RESTART_DELAY}"
    if ! kill -0 "${HMI_PID}" 2>/dev/null; then
      cleanup
      exit 1
    fi
    start_rt
  fi
  sleep 0.5
done
