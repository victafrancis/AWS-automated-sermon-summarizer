"""Sermon MP3 -> plain-text transcript with faster-Whisper (GPU if it works, else CPU).

  ..\\..\\audiobook-converter\\.venv\\Scripts\\python transcribe.py sermon.mp3 transcript.txt [model]
"""
import os
import sys
import time
from pathlib import Path

# faster-Whisper needs cuBLAS/cuDNN for the GPU; torch (installed for Kokoro) ships them in torch\lib.
# Without this it silently falls back to the CPU, about 20x slower (an hour-long sermon took over an hour).
_torch_lib = Path(sys.prefix) / "Lib" / "site-packages" / "torch" / "lib"
if _torch_lib.is_dir():
    os.add_dll_directory(str(_torch_lib))
    os.environ["PATH"] = str(_torch_lib) + os.pathsep + os.environ.get("PATH", "")

from faster_whisper import WhisperModel  # noqa: E402

src, out = sys.argv[1], sys.argv[2]
name = sys.argv[3] if len(sys.argv) > 3 else "medium"
t0 = time.time()
try:
    model = WhisperModel(name, device="cuda", compute_type="int8")
    where = "GPU"
    segments, info = model.transcribe(src, beam_size=5, vad_filter=True)
    segments = list(segments)
except Exception as e:  # CUDA libraries missing or unsupported: fall back to the CPU
    print(f"GPU failed ({str(e)[:120]}), using the CPU", flush=True)
    model = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=6)
    where = "CPU"
    segments, info = model.transcribe(src, beam_size=5, vad_filter=True)
    segments = list(segments)

paras, cur, last_end = [], [], 0.0
for s in segments:
    if cur and s.start - last_end > 1.5:  # a pause starts a new paragraph
        paras.append(" ".join(cur))
        cur = []
    cur.append(s.text.strip())
    last_end = s.end
if cur:
    paras.append(" ".join(cur))
with open(out, "w", encoding="utf-8") as f:
    f.write("\n\n".join(paras) + "\n")
words = sum(len(p.split()) for p in paras)
print(f"{where} {name}: {info.duration / 60:.0f} min of audio, {words} words, in {(time.time() - t0) / 60:.1f} min")
