# /// script
# requires-python = ">=3.11"
# dependencies = ["fal-client", "python-dotenv", "pillow", "beautifulsoup4"]
# ///
"""
harness_v1 with the taste step plugged in. harness_v1.py is not changed.

    uv run harness_v1_taste.py briefs/01-ep-133.md --until plan --auto   # free test
    uv run harness_v1_taste.py outputs/<run> --model 2.5                  # resume and generate

Replaces two of Tom's stages, everything else is his:
    3. concepts()  -> taste step: brand profile, 5 concepts on forced axes, judged with
                      Assaf's taste profile (video)
    4. plan()      -> taste step: one Seedance 2.5 prompt for the whole film, checked
                      against the prompt rules, with the research images as references
Adds the Seedance 2.5 reference endpoint as --model 2.5.
"""

import argparse
import asyncio
import json
import os
import random
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TASTE = next(p for p in (HERE / "taste", HERE.parent / "taste") if p.exists())
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(TASTE))

import harness_v1 as h          # Tom's harness, unchanged
import taste_step as taste      # Assaf's taste step

h.SEEDANCE["2.5"] = ("bytedance/seedance-2.5/reference-to-video", 0.0214, 30)
SCORE_NUM = {"5": 10, "4T": 8, "4P": 7, "3": 5, "2": 3, "1": 1}
LENGTH, ASPECT = 15, "16:9"     # 16:9 matches the harness assembly


def _log(tracer, trace: dict):
    for s in trace["steps"]:
        tracer.add(f"taste-{s['name']}", s.get("model", "local"), {"prompt": s.get("prompt")},
                   s.get("outputs"), s.get("duration_ms", 0), error=s.get("error"))
    trace["steps"].clear()


def _assets(r: dict, d: dict) -> list[dict]:
    notes = {im["id"]: im for im in d.get("images", [])}
    out = []
    for im in r["images"]:
        n = notes.get(im["id"], {})
        if n.get("use_as") == "reject":
            continue
        out.append({"id": im["id"], "path": im["path"], "kind": "image", "role": n.get("use_as"),
                    "description": f"{n.get('shows', '')} (quality {n.get('quality', '?')}/5)"})
    return out


async def taste_concepts(tracer, r: dict, d: dict, out: Path) -> dict:
    trace, rng = {"steps": []}, random.Random()
    research = {"facts": {k: r.get(k) for k in ("brand", "product", "summary", "audience", "tone",
                                                "key_features", "claims_to_avoid")},
                "visual_dna": {k: v for k, v in d.items() if k != "images"}}
    brief = (out / "brief.md").read_text()
    assets = _assets(r, d)
    run = lambda f, *a: asyncio.to_thread(f, *a)
    print("   taste: read")
    profile = await run(taste.read, research, brief, assets, taste_model(), trace)
    history = json.loads(taste.HISTORY.read_text()) if taste.HISTORY.exists() else []
    past = [x for x in history if x.get("brand") == profile.get("brand")]
    axes = taste.draw_axes(5, taste.read_library(taste.LIBRARY.read_text()),
                           taste.tension_axes(taste.GUIDE.read_text()), profile, past, rng)
    print("   taste: ideate")
    ideas = await run(taste.ideate, profile, axes, taste_model(), trace)
    print("   taste: judge")
    judgments = await run(taste.judge, profile, ideas, taste_model(), trace, rng)
    chosen, verdict = taste.pick(ideas, judgments, rng)
    _log(tracer, trace)
    by_id = {j["id"]: j for j in judgments}
    scores = sorted([{"id": c["id"], "score": SCORE_NUM.get(str(by_id.get(c["id"], {}).get("score")), 0),
                      "taste_score": by_id.get(c["id"], {}).get("score"),
                      "reason": by_id.get(c["id"], {}).get("decisive_reason", "")} for c in ideas],
                    key=lambda s: -s["score"])
    concepts = [{**c, "hook": c.get("one_line_idea", ""), "story": c.get("how_it_proves_the_truth", ""),
                 "ending": c.get("provocation", "")} for c in ideas]
    return {"chosen": chosen["id"], "concepts": concepts, "scores": scores,
            "taste": {"profile": profile, "judgments": judgments, "assets": assets}}


async def taste_plan(tracer, r: dict, d: dict, c: dict, out: Path) -> dict:
    trace = {"steps": []}
    t = c["taste"]
    profile, assets = t["profile"], t["assets"]
    chosen = next(x for x in c["concepts"] if x["id"] == c["chosen"])
    verdict = next((j for j in t["judgments"] if j["id"] == chosen["id"]), {})
    usable = {a["id"] for a in profile.get("assets", []) if a.get("usable")}
    by_id = {a["id"]: a for a in assets if a["id"] in usable}
    problems = []
    for attempt in (1, 2):
        print(f"   taste: write (attempt {attempt})")
        req = await asyncio.to_thread(taste.write, profile, chosen, verdict, assets, LENGTH, ASPECT,
                                      taste_model(), trace, problems)
        problems = taste.check(req, profile, by_id)
        trace["steps"][-1]["rule_problems"] = problems
        if not problems:
            break
        print("   rule problems: " + "; ".join(problems))
    _log(tracer, trace)
    ids = req.get("image_ids", [])
    prompt = re.sub(r"@Image(\d+)", lambda m: f"[{ids[int(m.group(1)) - 1]}]"
                    if int(m.group(1)) <= len(ids) else m.group(0), req["prompt"])
    return {"concept": chosen.get("one_line_idea", ""),
            "tagline": profile.get("brand_line") or chosen.get("title", ""),
            "brand_color": next((x for x in profile.get("colours", []) if re.fullmatch(r"#[0-9a-fA-F]{6}", str(x))), "#111111"),
            "music_prompt": "",
            "native_audio": True,
            "aspect_ratio": req.get("aspect_ratio", ASPECT),
            "shots": [{"prompt": prompt, "image_ids": ids, "duration": int(req["duration"])}],
            "on_screen_text": req.get("on_screen_text", []),
            "rule_problems": problems}


_tom_build = h.build_requests


def build_requests(p, r, model, res):
    reqs = _tom_build(p, r, model, res)
    for q in reqs:
        q["args"]["prompt"] = re.sub(r"\s*\(img_\d+\)", "", q["args"]["prompt"])
        if p.get("native_audio"):
            q["args"]["generate_audio"] = True
        q["args"]["aspect_ratio"] = p.get("aspect_ratio", q["args"]["aspect_ratio"])
    return reqs


def taste_model():
    return h.LLM_MODEL


_tom_generate, _tom_assemble = h.generate, h.assemble


async def generate(tracer, reqs, p, out):
    """Native-audio films skip Tom's separate music track."""
    if not p.get("native_audio"):
        return await _tom_generate(tracer, reqs, p, out)
    cache = {}
    async def one(q):
        urls = []
        for im in q["images"]:
            if im["path"] not in cache:
                cache[im["path"]] = await h.fal_client.upload_file_async(im["path"])
            urls.append(cache[im["path"]])
        res = await h.call_fal(tracer, f"seedance-{q['shot']}", q["endpoint"],
                               {**q["args"], "image_urls": urls})
        return str(h.download(res["video"]["url"], out / f"shot_{q['shot']}.mp4"))
    clips = await asyncio.gather(*(one(q) for q in reqs))
    return {"clips": clips, "music": None}


def assemble(tracer, p, brand, g, out):
    """Keep Seedance's own sound. No end card: the film ends where Seedance ends it."""
    if g.get("music"):
        return _tom_assemble(tracer, p, brand, g, out)
    t0 = h.time.time()
    final = out / "final.mp4"
    clips = g["clips"]
    if len(clips) == 1:
        h.ffmpeg("-i", clips[0], "-c", "copy", final)
    else:
        inputs = [x for c in clips for x in ("-i", c)]
        chain = "".join(f"[{i}:v][{i}:a]" for i in range(len(clips)))
        h.ffmpeg(*inputs, "-filter_complex", f"{chain}concat=n={len(clips)}:v=1:a=1[v][a]",
                 "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-c:a", "aac", final)
    tracer.add("assemble", "ffmpeg", g, {"video": str(final), "seconds": h.duration_of(final)},
               int((h.time.time() - t0) * 1000))
    return final


h.concepts, h.plan, h.build_requests = taste_concepts, taste_plan, build_requests
h.generate, h.assemble = generate, assemble


if __name__ == "__main__":
    h.load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target")
    ap.add_argument("--until", choices=h.STAGES)
    ap.add_argument("--redo", choices=h.STAGES)
    ap.add_argument("--model", choices=list(h.SEEDANCE), default="2.5")
    ap.add_argument("--res", choices=list(h.RES_DIMS), default="480p")
    ap.add_argument("--auto", action="store_true")
    a = ap.parse_args()
    h.AUTO = a.auto
    needs_fal = a.until not in ("research", "dna", "concepts", "plan")
    key = os.getenv("FAL_KEY", "").strip()
    if needs_fal and (not key or ":" not in key):
        sys.exit("FAL_KEY missing in .env. Use --until plan to test the free stages.")
    asyncio.run(h.run(a.target, a.until or "", a.redo, a.model, a.res))
