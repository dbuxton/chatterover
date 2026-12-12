#!/usr/bin/env python3
"""vo: turn a timed script and a voice sample into a voiceover, optionally muxed onto a video.

Script format (plain text, or the older JSON):

    # lines starting with # are comments
    [0:00.8] Text to speak at 0.8 seconds. It can continue
    onto following lines until the next timestamp.
    [0:06.8-0:12.2] An explicit end time is optional.
    [84.4] Plain seconds also work. With no end, the line runs until the next one starts.

Examples:
    vo script.txt --video demo.mp4                    # -> demo-vo.mp4, cloned voice
    cat script.txt | vo --video demo.mp4 -o out.mp4   # script piped in
    vo script.txt -o narration.wav                    # audio only, no video
    vo script.txt --video demo.mp4 --engine openai    # use OpenAI instead (needs OPENAI_API_KEY)

Any audio already on the video is replaced by the voiceover.
Generated lines are cached in ~/.cache/vo, so re-runs only regenerate lines whose text changed.
"""
import argparse, hashlib, json, os, re, subprocess, sys, tempfile, urllib.request

HERE = os.path.dirname(os.path.realpath(__file__))
CACHE = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "vo", "clips")
DEFAULT_SAMPLE = os.environ.get("VO_SAMPLE", os.path.join(HERE, "my_voice.wav"))
AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg"}
OPENAI_INSTRUCTIONS = ("Speak in calm, confident British English, like a senior product lead presenting to "
                       "professionals. Measured pace, warm and understated, no hard sell. "
                       "Brief natural pauses at commas and full stops.")
MARK = re.compile(r"^\s*\[\s*([\d:.]+)\s*(?:-\s*([\d:.]+)\s*)?\]\s*(.*)$")


def die(msg):
    sys.exit(f"vo: {msg}")


def run(cmd):
    try:
        return subprocess.run(cmd, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as e:
        die(f"{cmd[0]} failed:\n{e.stderr.strip()[-800:]}")


def duration(path):
    return float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                      "-of", "default=nw=1:nk=1", path]).stdout.strip())


def file_sha(path):
    with open(path, "rb") as f:
        return hashlib.sha1(f.read()).hexdigest()[:12]


def parse_time(s):
    parts = s.strip().split(":")
    if len(parts) > 3 or not all(parts):
        raise ValueError(s)
    secs = 0.0
    for p in parts:
        secs = secs * 60 + float(p)
    return secs


# ---------- script parsing ----------

def parse_text(text):
    lines, cur = [], None
    for n, raw in enumerate(text.splitlines(), 1):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        m = MARK.match(s)
        if m:
            try:
                start = parse_time(m.group(1))
                end = parse_time(m.group(2)) if m.group(2) else None
            except ValueError:
                die(f"script line {n}: bad timestamp in {s[:40]!r} (use [m:ss.s] or [seconds])")
            cur = {"start": start, "end": end, "text": m.group(3).strip()}
            lines.append(cur)
        elif cur is not None:
            cur["text"] = (cur["text"] + " " + s).strip()
        else:
            die(f"script line {n}: text appears before the first [timestamp]")
    return lines


def parse_json(text):
    data = json.loads(text)
    items = data["lines"] if isinstance(data, dict) else data
    return [{"start": float(x["start"]), "end": float(x["end"]) if x.get("end") is not None else None,
             "text": x["text"].strip()} for x in items]


def load_script(path):
    if path and path != "-":
        text = open(path, encoding="utf-8").read()
    elif not sys.stdin.isatty():
        text = sys.stdin.read()
    else:
        die("no script given. Pass a file, or pipe one in:  cat script.txt | vo --video demo.mp4")
    lines = parse_json(text) if text.lstrip().startswith(("{", "[{")) else parse_text(text)
    return [l for l in lines if l["text"]]


def finalize(lines, video_len, gap):
    if not lines:
        die("the script has no lines")
    for a, b in zip(lines, lines[1:]):
        if b["start"] <= a["start"]:
            die(f"timestamps must increase: {a['start']:.1f}s then {b['start']:.1f}s")
    for i, l in enumerate(lines):
        l["id"] = f"{i + 1:02d}"
        if l["end"] is None:
            if i + 1 < len(lines):
                l["end"] = lines[i + 1]["start"] - gap
            elif video_len:
                l["end"] = video_len - 0.2
        if l["start"] >= (video_len or 1e9):
            die(f"line {l['id']} starts at {l['start']:.1f}s, after the end of the video ({video_len:.1f}s)")
        if l["end"] is not None and l["end"] - l["start"] < 0.3:
            die(f"line {l['id']} has almost no room ({l['start']:.1f}s to {l['end']:.1f}s)")
    return lines


# ---------- pronunciations ----------

def load_pronunciations(paths):
    """Read 'term = respelling' lines. Later files override earlier ones. Returns {lowercase term: respelling}."""
    table = {}
    for path in paths:
        if not os.path.exists(path):
            continue
        for n, raw in enumerate(open(path, encoding="utf-8"), 1):
            s = raw.strip()
            if not s or s.startswith("#"):
                continue
            if "=" not in s:
                die(f"{path} line {n}: expected 'term = how to say it', got {s[:40]!r}")
            term, _, said = s.partition("=")
            term, said = term.strip(), said.strip()
            if not term or not said:
                die(f"{path} line {n}: both sides of '=' are needed")
            table[term.lower()] = said
    return table


def apply_pronunciations(text, table):
    """Replace whole-word, case-insensitive matches in one pass. Returns (new text, list of (term, respelling))."""
    if not table:
        return text, []
    terms = sorted(table, key=len, reverse=True)  # longest first, so 'Deliver Pro' beats 'Deliver'
    pattern = re.compile(r"(?<!\w)(" + "|".join(re.escape(t) for t in terms) + r")(?!\w)", re.IGNORECASE)
    used = []

    def swap(m):
        said = table[m.group(1).lower()]
        used.append((m.group(1), said))
        return said
    return pattern.sub(swap, text), used


# ---------- engines ----------

def trim_silence(path):
    tmp = path + ".trim.wav"
    run(["ffmpeg", "-y", "-v", "error", "-i", path, "-af",
         "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.04,"
         "areverse,silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.12,areverse", tmp])
    os.replace(tmp, path)


class DryEngine:
    tag = "dry"

    def synth(self, text, path):
        run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
             f"sine=frequency=220:duration={max(1.0, len(text.split()) / 2.5)}", "-ar", "24000", "-ac", "1", path])


class OpenAIEngine:
    def __init__(self, voice, instructions):
        if not os.environ.get("OPENAI_API_KEY"):
            die("OPENAI_API_KEY is not set")
        self.voice, self.instructions = voice, instructions
        self.tag = f"openai|gpt-4o-mini-tts|{voice}|{instructions}"

    def synth(self, text, path):
        body = json.dumps({"model": "gpt-4o-mini-tts", "voice": self.voice, "input": text,
                           "instructions": self.instructions, "response_format": "wav"}).encode()
        req = urllib.request.Request("https://api.openai.com/v1/audio/speech", data=body, method="POST",
                                     headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"],
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as r, open(path, "wb") as f:
            f.write(r.read())


def check_watermarker():
    """resemble-perth (used by Chatterbox) sets its watermarker to None if any import fails, which later
    surfaces as "'NoneType' object is not callable". Catch that early and show the real error."""
    try:
        import perth
    except ImportError:
        return
    if getattr(perth, "PerthImplicitWatermarker", True) is not None:
        return
    try:
        from perth.perth_net.perth_net_implicit.perth_watermarker import PerthImplicitWatermarker  # noqa: F401
        why = "it failed to initialise for an unknown reason"
    except Exception as e:
        why = f"{type(e).__name__}: {e}"
    hint = ("  A setuptools too new to include pkg_resources causes this. Fix, inside the .venv:\n"
            "    pip install 'setuptools<81'") if "pkg_resources" in why else \
           "  Install whatever that error says is missing into the same .venv, then re-run."
    die(f"Chatterbox's watermarking dependency (resemble-perth) could not be imported:\n  {why}\n{hint}")


class LocalEngine:
    """Chatterbox zero-shot voice cloning. Loads on first use, so fully cached runs are instant."""

    def __init__(self, sample, device, exaggeration, cfg_weight):
        if not os.path.exists(sample):
            die(f"voice sample not found: {sample}\n  record one and run ./prep_sample.sh, or pass --sample FILE")
        self.sample = os.path.abspath(sample)
        self.device_pref, self.exaggeration, self.cfg_weight = device, exaggeration, cfg_weight
        self.model = None
        self.tag = f"local|{file_sha(self.sample)}|{exaggeration}|{cfg_weight}"

    def _load(self):
        try:
            import torch
            from chatterbox.tts import ChatterboxTTS
        except ImportError:
            die("Chatterbox is not installed in this Python. Run ./setup_mac.sh, or use the `vo` wrapper.")
        check_watermarker()
        device = self.device_pref
        if device == "auto":
            device = "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else "cpu")
        print(f"loading Chatterbox on {device} (first run downloads the model)...", file=sys.stderr, flush=True)
        self.model = ChatterboxTTS.from_pretrained(device=device)
        # Only the first ~10 s of the sample is used; prepare once so every line shares the same conditioning.
        self.model.prepare_conditionals(self.sample, exaggeration=self.exaggeration)

    def synth(self, text, path):
        import torchaudio
        if self.model is None:
            self._load()
        wav = self.model.generate(text, exaggeration=self.exaggeration, cfg_weight=self.cfg_weight)
        torchaudio.save(path, wav.detach().cpu(), self.model.sr)
        trim_silence(path)


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser(description="Voiceover from a timed script and a voice sample.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("script", nargs="?", help="script file, or '-' / omit to read stdin")
    ap.add_argument("-v", "--video", help="video to add the voiceover to (omit for audio-only output)")
    ap.add_argument("-o", "--out", help="output file (default: VIDEO-vo.mp4, or voiceover.wav without a video)")
    ap.add_argument("-s", "--sample", default=DEFAULT_SAMPLE, help="your voice sample (default: my_voice.wav beside vo)")
    ap.add_argument("--engine", choices=["local", "openai", "dry"], default="local")
    ap.add_argument("--voice", default="marin", help="OpenAI voice (openai engine)")
    ap.add_argument("--instructions", default=OPENAI_INSTRUCTIONS, help="OpenAI delivery instructions")
    ap.add_argument("--device", default="auto", choices=["auto", "mps", "cuda", "cpu"])
    ap.add_argument("--exaggeration", type=float, default=0.5, help="expressiveness: 0.25 flat to 1.0 dramatic")
    ap.add_argument("--cfg-weight", type=float, default=0.5, help="lower (~0.3) = slower, more deliberate pacing")
    ap.add_argument("--max-speedup", type=float, default=1.12, help="most a long line may be sped up (default 1.12)")
    ap.add_argument("--gap", type=float, default=0.2, help="silence left before the next line when no end is given")
    ap.add_argument("-p", "--pronounce", action="append", default=[], metavar="FILE",
                    help="pronunciation file of 'term = respelling' lines (repeatable). "
                         "pronunciations.txt beside vo and in the current folder are read automatically")
    ap.add_argument("--strict", action="store_true", help="exit with an error if any line overruns its slot")
    a = ap.parse_args()

    lines = load_script(a.script)
    if a.video and not os.path.exists(a.video):
        die(f"video not found: {a.video}")
    video_len = duration(a.video) if a.video else None
    out = a.out or (os.path.splitext(a.video)[0] + "-vo.mp4" if a.video else "voiceover.wav")
    audio_only = os.path.splitext(out)[1].lower() in AUDIO_EXTS
    if not a.video and not audio_only:
        die("without --video the output must be an audio file (.wav, .mp3, .m4a ...)")
    if a.video and audio_only:
        die("with --video the output should be a video file such as .mp4")
    lines = finalize(lines, video_len, a.gap)

    pron_files = [os.path.join(HERE, "pronunciations.txt"), os.path.join(os.getcwd(), "pronunciations.txt"), *a.pronounce]
    for p in a.pronounce:
        if not os.path.exists(p):
            die(f"pronunciation file not found: {p}")
    table = load_pronunciations(pron_files)
    for l in lines:
        l["spoken"], l["respelled"] = apply_pronunciations(l["text"], table)

    engine = (DryEngine() if a.engine == "dry" else
              OpenAIEngine(a.voice, a.instructions) if a.engine == "openai" else
              LocalEngine(a.sample, a.device, a.exaggeration, a.cfg_weight))
    os.makedirs(CACHE, exist_ok=True)

    inputs, filters, labels, ends, overruns = [], [], [], [], 0
    for i, l in enumerate(lines):
        key = hashlib.sha1(json.dumps([l["spoken"], engine.tag]).encode()).hexdigest()[:16]
        clip = os.path.join(CACHE, f"{key}.wav")
        if not os.path.exists(clip):
            engine.synth(l["spoken"], clip)
        d = duration(clip)
        slot = (l["end"] - l["start"]) if l["end"] is not None else None
        tempo = max(1.0, d / slot) if slot else 1.0
        used = min(tempo, a.max_speedup)
        note = "ok" if tempo == 1.0 else f"sped up x{used:.2f}"
        if tempo > a.max_speedup:
            note += "  OVERRUNS: shorten this line or widen its slot"
            overruns += 1
        print(f"[{l['start']:6.1f}s] {l['id']}  {d:5.2f}s" + (f" in {slot:4.1f}s slot" if slot else " (open-ended)")
              + f"  {note}", file=sys.stderr, flush=True)
        if l["respelled"]:
            swaps = ", ".join(f"{t} -> {s}" for t, s in dict.fromkeys(l["respelled"]))
            print(f"           said as: {swaps}", file=sys.stderr, flush=True)
        ends.append(l["start"] + d / used)
        chain = f"[{i}:a]" + (f"atempo={used:.4f}," if used > 1.0 else "") + f"adelay={int(l['start'] * 1000)}:all=1[a{i}]"
        filters.append(chain)
        labels.append(f"[a{i}]")
        inputs += ["-i", clip]

    total = video_len or (max(ends) + 0.5)
    mix = ("".join(labels) + f"amix=inputs={len(labels)}:normalize=0,"
           f"loudnorm=I=-16:TP=-1.5:LRA=7,apad=whole_dur={total:.3f}[vo]")
    with tempfile.TemporaryDirectory() as tmp:
        track = os.path.join(tmp, "vo.wav")
        run(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", ";".join(filters + [mix]),
             "-map", "[vo]", "-t", f"{total:.3f}", "-ar", "48000", "-ac", "2", track])
        if audio_only:
            run(["ffmpeg", "-y", "-v", "error", "-i", track, out])
        else:
            run(["ffmpeg", "-y", "-v", "error", "-i", a.video, "-i", track, "-map", "0:v", "-map", "1:a",
                 "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.3f}", "-movflags", "+faststart", out])
    print(f"wrote {out}", file=sys.stderr)
    if a.strict and overruns:
        sys.exit(2)


if __name__ == "__main__":
    main()
