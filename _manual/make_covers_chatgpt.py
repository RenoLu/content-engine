"""Generate article cover images through ChatGPT in the user's own browser (Kimi WebBridge).

Why not the engine's Pollinations path: flux renders these prompts as glossy photoreal
3D on a saturated background and sprinkles garbled pseudo-text over every paper and
screen, which fails the house look (flat vector, isometric, teal and slate-blue on soft
near-white, no lettering anywhere). Every cover from 0001 to 0034 came from ChatGPT, so
this keeps the set consistent. Pollinations stays the CI-safe fallback for anything
published without a committed jpg.

Requires: Kimi daemon at 127.0.0.1:10086, the extension connected, and that browser
logged into chatgpt.com. One tab at a time, so this runs strictly sequentially.

Usage:
  python _manual/make_covers_chatgpt.py 0035 0036 ...     # prefixes to generate
  python _manual/make_covers_chatgpt.py --all             # every queue item missing a jpg
  python _manual/make_covers_chatgpt.py --all --loop      # keep going across image limits
  python _manual/make_covers_chatgpt.py --all --loop --cooldown-hours 12

The ChatGPT Free plan allows about five images per 24 hours. With --loop, hitting the limit
(or a failed image) ends the wave, the script waits out the cooldown and then resumes
with whatever is still missing. Finished covers are never regenerated. Exit code is 0
only when every requested cover exists.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent
QUEUE = HERE / "queue"
PUBLISHED = HERE / "published"
ASSETS = HERE.parent / "assets" / "posts"
RAW = "https://raw.githubusercontent.com/RenoLu/content-engine/main/assets/posts/"
BASE = "http://127.0.0.1:10086/command"
SESSION = "cover-gen"

# The house look, stated positively then fenced with an explicit ban on lettering.
# gpt-image respects the ban; flux does not.
STYLE = (
    "Style: flat vector editorial illustration, isometric, clean crisp shapes, matte "
    "surfaces, teal and slate-blue palette on a soft near-white background, subtle "
    "dot-grid and faint circle accents, generous negative space. Not photorealistic, "
    "not a glossy 3D product render, no depth-of-field blur. "
    "Absolutely no text anywhere in the image: no letters, words, numbers, logos, "
    "brand marks, signage or captions. Every document, screen, label and card face is "
    "blank or carries plain grey placeholder bars. Readable as a small thumbnail: one "
    "clear subject, no clutter."
)


def cmd(action: str, args: dict, timeout: int = 180) -> dict:
    body = json.dumps({"action": action, "args": args, "session": SESSION}).encode()
    req = urllib.request.Request(BASE, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def ev(code: str, timeout: int = 180):
    r = cmd("evaluate", {"code": code}, timeout)
    if not r.get("ok"):
        raise RuntimeError(f"evaluate failed: {r.get('error')}")
    return r["data"]["value"]


JS_FILL = r"""((prompt) => {
  const ta = document.querySelector('#prompt-textarea, div[contenteditable="true"]');
  if (!ta) return 'no composer';
  ta.focus();
  document.execCommand('selectAll', false, null);
  document.execCommand('insertText', false, prompt);
  return (ta.innerText || ta.value || '').length;
})"""

JS_CLICK_SEND = r"""(() => {
  const btn = document.querySelector('[data-testid="send-button"]')
           || [...document.querySelectorAll('button')].find(b => /^(send|submit)$/i.test(b.getAttribute('aria-label') || ''));
  if (!btn) return 'no send button';
  if (btn.disabled) return 'send disabled';
  btn.click();
  return 'sent';
})()"""

# Signed-out visitors get a chat box too, so look for the log-in button, not the composer.
JS_SIGNED_OUT = r"""(() => location.host !== 'chatgpt.com' ||
  [...document.querySelectorAll('button, a')].some(b => /^log in$/i.test(b.innerText.trim())))()"""

# A generated image is a large <img> served from oaiusercontent; avatars and icons are small.
JS_FIND_IMAGE = r"""(() => {
  const imgs = [...document.querySelectorAll('img')].filter(i =>
    (i.naturalWidth || 0) >= 512 &&
    /oaiusercontent|blob:|\/backend-api\/(estuary\/)?content/.test(i.src || ''));
  const last = imgs[imgs.length - 1];
  return last ? last.src : '';
})()"""

JS_STAGE = r"""(async (url) => {
  const r = await fetch(url);
  const buf = await r.arrayBuffer();
  const bytes = new Uint8Array(buf);
  let bin = '';
  const CH = 0x8000;
  for (let i = 0; i < bytes.length; i += CH) {
    bin += String.fromCharCode.apply(null, bytes.subarray(i, i + CH));
  }
  window.__cover = btoa(bin);
  return window.__cover.length;
})"""


def send_prompt(prompt: str) -> None:
    """Two steps with a pause: ChatGPT's composer re-renders after the insert, and an
    async evaluate spanning that re-render loses its promise ("Promise was collected")."""
    n = ev(f"({JS_FILL})({json.dumps(prompt)})")
    if not isinstance(n, int) or n < 50:
        raise RuntimeError(f"prompt did not land in the composer: {n}")
    time.sleep(2)
    out = ev(JS_CLICK_SEND)
    if out != "sent":
        raise RuntimeError(f"could not send the prompt: {out}")


# Only text after the last "ChatGPT said:" heading is searched, so our own prompt can never
# match. (The data-message-author-role attribute used for this was gone by 2026-12.)
# Seen on Free, 2026-12-03: "There's not enough usage available on your plan to create
# images right now, but more will be available tomorrow after 1:12 AM."
JS_LIMIT = r"""(() => {
  const body = (document.querySelector('main') || document.body).innerText;
  const at = body.lastIndexOf('ChatGPT said:');
  const reply = at < 0 ? '' : body.slice(at + 13);
  const alerts = [...document.querySelectorAll('[role="alert"]')].map(a => a.innerText).join(' ');
  const text = (reply + ' ' + alerts).replace(/\s+/g, ' ').trim();
  const hit = /not enough usage|(image|creat|generat|plan)[^.]{0,80}limit|limit[^.]{0,80}(image|creat|generat|reset)|too many requests/i;
  return hit.test(text) ? text.slice(0, 300) : '';
})()"""


class ImageLimit(Exception):
    """ChatGPT refused because the plan's image allowance is used up."""


class NotLoggedIn(Exception):
    """The browser is signed out of ChatGPT, so image generation is unavailable."""


def wait_for_image(timeout_s: int = 720, poll: int = 15) -> str:
    """Generation runs 4 to 8 minutes for these prompts, and the <img> only appears when
    it is done, so poll patiently rather than declaring failure at five minutes."""
    deadline = time.time() + timeout_s
    seen = ""
    while time.time() < deadline:
        time.sleep(poll)
        src = ev(JS_FIND_IMAGE)
        if src and src != seen:
            # let the full-resolution swap settle, then re-read
            time.sleep(6)
            return ev(JS_FIND_IMAGE) or src
        limit = ev(JS_LIMIT)
        if limit:
            raise ImageLimit(limit)
    return ""


def pull_bytes(url: str) -> bytes:
    """Read the image through the page, so signed URLs and blob: both work."""
    total = int(ev(f"({JS_STAGE})({json.dumps(url)})", timeout=180))
    chunk = 120_000
    parts: list[str] = []
    for start in range(0, total, chunk):
        parts.append(ev(f"window.__cover.slice({start},{start + chunk})"))
    ev("window.__cover = ''; 1")
    return base64.b64decode("".join(parts))


def to_jpg(data: bytes, dest: Path) -> int:
    from PIL import Image
    img = Image.open(io.BytesIO(data)).convert("RGB")
    if img.width != 1280:
        img = img.resize((1280, round(img.height * 1280 / img.width)), Image.LANCZOS)
    img.save(dest, "JPEG", quality=88, optimize=True)
    return dest.stat().st_size


def new_chat() -> None:
    cmd("navigate", {"url": "https://chatgpt.com/", "newTab": False, "group_title": "Cover gen"})
    time.sleep(7)
    if ev(JS_SIGNED_OUT):
        raise NotLoggedIn("sign in to chatgpt.com in the Kimi browser")


def pending(args: list[str]) -> list[Path]:
    """Items that still need a cover, in publish order. Re-read before every wave because
    the daily job may have moved an item to published/ during a cooldown."""
    items = []
    pool = sorted(QUEUE.glob("*.json"))
    if args:  # explicit prefixes may also name already-published items
        pool += sorted(PUBLISHED.glob("*.json"))
    for f in pool:
        prefix = f.stem.split("-")[0]
        if args and prefix not in args:
            continue
        if (ASSETS / f"{f.stem}.jpg").exists():
            continue  # already has a ChatGPT cover
        items.append(f)
    return items


def run_wave(items: list[Path]) -> str:
    """Generate until done or stopped. Returns "done", "limit", "signed_out" or "failed"."""
    fails = 0
    skipped = 0
    for f in items:
        item = json.loads(f.read_text(encoding="utf-8"))
        subject = (item.get("image_prompt") or "").strip()
        if not subject:
            print(f"SKIP {f.stem}: no image_prompt")
            skipped += 1
            continue
        prompt = (f"Create a 16:9 article cover illustration. Subject: {subject} {STYLE}")
        print(f"{f.stem}: sending prompt")
        try:
            new_chat()
            send_prompt(prompt)
            url = wait_for_image()
        except NotLoggedIn as e:
            print(f"  STOP {f.stem}: {e}")
            return "signed_out"
        except ImageLimit as e:
            print(f"  LIMIT {f.stem}: {e}")
            return "limit"
        except (RuntimeError, OSError) as e:
            print(f"  ERROR {f.stem}: {e}")
            url = ""
        if not url:
            fails += 1
            print(f"  FAILED {f.stem}: no image appeared")
            if fails >= 2:
                print("  stopping: 2 failures in a row (likely the ChatGPT image cap)")
                return "limit"
            continue
        fails = 0
        data = pull_bytes(url)
        dest = ASSETS / f"{f.stem}.jpg"
        size = to_jpg(data, dest)
        item["image_url"] = RAW + dest.name
        f.write_text(json.dumps(item, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"  wrote {dest.name} ({size // 1024} KB)")
    return "failed" if (fails or skipped) else "done"


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate article covers through ChatGPT.")
    ap.add_argument("prefixes", nargs="*", help="queue prefixes, e.g. 0105 0106")
    ap.add_argument("--all", action="store_true", help="every queue item missing a jpg")
    ap.add_argument("--loop", action="store_true", help="wait out image limits and resume")
    ap.add_argument("--cooldown-hours", type=float, default=24.0)
    ap.add_argument("--max-waves", type=int, default=20, help="stop looping after this many")
    opt = ap.parse_args()
    if not opt.prefixes and not opt.all:
        ap.error("name prefixes or pass --all")
    sys.stdout.reconfigure(line_buffering=True)

    for wave in range(1, (opt.max_waves if opt.loop else 1) + 1):
        items = pending(opt.prefixes)
        if not items:
            print("nothing to generate")
            return 0
        print(f"wave {wave}: {len(items)} cover(s) to make")
        status = run_wave(items)
        left = len(pending(opt.prefixes))
        print(f"wave {wave} ended: {status}, {left} left")
        if not left:
            return 0
        # Waiting cannot fix a signed-out browser, so hand back to the user at once.
        if status == "signed_out" or not opt.loop or wave == opt.max_waves:
            return 1
        resume = time.strftime("%a %H:%M", time.localtime(time.time() + opt.cooldown_hours * 3600))
        print(f"cooling down {opt.cooldown_hours:g}h, resuming about {resume}")
        time.sleep(opt.cooldown_hours * 3600)
    return 1


if __name__ == "__main__":
    sys.exit(main())
