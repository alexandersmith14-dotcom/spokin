# Spokin

Push-to-talk dictation for Windows. Tap Right Ctrl (or hold a hotkey), speak, and the text is transcribed on your own PC with faster-whisper and pasted into whatever field has focus, in any app. Nothing is sent anywhere unless you turn on the optional cloud features. Built from `spec.md`.

> **A personal project, shared as is.** I built this for my own daily use and to learn, and I'm sharing it because it was built on other people's open-source work. It works well for me on Windows 11. There is no promise of support or fixes, but you're welcome to use it, change it, and send improvements.

## Install

Double-click `install.cmd`. It finds Python 3.10 to 3.13 (offers to install 3.12 with winget if missing), creates `.venv`, installs the packages, adds Start menu and sign-in shortcuts, and starts the app. The first run opens the settings window. The speech model downloads the first time it is used (about 500 MB for `small`).

To remove it, run `uninstall.cmd`: it stops the app, removes the shortcuts, and asks before deleting settings or `.venv`.

## Use

| Action | Default |
|---|---|
| Dictate | Hold **Ctrl+Win**, speak, release (or pick a key and "press to start, press to stop" in Settings) |
| Dictate with the mouse (optional) | Hold the side button set in Settings; double-click it for hands-free |
| Hands-free | Double-tap the shortcut, speak, tap once to stop |
| Cancel | **Esc** (or triple-tap) |
| Paste last transcript | **Alt+Shift+V** |
| Punctuation and line breaks | Say "comma", "colon", "semicolon", "question mark", "exclamation point", "new line", "new paragraph" |
| Press Enter after insert | End with "press enter" |
| Press other keys | Say "press tab", "press escape", "press control S", "press alt F4", "press tab 3 times"; or end a dictation with one ("Dear team, press tab"). "Backspace 5", "tab" and "delete" also work on their own |
| Undo the cleanup | Say "revert" (or "revert that"): your last dictation is swapped for exactly what Whisper heard, before filler removal, spoken punctuation and dictionary fixes. Same rules as "scratch that" |
| Take back the last dictation | Say "scratch that" (or "delete that", "undo that"). Works once, in the same app, and only if the text is still right before the cursor and no Enter or other key was pressed after it |

Filler words (um, uh, hmm) and accidental repeats ("the the") are removed. Phantom lines Whisper sometimes invents on silence or background noise ("Thanks for watching!", "Please subscribe", "Subtitles by ...") are dropped; add your own to `ignored_phrases` in config.json. Pasted text is marked so Windows leaves it out of clipboard history (Win+V) and cloud clipboard sync; turn this off in Settings if you want dictations there. On long dictations, finished stretches are transcribed at your pauses while you keep talking, so the wait after you stop stays short.

The microphone icon by the clock (Windows may hide it under the **^** arrow; drag it out to keep it visible) changes colour while listening and transcribing. Right-click it for **Pause dictation**, **History**, **What can I say?**, **Settings**, **Open log** and **Quit**.

**Microphone** (Settings > Microphone tab): list the mics you want in order, for example your laptop mic first and a Bluetooth headset second, or the other way round. The first one that is connected is used; if none is, the Windows default mic. Connecting or removing a headset is noticed without a restart (the app listens for Windows audio device changes). **Test a mic** shows a live level bar; **Compare mics** records every connected mic at once while you read one sentence, then shows what each heard and how many words it got right. If a recording gives no text and the mic was very quiet or sent pure silence, you see "mic very quiet: check mute or input" instead of "didn't catch that", and a muted mic is flagged after 2 seconds while you are still talking.

**Cloud accuracy mode** (Settings > Cloud tab, off by default): sends each recording to an OpenAI-compatible endpoint, normally an LLM gateway such as FreeLLMAPI running on this PC at `http://127.0.0.1:31415/v1` (the FreeLLMAPI desktop app; its Docker version uses port 3001), which passes it to a provider's large Whisper model (`whisper-large-v3`). If the gateway is offline, slow (`cloud_timeout_s`, default 8 s) or out of free quota, this PC's own model transcribes instead, and the cloud is skipped for a minute so an offline PC does not wait on every dictation. **Test connection** checks the address and key. When it is on, recordings leave this PC.

**What can I say?** lists every spoken command and keyboard shortcut for your current settings, with a search box. Commands you have switched off are left out.

**History** lists your recent dictations (last 7 days): copy any of them back, or **Copy original** for the words before cleanup. **Better transcript** runs the recording again through a bigger model (`better_model`, default `medium`: about 3 times slower than `small`, downloads about 1.5 GB the first time, freed from memory right after) and copies the result. Every recording is saved to disk while you speak, so if you cancel by mistake, transcription fails, or the app crashes, the recording is kept and **Transcribe recording** turns it into text later (copied to the clipboard). The newest 50 recordings are kept (older entries keep their text only); set `history_keep_audio` to false to delete the recording of every pasted dictation right away. Everything stays in `%APPDATA%\ptt-dictation\history`. Turn it off in Settings.

To run it from a terminal instead:

```powershell
.\.venv\Scripts\python.exe -m ptt_dictation          # with on-screen indicator and tray icon
.\.venv\Scripts\python.exe -m ptt_dictation --headless -v
```

## Settings

The settings window covers the shortcut, press or hold mode, mouse button, speech model, filler removal, spoken commands, faster results, sound, clipboard history, start at sign-in, and **words to expect** (names and terms Whisper should spell your way). Saving restarts the app.

Everything is stored in `%APPDATA%\ptt-dictation\config.json`, except the gateway API key, which is kept in Windows Credential Manager (shown there as `Spokin/cloud_api_key`), not in the file. Other options there: `block_shortcut_key` (for a single-key shortcut such as `scroll_lock`: other apps never see the key), `mouse_button_suppress`, `debounce_ms` (200 to 1000), `fallback_model`, `device` (`auto`, `cpu`, `cuda`), `incremental_min_s`, `pause_ms`, `pause_rms`, `snippets`, `dictionary`, `ignored_phrases`, `history_keep_days`, `history_keep_audio`, `better_model`, `messaging_apps`, `deny_apps`. Log: `%APPDATA%\ptt-dictation\app.log`.

Only one copy runs at a time; a second launch exits.

### Languages

Settings > Language: English (default), any of Whisper's ~100 languages, or **Detect automatically**. With detection on, "Detect only among" (for example `English, Spanish`) stops short clips being taken for a random language. Measured on 15 real English recordings: fixed English 1.9% word errors at 1.3 s per dictation; detection also 1.9% with no wrong guesses, but about a second slower (2.3 s), so pick a fixed language unless you switch often. English-only models (`*.en`) are swapped for the multilingual model of the same size when another language or detection is chosen. Spoken commands ("comma", "new line", "scratch that") stay in English; filler removal (um, uh) only runs on English text, since "um" is a word in Portuguese. Config: `language` (code such as `es`, or null to detect), `detect_languages`.

### Live preview

While you speak, a bubble above the pill shows the words so far, updated about every 1.2 seconds. It is a quick rough pass by a small separate model (`preview_model`, default `base.en`, on 2 CPU cores), so it never delays the real result: measured on real recordings, the final text arrived as fast as with the preview off (1.3 s for a 4 s dictation, 2.1 s for 18 s). The pasted text still comes from your main model, so it can differ slightly from the preview. It is always local, even in cloud mode. Turn it off in Settings ("Show words as I speak"). The first words appear about a second after you start (retried every `preview_first_ms` until something is heard), then the bubble updates every `preview_interval_ms` and stays up `preview_linger_ms` after you stop. `preview_after_s` keeps it hidden on short dictations. Options: `live_preview`, `preview_first_ms`, `preview_interval_ms`, `preview_linger_ms`, `preview_after_s`, `preview_max_s`, `preview_model`.

### Edit mode

Select some text, press **Right Ctrl + Right Shift**, say what to change ("make this shorter", "more formal", "turn this into bullet points", "fix the grammar"), then press the same keys again (or tap your dictation key). The selection is replaced with the rewrite; say "revert" to get the original back. Esc cancels while it is working.

It uses the LLM gateway set in Settings > Cloud (address and key; cloud transcription itself can stay off), with named models tried in order (`edit_models`, default `llama-3.3-70b-fp8-fast` on Cloudflare, then `gemini-flash-lite` on Google; "auto" is never used, so text is not routed to volunteer-run servers). The selected text and your instruction leave the PC for that one request; nothing is kept in history. If the gateway is off or the edit fails, the text is left as it was. The selection is read through UI Automation, or with Ctrl+C where an app does not expose it (never in terminals, where Ctrl+C would stop the running program). Before pasting it checks you are still in the same app with the same selection. Options: `edit_mode`, `edit_shortcut`, `edit_models`, `edit_timeout_s`.

### Auto-learn words you correct

After a paste, the app keeps an eye on that text (same app, about a minute). If you fix a name or term by hand, for example "Centrix" to "Zentrix" or "ofac" to "OFAC", a small bubble above the pill asks **Add "Zentrix" to your words?** Add puts it in the word list straight away (no restart); No means it is never suggested again (`learn_declined` in config.json); ignoring it closes the bubble after 20 seconds.

Only edits that look like a misheard name or term are offered: the new spelling has a capital letter or a digit, and looks like what was pasted. Wording edits ("clear" to "clearer") and sentence capitals are ignored. The text is read through UI Automation, never from password fields, and nothing leaves the PC. Apps that do not expose their text (some terminals and chat apps) simply get no suggestions. Turn it off in Settings ("Offer to add names and terms I correct to my words").

## Privacy and security

- Speech is transcribed on your PC. Nothing is sent anywhere unless you turn on cloud accuracy mode or edit mode, and then only to the gateway address you set (`http://` or `https://` only).
- The keyboard hook only reacts to your shortcuts. It never records what you type, and the log never names the letter or number keys you pressed.
- Dictation history and saved recordings stay in your Windows user folder and are deleted after 7 days.
- Dictated text is marked so it stays out of Windows clipboard history and cloud clipboard sync, and whatever was on your clipboard before (text, images, files) is put back after each paste.
- The API key lives in Windows Credential Manager, encrypted with your Windows sign-in.
- `install.cmd` installs the exact package versions in `constraints.txt` (tested on Python 3.12).

## Accuracy benchmark

`python -m ptt_dictation.benchmark record` opens a window that walks you through 15 sentences (names, numbers, compliance terms, chat, one-word replies). Read them where you normally dictate, once per microphone. `python -m ptt_dictation.benchmark score [--engine medium|cloud]` then reports the word error rate (WER) of a setup on exactly those recordings, so changes are kept only if they measurably help. Recordings stay in `%APPDATA%\ptt-dictation\benchmark`.

## Test

```powershell
.\.venv\Scripts\python.exe -m pytest -q          # spec test cases on a fake clock
.\.venv\Scripts\python.exe tools\smoke_test.py   # real whisper, mic, foreground checks
```

## Layout

| File | Role |
|---|---|
| `controller.py` | State machine, gesture timing, gates, session pipeline |
| `hotkey.py` | Global key listener; chord edges, other-key, dismiss |
| `recorder.py` | Mic capture, 100 ms chunks |
| `transcriber.py` | faster-whisper primary + fallback engine |
| `formatter.py` | Snippets, dictionary, context casing/spacing, chat period, "press enter", key and "scratch that" commands |
| `keys.py` | Parses spoken key names ("control shift t", "tab 3 times") |
| `history.py`, `history_ui.py` | Dictation history, saved recordings, crash recovery, History window |
| `cheatsheet.py` | "What can I say?" window, built from the config |
| `edit.py` | Edit mode: rewrite the selection through the LLM gateway |
| `learn.py`, `learn_ui.py` | Auto-learn: spots corrections after a paste, asks before adding a word |
| `benchmark.py` | Benchmark recorder and WER scorer |
| `cloud.py` | Cloud accuracy mode (OpenAI-compatible `/audio/transcriptions`) with local fallback |
| `mics.py`, `mic_test.py` | Mic priority list, device change notices, mic test and compare |
| `inserter.py` | Clipboard save, paste, restore (Win32, kept out of clipboard history), key presses |
| `indicator.py` | Always-on-top pill that never takes focus |

## Differences from spec (local build)

- R12 sign-in, R23 host allowlist, R19 codec fallback: not applicable, everything runs locally on raw PCM.
- R22 streaming: transcription runs after release; the model is preloaded at startup to keep latency down.
- R24 fallback: a second, smaller Whisper model on CPU instead of a second network path.
- R30 context matching: reads up to 200 characters before the caret through Windows UI Automation (skips password fields, gives up after 300 ms). Apps that don't expose their text to UI Automation get no context matching.
- R27 partial-loss retry: uses Whisper's segment timings; the tail is retried only if it is not silence (`partial_loss_ms`, `tail_speech_rms`).

## Credits

Spokin stands on these open-source projects:

- [Whisper](https://github.com/openai/whisper) speech recognition models (MIT)
- [faster-whisper](https://github.com/SYSTRAN/faster-whisper) and CTranslate2 (MIT)
- [pynput](https://github.com/moses-palmer/pynput) for the keyboard hook (LGPL-3.0)
- [sounddevice](https://github.com/spatialaudio/python-sounddevice) for the microphone (MIT)
- [pystray](https://github.com/moses-palmer/pystray) for the tray icon (LGPL-3.0)
- [comtypes](https://github.com/enthought/comtypes), [Pillow](https://github.com/python-pillow/Pillow), [NumPy](https://numpy.org/), [pyperclip](https://github.com/asweigart/pyperclip)

These are installed as separate packages, under their own licenses.

## License

MIT. See [LICENSE](LICENSE).
