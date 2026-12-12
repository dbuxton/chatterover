#!/usr/bin/env bash
# Usage: ./prep_sample.sh recording.m4a   ->  my_voice.wav
# Converts a Voice Memos / QuickTime recording to a clean mono WAV, keeping the best 20 seconds.
set -euo pipefail
cd "$(dirname "$0")"
[ $# -eq 1 ] || { echo "usage: $0 recording.m4a"; exit 1; }
ffmpeg -y -v error -i "$1" -t 20 -ac 1 -ar 24000 \
  -af "highpass=f=70,silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.1,loudnorm=I=-20" \
  my_voice.wav
echo "wrote my_voice.wav ($(ffprobe -v error -show_entries format=duration -of csv=p=0 my_voice.wav | cut -c1-5)s)"
