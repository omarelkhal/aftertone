"""
Lower or pause other media while Aftertone TTS plays.

Modes (speak_summary.toml ``media_duck``):
  off   — no-op
  duck  — lower other playback streams, restore after (Linux or Windows)
  pause — pause MPRIS players via playerctl, resume after

Best-effort: unavailable audio controls leave playback running.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable, Iterator

_VOLUME_RE = re.compile(r"Volume:\s*([0-9.]+)")
_STREAM_LINE_RE = re.compile(r"^\s+(\d+)\.\s+(\S.*\S)\s*$")
_SINK_INPUT_SHORT_RE = re.compile(r"^(\d+)\s+")

# Do not duck our own TTS clients if they appear in the stream list mid-play.
_SKIP_NAME_SUBSTR = (
    "aplay",
    "tts_daemon",
    "aftertone",
    "portaudio",
    "python3",  # sounddevice often shows as python
)

_DEFAULT_FADE_MS = 280
_DEFAULT_DUCK_PERCENT = 10
_FADE_STEPS = 8


@dataclass
class DuckPlan:
    mode: str = "off"  # off | duck | pause
    percent: int = _DEFAULT_DUCK_PERCENT  # target level while speaking (0–100)
    fade_ms: int = _DEFAULT_FADE_MS  # smooth ramp in/out
    backend: str = ""  # wpctl | pactl | playerctl | ""
    restored: list[tuple[int, float]] = field(default_factory=list)
    paused_players: list[str] = field(default_factory=list)


def normalize_media_duck(raw: object) -> str:
    s = str(raw or "off").strip().lower()
    if s in ("duck", "ducking", "lower"):
        return "duck"
    if s in ("pause", "pause_media", "playerctl"):
        return "pause"
    return "off"


def media_duck_percent(raw: object, default: int = _DEFAULT_DUCK_PERCENT) -> int:
    try:
        n = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(0, min(100, n))


def media_duck_fade_ms(raw: object, default: int = _DEFAULT_FADE_MS) -> int:
    try:
        n = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    # 0 = instant; cap so we never block TTS for seconds
    return max(0, min(1500, n))


def duck_plan_from_cfg(cfg: dict | None) -> DuckPlan:
    cfg = cfg or {}
    return DuckPlan(
        mode=normalize_media_duck(cfg.get("media_duck", "off")),
        percent=media_duck_percent(cfg.get("media_duck_percent")),
        fade_ms=media_duck_fade_ms(cfg.get("media_duck_fade_ms", _DEFAULT_FADE_MS)),
    )


def _ease_in_out(t: float) -> float:
    """Smoothstep 0..1 → 0..1 (gentle start and end)."""
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _ramp_volumes(
    pairs: list[tuple[int, float, float]],
    *,
    fade_ms: int,
    set_volume: Callable[[int, float], None],
) -> None:
    """
    pairs: (stream_id, start_vol, end_vol).
    Fade over fade_ms with eased steps. Instant if fade_ms is 0 or one pair endpoint equal.
    """
    if not pairs:
        return
    if fade_ms <= 0:
        for sid, _start, end in pairs:
            set_volume(sid, end)
        return
    steps = max(3, _FADE_STEPS)
    delay = (fade_ms / 1000.0) / steps
    for i in range(1, steps + 1):
        t = _ease_in_out(i / steps)
        for sid, start, end in pairs:
            set_volume(sid, start + (end - start) * t)
        if i < steps:
            time.sleep(delay)


def _run(cmd: list[str], timeout: float = 2.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _wpctl_available() -> bool:
    return shutil.which("wpctl") is not None


def _pactl_available() -> bool:
    return shutil.which("pactl") is not None


def _playerctl_available() -> bool:
    return shutil.which("playerctl") is not None


def _parse_wpctl_volume(stdout: str) -> float | None:
    m = _VOLUME_RE.search(stdout or "")
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def _wpctl_stream_ids_from_status(status: str) -> list[tuple[int, str]]:
    """Top-level Audio → Streams node ids (Chrome, Spotify, …)."""
    lines = status.splitlines()
    in_audio = False
    in_streams = False
    out: list[tuple[int, str]] = []
    for line in lines:
        if line.startswith("Audio"):
            in_audio = True
            in_streams = False
            continue
        if in_audio and (line.startswith("Video") or line.startswith("Settings")):
            break
        if in_audio and "Streams:" in line:
            in_streams = True
            continue
        if not in_streams:
            continue
        # Child channel lines are more indented and contain output_/input_
        if "output_" in line or "input_" in line or "monitor_" in line:
            continue
        m = _STREAM_LINE_RE.match(line)
        if not m:
            continue
        name = m.group(2).strip()
        if name.endswith(":"):
            continue
        try:
            out.append((int(m.group(1)), name))
        except ValueError:
            continue
    return out


def _wpctl_is_output_stream(node_id: int) -> bool:
    try:
        proc = _run(["wpctl", "inspect", str(node_id)], timeout=1.5)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    text = proc.stdout or ""
    if 'media.class = "Stream/Output/Audio"' in text:
        return True
    # Older WirePlumber may omit quotes differently
    return "Stream/Output/Audio" in text


def _should_skip_stream_name(name: str) -> bool:
    low = name.lower()
    return any(s in low for s in _SKIP_NAME_SUBSTR)


def list_wpctl_playback_streams() -> list[tuple[int, str, float]]:
    """Return (id, name, volume 0.0–1.0+) for duckable playback streams."""
    if not _wpctl_available():
        return []
    try:
        status = _run(["wpctl", "status"], timeout=2.5)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    if status.returncode != 0:
        return []
    found: list[tuple[int, str, float]] = []
    for node_id, name in _wpctl_stream_ids_from_status(status.stdout or ""):
        if _should_skip_stream_name(name):
            continue
        if not _wpctl_is_output_stream(node_id):
            continue
        try:
            vol_proc = _run(["wpctl", "get-volume", str(node_id)], timeout=1.0)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue
        vol = _parse_wpctl_volume(vol_proc.stdout or "")
        if vol is None:
            continue
        found.append((node_id, name, vol))
    return found


def list_pactl_sink_inputs() -> list[tuple[int, float]]:
    """Return (sink_input_id, volume_as_linear_approx) via pactl short + get."""
    if not _pactl_available():
        return []
    try:
        short = _run(["pactl", "list", "short", "sink-inputs"], timeout=2.0)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    if short.returncode != 0:
        return []
    out: list[tuple[int, float]] = []
    for line in (short.stdout or "").splitlines():
        m = _SINK_INPUT_SHORT_RE.match(line)
        if not m:
            continue
        sid = int(m.group(1))
        # Volume from verbose list is painful; use pactl get-sink-input-volume
        try:
            v = _run(["pactl", "get-sink-input-volume", str(sid)], timeout=1.0)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue
        # e.g. "Volume: front-left: 65536 / 100% / 0.00 dB, ..."
        pct = re.search(r"(\d+)%", v.stdout or "")
        if not pct:
            continue
        out.append((sid, int(pct.group(1)) / 100.0))
    return out


def _wpctl_set_volume(node_id: int, vol: float) -> None:
    try:
        _run(["wpctl", "set-volume", str(node_id), f"{max(0.0, vol):.4f}"], timeout=1.0)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass


def _pactl_set_volume(sid: int, vol: float) -> None:
    pct = int(round(max(0.0, min(1.5, vol)) * 100))
    try:
        _run(["pactl", "set-sink-input-volume", str(sid), f"{pct}%"], timeout=1.0)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass


def _apply_duck_wpctl(percent: int, fade_ms: int) -> list[tuple[int, float]]:
    factor = max(0.0, min(1.0, percent / 100.0))
    streams = list_wpctl_playback_streams()
    saved: list[tuple[int, float]] = [(node_id, vol) for node_id, _name, vol in streams]
    pairs = [(node_id, vol, vol * factor) for node_id, _name, vol in streams]
    _ramp_volumes(pairs, fade_ms=fade_ms, set_volume=_wpctl_set_volume)
    return saved


def _restore_duck_wpctl(saved: list[tuple[int, float]], fade_ms: int) -> None:
    pairs: list[tuple[int, float, float]] = []
    for node_id, original in saved:
        try:
            cur_proc = _run(["wpctl", "get-volume", str(node_id)], timeout=1.0)
            cur = _parse_wpctl_volume(cur_proc.stdout or "")
        except (FileNotFoundError, subprocess.TimeoutExpired):
            cur = None
        # Start from live ducked level when possible so the fade-up feels continuous
        start = cur if cur is not None else original
        pairs.append((node_id, start, original))
    _ramp_volumes(pairs, fade_ms=fade_ms, set_volume=_wpctl_set_volume)


def _apply_duck_pactl(percent: int, fade_ms: int) -> list[tuple[int, float]]:
    factor = max(0.0, min(1.0, percent / 100.0))
    streams = list_pactl_sink_inputs()
    saved: list[tuple[int, float]] = list(streams)
    pairs = [(sid, vol, vol * factor) for sid, vol in streams]
    _ramp_volumes(pairs, fade_ms=fade_ms, set_volume=_pactl_set_volume)
    return saved


def _restore_duck_pactl(saved: list[tuple[int, float]], fade_ms: int) -> None:
    pairs: list[tuple[int, float, float]] = []
    for sid, original in saved:
        # Approximate current as ducked level if we cannot re-read
        start = original * 0.25
        pairs.append((sid, start, original))
    # Re-read when possible for smoother restore start
    live = {sid: vol for sid, vol in list_pactl_sink_inputs()}
    pairs = [(sid, live.get(sid, start), end) for sid, start, end in pairs]
    _ramp_volumes(pairs, fade_ms=fade_ms, set_volume=_pactl_set_volume)


def _playerctl_playing() -> list[str]:
    if not _playerctl_available():
        return []
    try:
        proc = _run(["playerctl", "-a", "status"], timeout=2.0)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    # With -a, output can be multi-line; also try --list-all + status per player
    players: list[str] = []
    try:
        listed = _run(["playerctl", "--list-all"], timeout=2.0)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        listed = proc
    for name in (listed.stdout or "").splitlines():
        name = name.strip()
        if not name:
            continue
        try:
            st = _run(["playerctl", "-p", name, "status"], timeout=1.0)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue
        if (st.stdout or "").strip().lower() == "playing":
            players.append(name)
    return players


def _playerctl_pause(players: list[str]) -> None:
    for name in players:
        try:
            _run(["playerctl", "-p", name, "pause"], timeout=1.0)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass


def _playerctl_play(players: list[str]) -> None:
    for name in players:
        try:
            _run(["playerctl", "-p", name, "play"], timeout=1.0)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass


def begin_media_duck(plan: DuckPlan) -> DuckPlan:
    """Apply duck/pause; mutate plan with restore metadata."""
    if plan.mode == "off" or os.name == "nt":
        return plan
    if plan.mode == "pause":
        plan.backend = "playerctl"
        plan.paused_players = _playerctl_playing()
        _playerctl_pause(plan.paused_players)
        return plan
    # duck — prefer WirePlumber (PipeWire), then PulseAudio pactl
    if _wpctl_available():
        plan.backend = "wpctl"
        plan.restored = _apply_duck_wpctl(plan.percent, plan.fade_ms)
        return plan
    if _pactl_available():
        plan.backend = "pactl"
        plan.restored = _apply_duck_pactl(plan.percent, plan.fade_ms)
        return plan
    return plan


def end_media_duck(plan: DuckPlan) -> None:
    if plan.mode == "off":
        return
    if plan.mode == "pause" or plan.backend == "playerctl":
        _playerctl_play(plan.paused_players)
        plan.paused_players = []
        return
    if plan.backend == "wpctl":
        _restore_duck_wpctl(plan.restored, plan.fade_ms)
    elif plan.backend == "pactl":
        _restore_duck_pactl(plan.restored, plan.fade_ms)
    plan.restored = []


@contextmanager
def _windows_duck(plan: DuckPlan) -> Iterator[None]:
    try:
        from comtypes import COMError, CoInitialize, CoUninitialize
        from pycaw.pycaw import AudioUtilities
    except (ImportError, OSError):
        yield
        return

    try:
        CoInitialize()
    except (COMError, OSError):
        yield
        return

    try:
        try:
            sessions = AudioUtilities.GetAllSessions()
        except (COMError, OSError):
            sessions = []

        volumes = {}
        pairs = []
        for index, session in enumerate(sessions):
            try:
                # PID zero is the system sounds session. State 1 means active.
                if session.ProcessId in (0, os.getpid()) or session.State != 1:
                    continue
                volume = session.SimpleAudioVolume
                original = volume.GetMasterVolume()
                target = original * plan.percent / 100
                if volume.GetMute() or target == original:
                    continue
                volumes[index] = volume
                pairs.append((index, original, target))
            except (COMError, OSError):
                # An app can close its session while it is being enumerated.
                continue

        applied = {}

        def set_volume(index: int, level: float) -> None:
            try:
                volumes[index].SetMasterVolume(level, None)
                applied[index] = level
            except (COMError, OSError):
                pass

        try:
            _ramp_volumes(pairs, fade_ms=plan.fade_ms, set_volume=set_volume)
            yield
        finally:
            restore = []
            for index, original, _target in pairs:
                if index not in applied:
                    continue
                try:
                    current = volumes[index].GetMasterVolume()
                    # Preserve a volume change made while speech was playing.
                    if abs(current - applied[index]) < 0.0001:
                        restore.append((index, current, original))
                except (COMError, OSError):
                    continue
            _ramp_volumes(restore, fade_ms=plan.fade_ms, set_volume=set_volume)
    finally:
        CoUninitialize()


@contextmanager
def media_duck_context(cfg: dict | None = None) -> Iterator[DuckPlan]:
    plan = duck_plan_from_cfg(cfg)
    if os.name == "nt" and plan.mode == "duck":
        with _windows_duck(plan):
            yield plan
        return
    begin_media_duck(plan)
    try:
        yield plan
    finally:
        end_media_duck(plan)


def load_hook_cfg(repo_root: str) -> dict:
    path = os.path.join(repo_root, ".cursor", "hooks", "speak_summary.toml")
    if not os.path.isfile(path):
        return {}
    try:
        import sys

        if sys.version_info >= (3, 11):
            import tomllib
        else:
            import tomli as tomllib  # type: ignore[no-redef]
        with open(path, "rb") as f:
            data = tomllib.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}
