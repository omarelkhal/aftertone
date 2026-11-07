"""Tests for pre-speech attention chime."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tts_io import (
    make_pre_speech_chime,
    pre_speech_chime_enabled,
    pre_speech_chime_gain,
)


def test_chime_enabled_parsing():
    assert pre_speech_chime_enabled({"pre_speech_chime": True}) is True
    assert pre_speech_chime_enabled({"pre_speech_chime": "true"}) is True
    assert pre_speech_chime_enabled({"pre_speech_chime": False}) is False
    assert pre_speech_chime_enabled({"pre_speech_chime": "off"}) is False
    assert pre_speech_chime_enabled({}) is False


def test_chime_gain_clamped():
    assert pre_speech_chime_gain({"pre_speech_chime_gain": 0.3}) == 0.3
    assert pre_speech_chime_gain({"pre_speech_chime_gain": 0.01}) == 0.05
    assert pre_speech_chime_gain({"pre_speech_chime_gain": 2.0}) == 0.8


def test_make_chime_shape():
    sr = 24000
    audio = make_pre_speech_chime(sr, gain=0.28)
    assert audio.dtype == np.float32
    assert audio.ndim == 1
    # ~0.09 + 0.035 + 0.11 ≈ 0.235s
    assert 0.15 * sr < audio.size < 0.40 * sr
    assert float(np.max(np.abs(audio))) <= 0.95
    assert float(np.max(np.abs(audio))) > 0.05
