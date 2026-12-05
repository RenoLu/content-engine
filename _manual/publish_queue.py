"""Publish the oldest queued article. NO model needed — run by the GitHub Action.

Content is pre-generated locally (the agent authors + gates it) and committed to
``_manual/queue/*.json`` (oldest filename first). This script only POSTs, so CI
never needs a model API or Anthropic credit. Each queue item::

    {"repo":"owner/name","generated_at":"...","title","summary","tags",
     "body_markdown","repo_url","canonical_url"}

Idempotency is the queue itself: a successful LIVE publish MOVES the item to
``_manual/published/`` (the Action commits that move), so it is never re-posted.
A dry-run never moves anything. The scheduled cron fires once/day.

A live run with an empty queue exits non-zero. It used to exit 0, which let the
lane post nothing for 15 days (2026-10-31 to 11-14) behind green runs. Low runway
and upcoming items without a cover are flagged as GitHub warning annotations.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from content_engine import imagegen
from content_engine.config import load_settings
from content_engine.models import ImageAsset, Post
from content_engine.publishers import build_publishers

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
from queue_health import cover_fix_command, missing_covers  # noqa: E402

# Warn once this many items or fewer are left, so the queue is refilled before it runs dry.
LOW_RUNWAY = 3
QUEUE = HERE / "queue"
PUBLISHED = HERE / "published"


def _queue_files() -> list[Path]:
    return sorted(QUEUE.glob("*.json")) if QUEUE.exists() else []


def _build_image(data: dict, s) -> "ImageAsset | None":
    """The item's committed ChatGPT cover (``image_url``), or None.

    Never generates an image here: Pollinations is banned (2026-10-19) and the
    ChatGPT covers can only be made locally through the browser. Disabled with
    POST_IMAGE=false."""
    if s.get_env("POST_IMAGE", "true").lower() != "true":
        return None
    url = (data.get("image_url") or "").strip()
    if not url or "pollinations" in url:
        return None
    return ImageAsset(url=url, alt=f"Illustration for: {data.get('title', '')}")


def main() -> int:
    s = load_settings()
    mode = s.publish_mode
    live = mode == "live"

    files = _queue_files()
    if not files:
        print(json.dumps({"status": "empty_queue", "mode": mode,
                          "fix": "author new articles and enqueue them, with covers"}))
        if live:
            print("::error title=Publish queue is empty::Nothing was posted today. "
                  "Refill _manual/queue/ (with covers) to resume daily posts.")
            return 1
        return 0

    item = files[0]
    data = json.loads(item.read_text(encoding="utf-8"))
    if (live and s.get_env("POST_IMAGE", "true").lower() == "true"
            and _build_image(data, s) is None):
        # Hold rather than publish without a cover. Exit non-zero so the run goes
        # red instead of looking healthy; generate the cover locally to unblock.
        print(json.dumps({"status": "waiting_for_cover", "mode": mode,
                          "queue_item": item.name,
                          "fix": "python _manual/make_covers_chatgpt.py " + item.stem.split("-")[0]}))
        return 1
    post = Post(
        title=data["title"],
        body_markdown=data["body_markdown"],
        summary=data["summary"],
        tags=list(data.get("tags", [])),
        canonical_url=data.get("canonical_url"),
        repo_url=data.get("repo_url"),
    )
    post.image = _build_image(data, s)
    repo = data.get("repo", item.stem)

    results = []
    posted = False
    for pub in build_publishers(s):
        dry = (pub.name == "dryrun") or (not live)
        res = pub.publish(post, dry_run=dry)
        if not dry and res.ok:
            posted = True
        results.append(res)

    if live and posted:
        status = "published"
        PUBLISHED.mkdir(parents=True, exist_ok=True)
        item.rename(PUBLISHED / item.name)
    elif live:
        status = "failed"   # leave queued to retry next run
    else:
        status = "dry_run"  # never consumes the queue

    print(json.dumps({
        "status": status,
        "mode": mode,
        "repo": repo,
        "queue_item": item.name,
        "remaining_in_queue": len(_queue_files()),
        "publish_results": [r.to_dict() for r in results],
    }, ensure_ascii=False, indent=2))
    _warn_about_runway(QUEUE)
    return 0 if status in ("published", "dry_run") else 1


def _warn_about_runway(queue: Path) -> None:
    """GitHub annotations for problems that will stop tomorrow's run, raised today."""
    remaining = len(sorted(queue.glob("*.json"))) if queue.exists() else 0
    if remaining <= LOW_RUNWAY:
        print(f"::warning title=Publish queue running low::{remaining} item(s) left "
              f"(about {remaining} day(s) of posts). Refill _manual/queue/ with covers.")
    missing = missing_covers(queue)
    if missing:
        names = ", ".join(name for name, _ in missing)
        print(f"::warning title=Queued items without covers::{names}. The run will hold "
              f"on the first of these. Fix: {cover_fix_command(missing)}")


if __name__ == "__main__":
    raise SystemExit(main())
