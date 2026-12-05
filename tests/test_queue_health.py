"""Guards against the two ways the publish lane went quiet in Oct/Nov 2026:
an empty queue that exited green, and queued items committed without covers."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from content_engine.config import load_settings

_MANUAL = Path(__file__).resolve().parents[1] / "_manual"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _MANUAL / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


queue_health = _load("queue_health")
publish_queue = _load("publish_queue")

RAW = queue_health.RAW_PREFIX + "main/assets/posts/"


def _item(queue: Path, name: str, **fields) -> Path:
    queue.mkdir(parents=True, exist_ok=True)
    data = {"repo": "o/r", "title": "T", "summary": "s", "tags": [],
            "body_markdown": "b", "repo_url": "https://github.com/o/r"}
    data.update(fields)
    p = queue / name
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


# --- queue_health -----------------------------------------------------------------

def test_item_with_committed_cover_is_ok(tmp_path):
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "0001-a.jpg").write_bytes(b"jpg")
    q = tmp_path / "queue"
    _item(q, "0001-a.json", image_url=RAW + "0001-a.jpg")
    assert queue_health.missing_covers(q, assets) == []


def test_missing_image_url_is_flagged(tmp_path):
    q = tmp_path / "queue"
    _item(q, "0001-a.json", image_prompt="a robot")
    assert queue_health.missing_covers(q, tmp_path) == [("0001-a.json", "no image_url")]


def test_image_url_without_committed_jpg_is_flagged(tmp_path):
    q = tmp_path / "queue"
    _item(q, "0001-a.json", image_url=RAW + "0001-a.jpg")
    [(name, why)] = queue_health.missing_covers(q, tmp_path)
    assert name == "0001-a.json" and "not in assets/posts" in why


def test_pollinations_is_flagged(tmp_path):
    q = tmp_path / "queue"
    _item(q, "0001-a.json", image_url="https://image.pollinations.ai/prompt/x")
    assert "pollinations" in queue_health.missing_covers(q, tmp_path)[0][1]


def test_fix_command_lists_prefixes_in_order(tmp_path):
    q = tmp_path / "queue"
    _item(q, "0002-b.json")
    _item(q, "0001-a.json")
    cmd = queue_health.cover_fix_command(queue_health.missing_covers(q, tmp_path))
    assert cmd == "python _manual/make_covers_chatgpt.py 0001 0002"


# --- publish_queue: empty queue and runway warnings ----------------------------------

def _run(monkeypatch, tmp_path, mode: str) -> int:
    s = load_settings(env={"PUBLISH_MODE": mode, "ENABLED_PUBLISHERS": "dryrun"},
                      load_dotenv_file=False)
    monkeypatch.setattr(publish_queue, "load_settings", lambda: s)
    monkeypatch.setattr(publish_queue, "QUEUE", tmp_path / "queue")
    monkeypatch.setattr(publish_queue, "PUBLISHED", tmp_path / "published")
    return publish_queue.main()


def test_empty_queue_fails_a_live_run(monkeypatch, tmp_path, capsys):
    assert _run(monkeypatch, tmp_path, "live") == 1
    out = capsys.readouterr().out
    assert '"empty_queue"' in out and "::error" in out


def test_empty_queue_is_fine_for_a_dry_run(monkeypatch, tmp_path, capsys):
    assert _run(monkeypatch, tmp_path, "dry_run") == 0
    assert "::error" not in capsys.readouterr().out


def test_low_runway_and_coverless_items_warn(monkeypatch, tmp_path, capsys):
    q = tmp_path / "queue"
    _item(q, "0001-a.json", image_url="https://example.com/a.jpg")
    _item(q, "0002-b.json")
    assert _run(monkeypatch, tmp_path, "dry_run") == 0
    out = capsys.readouterr().out
    assert "::warning title=Publish queue running low::2 item(s) left" in out
    assert "::warning title=Queued items without covers::0002-b.json" in out
    assert "make_covers_chatgpt.py 0002" in out


def test_healthy_queue_has_no_warnings(monkeypatch, tmp_path, capsys):
    q = tmp_path / "queue"
    for i in range(1, 6):
        _item(q, f"000{i}-x.json", image_url="https://example.com/x.jpg")
    assert _run(monkeypatch, tmp_path, "dry_run") == 0
    assert "::warning" not in capsys.readouterr().out
