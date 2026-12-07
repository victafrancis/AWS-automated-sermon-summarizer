"""Transcript -> sermon summary HTML with Claude through the owner's subscription (claude.exe -p).

  python summarize_claude.py transcript.txt "Title | Speaker" out.html [model] [prompt file]

Uses the same instructions as the Lambda (prompt_v2.txt by default), with the transcript instead of audio.
Runs in the transcript's folder so no project notes (CLAUDE.md) are loaded.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

CLAUDE = os.environ.get("CLAUDE_EXE", str(Path.home() / ".local" / "bin" / "claude.exe"))
REPO = Path(__file__).resolve().parents[1]

transcript_file, title, out = sys.argv[1], sys.argv[2], sys.argv[3]
model = sys.argv[4] if len(sys.argv) > 4 else "opus"
prompt_file = REPO / (sys.argv[5] if len(sys.argv) > 5 else "prompt_v2.txt")

transcript = Path(transcript_file).read_text(encoding="utf-8")
prompt = prompt_file.read_text(encoding="utf-8").format(
    title=title,
    transcript="The source is the full transcript below, made by speech-to-text, so names and Bible "
               "references may be misspelled: correct them when the right one is clear.",
)
prompt += ("\n\nReply with the email HTML only, nothing before or after it.\n\n<transcript>\n"
           + transcript + "\n</transcript>\n")

t0 = time.time()
res = subprocess.run([CLAUDE, "-p", "--model", model, "--output-format", "text"], input=prompt,
                     capture_output=True, text=True, encoding="utf-8", timeout=900,
                     cwd=str(Path(transcript_file).resolve().parent))
if res.returncode != 0 or not res.stdout.strip():
    sys.exit(f"claude failed: {res.stderr.strip()[:400]}")
html = res.stdout.strip()
if html.startswith("```"):
    html = html.split("\n", 1)[1].rsplit("```", 1)[0].strip()
Path(out).write_text(html, encoding="utf-8")
print(f"{model}: {len(html.split())} words in {time.time() - t0:.0f} s -> {out}")
