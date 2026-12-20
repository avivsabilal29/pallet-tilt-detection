#!/usr/bin/env bash
set -euo pipefail

echo "[dev] pallet-tilt dev mode: source /app/src, config ${APP_CONFIG:-/app/configs/default.yaml}"
exec python -m pallet_tilt.probe --quick --loop --interval "${DEV_LOOP_INTERVAL:-5}"
