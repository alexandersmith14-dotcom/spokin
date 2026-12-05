"""Edit mode (item 23): rewrite the selected text the way you say ("shorter", "more formal").

Select text, press the edit shortcut (Right Ctrl + Right Shift), say what to change, press
again (or tap your dictation key). The instruction and the selected text go to the local LLM
gateway (FreeLLMAPI, OpenAI-compatible chat) and the answer replaces the selection.
"revert that" puts the original back.

Only named models are used (never "auto", which may route to volunteer-run servers). Each
model in `models` is tried in turn; if all fail, the text is left as it was.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional, Sequence

log = logging.getLogger(__name__)

SYSTEM = (
    "You are a text editing tool inside a dictation app. The user selected some text and spoke an "
    "instruction. Apply the instruction to the text. Reply with only the resulting text: no quotes, "
    "no preamble, no explanation, no markdown fences. Keep the original language, meaning, names and "
    "line breaks unless the instruction asks otherwise. If the instruction is not about editing the "
    "text, apply it as best you can to the text anyway."
)

MAX_CHARS = 8000  # longer selections are refused: slow, and likely selected by mistake


class EditError(RuntimeError):
    pass


@dataclass
class EditResult:
    text: str
    model: str
    routed: str = ""  # provider that served it, from the gateway's X-Routed-Via header


def clean_reply(reply: str, original: str) -> str:
    """Strip what models add around the answer: code fences, wrapping quotes, a 'Here is' line."""
    t = reply.strip()
    fence = re.match(r"^```[\w-]*\n(.*)\n```$", t, re.S)
    if fence:
        t = fence.group(1).strip()
    if re.match(r"^(here is|here's|sure|okay|certainly)\b[^\n]*:\s*\n", t, re.I):
        t = t.split("\n", 1)[1].strip()
    for q in ('"', "“", "'"):
        close = "”" if q == "“" else q
        if len(t) > 1 and t.startswith(q) and t.endswith(close) and not (
                original.strip().startswith(q) and original.strip().endswith(close)):
            t = t[1:-1].strip()
    # keep a trailing newline if the selection had one (whole-line selections)
    if original.endswith("\n") and not t.endswith("\n"):
        t += "\n"
    return t


def rewrite(instruction: str, text: str, base_url: str, api_key: str, models: Sequence[str],
            timeout_s: float = 10.0) -> EditResult:
    if not text.strip():
        raise EditError("no text selected")
    if len(text) > MAX_CHARS:
        raise EditError("selection too long to edit")
    if not models:
        raise EditError("no edit model set")
    from .cloud import check_url

    try:
        base_url = check_url(base_url)
    except ValueError as e:
        raise EditError(str(e)) from e
    errors = []
    for model in models:
        try:
            reply, routed = _chat(base_url, api_key, model, instruction, text, timeout_s)
        except EditError as e:
            log.warning("edit with %s failed: %s", model, e)
            errors.append(str(e))
            continue
        out = clean_reply(reply, text)
        if out.strip():
            return EditResult(out, model, routed)
        errors.append("empty reply")
    raise EditError(errors[-1] if errors else "edit failed")


def _chat(base_url: str, api_key: str, model: str, instruction: str, text: str,
          timeout_s: float) -> tuple[str, str]:
    body = json.dumps({
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"Instruction: {instruction.strip()}\n\nText:\n{text}"},
        ],
    }).encode("utf-8")
    req = urllib.request.Request(base_url.rstrip("/") + "/chat/completions", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    if api_key:
        req.add_header("Authorization", f"Bearer {api_key}")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            routed = resp.headers.get("X-Routed-Via", "")
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise EditError(f"gateway said HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise EditError("gateway not reachable" if not isinstance(e, TimeoutError) else "gateway timed out") from e
    except ValueError as e:
        raise EditError("gateway reply was not JSON") from e
    try:
        return data["choices"][0]["message"]["content"] or "", routed
    except (KeyError, IndexError, TypeError) as e:
        raise EditError("gateway reply had no text") from e


def selected_text_via_clipboard(clipboard, keyboard, wait_s: float = 0.6, sleep=None) -> Optional[str]:
    """Copy the selection with Ctrl+C and read it, then put the clipboard back.
    Returns None if nothing was copied (no selection)."""
    import time

    from .inserter import restore_clipboard, save_clipboard

    sleep = sleep or time.sleep
    saved = save_clipboard(clipboard)  # every format, so a copied image survives
    marker = "⁣ptt-edit-probe⁣"
    try:
        clipboard.set(marker)
        keyboard.press_keys(("ctrl", "c"))
        got = None
        waited = 0.0
        while waited < wait_s:
            sleep(0.05)
            waited += 0.05
            cur = clipboard.get()
            if cur != marker:
                got = cur
                break
        return got if got else None
    finally:
        try:
            if saved is not None:
                restore_clipboard(clipboard, saved)
        except Exception:
            log.warning("could not restore the clipboard after copying the selection")
