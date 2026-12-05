"""Microphone priority list, quiet-mic warnings, and the mic test helpers."""

import numpy as np

from ptt_dictation import mics
from ptt_dictation.mic_test import GOOD, QUIET, SILENT, verdict, word_accuracy
from ptt_dictation.settings_ui import build_changes
from ptt_dictation.config import Config

from .conftest import make_rig


AVAILABLE = {"Microphone (Realtek(R) Audio)": 9, "Headset Microphone (Bose QC35 II Hands-Free)": 14}


def test_priority_order_and_fallback():
    got = mics.order_candidates(["Headset Microphone (Bose QC35 II Hands-Free)",
                                 "Microphone (Realtek(R) Audio)"], AVAILABLE)
    assert [i for _, i in got] == [14, 9]
    got = mics.order_candidates(["Missing Mic", "microphone (realtek(r) audio)"], AVAILABLE)
    assert got == [("Microphone (Realtek(R) Audio)", 9)]  # case-insensitive, missing ones skipped
    assert mics.order_candidates(["Missing Mic"], AVAILABLE) == []
    assert mics.order_candidates([], AVAILABLE) == []


def test_candidates_always_end_with_windows_default(monkeypatch):
    monkeypatch.setattr(mics, "wasapi_inputs", lambda: dict(AVAILABLE))
    monkeypatch.setattr(mics, "_watcher", object())  # pretend Windows notifications are on
    names = [c.name for c in mics.candidates(["Microphone (Realtek(R) Audio)"])]
    assert names == ["Microphone (Realtek(R) Audio)", mics.DEFAULT_NAME]
    assert [c.name for c in mics.candidates([])] == [mics.DEFAULT_NAME]


def test_loopback_inputs_are_not_mics():
    assert not mics.is_mic_name("Stereo Mix (Realtek HD Audio Stereo input)")
    assert mics.is_mic_name("Headset Microphone (Bose)")


def test_verdict_levels():
    assert verdict(0.0) == SILENT
    assert verdict(0.005) == QUIET
    assert verdict(0.15) == GOOD


def test_word_accuracy():
    ref = "Please send the report to Sarah by Friday."
    assert word_accuracy(ref, "please send the report to sarah by friday") == 1.0
    assert word_accuracy(ref, "please send the report to Sara by Friday") == 7 / 8
    assert word_accuracy(ref, "") == 0.0
    assert word_accuracy(ref, "completely different words here and lots more of them too") == 0.0


def test_settings_save_mic_priority():
    changes = build_changes("Right Ctrl", [], "toggle", "Off", "small (balanced, recommended)", "small",
                            {}, "", ["Headset Mic", " "])
    assert changes["mic_priority"] == ["Headset Mic"]
    assert "mic_priority" not in build_changes("Right Ctrl", [], "toggle", "Off", "small", "small", {}, "")


def test_config_cleans_mic_priority():
    assert Config(mic_priority=["  A ", "", "B"]).mic_priority == ["A", "B"]


def _empty_rig(amplitude):
    r = make_rig()
    r.stt.text = ""
    r.rec.amplitude = amplitude
    return r


def test_quiet_mic_says_so_instead_of_didnt_catch_that():
    r = _empty_rig(0.004)
    r.hold(1500)
    assert "mic very quiet: check mute or input" in r.c.notices


def test_muted_mic_warns_while_listening_and_after():
    r = _empty_rig(0.0)
    r.hold(2500)
    assert "mic sends no sound: is it muted?" in r.c.notices
    assert "mic sends no sound: check mute or input" in r.c.notices


def test_normal_level_keeps_didnt_catch_that():
    r = _empty_rig(0.1)
    r.hold(1500)
    assert "didn't catch that" in r.c.notices
    assert not any("mic" in n for n in r.c.notices)


def test_switching_mic_is_announced():
    r = make_rig()
    r.rec.mic_change = "Headset Microphone (Bose)"
    r.hold(600)
    assert "using Headset Microphone (Bose)" in r.c.notices
