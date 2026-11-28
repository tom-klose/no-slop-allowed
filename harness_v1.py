# /// script
# requires-python = ">=3.11"
# dependencies = ["fal-client", "python-dotenv", "pillow", "beautifulsoup4"]
# ///
"""
Brief -> brand research -> reviewed plan -> Seedance (reference-to-video) -> final video.  (v1)

    uv run harness_v1.py briefs/01-ep-133.md                # interactive, pauses at each checkpoint
    uv run harness_v1.py briefs/01-ep-133.md --until plan   # stop before anything paid (free test)
    uv run harness_v1.py outputs/01-ep-133-20261128-150000  # resume a run; finished stages are reused
    uv run harness_v1.py outputs/<run> --redo plan          # throw away plan (and later stages), redo
    uv run harness_v1.py briefs/01-ep-133.md --auto         # no pauses

Stages (each writes one file into the run folder, then pauses for your approval):

    1. research()  your site scrape + Claude web research   -> research.json, refs/img_NN.jpg
    2. dna()       Claude looks at the reference images     -> dna.json
    3. concepts()  Claude writes concepts, scores them      -> concepts.json  (you can pick another)
    4. plan()      Claude writes shots with image refs      -> plan.json
    5. generate()  Seedance via fal, shots in parallel,     -> requests.json, shot_N.mp4, music.wav
                   music alongside (paid: shows estimate)
    6. assemble()  local ffmpeg + end card                  -> final.mp4

At a checkpoint you can edit the JSON file before pressing Enter; the edited file is what the
next stage uses. Claude runs through the `claude` CLI on your subscription; fal uses FAL_KEY.
"""

import argparse
import asyncio
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import fal_client
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from PIL import Image, ImageDraw, ImageFont, ImageOps

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
LLM_MODEL = "sonnet"                          # `claude -p` on your Claude subscription
MUSIC_MODEL = "cassetteai/music-generator"    # $0.02 / output minute

# Seedance reference-to-video endpoints on fal: (endpoint, $ per 1000 video tokens, max images)
SEEDANCE = {
    "mini":  ("bytedance/seedance-2.0/mini/reference-to-video", 0.007, 9),
    "fast":  ("bytedance/seedance-2.0/fast/reference-to-video", 0.0112, 9),
    "flash": ("bytedance/seedance-2.5/flash/reference-to-video", 0.014, 10),
}
RES_DIMS = {"480p": (854, 480), "720p": (1280, 720)}   # used for the cost estimate only
SEEDANCE_FPS = 24

NUM_SHOTS = 3
SHOT_SECONDS = (4, 6)          # min/max seconds per shot the plan may choose (Seedance min is 4)
NUM_CONCEPTS = 5
MAX_REFS = 16                  # reference images kept after research
MAX_REFS_PER_SHOT = 4
MIN_REF_SIDE = 400             # px; smaller images are icons/thumbnails

END_CARD_SECONDS = 2
FPS = 24
W, H = 1280, 720
FONT = "/System/Library/Fonts/Helvetica.ttc"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"

STAGES = ["research", "dna", "concepts", "plan", "generate", "assemble"]
STAGE_FILE = {"research": "research.json", "dna": "dna.json", "concepts": "concepts.json",
              "plan": "plan.json", "generate": "clips.json", "assemble": "final.mp4"}

AUTO = False   # set from --auto


# ---------------------------------------------------------------------------
# Tracing (appends on resume)
# ---------------------------------------------------------------------------
class Tracer:
    def __init__(self, brief_path: str, out: Path):
        self.path = out / "traces.json"
        if self.path.exists():
            self.data = json.loads(self.path.read_text())
            self.data["finished_at"] = None
        else:
            self.data = {"brief": brief_path, "output_video": str(out / "final.mp4"),
                         "started_at": now(), "finished_at": None, "config": {},
                         "steps": [], "approvals": []}

    def add(self, name, model, inputs, outputs, duration_ms, prompt=None, error=None):
        self.data["steps"].append({
            "id": f"step-{len(self.data['steps']) + 1}", "name": name, "model": model,
            "prompt": prompt, "inputs": inputs, "outputs": outputs,
            "duration_ms": duration_ms, "error": error, "at": now()})
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.data, indent=2))


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def load(path: Path):
    return json.loads(path.read_text())


def save(path: Path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False))


# ---------------------------------------------------------------------------
# Human checkpoint
# ---------------------------------------------------------------------------
def checkpoint(tracer: Tracer, stage: str, path: Path, summary: list[str],
               open_paths: list[Path] = (), paid: bool = False, pick=None) -> None:
    """Show a summary, let the person edit `path`, then continue or stop.
    `pick(answer)` handles any other typed answer (e.g. choosing a concept) and returns
    True if it understood it."""
    print(f"\n── Checkpoint: {stage} " + "─" * max(0, 50 - len(stage)))
    for line in summary:
        print("  " + line)
    print(f"  File: {path}  (edit it now if you want; your edits are used)")
    if AUTO:
        print("  --auto: continuing")
    elif not sys.stdin.isatty():
        sys.exit("Checkpoint needs a terminal. Re-run with --auto to skip checkpoints.")
    else:
        go = "y + Enter to pay and continue" if paid else "Enter to continue"
        while True:
            extra = "   <id> pick" if pick else ""
            ans = input(f"  [{go}]   o open files{extra}   q stop here > ").strip()
            if ans.lower() == "q":
                tracer.data["approvals"].append({"stage": stage, "approved": False, "at": now()})
                tracer.save()
                sys.exit(f"Stopped at {stage}. Resume with: uv run harness_v1.py {path.parent}")
            if ans.lower() == "o":
                subprocess.run(["open", str(path), *map(str, open_paths)])
                continue
            if pick and ans and ans.lower() not in ("y", "") and pick(ans):
                continue
            if paid and ans.lower() != "y":
                print("  Paid step: type y to continue, or q to stop.")
                continue
            break
    tracer.data["approvals"].append({"stage": stage, "approved": True, "at": now(),
                                     "file": path.name, "sha256": sha(path)})
    tracer.save()


# ---------------------------------------------------------------------------
# Claude via the CLI (structured JSON output)
# ---------------------------------------------------------------------------
async def claude_json(tracer: Tracer, name: str, prompt: str, schema: dict,
                      system: str, tools: tuple = (), timeout: int = 900) -> dict:
    cmd = ["claude", "-p", "--model", LLM_MODEL, "--system-prompt", system,
           "--json-schema", json.dumps(schema),
           "--strict-mcp-config", "--no-session-persistence", "--output-format", "json"]
    cmd += ["--tools", *tools, "--allowedTools", *tools] if tools else ["--tools", ""]
    # Drop any API key so the CLI uses the subscription login, not API billing.
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    inputs = {"model": LLM_MODEL, "tools": list(tools), "system_prompt": system}
    print(f"  -> {name} (claude {LLM_MODEL}{', tools: ' + ' '.join(tools) if tools else ''})")
    t0 = time.time()
    err = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, stderr = await asyncio.wait_for(proc.communicate(prompt.encode()), timeout)
        events = json.loads(stdout) if stdout else []
        if isinstance(events, dict):
            events = [events]
        result = next((e for e in reversed(events) if e.get("type") == "result"), None)
        if not result or result.get("is_error") or proc.returncode != 0:
            raise RuntimeError((result or {}).get("result") or stderr.decode().strip()
                               or f"exit {proc.returncode}")
        data = result.get("structured_output")
        if data is None:
            text = result["result"]
            data = json.loads(text[text.find("{"): text.rfind("}") + 1])
    except asyncio.TimeoutError:
        err = f"timed out after {timeout}s"
    except Exception as e:
        err = str(e)
    ms = int((time.time() - t0) * 1000)
    if err:
        tracer.add(name, "claude-cli", inputs, None, ms, prompt=prompt, error=err)
        raise RuntimeError(f"{name}: claude CLI failed: {err}")
    # Keep the trace lean: no session ids or credential metadata.
    tracer.add(name, "claude-cli", inputs,
               {"data": data, "num_turns": result.get("num_turns"),
                "usage": result.get("usage"), "cost_usd_notional": result.get("total_cost_usd")},
               ms, prompt=prompt)
    print(f"  <- {name} done in {ms / 1000:.1f}s")
    return data


async def call_fal(tracer: Tracer, name: str, model: str, args: dict) -> dict:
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


def http_get(url: str, max_bytes: int = 20_000_000) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = r.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("too large")
    return data


def download(url: str, dest: Path) -> Path:
    dest.write_bytes(http_get(url, 500_000_000))
    return dest


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *map(str, args)], check=True)


def duration_of(p: Path) -> float:
    out = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                   "-of", "csv=p=0", str(p)], text=True)
    return float(out.strip())


# ---------------------------------------------------------------------------
# Stage 1: research -> facts + reference images
# ---------------------------------------------------------------------------
RESEARCH_SCHEMA = {
    "type": "object",
    "required": ["brand", "product", "summary", "audience", "tone", "key_features",
                 "claims_to_avoid", "official_urls", "image_urls"],
    "properties": {
        "brand": {"type": "string"}, "product": {"type": "string"},
        "summary": {"type": "string"}, "audience": {"type": "string"},
        "tone": {"type": "string", "description": "the brand's tone of voice and visual attitude"},
        "key_features": {"type": "array", "items": {"type": "string"}},
        "claims_to_avoid": {"type": "array", "items": {"type": "string"},
                            "description": "things a promo must not claim or show"},
        "official_urls": {"type": "array", "items": {"type": "string"},
                          "description": "official pages with good product photography"},
        "image_urls": {"type": "array", "items": {"type": "string"},
                       "description": "direct image file URLs seen on official pages"},
    },
}


def page_image_urls(page_url: str) -> list[str]:
    """Image URLs from one HTML page: og/twitter images, JSON-LD, <img>/<source> (largest srcset)."""
    soup = BeautifulSoup(http_get(page_url, 8_000_000).decode("utf-8", "ignore"), "html.parser")
    found = []
    for m in soup.find_all("meta"):
        key = (m.get("property") or m.get("name") or "").lower()
        if key in ("og:image", "og:image:url", "og:image:secure_url", "twitter:image",
                   "twitter:image:src"):
            found.append(m.get("content"))

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "image":
                    found.extend([v] if isinstance(v, str) else
                                 [x if isinstance(x, str) else (x or {}).get("url") for x in v]
                                 if isinstance(v, list) else [(v or {}).get("url")])
                else:
                    walk(v)
        elif isinstance(o, list):
            for x in o:
                walk(x)
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            walk(json.loads(s.string or ""))
        except Exception:
            pass
    for el in soup.find_all(["img", "source"]):
        for attr in ("srcset", "data-srcset"):
            if el.get(attr):
                found.append(el[attr].split(",")[-1].strip().split(" ")[0])
        for attr in ("src", "data-src", "data-original", "data-lazy-src"):
            if el.get(attr):
                found.append(el[attr])
    urls = []
    for u in found:
        if not u or not isinstance(u, str) or u.startswith("data:"):
            continue
        u = urljoin(page_url, u.strip())
        if re.search(r"\.(svg|gif|ico)(\?|$)", u, re.I) or u in urls:
            continue
        urls.append(u)
    return urls


def fetch_ref(url: str) -> dict | None:
    """Download one candidate; keep it only if it's a real photo-sized image."""
    try:
        im = Image.open(io.BytesIO(http_get(url)))
        im = ImageOps.exif_transpose(im).convert("RGB")
    except Exception:
        return None
    w, h = im.size
    if min(w, h) < MIN_REF_SIDE or max(w, h) / min(w, h) > 2.6:
        return None
    im.thumbnail((2048, 2048))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    return {"source_url": url, "width": w, "height": h, "bytes": buf.getvalue(),
            "hash": hashlib.sha256(buf.getvalue()).hexdigest()}


def contact_sheet(images: list[dict], dest: Path) -> Path:
    cols, tw, th = 4, 320, 240
    rows = max(1, math.ceil(len(images) / cols))
    sheet = Image.new("RGB", (cols * tw, rows * (th + 28)), "white")
    d = ImageDraw.Draw(sheet)
    font = ImageFont.truetype(FONT, 18)
    for i, img in enumerate(images):
        im = Image.open(img["path"])
        im.thumbnail((tw - 8, th - 8))
        x, y = (i % cols) * tw, (i // cols) * (th + 28)
        sheet.paste(im, (x + (tw - im.width) // 2, y + (th - im.height) // 2))
        d.text((x + 8, y + th + 2), img["id"], font=font, fill="black")
    sheet.save(dest, quality=85)
    return dest


async def research(tracer: Tracer, brief: str, url: str, out: Path) -> dict:
    refs = out / "refs"
    refs.mkdir(exist_ok=True)
    facts = await claude_json(
        tracer, "research", brief, RESEARCH_SCHEMA, tools=("WebSearch", "WebFetch"),
        system="You are a brand researcher preparing reference material for a short promo "
               "video. Use web search and fetch. Rely on official sources (the brand's own "
               "site, product pages, press kits). Only list image URLs you actually saw in "
               "fetched pages; never guess URLs. Prefer large product and lifestyle "
               "photography; skip icons, logos alone and UI sprites.")

    # Scrape the brief URL plus Claude's official pages ourselves: more reliable for image URLs.
    pages = list(dict.fromkeys([url, *facts.get("official_urls", [])[:4]]))
    candidates = list(facts.get("image_urls", []))
    t0 = time.time()
    for p in pages:
        try:
            got = page_image_urls(p)
            print(f"     {len(got):3d} images on {p}")
            candidates += got
        except Exception as e:
            print(f"     could not scrape {p}: {e}")
    candidates = list(dict.fromkeys(candidates))[:120]
    with ThreadPoolExecutor(12) as pool:
        fetched = [r for r in pool.map(fetch_ref, candidates) if r]
    seen, kept = set(), []
    for r in sorted(fetched, key=lambda r: -r["width"] * r["height"]):
        if r["hash"] not in seen:
            seen.add(r["hash"])
            kept.append(r)
    images = []
    for i, r in enumerate(kept[:MAX_REFS], 1):
        path = refs / f"img_{i:02d}.jpg"
        path.write_bytes(r["bytes"])
        images.append({"id": f"img_{i:02d}", "path": str(path), "source_url": r["source_url"],
                       "width": r["width"], "height": r["height"]})
    tracer.add("collect-refs", "local", {"pages": pages, "candidates": len(candidates)},
               {"kept": [{k: v for k, v in im.items()} for im in images]},
               int((time.time() - t0) * 1000))
    if images:
        contact_sheet(images, refs / "contact_sheet.jpg")
    return {**facts, "pages_scraped": pages, "images": images}


def research_summary(r: dict, out: Path) -> list[str]:
    lines = [f"{r['brand']} / {r['product']}", r["summary"][:160],
             f"{len(r['images'])} reference images kept (see refs/contact_sheet.jpg)."]
    lines += ["Remove an entry from \"images\" to exclude it, or drop your own .jpg into",
              "refs/ and add an entry for it."]
    if len(r["images"]) < 2:
        lines.append("WARNING: fewer than 2 images. Add some to refs/ before continuing.")
    return lines


# ---------------------------------------------------------------------------
# Stage 2: brand DNA from the actual images
# ---------------------------------------------------------------------------
DNA_SCHEMA = {
    "type": "object",
    "required": ["palette", "lighting", "composition", "materials", "mood",
                 "product_identity", "avoid", "images"],
    "properties": {
        "palette": {"type": "array", "items": {"type": "string"}, "description": "#RRGGBB"},
        "lighting": {"type": "string"}, "composition": {"type": "string"},
        "materials": {"type": "string"}, "mood": {"type": "string"},
        "product_identity": {"type": "array", "items": {"type": "string"},
                             "description": "visual details that must stay exactly right"},
        "avoid": {"type": "array", "items": {"type": "string"}},
        "images": {"type": "array", "items": {
            "type": "object", "required": ["id", "shows", "use_as", "quality"],
            "properties": {
                "id": {"type": "string"}, "shows": {"type": "string"},
                "use_as": {"enum": ["product", "lifestyle", "detail", "texture", "reject"]},
                "quality": {"type": "integer", "minimum": 1, "maximum": 5}}}},
    },
}


async def dna(tracer: Tracer, r: dict, out: Path) -> dict:
    listing = "\n".join(f"- {im['id']}: {Path(im['path']).resolve()}" for im in r["images"])
    facts = {k: r[k] for k in ("brand", "product", "summary", "tone", "key_features")}
    return await claude_json(
        tracer, "dna",
        f"Brand facts:\n{json.dumps(facts, indent=2)}\n\nReference images (Read every one):\n"
        f"{listing}\n\nDescribe the brand's visual DNA from what the images actually show. "
        "Mark images that are off-brand, low quality, mostly text or not this product as "
        "use_as=reject.",
        DNA_SCHEMA, tools=("Read",),
        system="You are an art director analysing real brand photography. Base every claim "
               "on the images you read, not on assumptions about the brand.")


# ---------------------------------------------------------------------------
# Stage 3: concepts, scored independently
# ---------------------------------------------------------------------------
CONCEPTS_SCHEMA = {"type": "object", "required": ["concepts"], "properties": {"concepts": {
    "type": "array", "items": {"type": "object",
                               "required": ["id", "title", "hook", "story", "ending"],
                               "properties": {k: {"type": "string"} for k in
                                              ("id", "title", "hook", "story", "ending")}}}}}
SCORES_SCHEMA = {"type": "object", "required": ["scores"], "properties": {"scores": {
    "type": "array", "items": {"type": "object",
                               "required": ["id", "brand_fit", "originality", "clarity",
                                            "feasibility", "reason"],
                               "properties": {"id": {"type": "string"}, "reason": {"type": "string"},
                                              **{k: {"type": "number"} for k in
                                                 ("brand_fit", "originality", "clarity",
                                                  "feasibility")}}}}}}


def total_seconds_hint():
    return f"{NUM_SHOTS} shots of {SHOT_SECONDS[0]}-{SHOT_SECONDS[1]} seconds plus a 2 second end card"


async def concepts(tracer: Tracer, r: dict, d: dict, out: Path) -> dict:
    ctx = json.dumps({"facts": {k: r[k] for k in ("brand", "product", "summary", "audience",
                                                   "tone", "key_features", "claims_to_avoid")},
                      "dna": {k: v for k, v in d.items() if k != "images"}}, indent=2)
    ideas = await claude_json(
        tracer, "concepts",
        f"{ctx}\n\nWrite {NUM_CONCEPTS} distinct concepts for a promo video: "
        f"{total_seconds_hint()}. Ids c1..c{NUM_CONCEPTS}. Every shot will be generated by a "
        "video model guided by the real product photos, so the product must appear as it "
        "really looks. No on-screen text, no spoken claims, no people's faces as the focus.",
        CONCEPTS_SCHEMA, system="You are a creative director at a small, sharp studio.")
    scores = await claude_json(
        tracer, "score-concepts",
        f"{ctx}\n\nConcepts:\n{json.dumps(ideas, indent=2)}\n\nScore each concept 0-10 on "
        "brand_fit, originality, clarity and feasibility (feasibility: can an AI video model "
        f"render it convincingly in {total_seconds_hint()}, from product reference photos?). "
        "Be critical; give a one-sentence reason.",
        SCORES_SCHEMA, system="You are an independent reviewer. You did not write these.")
    for s in scores["scores"]:
        s["score"] = round(sum(s[k] for k in ("brand_fit", "originality", "clarity",
                                              "feasibility")) / 4, 2)
    ranked = sorted(scores["scores"], key=lambda s: -s["score"])
    valid = {c["id"] for c in ideas["concepts"]}
    chosen = next((s["id"] for s in ranked if s["id"] in valid), ideas["concepts"][0]["id"])
    return {"chosen": chosen, "concepts": ideas["concepts"], "scores": ranked}


def concepts_summary(c: dict) -> list[str]:
    by_id = {x["id"]: x for x in c["concepts"]}
    lines = []
    for s in c["scores"]:
        mark = "→" if s["id"] == c["chosen"] else " "
        lines.append(f"{mark} {s['id']}  {s['score']:4.1f}  {by_id.get(s['id'], {}).get('title', '?')}")
    lines.append(f"Chosen: {c['chosen']}. Type another id to pick it.")
    return lines


# ---------------------------------------------------------------------------
# Stage 4: shot plan with explicit reference images
# ---------------------------------------------------------------------------
PLAN_SCHEMA = {
    "type": "object",
    "required": ["concept", "tagline", "brand_color", "music_prompt", "shots"],
    "properties": {
        "concept": {"type": "string"},
        "tagline": {"type": "string", "description": "end card line, max 6 words"},
        "brand_color": {"type": "string", "description": "#RRGGBB end card background"},
        "music_prompt": {"type": "string"},
        "shots": {"type": "array", "minItems": NUM_SHOTS, "maxItems": NUM_SHOTS, "items": {
            "type": "object", "required": ["prompt", "image_ids", "duration"],
            "properties": {
                "prompt": {"type": "string"},
                "image_ids": {"type": "array", "minItems": 1, "maxItems": MAX_REFS_PER_SHOT,
                              "items": {"type": "string"}},
                "duration": {"type": "integer", "minimum": SHOT_SECONDS[0],
                             "maximum": SHOT_SECONDS[1]}}}},
    },
}


async def plan(tracer: Tracer, r: dict, d: dict, c: dict, out: Path) -> dict:
    usable = [im for im in d["images"] if im["use_as"] != "reject"
              and any(x["id"] == im["id"] for x in r["images"])]
    chosen = next(x for x in c["concepts"] if x["id"] == c["chosen"])
    p = await claude_json(
        tracer, "plan",
        f"Concept:\n{json.dumps(chosen, indent=2)}\n\nVisual DNA:\n"
        f"{json.dumps({k: v for k, v in d.items() if k != 'images'}, indent=2)}\n\n"
        f"Reference images you may use:\n{json.dumps(usable, indent=2)}\n\n"
        f"Write exactly {NUM_SHOTS} shots that form one continuous sequence. Each shot is "
        "generated separately by Seedance (reference-to-video) from its prompt plus 1-"
        f"{MAX_REFS_PER_SHOT} reference images. In each prompt, mention the references inline "
        "by id in square brackets, e.g. 'the sampler from [img_03] on the desk from [img_07]'. "
        "Describe subject, action, camera move, lighting and pace for that shot alone. Keep "
        "the product identical to the references. No on-screen text, captions or logos "
        "added. Keep continuity between shots (same setting, light and palette).",
        PLAN_SCHEMA, system="You are a film director writing prompts for an AI video model.")
    return p


def validate_plan(p: dict, r: dict) -> list[str]:
    ids = {im["id"] for im in r["images"]}
    problems = []
    for i, s in enumerate(p["shots"]):
        refs = set(s["image_ids"]) | set(re.findall(r"\[(img_\d+)\]", s["prompt"]))
        if missing := refs - ids:
            problems.append(f"shot {i}: unknown image ids {sorted(missing)}")
        if not SHOT_SECONDS[0] <= int(s["duration"]) <= 15:
            problems.append(f"shot {i}: duration {s['duration']} outside 4-15 s")
    return problems


# ---------------------------------------------------------------------------
# Stage 5: Seedance generation (+ music in parallel)
# ---------------------------------------------------------------------------
def build_requests(p: dict, r: dict, model: str, res: str) -> list[dict]:
    """Turn [img_NN] mentions into Seedance's @Image1..@ImageN, per shot."""
    paths = {im["id"]: im["path"] for im in r["images"]}
    max_imgs = SEEDANCE[model][2]
    reqs = []
    for i, s in enumerate(p["shots"]):
        order = list(dict.fromkeys(re.findall(r"\[(img_\d+)\]", s["prompt"]) + s["image_ids"]))
        order = order[:max_imgs]
        prompt = s["prompt"]
        for k, iid in enumerate(order, 1):
            prompt = prompt.replace(f"[{iid}]", f"@Image{k}")
        reqs.append({"shot": i, "endpoint": SEEDANCE[model][0],
                     "args": {"prompt": prompt, "duration": str(int(s["duration"])),
                              "resolution": res, "aspect_ratio": "16:9",
                              "generate_audio": False},
                     "images": [{"id": iid, "path": paths[iid]} for iid in order]})
    return reqs


def estimate_cost(reqs: list[dict], model: str, res: str) -> float:
    w, h = RES_DIMS[res]
    secs = sum(int(q["args"]["duration"]) for q in reqs)
    tokens = w * h * SEEDANCE_FPS * secs / 1024
    return tokens / 1000 * SEEDANCE[model][1]


async def generate(tracer: Tracer, reqs: list[dict], p: dict, out: Path) -> dict:
    cache_path = out / "refs" / "uploads.json"
    cache = load(cache_path) if cache_path.exists() else {}
    for path in {im["path"] for q in reqs for im in q["images"]}:
        key = f"{path}:{sha(Path(path))}"
        if key not in cache:
            cache[key] = await fal_client.upload_file_async(path)
    save(cache_path, cache)

    async def one(q):
        urls = [cache[f"{im['path']}:{sha(Path(im['path']))}"] for im in q["images"]]
        res = await call_fal(tracer, f"seedance-{q['shot']}", q["endpoint"],
                             {**q["args"], "image_urls": urls})
        return str(download(res["video"]["url"], out / f"shot_{q['shot']}.mp4"))

    total = sum(int(q["args"]["duration"]) for q in reqs) + END_CARD_SECONDS

    async def music():
        res = await call_fal(tracer, "music", MUSIC_MODEL,
                             {"prompt": p["music_prompt"], "duration": max(10, total + 1)})
        return str(download(res["audio_file"]["url"], out / "music.wav"))

    *clips, music_path = await asyncio.gather(*(one(q) for q in reqs), music())
    return {"clips": clips, "music": music_path}


# ---------------------------------------------------------------------------
# Stage 6: assemble locally
# ---------------------------------------------------------------------------
def end_card(p: dict, brand: str, out: Path) -> Path:
    color = p.get("brand_color", "#111111")
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        color = "#111111"
    img = Image.new("RGB", (W, H), color)
    d = ImageDraw.Draw(img)
    for text, size, y in [(brand, 72, H // 2 - 60), (p["tagline"], 40, H // 2 + 40)]:
        font = ImageFont.truetype(FONT, size)
        d.text(((W - d.textlength(text, font=font)) / 2, y), text, font=font, fill="white")
    png = out / "end_card.png"
    img.save(png)
    mp4 = out / "end_card.mp4"
    ffmpeg("-loop", "1", "-i", png, "-t", END_CARD_SECONDS, "-r", FPS, "-pix_fmt", "yuv420p", mp4)
    return mp4


def assemble(tracer: Tracer, p: dict, brand: str, g: dict, out: Path) -> Path:
    t0 = time.time()
    parts = []
    for c in [*map(Path, g["clips"]), end_card(p, brand, out)]:
        n = c.with_name(c.stem + "_norm.mp4")
        ffmpeg("-i", c, "-an", "-vf",
               f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
               f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,fps={FPS},format=yuv420p",
               "-c:v", "libx264", n)
        parts.append(n)
    listfile = out / "concat.txt"
    listfile.write_text("".join(f"file '{x.name}'\n" for x in parts))
    silent = out / "video_silent.mp4"
    ffmpeg("-f", "concat", "-safe", "0", "-i", listfile, "-c", "copy", silent)
    total = duration_of(silent)
    final = out / "final.mp4"
    ffmpeg("-i", silent, "-i", g["music"], "-map", "0:v", "-map", "1:a", "-c:v", "copy",
           "-c:a", "aac", "-af", f"afade=t=out:st={max(0, total - 1):.2f}:d=1", "-shortest", final)
    tracer.add("assemble", "ffmpeg", g, {"video": str(final), "seconds": total},
               int((time.time() - t0) * 1000))
    return final


# ---------------------------------------------------------------------------
# Orchestration: each stage is skipped if its file already exists in the run folder
# ---------------------------------------------------------------------------
async def run(target: str, until: str, redo: str | None, model: str, res: str):
    t = Path(target)
    if t.is_dir():
        out = t
        brief_path = out / "brief.md"
    else:
        out = Path("outputs") / f"{t.stem}-{datetime.now():%Y%m%d-%H%M%S}"
        out.mkdir(parents=True, exist_ok=True)
        shutil.copy(t, out / "brief.md")
        brief_path = out / "brief.md"
    brief = brief_path.read_text()
    brand = brief.splitlines()[0].lstrip("# ").strip()
    m = re.search(r"https?://\S+", brief)
    url = m.group(0) if m else None
    if not url:
        sys.exit("The brief needs a 'URL: https://...' line for research.")

    if redo:
        for s in STAGES[STAGES.index(redo):]:
            (out / STAGE_FILE[s]).unlink(missing_ok=True)

    tracer = Tracer(str(target), out)
    tracer.data["config"] = {"llm": LLM_MODEL, "video": SEEDANCE[model][0], "resolution": res,
                             "music": MUSIC_MODEL, "num_shots": NUM_SHOTS}
    print(f"Run dir: {out}")

    def have(stage):
        f = out / STAGE_FILE[stage]
        if f.exists():
            print(f"{STAGES.index(stage) + 1}. {stage}: reusing {f.name}")
            return True
        print(f"{STAGES.index(stage) + 1}. {stage}")
        return False

    def stop_after(stage):
        if stage == until:
            tracer.data["finished_at"] = now()
            tracer.save()
            print(f"\nStopped after {stage} (--until). Continue with:\n"
                  f"  uv run harness_v1.py {out}")
            sys.exit(0)

    f = out / "research.json"
    if not have("research"):
        save(f, await research(tracer, brief, url, out))
        checkpoint(tracer, "research", f, research_summary(load(f), out),
                   open_paths=[out / "refs" / "contact_sheet.jpg"])
    r = load(f)
    stop_after("research")

    f = out / "dna.json"
    if not have("dna"):
        save(f, await dna(tracer, r, out))
        d = load(f)
        rej = [im["id"] for im in d["images"] if im["use_as"] == "reject"]
        checkpoint(tracer, "dna", f, [f"Mood: {d['mood'][:140]}",
                                       f"Palette: {' '.join(d['palette'][:6])}",
                                       f"Must keep: {'; '.join(d['product_identity'][:3])[:160]}",
                                       f"Rejected images: {', '.join(rej) or 'none'}"])
    d = load(f)
    stop_after("dna")

    f = out / "concepts.json"
    if not have("concepts"):
        save(f, await concepts(tracer, r, d, out))

        def pick(ans):
            c = load(f)
            if ans in {x["id"] for x in c["concepts"]}:
                c["chosen"] = ans
                save(f, c)
                print(f"  Chosen: {ans}")
                return True
            return False
        checkpoint(tracer, "concepts", f, concepts_summary(load(f)), pick=pick)
    c = load(f)
    stop_after("concepts")

    f = out / "plan.json"
    if not have("plan"):
        save(f, await plan(tracer, r, d, c, out))
        p = load(f)
        summary = [f"Concept: {p['concept'][:150]}", f"Tagline: {p['tagline']}"]
        summary += [f"Shot {i} ({s['duration']}s, {', '.join(s['image_ids'])}): {s['prompt'][:110]}…"
                    for i, s in enumerate(p["shots"])]
        summary += [f"PROBLEM: {x}" for x in validate_plan(p, r)]
        checkpoint(tracer, "plan", f, summary)
    p = load(f)
    if problems := validate_plan(p, r):
        sys.exit("Plan has problems; edit plan.json and resume:\n  " + "\n  ".join(problems))
    stop_after("plan")

    f = out / "clips.json"
    if not have("generate"):
        reqs = build_requests(p, r, model, res)
        rf = out / "requests.json"
        save(rf, reqs)
        cost = estimate_cost(reqs, model, res)
        secs = sum(int(q["args"]["duration"]) for q in reqs)
        checkpoint(tracer, "generate", rf,
                   [f"{len(reqs)} Seedance calls ({model}, {res}), {secs}s of video total.",
                    f"Estimated cost ≈ ${cost:.2f} + music ≈ $0.01 (estimate; fal bills actual tokens).",
                    "requests.json is the exact prompt and image list per shot."],
                   paid=True)
        reqs = load(rf)
        save(f, await generate(tracer, reqs, p, out))
    g = load(f)
    stop_after("generate")

    final = out / "final.mp4"
    if not have("assemble"):
        final = assemble(tracer, p, brand, g, out)
    tracer.data["finished_at"] = now()
    tracer.save()
    print(f"\nDone: {final}\nTrace: {tracer.path}")


if __name__ == "__main__":
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", help="a brief (.md) to start a new run, or a run folder to resume")
    ap.add_argument("--until", choices=STAGES, help="stop after this stage")
    ap.add_argument("--redo", choices=STAGES, help="delete this stage's output (and later ones) first")
    ap.add_argument("--model", choices=list(SEEDANCE), default="mini", help="Seedance variant")
    ap.add_argument("--res", choices=list(RES_DIMS), default="480p")
    ap.add_argument("--auto", action="store_true", help="skip all checkpoints")
    a = ap.parse_args()
    AUTO = a.auto
    needs_fal = a.until not in ("research", "dna", "concepts", "plan")
    key = os.getenv("FAL_KEY", "").strip()
    if needs_fal and (not key or ":" not in key):
        sys.exit("FAL_KEY missing or incomplete in .env (expected '<key_id>:<key_secret>'). "
                 "Use --until plan to test the free stages without it.")
    asyncio.run(run(a.target, a.until or "", a.redo, a.model, a.res))
