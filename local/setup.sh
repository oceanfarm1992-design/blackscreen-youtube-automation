#!/usr/bin/env bash
# One-time setup of the video factory on your own Ubuntu machine (a rented
# server, or Windows + WSL). Run from the repo folder:   bash local/setup.sh
#
# Installs: system tools (ffmpeg, fonts, build tools), the Python packages,
# ACE-Step 1.5 (acestep.cpp, built for THIS machine's CPU) + its models
# (~2.4 GB), and -- if the imagee repo is next to this one -- the free image
# generator. Safe to run again: finished parts are skipped.
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="$PWD"
AI="${AI_HOME:-$HOME/ai}"
ACE_COMMIT=de858d8e1a94f0e1939cf9bdd8ff7d9631953077
MODELS="$AI/acestep15"
IMAGEE_SRC="${IMAGEE_SRC:-$(dirname "$REPO")/imagee}"

echo "== System packages"
sudo apt-get update -o Acquire::Retries=5
sudo apt-get install -y -o Acquire::Retries=5 \
  python3 python3-venv python3-pip ffmpeg fonts-dejavu-core fonts-dejavu-extra \
  git curl cmake build-essential libopenblas-dev util-linux

echo "== Python packages (.venv)"
python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt "huggingface_hub[cli]"

echo "== ACE-Step 1.5 (acestep.cpp, MIT)"
mkdir -p "$AI"
if [ ! -x "$AI/acestep.cpp/build/ace-synth" ]; then
  if [ ! -d "$AI/acestep.cpp/.git" ]; then
    git clone https://github.com/ServeurpersoCom/acestep.cpp "$AI/acestep.cpp"
  fi
  git -C "$AI/acestep.cpp" checkout -q "$ACE_COMMIT"
  git -C "$AI/acestep.cpp" submodule update --init --recursive
  cmake -S "$AI/acestep.cpp" -B "$AI/acestep.cpp/build" \
    -DGGML_BLAS=ON -DGGML_BLAS_VENDOR=OpenBLAS -DCMAKE_BUILD_TYPE=Release
  cmake --build "$AI/acestep.cpp/build" --config Release -j "$(nproc)" --target ace-synth
fi
mkdir -p "$MODELS"
for f in vae-BF16.gguf Qwen3-Embedding-0.6B-Q8_0.gguf acestep-v15-turbo-Q4_K_M.gguf; do
  [ -f "$MODELS/$f" ] || .venv/bin/hf download Serveurperso/ACE-Step-1.5-GGUF "$f" --local-dir "$MODELS"
done
rm -rf "$MODELS/.cache"

echo "== imagee (free scene pictures)"
if [ -f "$IMAGEE_SRC/generate.py" ]; then
  python3 -m venv "$AI/imagee-venv"
  "$AI/imagee-venv/bin/pip" install -q -r "$IMAGEE_SRC/requirements.txt"
  "$AI/imagee-venv/bin/python" "$IMAGEE_SRC/generate.py" --prompt "a quiet green valley" \
    --size 1920x1080 --seed 1 --out "$AI/imagee-test"
  echo "imagee works: test picture in $AI/imagee-test"
else
  echo "(imagee not found at $IMAGEE_SRC -- scene pictures will use Replicate only)"
fi

echo "== Tests"
.venv/bin/pip install -q pytest pyyaml
.venv/bin/python -m pytest -q tests || echo "!! some tests failed -- check before scheduling"

[ -f .env ] || { cp local/env.example .env; chmod 600 .env; echo "Created .env -- fill in your keys."; }
echo
echo "Done. Next: fill in .env, then try one Short with:"
echo "  bash local/run.sh manor 1 --no-upload"
