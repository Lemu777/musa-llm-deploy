#!/usr/bin/env bash
# install_asr.sh — faster-whisper installer (asr-pro capability track).
# NVIDIA boxes get pip cuDNN9/cuBLAS12 (no system CUDA needed); CPU-only is a
# first-class path. Models download on first use (HF_ENDPOINT=hf-mirror fallback).
set -euo pipefail

command -v ffmpeg >/dev/null 2>&1 || {
    echo "[asr] installing ffmpeg..."
    (apt-get install -y ffmpeg 2>/dev/null || apt install -y ffmpeg \
     || sudo apt install -y ffmpeg || brew install ffmpeg) \
        || echo "WARN: ffmpeg missing - .m4a/.wma/.webm inputs will fail"
}
python3 -c "import faster_whisper" 2>/dev/null || \
    pip install -q faster-whisper

if command -v nvidia-smi >/dev/null 2>&1; then
    python3 -c "import ctranslate2, os; assert int(ctranslate2.__version__.split('.')[0]) >= 4" 2>/dev/null && {
        pip install -q nvidia-cublas-cu12 'nvidia-cudnn-cu12>=9' || true
        LD_LINE='export LD_LIBRARY_PATH=$LD_LIBRARY_PATH:'"$(python3 - <<'PY'
import os, sys
try:
    import nvidia.cudnn, nvidia.cublas
    dirs = [os.path.join(os.path.dirname(m.__file__), 'lib')
            for m in (nvidia.cudnn, nvidia.cublas)]
    print(':'.join(d for d in dirs if os.path.isdir(d)))
except Exception:
    print('')
PY
)"
        if [ -n "${LD_LINE##*:=}" ] && ! grep -q nvidia.cudnn ~/.bashrc 2>/dev/null; then
            echo "$LD_LINE" >> ~/.bashrc
            export LD_LIBRARY_PATH="${LD_LINE#export LD_LIBRARY_PATH=}"
            echo "[asr] LD_LIBRARY_PATH wired into ~/.bashrc"
        fi
    } || echo "[asr] ctranslate2 <4 (GPU needs cuDNN8 stack - CPU lane still works)"
fi
python3 - <<'PY'
import faster_whisper
print(f"[asr] ready: faster-whisper {getattr(faster_whisper, '__version__', '?')}")
PY
echo "[asr] next: python3 scripts/remote/probe_device.py && python3 scripts/remote/asr_transcribe.py <audio>"
