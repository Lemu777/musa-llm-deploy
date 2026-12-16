#!/usr/bin/env python3
"""asr_transcribe — local zh/en transcription, absorbed from asr-pro.

Reads the probe config written by probe_device.py (asr matrix decision:
model/compute-type/beam by VRAM or RAM), overrides via flags, runs
faster-whisper with VAD always on, writes txt/srt/json + measured RTF.

Usage:
  asr_transcribe.py <audio-or-dir...> [--lang zh|en] [--model NAME]
                    [--device D] [--compute-type T] [--beam N] [--words]
                    [--outdir DIR]
RTF = process_time / audio_duration; < 1 means faster than real-time.
"""

import json
import sys
import time
from pathlib import Path

AUDIO_EXT = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".opus", ".aac",
             ".wma", ".webm"}
CACHE = Path.home() / ".cache" / "gpu-llm-deploy"
ZH_PROMPT = "以下是普通话的句子，请用简体中文和规范标点转写。"


def srt_time(sec):
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(segments):
    return "".join(f"{i}\n{srt_time(s['start'])} --> {srt_time(s['end'])}\n"
                   f"{s['text'].strip()}\n\n"
                   for i, s in enumerate(segments, 1))


def rtf(process_sec, audio_sec):
    return round(process_sec / audio_sec, 3) if audio_sec > 0 else None


def collect_paths(paths):
    out = []
    for p in paths:
        f = Path(p)
        if f.is_dir():
            out += sorted(x for x in f.rglob("*") if x.suffix.lower() in AUDIO_EXT)
        elif f.suffix.lower() in AUDIO_EXT:
            out.append(f)
        else:
            sys.exit(f"not an audio file/dir: {p}")
    if not out:
        sys.exit("no audio files found")
    return out


def load_config():
    p = CACHE / "device.json"
    if p.exists():
        try:
            return json.loads(p.read_text())["config"]["asr"]
        except Exception:
            pass
    # no probe yet -> safe CPU default (probe_device.py decides properly)
    return {"device": "cpu", "model": "base", "compute_type": "int8",
            "beam_size": 1, "cpu_threads": 4, "num_workers": 1,
            "vad_filter": True, "word_timestamps": False, "language": None}


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    cfg = load_config()

    def opt(name, cast=str):
        if name in args:
            return cast(args[args.index(name) + 1])
        return None

    flags = ("--lang", "--model", "--device", "--compute-type",
             "--beam", "--outdir")
    files = collect_paths([a for i, a in enumerate(args)
                           if not a.startswith("-")
                           and (i == 0 or args[i - 1] not in flags)])
    cfg.update({
        "language": opt("--lang") or cfg["language"],
        "model": opt("--model") or cfg["model"],
        "device": opt("--device") or cfg["device"],
        "compute_type": opt("--compute-type") or cfg["compute_type"],
        "beam_size": opt("--beam", int) or cfg["beam_size"],
        "word_timestamps": "--words" in args,
    })
    outdir = Path(opt("--outdir") or files[0].parent)
    outdir.mkdir(parents=True, exist_ok=True)

    try:
        from faster_whisper import WhisperModel
    except ImportError:
        sys.exit("faster-whisper missing — run: bash scripts/install_asr.sh")

    model = WhisperModel(cfg["model"], device=cfg["device"],
                         compute_type=cfg["compute_type"],
                         cpu_threads=cfg["cpu_threads"],
                         num_workers=cfg["num_workers"])
    print(f"model={cfg['model']} {cfg['device']}/{cfg['compute_type']} "
          f"beam={cfg['beam_size']} vad=on lang={cfg['language'] or 'auto'}")

    for f in files:
        t0 = time.perf_counter()
        seg_iter, info = model.transcribe(
            str(f), language=cfg["language"],
            beam_size=cfg["beam_size"], vad_filter=cfg["vad_filter"],
            word_timestamps=cfg["word_timestamps"],
            initial_prompt=ZH_PROMPT if cfg["language"] == "zh" else None)
        segments = [{"start": s.start, "end": s.end, "text": s.text.strip()}
                    for s in seg_iter]
        elapsed = time.perf_counter() - t0
        stem = outdir / f.stem
        stem.with_suffix(".txt").write_text(
            "".join(s["text"] + "\n" for s in segments), encoding="utf-8")
        stem.with_suffix(".srt").write_text(to_srt(segments), encoding="utf-8")
        rec = {"file": str(f), "language": info.language,
               "language_prob": round(info.language_probability, 2),
               "audio_sec": round(info.duration, 1),
               "process_sec": round(elapsed, 1),
               "rtf": rtf(elapsed, info.duration), "segments": len(segments),
               "model": cfg["model"], "device": cfg["device"]}
        stem.with_suffix(".json").write_text(
            json.dumps({"meta": rec, "segments": segments},
                       ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{f.name}: {rec['language']}({rec['language_prob']}) "
              f"{rec['audio_sec']}s audio in {rec['process_sec']}s "
              f"rtf={rec['rtf']} -> {stem}.txt/.srt/.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
