#!/usr/bin/env bash
# Legged-robot locomotion training (Isaac Lab + rsl_rl) as an Azure ML command job.
# Clones the training extension from TRAIN_REPO, trains TRAIN_TASK for MAX_ITERATIONS, mirrors the
# TensorBoard curves into MLflow while it trains, exports policy.onnx + encoder.onnx and writes:
#   outputs/model/   exported policy (register with: amlx model register <job> outputs/model --name ...)
#   outputs/run/     rsl_rl run folder (checkpoints, TensorBoard events, params)
#
# Environment: TRAIN_REPO, TRAIN_TASK (required); MAX_ITERATIONS (2000), NUM_ENVS (4096).
# Runs in the Isaac Lab container (environment isaaclab-dev, or nvcr.io/nvidia/isaac-lab:2.1.0).
set -euo pipefail
: "${TRAIN_REPO:?set TRAIN_REPO (git URL of the RL training extension)}"
: "${TRAIN_TASK:?set TRAIN_TASK (Isaac Lab task ID)}"
MAX_ITERATIONS="${MAX_ITERATIONS:-2000}"; NUM_ENVS="${NUM_ENVS:-4096}"
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="${HERE}/outputs"; mkdir -p "$OUT/model"
PY=/workspace/isaaclab/_isaac_sim/python.sh
export ACCEPT_EULA=Y PRIVACY_CONSENT=Y

nvidia-smi -L
git clone --quiet --depth 1 "$TRAIN_REPO" /tmp/train && cd /tmp/train
echo "source commit: $(git rev-parse HEAD)"
$PY -m pip uninstall -y -q rsl-rl-lib >/dev/null 2>&1 || true      # the extension vendors its own rsl_rl
$PY -m pip install -q toml >/dev/null 2>&1
$PY -m pip install -q --no-build-isolation -e exts/bipedal_locomotion -e rsl_rl
$PY -c "import azureml.mlflow" 2>/dev/null || $PY -m pip install -q "mlflow-skinny>=3" azureml-mlflow >/dev/null 2>&1
export PYTHONPATH=/tmp/train/rsl_rl:${PYTHONPATH:-}

# Live metrics: TensorBoard -> MLflow every 30 s (Azure ML preconfigures the MLflow run)
mkdir -p logs/rsl_rl
$PY "$HERE/tb2mlflow.py" logs/rsl_rl --interval 30 &
SYNC=$!
trap 'kill -TERM $SYNC 2>/dev/null || true; wait $SYNC 2>/dev/null || true' EXIT

$PY scripts/rsl_rl/train.py --task "$TRAIN_TASK" --num_envs "$NUM_ENVS" --headless \
  --max_iterations "$MAX_ITERATIONS" 2>&1 | tee /tmp/train.log \
  | grep -E --line-buffered "Learning iteration|Mean reward|Mean episode length|Iteration time|Traceback|Error" || true

RUN_DIR=$(ls -td logs/rsl_rl/*/*/ 2>/dev/null | head -1 || true); RUN_DIR=${RUN_DIR%/}
if [ -z "$RUN_DIR" ] || ! ls "$RUN_DIR"/model_*.pt >/dev/null 2>&1; then
  echo "training produced no checkpoint; last lines of the trainer output:"
  tail -40 /tmp/train.log
  exit 1
fi
CKPT=$(ls -v "$RUN_DIR"/model_*.pt | tail -1)
echo "exporting $CKPT"
# play.py writes exported/{policy,encoder}.onnx and then plays forever: stop it once the export exists
$PY scripts/rsl_rl/play.py --task "$TRAIN_TASK" --num_envs 1 --headless --checkpoint_path "$CKPT" > /tmp/play.log 2>&1 &
PID=$!
for _ in $(seq 1 120); do
  [ -f "$RUN_DIR/exported/policy.onnx" ] && [ -f "$RUN_DIR/exported/encoder.onnx" ] && break
  kill -0 "$PID" 2>/dev/null || break
  sleep 5
done
sleep 5; kill "$PID" 2>/dev/null || true; wait "$PID" 2>/dev/null || true
test -f "$RUN_DIR/exported/policy.onnx" || { tail -40 /tmp/play.log; exit 1; }

cp "$RUN_DIR"/exported/*.onnx "$OUT/model/"
cp -r "$RUN_DIR" "$OUT/run"
git rev-parse HEAD > "$OUT/model/source_commit"
printf '{"task": "%s", "iterations": %s, "num_envs": %s}\n' "$TRAIN_TASK" "$MAX_ITERATIONS" "$NUM_ENVS" > "$OUT/model/train.json"
ls -la "$OUT/model"
