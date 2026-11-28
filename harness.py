# /// script
# requires-python = ">=3.11"
# dependencies = ["fal-client", "python-dotenv", "pillow"]
# ///
"""
Minimal brief -> video harness (v0).

    uv run harness.py briefs/01-ep-133.md            # full run (~$0.25)
    uv run harness.py briefs/01-ep-133.md --stills   # skip AI video, pan/zoom stills (~$0.05)

Stages (each one is a plain function below, so you can swap any of them):

    1. plan()       Claude via `claude -p` (your subscription) -> plan.json
    2. keyframes()  fal image model, in parallel     -> shot_N.jpg
    3. clips()      fal image-to-video, in parallel  -> shot_N.mp4   (or local pan/zoom with --stills)
    4. music()      fal music model                  -> music.wav    (runs alongside 2-3)
    5. assemble()   local ffmpeg + Pillow end card   -> final.mp4

Every fal call goes through call_fal(), which also writes the step into traces.json.
"""

import argparse
import asyncio
import json
import math
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import fal_client
from dotenv import load_dotenv
from PIL import Image, ImageDraw, ImageFont

# ---------------------------------------------------------------------------
# Config: models and cheap settings. Change these freely.
# ---------------------------------------------------------------------------
LLM_MODEL = "sonnet"                         # via `claude -p` on your Claude subscription
IMAGE_MODEL = "fal-ai/flux/schnell"          # $0.003 / megapixel
VIDEO_MODEL = "fal-ai/ltxv-13b-098-distilled/image-to-video"  # $0.02 / second
MUSIC_MODEL = "cassetteai/music-generator"   # $0.02 / output minute

NUM_SHOTS = 3
FPS = 24
SHOT_FRAMES = 73          # ~3s per shot (LTX wants 8k+1 frames)
END_CARD_SECONDS = 2
W, H = 1280, 720
FONT = "/System/Library/Fonts/Helvetica.ttc"


# ---------------------------------------------------------------------------
# Tracing: one record per step, saved to traces.json after every step
# ---------------------------------------------------------------------------
class Tracer:
    def __init__(self, brief_path: str, out_dir: Path):
        self.path = out_dir / "traces.json"
        self.data = {
            "brief": brief_path,
            "output_video": str(out_dir / "final.mp4"),
            "started_at": now(),
            "finished_at": None,
            "config": {"llm": LLM_MODEL, "image": IMAGE_MODEL, "video": VIDEO_MODEL,
                       "music": MUSIC_MODEL, "num_shots": NUM_SHOTS},
            "steps": [],
        }

    def add(self, name, model, inputs, outputs, duration_ms, prompt=None, error=None):
        self.data["steps"].append({
            "id": f"step-{len(self.data['steps']) + 1}",
            "name": name, "model": model, "prompt": prompt,
            "inputs": inputs, "outputs": outputs,
            "duration_ms": duration_ms, "error": error,
        })
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.data, indent=2))


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def call_fal(tracer: Tracer, name: str, model: str, args: dict) -> dict:
    """The single place we talk to fal. Times the call and records it in the trace."""
    print(f"  -> {name} ({model})")
    t0 = time.time()
    try:
        result = await fal_client.subscribe_async(model, arguments=args)
    except Exception as e:
        tracer.add(name, model, args, None, int((time.time() - t0) * 1000),
                   prompt=args.get("prompt"), error=str(e))
        raise
    ms = int((time.time() - t0) * 1000)
    tracer.add(name, model, args, result, ms, prompt=args.get("prompt"))
    print(f"  <- {name} done in {ms / 1000:.1f}s")
    return result


def download(url: str, dest: Path) -> Path:
    urllib.request.urlretrieve(url, dest)
    return dest


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


# ---------------------------------------------------------------------------
# Stage 1: brief -> structured plan (LLM)
# ---------------------------------------------------------------------------
PLAN_SYSTEM = f"""You are a creative director making a short promo video.
Return ONLY a JSON object, no prose, no code fences, with this shape:
{{
  "concept": "one sentence describing the idea of the video",
  "style": "visual style keywords appended to every image prompt (lighting, palette, lens, mood)",
  "brand_color": "#RRGGBB for the end card background",
  "tagline": "short line for the end card, max 6 words",
  "music_prompt": "genre, tempo, mood, instruments for the soundtrack",
  "shots": [
    {{"image_prompt": "what the first frame shows; no text or logos in the image",
      "motion_prompt": "how the camera and subject move over ~3 seconds"}}
  ]
}}
Exactly {NUM_SHOTS} shots. Make the shots form a sequence, not three random images."""


async def plan(tracer: Tracer, brief: str, out: Path) -> dict:
    """Runs on your Claude subscription via the logged-in `claude` CLI (headless)."""
    cmd = ["claude", "-p", "--model", LLM_MODEL, "--system-prompt", PLAN_SYSTEM,
           "--tools", "", "--strict-mcp-config", "--no-session-persistence",
           "--output-format", "json"]
    # Drop any API key so the CLI uses the subscription login, not API billing.
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    inputs = {"model": LLM_MODEL, "system_prompt": PLAN_SYSTEM}
    print(f"  -> plan (claude CLI, {LLM_MODEL})")
    t0 = time.time()
    proc = await asyncio.create_subprocess_exec(
        *cmd, env=env, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    stdout, stderr = await proc.communicate(brief.encode())
    ms = int((time.time() - t0) * 1000)
    try:
        result = json.loads(stdout)
        if isinstance(result, list):   # newer CLIs emit the full event list
            result = next(e for e in reversed(result) if e.get("type") == "result")
        if proc.returncode != 0 or result.get("is_error"):
            raise RuntimeError(result.get("result") or stderr.decode())
    except Exception as e:
        err = str(e) if stdout else (stderr.decode().strip() or str(e))
        tracer.add("plan", "claude-cli", inputs, None, ms, prompt=brief, error=err)
        raise RuntimeError(f"claude CLI failed: {err}") from None
    tracer.add("plan", "claude-cli", inputs, result, ms, prompt=brief)
    print(f"  <- plan done in {ms / 1000:.1f}s")
    text = result["result"].strip()
    text = text[text.find("{"): text.rfind("}") + 1]   # tolerate stray prose/fences
    p = json.loads(text)
    (out / "plan.json").write_text(json.dumps(p, indent=2))
    return p


# ---------------------------------------------------------------------------
# Stage 2: one keyframe image per shot (parallel)
# ---------------------------------------------------------------------------
async def keyframes(tracer: Tracer, p: dict, out: Path) -> list[dict]:
    async def one(i, shot):
        r = await call_fal(tracer, f"keyframe-{i}", IMAGE_MODEL, {
            "prompt": f"{shot['image_prompt']}. {p['style']}",
            "image_size": "landscape_16_9",
        })
        url = r["images"][0]["url"]
        return {"url": url, "path": download(url, out / f"shot_{i}.jpg")}

    return await asyncio.gather(*(one(i, s) for i, s in enumerate(p["shots"])))


# ---------------------------------------------------------------------------
# Stage 3: animate each keyframe (parallel), or local pan/zoom with --stills
# ---------------------------------------------------------------------------
async def clips(tracer: Tracer, p: dict, frames: list[dict], out: Path, stills: bool) -> list[Path]:
    async def one(i, shot, frame):
        dest = out / f"shot_{i}.mp4"
        if stills:
            # Slow zoom on the still image, rendered locally for free.
            ffmpeg("-i", str(frame["path"]), "-vf",
                   f"scale={W * 2}:-2,zoompan=z='min(zoom+0.0015,1.3)':"
                   f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={SHOT_FRAMES}:s={W}x{H}:fps={FPS}",
                   "-frames:v", str(SHOT_FRAMES), "-pix_fmt", "yuv420p", str(dest))
            return dest
        r = await call_fal(tracer, f"clip-{i}", VIDEO_MODEL, {
            "prompt": shot["motion_prompt"],
            "image_url": frame["url"],
            "num_frames": SHOT_FRAMES,
            "frame_rate": FPS,
            "resolution": "720p",
            "aspect_ratio": "16:9",
        })
        return download(r["video"]["url"], dest)

    return await asyncio.gather(*(one(i, s, f) for i, (s, f) in
                                  enumerate(zip(p["shots"], frames))))


# ---------------------------------------------------------------------------
# Stage 4: soundtrack
# ---------------------------------------------------------------------------
async def music(tracer: Tracer, p: dict, out: Path, seconds: float) -> Path:
    r = await call_fal(tracer, "music", MUSIC_MODEL, {
        "prompt": p["music_prompt"],
        "duration": max(10, math.ceil(seconds) + 1),
    })
    return download(r["audio_file"]["url"], out / "music.wav")


# ---------------------------------------------------------------------------
# Stage 5: assemble locally (no fal cost)
# ---------------------------------------------------------------------------
def end_card(p: dict, brand: str, out: Path) -> Path:
    img = Image.new("RGB", (W, H), p.get("brand_color", "#111111"))
    d = ImageDraw.Draw(img)
    for text, size, y in [(brand, 72, H // 2 - 60), (p["tagline"], 40, H // 2 + 40)]:
        font = ImageFont.truetype(FONT, size)
        tw = d.textlength(text, font=font)
        d.text(((W - tw) / 2, y), text, font=font, fill="white")
    png = out / "end_card.png"
    img.save(png)
    mp4 = out / "end_card.mp4"
    ffmpeg("-loop", "1", "-i", str(png), "-t", str(END_CARD_SECONDS), "-r", str(FPS),
           "-pix_fmt", "yuv420p", str(mp4))
    return mp4


def assemble(tracer: Tracer, p: dict, brand: str, shot_clips: list[Path],
             music_path: Path, out: Path) -> Path:
    t0 = time.time()
    # Normalise every clip to the same size/fps/codec so they concatenate cleanly.
    parts = []
    for c in [*shot_clips, end_card(p, brand, out)]:
        n = c.with_name(c.stem + "_norm.mp4")
        ffmpeg("-i", str(c), "-an", "-vf",
               f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
               f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,fps={FPS},format=yuv420p",
               "-c:v", "libx264", str(n))
        parts.append(n)
    listfile = out / "concat.txt"
    listfile.write_text("".join(f"file '{x.name}'\n" for x in parts))
    silent = out / "video_silent.mp4"
    ffmpeg("-f", "concat", "-safe", "0", "-i", str(listfile), "-c", "copy", str(silent))

    total = len(shot_clips) * SHOT_FRAMES / FPS + END_CARD_SECONDS
    final = out / "final.mp4"
    ffmpeg("-i", str(silent), "-i", str(music_path), "-map", "0:v", "-map", "1:a",
           "-c:v", "copy", "-c:a", "aac",
           "-af", f"afade=t=out:st={total - 1:.2f}:d=1", "-shortest", str(final))
    tracer.add("assemble", "ffmpeg", {"clips": [str(c) for c in shot_clips],
                                      "music": str(music_path)},
               {"video": str(final)}, int((time.time() - t0) * 1000))
    return final


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
async def run(brief_path: str, stills: bool):
    brief = Path(brief_path).read_text()
    brand = brief.splitlines()[0].lstrip("# ").strip()
    out = Path("outputs") / f"{Path(brief_path).stem}-{datetime.now():%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)
    tracer = Tracer(brief_path, out)
    print(f"Run dir: {out}")

    print("1. plan");               p = await plan(tracer, brief, out)
    print(f"   concept: {p['concept']}")

    total_s = NUM_SHOTS * SHOT_FRAMES / FPS + END_CARD_SECONDS
    music_task = asyncio.create_task(music(tracer, p, out, total_s))   # 4. in background

    print("2. keyframes");          frames = await keyframes(tracer, p, out)
    print("3. clips" + (" (stills)" if stills else ""))
    shot_clips = await clips(tracer, p, frames, out, stills)
    print("4. music");              music_path = await music_task
    print("5. assemble");           final = assemble(tracer, p, brand, shot_clips, music_path, out)

    tracer.data["finished_at"] = now()
    tracer.save()
    print(f"\nDone: {final}\nTrace: {tracer.path}")


if __name__ == "__main__":
    load_dotenv()
    fal_key = os.getenv("FAL_KEY", "").strip()
    if not fal_key:
        sys.exit("FAL_KEY not set. Put FAL_KEY=... in a .env file in the repo root.")
    if ":" not in fal_key:
        sys.exit(f"FAL_KEY looks incomplete ({len(fal_key)} chars, no ':'). A fal key is "
                 "'<key_id>:<key_secret>' (~100 chars). Copy the full key from "
                 "https://fal.ai/dashboard/keys into .env.")
    ap = argparse.ArgumentParser()
    ap.add_argument("brief")
    ap.add_argument("--stills", action="store_true", help="skip AI video; animate stills locally")
    a = ap.parse_args()
    asyncio.run(run(a.brief, a.stills))
