#!/usr/bin/env bash
# One-time setup for the local voice-clone engine on macOS (Apple Silicon).
set -euo pipefail
cd "$(dirname "$0")"

command -v ffmpeg >/dev/null || { echo "Installing ffmpeg..."; brew install ffmpeg; }

# Chatterbox pins torch 2.6, which needs Python 3.10-3.13. 3.11 is the version it is tested on.
PY="$(command -v python3.11 || true)"
[ -z "$PY" ] && command -v pyenv >/dev/null && PY="$(pyenv which python3.11 2>/dev/null || true)"
if [ -z "$PY" ]; then
  echo "Python 3.11 not found. Install it, then re-run:"
  echo "  pyenv install 3.11 && pyenv local 3.11     (or: brew install python@3.11)"
  exit 1
fi

"$PY" -m venv .venv
. .venv/bin/activate
pip install --upgrade pip
pip install chatterbox-tts
# Chatterbox's watermarking dependency needs pkg_resources, which newer setuptools no longer ships.
pip install "setuptools<81"
python -c "import perth; assert perth.PerthImplicitWatermarker is not None" \
  || { echo "The watermarking dependency (resemble-perth) still fails to import; see the error above."; exit 1; }
echo
echo "Done. Next: record your voice sample and run ./prep_sample.sh (see README.md), then:"
echo "  ln -s \"\$PWD/vo\" ~/.local/bin/vo"
