"""Turn the CCF sermon summaries (written by the AWS Lambda) into a private podcast on this PC.

Each run:
  1. reads the sermon records from DynamoDB with the AWS CLI (read-only profile, see README-local.md);
  2. for every summary not yet spoken, Kokoro reads it on the GPU (voices alternate per episode);
  3. saves an MP3 in D:\\Sermons\\audio and rewrites D:\\Sermons\\feed.xml, which Tailscale Serve
     publishes to the owner's tailnet at https://<pc>.ts.net/sermons/feed.xml (AntennaPod subscribes to it).

Run with Audiobook Maker's Python, which has Kokoro, torch and ffmpeg:
  ..\\audiobook-converter\\.venv\\Scripts\\python local\\sermon_audio.py            # normal scheduled run
  ... sermon_audio.py --test-html summary.html --title "A Title | Speaker"    # voice test, not in the feed
  ... sermon_audio.py --feed-only                                             # rebuild feed.xml
"""

import argparse
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from email.utils import format_datetime
from html.parser import HTMLParser
from pathlib import Path

# Audiobook Maker (Kokoro engine) sits next to this repo by default
AUDIOBOOK_DIR = Path(os.environ.get("AUDIOBOOK_DIR", Path(__file__).resolve().parents[2] / "audiobook-converter"))
OUT_DIR = Path(os.environ.get("SERMON_DIR", r"D:\Sermons"))
AWS_PROFILE = os.environ.get("SERMON_AWS_PROFILE", "sermon-audio")
TABLE = os.environ.get("SERMON_TABLE", "CCFProcessedAudio")
FEED_BASE = os.environ.get("SERMON_FEED_BASE", "")  # empty = this PC's Tailscale name + /sermons
VOICES = ["af_heart", "am_michael"]  # alternate per episode: Heart, Michael, Heart, ...
VOICE_NAMES = {"af_heart": "Heart", "am_michael": "Michael"}
PACE = 0.92  # Audiobook Maker's "Relaxed"; stories use 0.85
MIN_FREE_GPU_MB = 2500
GPU_WAIT_MIN = 30

STATE = OUT_DIR / "episodes.json"
LOG = OUT_DIR / "log.txt"
EMOJI = re.compile("[\U0001F000-\U0001FFFF\u2600-\u27BF\uFE0F\u200D]")


def log(msg: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line, flush=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


# ---------- summary HTML -> spoken blocks ----------

class _Blocks(HTMLParser):
    """Collects headings, paragraphs and list items as (kind, text) in reading order."""

    BLOCK = {"p", "li", "h1", "h2", "h3", "h4", "div", "br"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple[str, str]] = []
        self.buf: list[str] = []
        self.kind = "p"

    def _flush(self):
        text = re.sub(r"\s+", " ", EMOJI.sub("", "".join(self.buf))).strip()
        text = text.replace("*", "").strip(" -")
        if text and not re.fullmatch(r"[-_=\s]+", text):
            self.blocks.append((self.kind, text))
        self.buf = []

    def handle_starttag(self, tag, attrs):
        if tag in self.BLOCK:
            self._flush()
            self.kind = "h" if tag.startswith("h") and tag != "hr" else "p"

    def handle_endtag(self, tag):
        if tag in self.BLOCK:
            self._flush()
            self.kind = "p"

    def handle_data(self, data):
        self.buf.append(data)

    def close(self):
        super().close()
        self._flush()


def spoken_blocks(summary_html: str, title: str, date_text: str) -> list[tuple[str, str]]:
    parser = _Blocks()
    parser.feed(summary_html)
    parser.close()
    sermon, _, speaker = title.partition("|")
    intro = f"C C F Sunday sermon, {date_text}. {sermon.strip()}."
    if speaker.strip():
        intro += f" Preached by {speaker.strip()}."
    blocks = [("h", intro)]
    for kind, text in parser.blocks:
        text = text.replace("&", " and ").replace(" / ", ", ")
        if kind == "h" and not text.endswith((".", "?", "!", ":")):
            text += "."
        blocks.append((kind, text))
    blocks.append(("h", "That's the end of this week's summary."))
    return blocks


# ---------- speech ----------

def gpu_free_mb() -> int | None:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=20).stdout.strip().splitlines()[0]
        used, total = (int(x) for x in out.split(","))
        return total - used
    except Exception:
        return None


def wait_for_gpu() -> bool:
    for _ in range(GPU_WAIT_MIN):
        free = gpu_free_mb()
        if free is None or free >= MIN_FREE_GPU_MB:
            return True
        log(f"GPU busy ({free} MB free), waiting a minute")
        time.sleep(60)
    return False


def speak(blocks: list[tuple[str, str]], voice: str, mp3_path: Path) -> float:
    """Kokoro reads the blocks; returns the length in seconds."""
    sys.path.insert(0, str(AUDIOBOOK_DIR))
    import numpy as np
    import soundfile as sf
    import imageio_ffmpeg
    from audiobook.engines import KokoroEngine
    from audiobook.text_prep import prepare

    engine = KokoroEngine(voice=voice, speed=PACE)
    sr = engine.sample_rate
    gap = lambda s: np.zeros(int(s * sr), np.float32)  # noqa: E731
    parts = []
    for i, (kind, text) in enumerate(blocks):
        if kind == "h" and i:
            parts.append(gap(0.9))
        parts.append(engine.synth(prepare(text, heading=(kind == "h"))))
        parts.append(gap(0.7 if kind == "h" else 0.5))
    audio = np.concatenate(parts)
    with tempfile.TemporaryDirectory(dir=OUT_DIR) as tmp:
        wav = Path(tmp) / "speech.wav"
        sf.write(wav, audio, sr)
        mp3_path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(wav),
                        "-af", "loudnorm=I=-16:TP=-1.5", "-ac", "1", "-ar", "24000", "-b:a", "64k",
                        str(mp3_path)], check=True)
    return len(audio) / sr


# ---------- DynamoDB (through the AWS CLI, read-only profile) ----------

def fetch_summaries() -> list[dict]:
    aws = r"C:\Program Files\Amazon\AWSCLIV2\aws.exe"
    aws = aws if os.path.exists(aws) else "aws"
    cmd = [aws, "dynamodb", "scan", "--table-name", TABLE, "--profile", AWS_PROFILE, "--output", "json"]
    # The summaries contain emoji: without UTF-8 the AWS CLI crashes on Windows ('charmap' codec)
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=120,
                         shell=(os.name == "nt"), env=env)
    if res.returncode != 0:
        raise RuntimeError(f"AWS CLI failed: {res.stderr.strip()[:300]}")
    items = []
    for raw in json.loads(res.stdout).get("Items", []):
        item = {k: v.get("S", "") for k, v in raw.items()}
        if item.get("summary_html"):
            items.append(item)
    items.sort(key=lambda i: (i.get("published_at") or i.get("sermon_date", ""), i.get("processed_at", "")))
    return items


# ---------- feed ----------

def load_state() -> list[dict]:
    return json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else []


def save_state(eps: list[dict]) -> None:
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(eps, indent=1), encoding="utf-8")
    tmp.replace(STATE)


def feed_base() -> str:
    global FEED_BASE
    if not FEED_BASE:
        out = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=30).stdout
        FEED_BASE = "https://" + json.loads(out)["Self"]["DNSName"].rstrip(".") + "/sermons"
    return FEED_BASE


def write_feed(eps: list[dict]) -> None:
    base = feed_base()
    esc = lambda s: html.escape(s or "", quote=True)  # noqa: E731
    items = []
    # extras.json: hand-added episodes (e.g. summary comparisons), same fields; not counted for the voice rotation
    extras_file = OUT_DIR / "extras.json"
    extras = json.loads(extras_file.read_text(encoding="utf-8")) if extras_file.exists() else []
    for ep in sorted(eps + extras, key=lambda e: e["published_at"], reverse=True):
        dur = int(ep["seconds"])
        items.append(f"""  <item>
   <title>{esc(ep['title'])}</title>
   <guid isPermaLink="false">{esc(ep['id'])}</guid>
   <pubDate>{format_datetime(datetime.fromisoformat(ep['published_at']))}</pubDate>
   <description>{esc(f"Summary read by {VOICE_NAMES.get(ep['voice'], ep['voice'])}. Full sermon: {ep.get('link', '')}")}</description>
   <link>{esc(ep.get('link', ''))}</link>
   <enclosure url="{esc(base + '/audio/' + ep['file'])}" length="{ep['bytes']}" type="audio/mpeg"/>
   <itunes:duration>{dur // 3600:02d}:{dur % 3600 // 60:02d}:{dur % 60:02d}</itunes:duration>
  </item>""")
    now = format_datetime(datetime.now(timezone.utc))
    feed = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
 <channel>
  <title>CCF Sermon Summaries</title>
  <link>{esc(base)}/feed.xml</link>
  <description>Private: this week's CCF sermon summaries, read aloud on the home PC.</description>
  <language>en</language>
  <lastBuildDate>{now}</lastBuildDate>
  <itunes:block>Yes</itunes:block>
{chr(10).join(items)}
 </channel>
</rss>
"""
    tmp = OUT_DIR / "feed.tmp"
    tmp.write_text(feed, encoding="utf-8")
    tmp.replace(OUT_DIR / "feed.xml")


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60]


def date_words(iso: str) -> str:
    d = datetime.fromisoformat(iso)
    return f"{d:%B} {d.day}, {d.year}"


def run() -> int:
    eps = load_state()
    done = {e["id"] for e in eps}
    try:
        items = [i for i in fetch_summaries() if i["episode_id"] not in done]
    except Exception as e:
        log(f"Could not read DynamoDB: {e}")
        return 1
    if not items:
        log("No new summaries.")
        write_feed(eps)
        return 0
    if not wait_for_gpu():
        log("GPU stayed busy; will try at the next scheduled run.")
        return 1
    for item in items:
        published = item.get("published_at") or (item["sermon_date"] + "T12:00:00-05:00")
        voice = VOICES[len(eps) % len(VOICES)]
        name = f"{published[:10]}-{slug(item['title'])}.mp3"
        log(f"Speaking '{item['title']}' with {VOICE_NAMES[voice]}")
        t0 = time.time()
        blocks = spoken_blocks(item["summary_html"], item["title"], date_words(published))
        seconds = speak(blocks, voice, OUT_DIR / "audio" / name)
        eps.append({"id": item["episode_id"], "title": item["title"], "published_at": published,
                    "link": item.get("link", ""), "voice": voice, "file": name, "seconds": round(seconds),
                    "bytes": (OUT_DIR / "audio" / name).stat().st_size})
        save_state(eps)
        write_feed(eps)
        log(f"Saved {name}: {seconds / 60:.1f} min of audio in {time.time() - t0:.0f} s")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--test-html", help="speak this summary HTML file into D:\\Sermons\\test (not the feed)")
    ap.add_argument("--title", default="Test Sermon | Test Speaker")
    ap.add_argument("--voice", default=VOICES[0])
    ap.add_argument("--feed-only", action="store_true")
    a = ap.parse_args()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if a.feed_only:
        write_feed(load_state())
        return 0
    if a.test_html:
        blocks = spoken_blocks(Path(a.test_html).read_text(encoding="utf-8"), a.title,
                               date_words(datetime.now().isoformat()))
        out = OUT_DIR / "test" / f"test-{a.voice}.mp3"
        secs = speak(blocks, a.voice, out)
        log(f"Test saved: {out} ({secs / 60:.1f} min)")
        return 0
    lock = OUT_DIR / "run.lock"
    if lock.exists() and time.time() - lock.stat().st_mtime < 3 * 3600:
        log("Another run is in progress; skipping.")
        return 0
    lock.write_text(str(os.getpid()))
    try:
        return run()
    finally:
        lock.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
