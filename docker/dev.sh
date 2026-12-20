#!/usr/bin/env bash
set -uo pipefail

APP_CONFIG="${APP_CONFIG:-/app/configs/default.yaml}"
APP_PORT="${APP_PORT:-8080}"
RT_RESTART_DELAY="${RT_RESTART_DELAY:-2}"
RT_BIN="${RT_BIN:-/app/bin/rt-core}"
RT_BUILD_DIR="${RT_BUILD_DIR:-/app/build}"

build_native() {
  if [ ! -f /app/native/CMakeLists.txt ]; then
    return 0
  fi
  if cmake -S /app/native -B "${RT_BUILD_DIR}" -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -Dpylon_DIR=/opt/pylon/share/pylon/cmake \
        -DCMAKE_BUILD_RPATH="/opt/pylon/lib;/opt/pylon/lib/gentlproducer/gtl" >/dev/null 2>&1 \
     && cmake --build "${RT_BUILD_DIR}" -j"$(nproc)" >/dev/null 2>&1; then
    if [ -x "${RT_BUILD_DIR}/rt_core" ]; then
      RT_BIN="${RT_BUILD_DIR}/rt_core"
      echo "[dev] native rt-core dibangun di ${RT_BUILD_DIR}"
      return 0
    fi
  fi
  echo "[dev] build native gagal; memakai ${RT_BIN} atau fallback Python"
}

build_native
if [ -x "${RT_BIN}" ]; then
  RT_MODE="rt-core C++ ${RT_BIN}"
else
  RT_MODE="fallback Python rt_app"
fi
echo "[dev] pallet-tilt dev mode: HMI --reload + RT ${RT_MODE} (config ${APP_CONFIG})"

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
    "${RT_BIN}" "${args[@]}" &
  else
    python -m pallet_tilt.rt_app "${args[@]}" &
  fi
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
    echo "[dev] RT berhenti (status ${rc}); restart dalam ${RT_RESTART_DELAY}s (tanpa auto-reload)"
    sleep "${RT_RESTART_DELAY}"
    if ! kill -0 "${HMI_PID}" 2>/dev/null; then
      cleanup
      exit 1
    fi
    start_rt
  fi
  sleep 0.5
done
