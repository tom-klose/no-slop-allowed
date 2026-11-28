# Taste step

Sits after the brand scrape. Turns brand research into one Seedance 2.5 request, held to Assaf's taste.

```
brand scrape  →  taste_step.py  →  prompt.json  →  send_to_seedance.py  →  final.mp4
```

## Run

```bash
python3 taste/taste_step.py --scrape brand_omni_runs/<run> --brief briefs/02-nike.md
uv run taste/send_to_seedance.py taste/runs/<run>/prompt.json --draft
```

Or inside Tom's harness (replaces its concepts and plan stages, uses Seedance 2.5 with its own sound):

```bash
uv run harness_v1_taste.py briefs/01-ep-133.md --until plan   # free
uv run harness_v1_taste.py outputs/<run> --model 2.5           # generate
```

Needs the `claude` CLI signed in. Sending needs `FAL_KEY`.

## Stages

1. **Read:** research to brand profile; picks the usable brand images.
2. **Ideate:** 5 concepts, each on different axes drawn by code.
3. **Judge:** each concept scored against the taste profile; best one kept.
4. **Write:** one Seedance 2.5 prompt, checked against the rules; one retry.

## Files

- `taste-guide-video.md`: the standard
- `taste-profile-video.md`: how concepts are judged
- `prompt-rules.md`: how Seedance prompts are written
- `axes.md`: concept types and visual styles for variety

Edit these to change taste. No code changes needed.

## Output

`taste/runs/<brand>-<time>/`: `prompt.json` (endpoint and arguments for fal), `prompt.md` (readable), `profile.json`, `concepts.json`, `judging.json`, `trace.json` (for `traces.json`).
