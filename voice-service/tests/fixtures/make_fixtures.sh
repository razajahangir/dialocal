#!/bin/sh
# Regenerates the synthetic English test clips with espeak-ng (local, no network TTS).
# Output: 8 kHz 16-bit mono WAV, the same format Asterisk sends over AudioSocket.
# en-us+klatt, 140 wpm, word gap 4: slow and clear, so Whisper small transcribes it reliably.
# en_hours_8k.wav has a sentence pause after "morning." that the VAD tests rely on.
set -eu
cd "$(dirname "$0")"
docker run --rm -v "$PWD":/out -w /out debian:bookworm-slim sh -c '
  apt-get update -qq >/dev/null && apt-get install -y -qq --no-install-recommends espeak-ng sox >/dev/null
  say() { espeak-ng -v en-us+klatt -s 140 -g 4 -w /tmp/x.wav "$2" && sox /tmp/x.wav -r 8000 -c 1 -b 16 "$1"; }
  say en_hours_8k.wav "Hello, good morning. I would like to know your opening hours, please."
  say en_customer_8k.wav "My customer number is three four five."
  chown '"$(id -u):$(id -g)"' *.wav'
ls -l *.wav
