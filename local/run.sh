#!/usr/bin/env bash
# Make (and upload) ONE scheduled video for one channel -- what each GitHub
# workflow run used to do.
#
#   bash local/run.sh CHANNEL SLOT [--no-upload] [--privacy private|unlisted|public]
#
# CHANNEL: main | aether | hearth | horizon | manor | resonance | sanctuary
# SLOT:    0 = the feature (only on that channel's feature day; otherwise it
#          just says so and stops), 1 = the Short (only on Short days)
#
# Only one video is made at a time (a shared lock), so runs that overlap wait
# their turn instead of fighting over the CPU. Output and logs are kept for 3
# days under runs/. Settings and keys come from .env (see local/env.example).
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="$PWD"
CHANNEL="${1:?channel: main aether hearth horizon manor resonance sanctuary}"
SLOT="${2:?slot: 0 = feature, 1 = Short}"
shift 2
UPLOAD=1
PRIVACY=public
while [ $# -gt 0 ]; do
  case "$1" in
    --no-upload) UPLOAD=0 ;;
    --privacy) PRIVACY="$2"; shift ;;
    *) echo "unknown option $1"; exit 2 ;;
  esac
  shift
done
case "$SLOT" in 0|1) ;; *) echo "slot must be 0 or 1"; exit 2 ;; esac
case "$CHANNEL" in
  main) DIR=scripts ;;
  aether|hearth|horizon|manor|resonance|sanctuary) DIR="$CHANNEL" ;;
  *) echo "unknown channel $CHANNEL"; exit 2 ;;
esac

# The day this run is FOR, fixed before waiting for the lock (UTC, like the
# GitHub schedule), so a run that waits past midnight still makes its own video.
RUN_DATE="$(date -u +%F)"
STAMP="$(date -u +%Y%m%d-%H%M%S)"
OUT="$REPO/runs/$CHANNEL-$RUN_DATE-slot$SLOT-$STAMP"
mkdir -p "$OUT" "$REPO/runs"
LOG="$OUT/run.log"
exec > >(tee -a "$LOG") 2>&1

set -a
# shellcheck disable=SC1091
[ -f .env ] && . ./.env
set +a
AI="${AI_HOME:-$HOME/ai}"
PY="$REPO/.venv/bin/python"

exec 9>"${LOCK_FILE:-/tmp/yt-video-factory.lock}"
echo "[$(date -u +%T)] $CHANNEL slot $SLOT for $RUN_DATE -- waiting for the lock if another video is rendering"
flock 9
echo "[$(date -u +%T)] started"

# AI music (ACE-Step), if set up
M="$AI/acestep15"
if [ -x "$AI/acestep.cpp/build/ace-synth" ] && [ -f "$M/acestep-v15-turbo-Q4_K_M.gguf" ] \
   && [ -f "$M/vae-BF16.gguf" ] && [ -f "$M/Qwen3-Embedding-0.6B-Q8_0.gguf" ]; then
  export ACESTEP_BIN="$AI/acestep.cpp/build/ace-synth" ACESTEP_MODELS="$M"
fi
# Scene pictures: our imagee first, Replicate (REPLICATE_API_KEY in .env) as backup
IMAGEE_SRC="${IMAGEE_SRC:-$(dirname "$REPO")/imagee}"
if [ -x "$AI/imagee-venv/bin/python" ] && [ -f "$IMAGEE_SRC/generate.py" ] \
   && [ "$("$PY" scripts/scenes_needed.py "$DIR")" = true ]; then
  export IMAGEE_PY="$AI/imagee-venv/bin/python" IMAGEE_DIR="$IMAGEE_SRC"
fi

status=0
"$PY" "$DIR/produce.py" --slot "$SLOT" --date "$RUN_DATE" --out-dir "$OUT" || status=$?
if [ "$status" = 0 ] && ls "$OUT"/*_manifest.json >/dev/null 2>&1; then
  if [ "$UPLOAD" = 1 ]; then
    "$PY" "$DIR/publish_queue.py" --out-dir "$OUT" --privacy "$PRIVACY" || status=$?
  else
    echo "Not uploading (--no-upload): the video is in $OUT"
  fi
fi

# Keep 3 days of runs (videos are big); never delete this run's folder.
find "$REPO/runs" -mindepth 1 -maxdepth 1 -type d -mtime +3 ! -path "$OUT" -exec rm -rf {} +
echo "[$(date -u +%T)] finished with status $status"
exit "$status"
