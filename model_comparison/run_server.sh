#!/usr/bin/env bash
# One command on the GPU server:
#   bash run_server.sh                         # all models, both levels, GPU where enabled in config.yaml
#   bash run_server.sh --quick                 # 1-2 minute smoke test
#   LEVELS=store_product bash run_server.sh    # only the store x product level
#   DEVICE=cpu bash run_server.sh              # same comparison on CPU only
#   bash run_server.sh --models lgbm,catboost  # a subset of models
# Long runs: start inside tmux (or with nohup) so they survive an SSH disconnect.
set -euo pipefail
cd "$(dirname "$0")"

DEVICE="${DEVICE:-gpu}"
LEVELS="${LEVELS:-store_category store_product}"
VENV="${VENV:-.venv}"

if [ ! -x "$VENV/bin/python" ]; then
  if command -v uv >/dev/null 2>&1; then
    uv venv "$VENV" --python "${PYTHON_VERSION:-3.12}"
  else
    python3 -m venv "$VENV"
  fi
fi
# shellcheck disable=SC1091
source "$VENV/bin/activate"
if command -v uv >/dev/null 2>&1; then
  uv pip install -q -r requirements.txt
else
  pip install -q --upgrade pip && pip install -q -r requirements.txt
fi

if [ ! -f data/snapshot/orders.parquet ]; then
  echo "No data snapshot yet: exporting from the source database (needs ../.env)"
  python -m mc.export_data --env-file "${ENV_FILE:-../.env}"
fi

python -m pytest -q

STAMP="$(date +%Y%m%d_%H%M%S)"
mkdir -p results
for LEVEL in $LEVELS; do
  RUN_NAME="${STAMP}_${LEVEL}_${DEVICE}"
  echo "=== level ${LEVEL} -> results/${RUN_NAME}"
  python -m mc.compare --config config.yaml --device "$DEVICE" --level "$LEVEL" --run-name "$RUN_NAME" "$@" \
    2>&1 | tee "results/${RUN_NAME}.log"
done
