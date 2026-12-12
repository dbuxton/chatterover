# chatterover

`vo` turns a timed script and a short recording of your voice into a voiceover, and can lay it onto a video.
It runs on your own machine using [Chatterbox](https://github.com/resemble-ai/chatterbox) (MIT licence), so there
is no API key and no per-video cost. It clones your voice from a short sample. There is no training step.

Built for and tested on Apple Silicon Macs. It should also work on Linux with an NVIDIA GPU, or on CPU (slowly).

## Setup

```
git clone https://github.com/dbuxton/chatterover
cd chatterover
./setup_mac.sh                              # installs ffmpeg and Chatterbox into a local .venv
ln -s "$PWD/vo" ~/.local/bin/vo             # so `vo` works from any folder (~/.local/bin must be on your PATH)
```

Needs Python 3.11 (Chatterbox pins a torch version that requires 3.10 to 3.13). The first real run downloads
the model, a few GB, so allow a few minutes.

## Your voice sample

Only the **first 10 seconds** shape the voice, so quality beats length.

- Quiet room with soft furnishings, mic 15-20 cm away, 15-20 seconds in Voice Memos or QuickTime.
- Speak in exactly the delivery you want in the videos: calm, measured, talking to one colleague.
  The model copies your pace and energy, not just your tone.
- No "ums", music or fan noise. Start talking within a second. Record 2-3 takes and keep the best.

```
./prep_sample.sh ~/Desktop/recording.m4a     # writes my_voice.wav beside vo
```

`vo` uses `my_voice.wav` beside itself by default. Use a different one with `-s other.wav`,
or set `export VO_SAMPLE=/path/to/voice.wav` in your shell profile. The sample is git-ignored.

## Using it

```
vo script.txt --video demo.mp4                      # writes demo-vo.mp4
cat script.txt | vo --video demo.mp4 -o final.mp4   # script piped in
pbpaste | vo --video demo.mp4 -o final.mp4          # script from the clipboard
vo script.txt -o narration.wav                      # audio only, no video
```

Any audio already on the video is replaced by the voiceover.

## Script format

Plain text. Each line of speech starts with a timestamp in square brackets:

```
# lines starting with # are comments
[0:00.8] Text to speak at 0.8 seconds. It can continue
onto following lines until the next timestamp.
[0:06.8-0:12.2] An explicit end time is optional.
[84.4] Plain seconds work too. With no end, a line runs until the next one starts.
```

- Times are `m:ss.s` or plain seconds. Timestamps must increase.
- The end time is the slot the line has to fit in. If the voice is longer than its slot, `vo` speeds it
  up by at most 12% (`--max-speedup`), then prints `OVERRUNS` so you can shorten the line.
  Add `--strict` to make that an error.
- The last line may be open-ended. Without `--video` the audio is as long as it needs to be.
- A JSON script (`{"lines": [{"start": 0.8, "end": 6.3, "text": "..."}]}`) also works.
- See `example_script.txt`.

## Pronunciations

Chatterbox has no phoneme input, so you fix a mispronounced word by respelling it. Put `term = respelling`
lines in a file:

```
Legl = Legal
SQL = sequel
Worcestershire = Wooster-shur
```

- Copy `pronunciations.example.txt` to `pronunciations.txt` (git-ignored). `vo` reads the one beside itself and
  the one in your current folder automatically; add more with `-p FILE`. Later files override earlier ones.
- Matches are whole words, case-insensitive, and the longest term wins. Your script is not changed, only what
  the voice is given. Each line printed by `vo` shows what was respelled.
- These are respellings, so audition and adjust: `echo "[0] Say the term in a sentence." | vo -o test.wav`

## Tuning

- `--cfg-weight 0.3`: slower, more deliberate pacing (default 0.5).
- `--exaggeration 0.35`: flatter and calmer; higher is more expressive (default 0.5).
- `--device cpu`: if the Apple GPU path misbehaves.
- `--engine openai --voice marin`: use OpenAI's text-to-speech instead (needs `OPENAI_API_KEY`).

Generated lines are cached in `~/.cache/vo`, keyed by text and voice sample, so re-running after an edit
only regenerates the lines you changed.

## Troubleshooting

**`TypeError: 'NoneType' object is not callable` at `perth.PerthImplicitWatermarker()`**, or `vo` reporting that
the watermarking dependency could not be imported. Chatterbox's `resemble-perth` dependency silently sets its
watermarker to `None` if any of its imports fail, often because `pkg_resources` is missing from a newer
`setuptools`. Fix, inside the `.venv`:

```
. .venv/bin/activate
pip install "setuptools<81"
python -c "import perth; print(perth.PerthImplicitWatermarker)"   # should not print None
```

`./setup_mac.sh` now does this for you.

## Notes

- Chatterbox embeds an inaudible watermark in its output. It does not change how it sounds.
- This is cloning from a short sample, not fine-tuning. If the result is close but not quite you, a better
  sample usually helps more than anything else.
- Only clone voices you have the right to use. Your own is fine.
