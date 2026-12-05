"""Keyboard hook resilience: callbacks off the hook thread, and a dead hook gets reinstalled."""

import threading
import time

from ptt_dictation.hotkey import ChordTracker, HookWatchdog, SerialDispatcher


class FakeHook:
    def __init__(self):
        self.last_event = 0.0
        self.restarts = 0

    def restart(self):
        self.restarts += 1


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def make(polls):
    hook, clock = FakeHook(), Clock()
    seq = iter(polls)
    wd = HookWatchdog(hook, lambda: next(seq, set()), clock=clock, grace=1.5, slack=0.4)
    return hook, clock, wd


def test_dead_hook_is_reinstalled_after_grace():
    hook, clock, wd = make([{0x41}, set(), set()])
    hook.last_event = 50.0  # hook silent for ages
    assert wd.check() is False  # activity seen, waiting
    clock.t += 1.0
    assert wd.check() is False  # still inside grace
    clock.t += 1.0
    assert wd.check() is True
    assert hook.restarts == 1


def test_live_hook_is_left_alone():
    hook, clock, wd = make([{0x41}, set(), {0x42}, set()])
    for _ in range(4):
        hook.last_event = clock.t  # the hook sees every key
        assert wd.check() is False
        clock.t += 1.0
    assert hook.restarts == 0


def test_hook_event_slightly_before_poll_counts():
    hook, clock, wd = make([{0x41}, set()])
    hook.last_event = clock.t - 0.2  # hook got it just before the poll noticed
    wd.check()
    clock.t += 3
    assert wd.check() is False
    assert hook.restarts == 0


def test_no_key_activity_means_no_restart():
    hook, clock, wd = make([set()] * 5)
    for _ in range(5):
        clock.t += 10
        assert wd.check() is False


def test_dispatcher_keeps_hook_fast_and_runs_in_order():
    d = SerialDispatcher()
    order, gate = [], threading.Event()

    def slow():
        gate.wait(2)
        order.append("down")

    tracker = ChordTracker(["ctrl_r"], "esc", ["alt", "shift", "z"], d.wrap(slow),
                           d.wrap(lambda: order.append("up")), lambda: None, lambda: None,
                           lambda: None, tap_only=True)
    t0 = time.monotonic()
    tracker.press("ctrl_r")
    tracker.release("ctrl_r")  # tap: fires down then up
    assert time.monotonic() - t0 < 0.1  # the hook thread never waited on the slow callback
    gate.set()
    d.wait_idle()
    assert order == ["down", "up"]
    d.stop()


def test_dispatcher_survives_a_failing_callback():
    d = SerialDispatcher()
    seen = []
    d.wrap(lambda: 1 / 0)()
    d.wrap(lambda: seen.append(1))()
    d.wait_idle()
    assert seen == [1]
    d.stop()


def _tap_tracker(is_down):
    fired = []
    t = ChordTracker(["ctrl_r"], "esc", ["alt", "shift", "v"], lambda: fired.append("down"),
                     lambda: fired.append("up"), lambda: None, lambda: None, lambda: None,
                     tap_only=True, is_down=is_down)
    return t, fired


def test_ghost_key_no_longer_blocks_the_tap():
    physically_down = set()
    t, fired = _tap_tracker(lambda k: k in physically_down)
    for k in ("cmd", "shift", "s"):  # Win+Shift+S
        physically_down.add(k)
        t.press(k)
    for k in ("s", "shift"):
        physically_down.discard(k)
        t.release(k)
    physically_down.discard("cmd")  # the screenshot tool eats the Win key release
    assert "cmd" in t.pressed  # ghost
    t.press("ctrl_r")
    t.release("ctrl_r")
    assert fired == ["down", "up"] and t.pressed == set()


def test_ghost_key_blocks_without_os_state():
    t, fired = _tap_tracker(None)
    t.press("cmd")  # release never seen
    t.press("ctrl_r")
    t.release("ctrl_r")
    assert fired == []  # the old failure


def test_real_combination_still_not_a_tap():
    down = {"c"}
    t, fired = _tap_tracker(lambda k: k in down)
    t.press("ctrl_r")
    t.press("c")  # Right Ctrl+C really held together
    t.release("c")
    t.release("ctrl_r")
    assert fired == []


def test_unknown_key_state_is_kept():
    t, fired = _tap_tracker(lambda k: None)
    t.press("cmd")
    t.press("ctrl_r")
    t.release("ctrl_r")
    assert fired == [] and "cmd" in t.pressed


def test_key_vk_names():
    from ptt_dictation.hotkey import key_vk

    assert key_vk("ctrl_r") == 0xA3 and key_vk("a") == 0x41 and key_vk("vk186") == 186
    assert key_vk("esc") == 0x1B and key_vk("nonsense_key") is None


def test_ctrl_letter_control_char_pairs_with_plain_release():
    t, fired = _tap_tracker(None)
    t.press("ctrl_l")
    t.press("\x18")   # Ctrl+X as the hook reports the press
    t.release("x")    # ...and the release
    t.release("ctrl_l")
    assert t.pressed == set()
    t.press("ctrl_r")
    t.release("ctrl_r")
    assert fired == ["down", "up"]


def test_key_names_use_physical_key_code():
    from pynput.keyboard import KeyCode

    from ptt_dictation.hotkey import _key_name

    assert _key_name(KeyCode(vk=0x58, char="\x18")) == "x"   # Ctrl+X
    assert _key_name(KeyCode(vk=0x31, char="!")) == "1"      # Shift+1
    assert _key_name(KeyCode(vk=0xBA, char=";")) == "vk186"  # same name with or without Shift
    assert _key_name(KeyCode(char="\x03")) == "c"            # no key code: control char mapped
