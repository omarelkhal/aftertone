"""
Shared audio playback helpers for Supertonic TTS (CLI and daemon).

Prefers sounddevice (PortAudio). Falls back to ALSA `aplay` on Linux when
PortAudio is unavailable.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile

import numpy as np
import soundfile as sf


def resolve_playback() -> str:
    try:
        import sounddevice as sd  # noqa: F401
    except (ImportError, OSError):
        pass
    else:
        return "sounddevice"
    if shutil.which("aplay"):
        return "aplay"
    return ""


def pre_speech_chime_enabled(cfg: dict | None) -> bool:
    if not cfg:
        return False
    raw = cfg.get("pre_speech_chime", False)
    if isinstance(raw, str):
        return raw.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(raw)


def pre_speech_chime_gain(cfg: dict | None, default: float = 0.28) -> float:
    if not cfg:
        return default
    try:
        g = float(cfg.get("pre_speech_chime_gain", default))
    except (TypeError, ValueError):
        return default
    return max(0.05, min(0.8, g))


def make_pre_speech_chime(
    sample_rate: int,
    *,
    gain: float = 0.28,
) -> np.ndarray:
    """
    Soft two-tone attention chime (no asset file).

    Short enough to cue listening without delaying speech much (~220 ms).
    """
    sr = max(8000, int(sample_rate))
    gain = max(0.05, min(0.8, float(gain)))

    def tone(freq: float, dur_s: float, amp: float) -> np.ndarray:
        n = max(1, int(sr * dur_s))
        t = np.arange(n, dtype=np.float32) / float(sr)
        # Fast attack, gentle decay so it does not click
        env = np.minimum(t / 0.008, 1.0) * np.exp(-t * 14.0)
        wave = np.sin(2.0 * np.pi * freq * t) * env * amp
        return wave.astype(np.float32)

    # Soft “di-ding”: A5 then D6-ish
    a = tone(880.0, 0.09, gain)
    gap = np.zeros(int(sr * 0.035), dtype=np.float32)
    b = tone(1174.7, 0.11, gain * 0.92)
    chime = np.concatenate([a, gap, b])
    peak = float(np.max(np.abs(chime))) if chime.size else 0.0
    if peak > 0.95:
        chime *= 0.95 / peak
    return chime


def play_audio_blocking(audio: np.ndarray, sample_rate: int, backend: str) -> None:
    if audio.size == 0:
        return
    if backend == "sounddevice":
        import sounddevice as sd

        sd.play(audio.astype(np.float32, copy=False), sample_rate, blocking=True)
        return
    if backend == "aplay":
        fd, path = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        try:
            sf.write(path, audio, sample_rate, subtype="PCM_16")
            subprocess.run(["aplay", "-q", path], check=False)
        finally:
            if os.path.isfile(path):
                os.unlink(path)
        return
    raise RuntimeError(f"unknown playback backend: {backend}")
