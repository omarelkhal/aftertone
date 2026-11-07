"""Unit tests for media ducking helpers (no live audio required)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from media_duck import (
    DuckPlan,
    _ease_in_out,
    _parse_wpctl_volume,
    _ramp_volumes,
    _wpctl_stream_ids_from_status,
    begin_media_duck,
    duck_plan_from_cfg,
    end_media_duck,
    media_duck_fade_ms,
    media_duck_percent,
    normalize_media_duck,
)


_FAKE_STATUS = """\
PipeWire 'pipewire-0'
Audio
 ├─ Sinks:
 │  *   88. Speakers    [vol: 1.00]
 │
 └─ Streams:
        80. GNOME Settings
             63. monitor_FR
             64. input_FL
        95. Google Chrome
             83. output_FR
             94. output_FL
        101. spotify
             102. output_FL
Video
 └─ Streams:
"""


def test_normalize_media_duck():
    assert normalize_media_duck("duck") == "duck"
    assert normalize_media_duck("DUCKING") == "duck"
    assert normalize_media_duck("pause") == "pause"
    assert normalize_media_duck("off") == "off"
    assert normalize_media_duck("") == "off"
    assert normalize_media_duck(None) == "off"


def test_media_duck_percent_clamped():
    assert media_duck_percent(25) == 25
    assert media_duck_percent(-5) == 0
    assert media_duck_percent(200) == 100
    assert media_duck_percent("nope") == 25


def test_duck_plan_from_cfg():
    plan = duck_plan_from_cfg(
        {
            "media_duck": "duck",
            "media_duck_percent": 30,
            "media_duck_fade_ms": 400,
        }
    )
    assert plan.mode == "duck"
    assert plan.percent == 30
    assert plan.fade_ms == 400


def test_media_duck_fade_ms_clamped():
    assert media_duck_fade_ms(280) == 280
    assert media_duck_fade_ms(-1) == 0
    assert media_duck_fade_ms(9999) == 1500


def test_ease_in_out_endpoints():
    assert _ease_in_out(0.0) == 0.0
    assert _ease_in_out(1.0) == 1.0
    assert 0.4 < _ease_in_out(0.5) < 0.6


def test_ramp_volumes_instant(monkeypatch):
    seen: list[tuple[int, float]] = []

    def set_vol(sid: int, vol: float) -> None:
        seen.append((sid, round(vol, 4)))

    _ramp_volumes([(1, 1.0, 0.25)], fade_ms=0, set_volume=set_vol)
    assert seen == [(1, 0.25)]


def test_ramp_volumes_steps(monkeypatch):
    seen: list[float] = []

    def set_vol(_sid: int, vol: float) -> None:
        seen.append(round(vol, 4))

    monkeypatch.setattr("media_duck.time.sleep", lambda _s: None)
    _ramp_volumes([(7, 1.0, 0.0)], fade_ms=200, set_volume=set_vol)
    assert seen[0] < 1.0
    assert seen[-1] == 0.0
    assert len(seen) >= 3


def test_parse_wpctl_volume():
    assert _parse_wpctl_volume("Volume: 1.00\n") == 1.0
    assert _parse_wpctl_volume("Volume: 0.25 [MUTED]\n") == 0.25
    assert _parse_wpctl_volume("") is None


def test_wpctl_stream_ids_from_status():
    ids = _wpctl_stream_ids_from_status(_FAKE_STATUS)
    names = {n for _i, n in ids}
    assert "Google Chrome" in names
    assert "spotify" in names
    assert "GNOME Settings" in names
    # Channel lines must not appear as streams
    assert not any("output_" in n for _i, n in ids)


def test_off_mode_is_noop(monkeypatch):
    calls: list[str] = []

    def boom(*_a, **_k):
        calls.append("boom")
        raise AssertionError("should not run")

    monkeypatch.setattr("media_duck._wpctl_available", lambda: True)
    monkeypatch.setattr("media_duck._apply_duck_wpctl", boom)
    plan = DuckPlan(mode="off", percent=25)
    begin_media_duck(plan)
    end_media_duck(plan)
    assert calls == []


def test_duck_wpctl_apply_and_restore(monkeypatch):
    applied: list[tuple[int, float]] = []
    restored: list[tuple[int, float]] = []

    monkeypatch.setattr("media_duck._wpctl_available", lambda: True)
    monkeypatch.setattr("media_duck._pactl_available", lambda: False)

    def fake_apply(percent: int, fade_ms: int):
        assert percent == 25
        assert fade_ms == 280
        applied.append((95, 1.0))
        return [(95, 1.0)]

    def fake_restore(saved, fade_ms: int):
        assert fade_ms == 280
        restored.extend(saved)

    monkeypatch.setattr("media_duck._apply_duck_wpctl", fake_apply)
    monkeypatch.setattr("media_duck._restore_duck_wpctl", fake_restore)

    plan = DuckPlan(mode="duck", percent=25)
    begin_media_duck(plan)
    assert plan.backend == "wpctl"
    assert plan.restored == [(95, 1.0)]
    end_media_duck(plan)
    assert restored == [(95, 1.0)]
    assert plan.restored == []
