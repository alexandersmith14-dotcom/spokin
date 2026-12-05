from ptt_dictation.hotkey import ChordTracker


def make():
    ev = []
    t = ChordTracker(["ctrl", "cmd"], "esc", ["alt", "shift", "v"],
                     on_down=lambda: ev.append("down"), on_up=lambda: ev.append("up"),
                     on_other=lambda: ev.append("other"), on_dismiss=lambda: ev.append("dismiss"),
                     on_paste_last=lambda: ev.append("paste_last"))
    return t, ev


def test_chord_edges_and_autorepeat():
    t, ev = make()
    t.press("ctrl_l"); t.press("cmd"); t.press("cmd"); t.press("ctrl_l")  # repeats
    t.release("cmd"); t.release("ctrl_l")
    assert ev == ["down", "up"]


def test_order_independent():
    t, ev = make()
    t.press("cmd_r"); t.press("ctrl_r"); t.release("ctrl_r")
    assert ev == ["down", "up"]


def test_other_key_while_held():
    t, ev = make()
    t.press("ctrl"); t.press("cmd"); t.press("right")
    assert ev == ["down", "other"]


def test_dismiss_and_paste_last():
    t, ev = make()
    t.press("esc")
    t.press("alt"); t.press("shift"); t.press("v"); t.press("v")
    assert ev == ["dismiss", "paste_last"]


# --- mouse push-to-talk -------------------------------------------------------

from ptt_dictation.config import Config
from ptt_dictation.hotkey import PynputMouseTrigger, mouse_event_button

WM_MBUTTONDOWN, WM_MBUTTONUP, WM_XBUTTONDOWN, WM_XBUTTONUP, WM_MOUSEMOVE = 0x207, 0x208, 0x20B, 0x20C, 0x200
X1, X2 = 1 << 16, 2 << 16


def test_mouse_event_mapping():
    assert mouse_event_button(WM_XBUTTONDOWN, X1) == ("x1", True)
    assert mouse_event_button(WM_XBUTTONUP, X2) == ("x2", False)
    assert mouse_event_button(WM_MBUTTONDOWN, 0) == ("middle", True)
    assert mouse_event_button(WM_MOUSEMOVE, 0) is None


def test_mouse_button_hold_gives_edges():
    t, ev = make()
    m = PynputMouseTrigger(t, "x1")
    assert m.handle(WM_XBUTTONDOWN, X1) is True
    assert m.handle(WM_XBUTTONDOWN, X1) is True  # repeated down is ignored
    assert m.handle(WM_XBUTTONUP, X1) is True
    assert ev == ["down", "up"]


def test_other_mouse_buttons_pass_through():
    t, ev = make()
    m = PynputMouseTrigger(t, "x1")
    assert m.handle(WM_XBUTTONDOWN, X2) is False
    assert m.handle(WM_MBUTTONDOWN, 0) is False
    assert ev == []


def test_mouse_double_tap_edges():
    t, ev = make()
    m = PynputMouseTrigger(t, "x2")
    for msg in (WM_XBUTTONDOWN, WM_XBUTTONUP, WM_XBUTTONDOWN):
        m.handle(msg, X2)
    assert ev == ["down", "up", "down"]  # the controller turns this into hands-free lock


def test_mouse_and_keys_together_fire_once():
    t, ev = make()
    t.button_press()
    t.press("ctrl"); t.press("cmd")      # chord while mouse held: no second down
    t.release("cmd")                     # chord ends while mouse held: no up yet
    t.button_release()
    assert ev == ["down", "up"]


def test_typing_while_mouse_held_is_not_a_conflict():
    t, ev = make()
    t.button_press(); t.press("a"); t.button_release()
    assert ev == ["down", "up"]


def test_mouse_button_config_validation():
    assert Config(mouse_button="X1").mouse_button == "x1"
    assert Config(mouse_button="left").mouse_button is None
    assert Config().mouse_button is None


def test_single_key_shortcut_scroll_lock():
    ev = []
    t = ChordTracker(["scroll_lock"], "esc", ["alt", "shift", "v"],
                     on_down=lambda: ev.append("down"), on_up=lambda: ev.append("up"),
                     on_other=lambda: ev.append("other"), on_dismiss=lambda: ev.append("dismiss"),
                     on_paste_last=lambda: ev.append("paste_last"))
    t.press("scroll_lock"); t.press("scroll_lock"); t.release("scroll_lock")
    assert ev == ["down", "up"]


# --- blocking a single-key shortcut ----------------------------------------------

from ptt_dictation.hotkey import PynputHotkey, suppressible_vk

WM_KEYDOWN, WM_KEYUP = 0x100, 0x101
VK_SCROLL = 0x91


def test_suppressible_vk():
    assert suppressible_vk(["scroll_lock"]) == VK_SCROLL
    assert suppressible_vk(["f8"]) == 0x77
    assert suppressible_vk(["ctrl", "cmd"]) is None   # chords are never blocked
    assert suppressible_vk(["ctrl_r"]) is None        # modifiers are never blocked


def test_blocked_key_still_drives_tracker():
    ev = []
    t = ChordTracker(["scroll_lock"], "esc", ["alt", "shift", "v"],
                     on_down=lambda: ev.append("down"), on_up=lambda: ev.append("up"),
                     on_other=lambda: None, on_dismiss=lambda: None, on_paste_last=lambda: None)
    h = PynputHotkey(t, VK_SCROLL)
    assert h.handle_blocked(WM_KEYDOWN, VK_SCROLL) is True
    assert h.handle_blocked(WM_KEYDOWN, VK_SCROLL) is True   # auto-repeat
    assert h.handle_blocked(WM_KEYUP, VK_SCROLL) is True
    assert h.handle_blocked(WM_KEYDOWN, 0x41) is False       # other keys pass through
    assert ev == ["down", "up"]


# --- right Ctrl, side-specific keys and tap-only ---------------------------------

def make_tap(shortcut=("ctrl_r",), tap_only=True):
    ev = []
    t = ChordTracker(list(shortcut), "esc", ["alt", "shift", "v"],
                     on_down=lambda: ev.append("down"), on_up=lambda: ev.append("up"),
                     on_other=lambda: ev.append("other"), on_dismiss=lambda: ev.append("dismiss"),
                     on_paste_last=lambda: ev.append("paste_last"), tap_only=tap_only)
    return t, ev


def test_right_ctrl_tap_fires_on_release():
    t, ev = make_tap()
    t.press("ctrl_r"); t.press("ctrl_r")   # auto-repeat
    assert ev == []
    t.release("ctrl_r")
    assert ev == ["down", "up"]


def test_left_ctrl_does_not_trigger_right_ctrl_shortcut():
    t, ev = make_tap()
    t.press("ctrl_l"); t.release("ctrl_l")
    assert ev == []


def test_right_ctrl_shortcut_combo_is_not_a_tap():
    t, ev = make_tap()
    t.press("ctrl_r"); t.press("c"); t.release("c"); t.release("ctrl_r")
    assert ev == []


def test_right_ctrl_while_other_key_held_is_not_a_tap():
    t, ev = make_tap()
    t.press("shift_l"); t.press("ctrl_r"); t.release("ctrl_r")
    assert ev == []


def test_click_cancels_tap():
    t, ev = make_tap()
    t.press("ctrl_r"); t.cancel_tap(); t.release("ctrl_r")
    assert ev == []


def test_generic_ctrl_still_matches_either_side():
    t, ev = make(); t.press("ctrl_r"); t.press("cmd_l"); t.release("ctrl_r")
    assert ev == ["down", "up"]


def test_right_ctrl_hold_mode_uses_edges():
    t, ev = make_tap(tap_only=False)
    t.press("ctrl_r"); t.release("ctrl_r")
    assert ev == ["down", "up"]


def test_modifiers_held():
    t, _ = make_tap()
    t.press("ctrl_r"); assert t.modifiers_held()
    t.release("ctrl_r"); t.press("a"); assert not t.modifiers_held()
