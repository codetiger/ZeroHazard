#!/usr/bin/env bash
# Phase 0: 10-seed open-flow Fmax for every reference config (same nextpnr target for all).
cd "$(dirname "$0")/.."
for c in $(python3 soc/configs/gen_configs.py --list | awk '{print $1}'); do
  python3 flow/zh_flow.py pnr "$c" --seeds 10 --freq 100 --jobs "$(sysctl -n hw.ncpu)"
done
