"""Real-component smoke test: Windows TTS -> 16 kHz WAV -> faster-whisper; plus mic and foreground checks.

Usage: python tools/smoke_test.py
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ptt_dictation.foreground import WindowsForeground  # noqa: E402
from ptt_dictation.formatter import Formatter  # noqa: E402
from ptt_dictation.recorder import SoundDeviceRecorder  # noqa: E402
from ptt_dictation.transcriber import FallbackTranscriber, WhisperTranscriber  # noqa: E402

PHRASE = "Testing one two three. Please schedule the meeting for Tuesday."


def synth(path: Path) -> None:
    ps = (
        "Add-Type -AssemblyName System.Speech;"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000,"
        "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,[System.Speech.AudioFormat.AudioChannel]::Mono);"
        f"$s.SetOutputToWaveFile('{path}', $f); $s.Speak('{PHRASE}'); $s.Dispose()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)


def load_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return data.astype(np.float32) / 32768.0


def main() -> int:
    ok = True
    with tempfile.TemporaryDirectory() as d:
        wav = Path(d) / "phrase.wav"
        synth(wav)
        audio = load_wav(wav)
    print(f"[tts] {len(audio) / 16000:.1f}s of audio")

    # Split into 100 ms chunks and rejoin, like the recorder pipeline does.
    chunks = [audio[i:i + 1600] for i in range(0, len(audio), 1600)]
    audio = np.concatenate(chunks)

    for name in ("small", "base.en"):
        t0 = time.perf_counter()
        eng = WhisperTranscriber(name, "cpu", "en")
        eng.load()
        t1 = time.perf_counter()
        text = eng.transcribe(audio, 16000)
        t2 = time.perf_counter()
        print(f"[whisper:{name}] load {t1 - t0:.1f}s, transcribe {t2 - t1:.1f}s -> {text!r}")
        if "one two three" not in text.lower().replace(",", "").replace("1, 2, 3", "one two three") \
                and "1, 2, 3" not in text and "123" not in text and "1-2-3" not in text:
            print(f"  WARN: expected phrase not found")
        if "tuesday" not in text.lower():
            ok = False
            print("  FAIL: 'Tuesday' missing")

    class Broken:
        def transcribe(self, a, sr):
            from ptt_dictation.ports import TranscriptionError
            raise TranscriptionError("simulated")

    fb = FallbackTranscriber(Broken(), WhisperTranscriber("base.en", "cpu", "en"))
    print(f"[fallback] -> {fb.transcribe(audio, 16000)!r}")

    f = Formatter({}, {"tuesday": "Tuesday"}, ["slack.exe"])
    print(f"[format slack] -> {f.format('see you Tuesday.', app_name='slack.exe').text!r}")

    rec = SoundDeviceRecorder()
    try:
        rec.check_available()
        got = []
        rec.start("smoke", lambda s, i, x: got.append((i, len(x))))
        time.sleep(0.5)
        rec.stop()
        print(f"[mic] ok, {len(got)} chunks in 0.5s, sizes {sorted({n for _, n in got})}")
        if not got:
            ok = False
    except Exception as e:
        print(f"[mic] unavailable: {e}")

    print(f"[foreground] {WindowsForeground().app_name()!r}")
    print("SMOKE", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
