"""Item 24: live preview of the words while you speak."""

from __future__ import annotations

from ptt_dictation.state import State

from .conftest import ManualExecutor, make_rig


class PreviewEngine:
    def __init__(self, text="hello so far"):
        self.text, self.calls, self.fail = text, [], False

    def transcribe_preview(self, audio, sr):
        self.calls.append(len(audio) / sr)
        if self.fail:
            raise RuntimeError("boom")
        return self.text


def _rig(**kw):
    r = make_rig(**kw)
    r.c.preview_engine = eng = PreviewEngine()
    r.c.preview_executor = ex = ManualExecutor()
    shown = []
    r.c.show_preview = shown.append
    r.c.cfg.incremental = False
    return r, eng, ex, shown


def _talk(r, ms):
    for _ in range(int(ms // 100)):
        r.clock.advance(100)
        if r.rec.running:
            r.rec.feed()


def test_preview_shows_words_and_hides_when_done():
    r, eng, ex, shown = _rig()
    r.c.key_down()
    _talk(r, 1500)
    assert len(ex.jobs) == 1  # one preview after 1.2 s
    ex.run_all()
    assert shown == ["hello so far"]
    _talk(r, 1300)
    assert len(ex.jobs) == 1  # next one about 1.2 s later
    ex.run_all()
    r.c.key_up()  # stop: preview hidden
    assert shown[-1] == ""
    assert r.c.state is State.IDLE


def test_no_new_preview_while_one_is_running():
    r, eng, ex, shown = _rig()
    r.c.key_down()
    _talk(r, 5000)
    assert len(ex.jobs) == 1  # earlier one still busy: no pile-up


def test_late_preview_after_stop_is_not_shown():
    r, eng, ex, shown = _rig()
    r.c.key_down()
    _talk(r, 1500)
    r.c.key_up()
    ex.run_all()  # finished after you stopped
    assert "hello so far" not in shown


def test_preview_failure_is_quiet():
    r, eng, ex, shown = _rig()
    eng.fail = True
    r.c.key_down()
    _talk(r, 1500)
    ex.run_all()
    assert shown == []
    _talk(r, 1300)
    assert len(ex.jobs) == 1  # keeps trying


def test_silence_is_not_previewed():
    r, eng, ex, shown = _rig()
    r.rec.amplitude = 0.0
    r.c.key_down()
    _talk(r, 3000)
    assert ex.jobs == []


def test_long_dictation_previews_only_the_last_stretch():
    r, eng, ex, shown = _rig()
    r.c.cfg.preview_max_s = 3.0
    r.c.cfg.preview_interval_ms = 5000
    r.c.cfg.preview_first_ms = 5000
    r.c.key_down()
    _talk(r, 5100)
    ex.run_all()
    assert eng.calls and eng.calls[-1] <= 3.0
    assert shown[-1] == "… hello so far"


def test_previews_continue_while_a_piece_is_transcribed():
    r, eng, ex, shown = _rig()
    r.c.cfg.incremental = True
    r.c.partial_executor = pieces = ManualExecutor()
    r.c.key_down()
    _talk(r, 1500)
    ex.run_all()
    assert shown[-1] == "hello so far"
    _talk(r, 3000)  # long enough for a piece...
    r.rec.amplitude = 0.0
    _talk(r, 500)   # ...cut at this pause
    assert pieces.jobs, "a piece should have been cut"
    r.rec.amplitude = 0.1
    eng.text = "and more"
    for _ in range(3):  # previews keep coming while the piece is pending
        _talk(r, 1300)
        ex.run_all()
    assert shown[-1].endswith("and more")
    assert "hello so far" in shown[-1]  # last guess stands in for the pending piece
    r.stt.text = "Hello so far, exactly."
    pieces.run_all()  # the real piece text replaces the guess
    assert shown[-1] == "Hello so far, exactly. and more"


def test_preview_for_audio_that_became_a_piece_is_dropped():
    r, eng, ex, shown = _rig()
    r.c.cfg.incremental = True
    r.c.partial_executor = pieces = ManualExecutor()
    r.c.key_down()
    _talk(r, 4500)  # a preview is queued...
    r.rec.amplitude = 0.0
    _talk(r, 500)   # ...then a piece is cut before it runs
    before = list(shown)
    ex.run_all()
    assert shown == before


def test_preview_only_for_long_dictations_and_less_often():
    r, eng, ex, shown = _rig()
    r.c.cfg.preview_after_s = 8.0
    r.c.cfg.preview_interval_ms = 3000
    r.c.key_down()
    _talk(r, 7500)
    assert ex.jobs == []  # nothing for the first 8 seconds
    _talk(r, 700)
    assert len(ex.jobs) == 1
    ex.run_all()
    _talk(r, 2500)
    assert ex.jobs == []  # next one only 3 s later
    _talk(r, 600)
    assert len(ex.jobs) == 1


def test_first_preview_comes_early_then_at_the_interval():
    r, eng, ex, shown = _rig()
    r.c.cfg.preview_interval_ms = 3000
    r.c.cfg.preview_first_ms = 1000
    r.c.key_down()
    _talk(r, 1100)
    assert len(ex.jobs) == 1  # about a second in
    ex.run_all()
    _talk(r, 2500)
    assert ex.jobs == []
    _talk(r, 600)
    assert len(ex.jobs) == 1  # then every 3 s


def test_retries_quickly_until_first_words_appear():
    r, eng, ex, shown = _rig()
    r.c.cfg.preview_interval_ms = 3000
    r.c.cfg.preview_first_ms = 1000
    eng.text = ""  # you haven't really started talking yet
    r.c.key_down()
    _talk(r, 1100)
    ex.run_all()
    assert shown == []
    eng.text = "first words"
    _talk(r, 1000)
    assert len(ex.jobs) == 1  # retried a second later, not three
    ex.run_all()
    assert shown == ["first words"]
    _talk(r, 1500)
    assert ex.jobs == []  # now calmer


def test_off_by_default_in_rig():
    r = make_rig()
    r.c.key_down()
    _talk(r, 3000)
    r.c.key_up()
    assert r.c.preview_engine is None
