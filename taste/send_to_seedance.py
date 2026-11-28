# /// script
# requires-python = ">=3.9"
# dependencies = ["fal-client", "python-dotenv"]
# ///
"""
Send a taste-step request to Seedance 2.5 on fal and save the video.

    uv run taste/send_to_seedance.py taste/runs/<run>/prompt.json
    uv run taste/send_to_seedance.py taste/runs/<run>/prompt.json --draft   # cheap 480p preview

Needs FAL_KEY in the environment or a .env file. This costs money: at 720p a
15-second film is roughly $7 (fal pricing, Nov 2026). Use --draft first.
Local images listed under "upload_first" are uploaded to fal before sending.
"""

import argparse
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

import fal_client
from dotenv import load_dotenv


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("prompt_json")
    ap.add_argument("--draft", action="store_true", help="480p draft preview")
    a = ap.parse_args()
    load_dotenv()
    if not os.getenv("FAL_KEY"):
        sys.exit("FAL_KEY not set. Put FAL_KEY=... in a .env file.")

    src = Path(a.prompt_json)
    req = json.loads(src.read_text())
    args = dict(req["arguments"])
    uploads = req.get("upload_first", {})
    if uploads:
        urls = []
        for u in args.get("image_urls", []):
            if u.startswith("UPLOAD:"):
                path = u[len("UPLOAD:"):]
                print(f"  uploading {path}")
                u = fal_client.upload_file(path)
            urls.append(u)
        args["image_urls"] = urls
    if a.draft:
        args["draft"] = True

    print(f"  -> {req['endpoint']} ({args.get('duration')}s, {args.get('aspect_ratio')})")
    t0 = time.time()
    result = fal_client.subscribe(req["endpoint"], arguments=args, with_logs=False)
    ms = int((time.time() - t0) * 1000)
    out = src.parent / ("draft.mp4" if a.draft else "final.mp4")
    urllib.request.urlretrieve(result["video"]["url"], out)
    (src.parent / "seedance_result.json").write_text(json.dumps(
        {"endpoint": req["endpoint"], "arguments": args, "result": result, "duration_ms": ms},
        indent=2))
    print(f"  <- done in {ms / 1000:.0f}s: {out}")


if __name__ == "__main__":
    main()
