"""The cover script's cooldown loop: it must outlast the ChatGPT image limit, never
redo finished covers, and not sit in a cooldown that waiting cannot fix."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "_manual" / "make_covers_chatgpt.py"


@pytest.fixture
def covers(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("make_covers_chatgpt", _PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for name in ("QUEUE", "PUBLISHED", "ASSETS"):
        d = tmp_path / name.lower()
        d.mkdir()
        monkeypatch.setattr(mod, name, d)
    for n in range(1, 4):
        (mod.QUEUE / f"000{n}-x.json").write_text(json.dumps({"image_prompt": "a robot"}),
                                                  encoding="utf-8")
    mod.sleeps = []
    monkeypatch.setattr(mod.time, "sleep", mod.sleeps.append)
    monkeypatch.setattr(mod, "new_chat", lambda: None)
    monkeypatch.setattr(mod, "send_prompt", lambda prompt: None)
    monkeypatch.setattr(mod, "pull_bytes", lambda url: b"img")
    monkeypatch.setattr(mod, "to_jpg", lambda data, dest: dest.write_bytes(data))
    return mod


def _run(mod, monkeypatch, *argv) -> int:
    monkeypatch.setattr(sys, "argv", ["make_covers_chatgpt.py", *argv])
    # capsys replaces stdout with an object that has no reconfigure
    monkeypatch.setattr(sys.stdout, "reconfigure", lambda **k: None, raising=False)
    return mod.main()


def _outcomes(mod, monkeypatch, outcomes):
    it = iter(outcomes)

    def wait():
        o = next(it)
        if isinstance(o, Exception):
            raise o
        return o
    monkeypatch.setattr(mod, "wait_for_image", wait)


def test_limit_cools_down_then_resumes_with_the_rest(covers, monkeypatch):
    _outcomes(covers, monkeypatch, ["u1", covers.ImageLimit("limit"), "u2", "u3"])
    assert _run(covers, monkeypatch, "--all", "--loop", "--cooldown-hours", "6") == 0
    assert covers.sleeps == [6 * 3600]
    assert len(list(covers.ASSETS.glob("*.jpg"))) == 3


def test_without_loop_the_limit_ends_the_run(covers, monkeypatch):
    _outcomes(covers, monkeypatch, [covers.ImageLimit("limit")])
    assert _run(covers, monkeypatch, "--all") == 1
    assert covers.sleeps == []


def test_signed_out_stops_at_once_even_when_looping(covers, monkeypatch):
    _outcomes(covers, monkeypatch, [covers.NotLoggedIn("sign in")])
    assert _run(covers, monkeypatch, "--all", "--loop") == 1
    assert covers.sleeps == []


def test_item_published_during_cooldown_is_dropped(covers, monkeypatch):
    _outcomes(covers, monkeypatch, [covers.ImageLimit("limit"), "u2", "u3"])
    monkeypatch.setattr(covers.time, "sleep",
                        lambda s: (covers.QUEUE / "0001-x.json").unlink(missing_ok=True))
    assert _run(covers, monkeypatch, "--all", "--loop") == 0
    assert sorted(p.stem for p in covers.ASSETS.glob("*.jpg")) == ["0002-x", "0003-x"]
