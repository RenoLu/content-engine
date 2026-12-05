"""Health checks for the publish queue: which items are missing a cover.

The daily publish job holds on any item without a committed ChatGPT cover, so a
queue item committed without one silently stalls the whole lane. This module is
the one place that decides "has a usable cover", shared by:

  * publish_queue.py   warns about upcoming items that will block
  * enqueue.py / batch_enqueue.py   remind right after queuing
  * the queue-check workflow   fails a push that commits a coverless item

Run it directly to check the queue (exit 1 if any item lacks a cover):

  python _manual/queue_health.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
QUEUE = HERE / "queue"
ASSETS = HERE.parent / "assets" / "posts"
RAW_PREFIX = "https://raw.githubusercontent.com/RenoLu/content-engine/"


def cover_problem(item: Path, assets: Path = ASSETS) -> str | None:
    """Why this queue item has no usable cover, or None when it has one."""
    try:
        data = json.loads(item.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return f"unreadable ({exc.__class__.__name__})"
    url = (data.get("image_url") or "").strip()
    if not url:
        return "no image_url"
    if "pollinations" in url:
        return "pollinations image_url (banned)"
    if url.startswith(RAW_PREFIX):
        # A cover hosted in this repo must actually be committed, or the raw URL 404s.
        name = url.rsplit("/", 1)[-1]
        if not (assets / name).exists():
            return f"image_url points at {name}, which is not in assets/posts/"
    return None


def missing_covers(queue: Path = QUEUE, assets: Path = ASSETS) -> list[tuple[str, str]]:
    """(filename, reason) for every queue item without a usable cover, in publish order."""
    if not queue.exists():
        return []
    out = []
    for item in sorted(queue.glob("*.json")):
        problem = cover_problem(item, assets)
        if problem:
            out.append((item.name, problem))
    return out


def cover_fix_command(missing: list[tuple[str, str]]) -> str:
    prefixes = " ".join(name.split("-")[0] for name, _ in missing)
    return f"python _manual/make_covers_chatgpt.py {prefixes}"


def main() -> int:
    missing = missing_covers()
    total = len(list(QUEUE.glob("*.json"))) if QUEUE.exists() else 0
    if not missing:
        print(f"queue ok: {total} item(s), all with covers")
        return 0
    print(f"{len(missing)} of {total} queued item(s) have no usable cover:")
    for name, why in missing:
        print(f"  {name}: {why}")
    print(f"fix: {cover_fix_command(missing)}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
