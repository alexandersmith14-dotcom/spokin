# Spokin: Build Spec

Version 1. Behavior only. This document describes what the feature must do, not how any existing product does it internally.

## 1. Summary

A desktop background app that lets a user hold a global hotkey, speak, release, and have the transcribed, cleaned-up text typed into whatever text field currently has focus, in any application.

Two ways to dictate:

- **Hold mode.** Hold the hotkey while speaking; release to finish.
- **Hands-free mode.** Double-tap the hotkey to start a recording that continues without holding. Press once to finish.

## 2. Components

| Component | Responsibility |
|---|---|
| Hotkey listener | Detects global key down and key up for the configured shortcut, even when another app is focused. |
| Controller | Owns the dictation state machine, timers, and gating checks. Single source of truth for state. |
| Audio recorder | Opens the microphone, produces ordered audio chunks with sequence numbers. |
| Transcription client | Streams chunks to a speech-to-text service during recording; returns final text. Has a fallback path. |
| Text formatter | Turns raw transcript into final text using user rules and target-field context. |
| Text inserter | Inserts final text into the focused field of the foreground app, then verifies. |
| Status indicator | Small always-on-top overlay showing current state (listening, processing, error). |

## 3. State machine

States:

| State | Meaning |
|---|---|
| `idle` | Nothing happening. Ready. |
| `initializing` | Hotkey pressed; checks running, mic opening, stream opening. |
| `listening` | Mic is live and audio is being captured. |
| `stopping` | Capture ending; last audio being flushed. |
| `processing` | Final transcription and formatting in progress. |
| `error` | A failure the user should see. Returns to `idle` after display. |
| `dismissed` | User cancelled. Nothing is inserted. Returns to `idle`. |

Flag: `locked` (boolean). True when in hands-free mode.

Allowed transitions:

```
idle        -> initializing          (key down, all gates pass)
initializing-> listening             (mic and stream ready)
initializing-> error                 (gate fails, mic fails)
listening   -> stopping              (stop condition met)
stopping    -> processing            (audio flushed, at least some audio captured)
stopping    -> idle                  (no audio captured; nothing to do)
processing  -> idle                  (text inserted)
processing  -> error                 (transcription failed or timed out)
any active  -> dismissed -> idle     (user presses dismiss key)
error       -> idle                  (after indicator shows the error)
```

Only the controller changes state. Every transition is logged with the session ID.

## 4. Requirements

### 4.1 Hotkey and gestures

- **R1.** The shortcut is user configurable. Default: a two-key modifier chord that is unlikely to clash (for example Ctrl+Win on Windows).
- **R1a.** Optionally, one mouse button (side button or middle) acts as a second trigger with the same gestures. Its normal click is suppressed while it is the trigger. Keys typed while it is held do not count as a shortcut conflict (R9).
- **R1b.** Optional toggle mode: a press while idle starts a hands-free session (as if locked); the next press stops it normally. Key up is ignored, and R4 to R7 and R9 do not apply. A single-key shortcut may be blocked from reaching other apps.
- **R2.** A single debounce window `T` controls all gesture timing. Default `T = 500 ms`, configurable 200 to 1000 ms.
- **R3. Hold.** Key down from `idle` starts a session (to `initializing`). If the key is released after `T` has passed since start, the session stops normally.
- **R4. Short tap.** If the key is released within `T` of start, do not stop yet. Start a `T` timer. If no second press arrives before it fires, cancel the session as a debounce (to `dismissed`, no text, no error shown).
- **R5. Double tap.** If a second key down arrives within `T` of session start while not locked, set `locked = true` and keep recording. Show the hands-free state in the indicator.
- **R6. Stop hands-free.** While locked, a single key down (after the `T` window) stops the session normally.
- **R7. Triple tap.** While locked, a further key down within `T` of start dismisses the session.
- **R8. Key up while locked** is ignored.
- **R9. Shortcut conflict.** If the user presses additional, non-shortcut keys within 1 second of starting a hold session that is not locked, dismiss the session. The user was reaching for a different shortcut.
- **R10. Dismiss key.** A configurable key (default Esc) dismisses any active session. Nothing is inserted.

### 4.2 Gates before starting

Before leaving `idle`, check in this order. On failure, go to `error` with a clear message and do not open the mic:

- **R11.** A previous session is still `stopping` or `processing`: refuse, show "still processing" (rate-limited to once per `T`).
- **R12.** User is signed in with a valid, unexpired token. If not, prompt re-auth.
- **R13.** The text inserter is ready. If not, wait up to 3 seconds, then show a persistent failure notice.
- **R14.** Microphone permission is granted.
- **R15.** The foreground app is not on an admin deny-list. If the deny-list check itself fails, allow (fail open) and log it.

### 4.3 Recording

- **R16.** Generate a unique session ID at start. Every chunk, log line, and request carries it.
- **R17.** Capture mono audio at 16 kHz. Emit chunks every 20 to 100 ms, each with an increasing sequence index starting at 0.
- **R18.** Drop chunks that belong to a stale session ID, have an invalid index, or arrive when the state is not `listening`, `stopping`, or `initializing`. Log any out-of-order index.
- **R19.** Prefer a compressed codec (Opus). If no compressed data has arrived within 2 seconds of raw audio, switch the session to raw PCM/WAV.
- **R20.** Hard cap on duration (default 6 minutes). On hitting it, stop normally and insert what was captured.
- **R21.** Keep a local copy of the session audio until the session ends, for retry and for history.

### 4.4 Transcription

- **R22.** Open the streaming connection during `initializing` so audio streams while the user speaks. Do not wait for key up.
- **R23.** Resolve the service host at startup and periodically from a remote config value. Accept only hosts in a built-in allowlist. Apply a changed host at the next session, never mid-session.
- **R24.** If the streaming path fails to connect or errors, fall back to a request/response HTTP path that uploads the stored audio. The fallback may run in parallel once the primary looks slow.
- **R25.** If the session is cancelled or replaced while the connection is still being set up, abort the setup cleanly.
- **R26.** On stop, flush all remaining chunks and wait for the final transcript. Processing timeout default 15 seconds, then `error`.
- **R27.** If the result covers noticeably less audio than was captured, log a "partial loss" warning and retry the tail once before finalizing.

### 4.5 Formatting

Apply in order. Each step must be skippable on error (log and pass the text through unchanged):

- **R28.** Snippet expansion. If the whole utterance equals a user snippet trigger, replace it with the expansion and skip punctuation changes.
- **R29.** Personal dictionary. Replace known misheard words with the user's preferred spelling.
- **R30.** Context match. Read the target field's text around the cursor where available, then match it:
  - Lowercase the first letter if inserting mid-sentence.
  - Add or remove a leading space.
  - Avoid doubled punctuation.
- **R31.** In chat or messaging apps, strip a single trailing period.
- **R32.** Voice command "press enter" at the end of an utterance: remove the phrase from the text and press Enter after insertion.

### 4.6 Insertion

- **R33.** Insert into the field that had focus when the key was pressed. If focus changed, insert into the current focus and log it.
- **R34.** Insertion method: save the clipboard, put the final text (plain, plus optional rich text) on it, send a paste keystroke, then restore the original clipboard after a short delay (default 300 ms).
- **R35.** Every insertion has a paste ID. Verify the insertion where the platform allows it, and record success or failure against that ID.
- **R36.** If the inserter is unavailable, keep the text, notify the user, and offer "paste last transcript" via a separate shortcut.
- **R37.** Always store the last transcript so "paste last transcript" works even after a failed insert.
- **R38.** Play a short confirmation sound on successful insert (user can turn it off).

### 4.7 Status indicator

- **R39.** Show distinct visuals for listening (with live mic level), hands-free locked, processing, and error.
- **R40.** Never take focus from the user's app.

## 5. Data

| Data | Source | Lifetime |
|---|---|---|
| Shortcut, debounce `T`, dismiss key | User settings | Persistent |
| Auth token | Sign-in flow | Persistent, refreshed |
| Service host allowlist | Built into app | App version |
| Current service host | Remote config, allowlist-checked | Refreshed periodically |
| Snippets, dictionary | User settings, synced | Persistent |
| App deny-list | Admin policy | Refreshed periodically |
| Session ID, state, `locked`, start time, trigger keys | Controller | One session |
| Audio chunks | Recorder | One session (plus history if enabled) |
| Focused app and field text | OS accessibility API | Read at start and before insert only |
| Last transcript | Controller | Until next successful session |

## 6. Edge cases and errors

| Case | Expected behavior |
|---|---|
| Tap shorter than `T`, no second tap | Session dismissed silently. Nothing inserted. |
| Key pressed during `processing` | Refused, "still processing" shown at most once per `T`. |
| Mic in use or blocked | `error` with "microphone unavailable". |
| No audio chunks received | Skip transcription, return to `idle`, warn the user. |
| Network down at start | Stream fails, HTTP fallback tried. If both fail, `error`. Audio stays stored for retry. |
| Network drops mid-recording | Keep recording locally, reconnect or fall back, then transcribe the full audio. |
| User switches app mid-dictation | Insert into the new focused field (R33). |
| Empty transcript | Insert nothing. Show "didn't catch that". |
| Clipboard held by another app | Retry once, then fall back to typing keystrokes. |
| Session replaced while a result is pending | Discard the stale result. Never insert text from an old session. |
| Duplicate stop signals | Ignore all but the first per session. |
| App crash mid-session | On restart, detect the unfinished session marker, discard it, and return to `idle`. |

## 7. Test cases

Timing tests use a fake clock. `T = 500 ms` unless noted.

| # | Test | Steps | Expected |
|---|---|---|---|
| T1 | Hold dictation | Down, wait 2 s, up | `idle → initializing → listening → stopping → processing → idle`. Text inserted once. |
| T2 | Short tap dismiss | Down, up at 100 ms, wait 600 ms | Ends `dismissed`. No insert. No error. |
| T3 | Double tap locks | Down, up 100 ms, down at 300 ms | `locked = true`, still `listening`. |
| T4 | Locked ignores key up | After T3, release key, wait 3 s | Still `listening`. |
| T5 | Stop locked | After T4, down at 4 s | Stops normally. Text inserted. |
| T6 | Triple tap dismiss | Down, down at 200 ms (lock), down at 400 ms | `dismissed`. No insert. |
| T7 | Other shortcut | Hold down, press another key at 300 ms | `dismissed`. |
| T8 | Esc dismiss | Hold 1 s, press Esc | `dismissed`. No insert. |
| T9 | Busy refusal | Start a session, stop it, press again during `processing` | Refused. One "still processing" notice. |
| T10 | Signed out | Expired token, press key | `error`, re-auth prompt, mic never opened. |
| T11 | Deny-listed app | Foreground app on deny-list | Not started. |
| T12 | Deny-list check fails | Deny-list lookup throws | Session starts. Warning logged. |
| T13 | Codec fallback | Recorder emits raw audio only for 2.1 s | Session switches to raw. Transcript still produced. |
| T14 | Stale chunks | Inject chunk with old session ID | Dropped, logged. |
| T15 | Out-of-order chunk | Send indexes 0,1,3 | Error logged for index 3. |
| T16 | Stream fails | Streaming endpoint refuses | HTTP fallback used. Text inserted. |
| T17 | Both paths fail | Both endpoints refuse | `error`. Audio kept. Last transcript unchanged. |
| T18 | Host allowlist | Remote config returns non-allowlisted host | Ignored. Previous host kept. |
| T19 | Host change timing | Config changes host mid-session | Current session unaffected. Next session uses new host. |
| T20 | Snippet | Say only a snippet trigger | Expansion inserted, no added punctuation. |
| T21 | Dictionary | Transcript contains a dictionary word | Replaced with preferred spelling. |
| T22 | Mid-sentence casing | Cursor after "hello " in field, say "World" | Inserts "world". |
| T23 | Messaging period | Target is a chat app, transcript "see you." | Inserts "see you". |
| T24 | Press enter | Say "sounds good press enter" | Inserts "sounds good", then Enter is pressed. |
| T25 | Clipboard restored | Clipboard holds "abc", dictate | After insert plus 300 ms, clipboard is "abc". |
| T26 | Inserter down | Inserter unavailable | Notice shown. "Paste last" inserts the text later. |
| T27 | Max duration | Lock and record 6 min | Auto-stops at cap. Text inserted. |
| T28 | Empty transcript | Silent recording | No insert. "Didn't catch that". |
| T29 | Stale result | Start session B before session A's result arrives | A's text never inserted. |
| T30 | Indicator focus | Run T1 with a text editor focused | Editor keeps focus throughout. |
| T31 | Custom `T` | Set `T = 300 ms`, double tap 400 ms apart | No lock (gap exceeds `T`). |

## 8. Out of scope (v1)

Command or rewrite modes, meeting recording, multi-language detection, history UI, and the choice of speech-to-text provider. Any streaming STT service that accepts chunked audio and returns a final transcript meets R22 to R27.
