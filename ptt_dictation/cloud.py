"""Cloud accuracy mode: transcribe through an OpenAI-compatible endpoint (an LLM gateway such as
FreeLLMAPI on this PC, or a provider directly), with the local model as the fallback.

Off by default: when on, each recording leaves this PC. Failures never lose a dictation: the
caller falls back to the local model, and after a failure the cloud is skipped for a while so
an offline PC does not wait for a timeout on every dictation.
"""

from __future__ import annotations

import io
import json
import logging
import time
import urllib.error
import urllib.request
import uuid
import wave
from typing import Callable, Optional

import numpy as np

from .ports import TranscriptionError, Transcript

log = logging.getLogger(__name__)


def wav_bytes(audio: np.ndarray, sample_rate: int) -> bytes:
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def multipart(fields: dict[str, str], file_field: str, filename: str, data: bytes,
              content_type: str = "audio/wav") -> tuple[bytes, str]:
    boundary = "----ptt" + uuid.uuid4().hex
    out = io.BytesIO()
    for k, v in fields.items():
        out.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    out.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
              f'filename="{filename}"\r\nContent-Type: {content_type}\r\n\r\n'.encode())
    out.write(data)
    out.write(f"\r\n--{boundary}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={boundary}"


def check_url(base_url: str) -> str:
    """Only plain web addresses (http/https): urllib would also open file:// and other
    schemes, which a mistyped or tampered setting should never reach."""
    from urllib.parse import urlparse

    scheme = urlparse(base_url.strip()).scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"gateway address must start with http:// or https:// (got {scheme or 'none'})")
    return base_url.strip()


class CloudTranscriber:
    def __init__(self, base_url: str, api_key: str = "", model: str = "whisper-large-v3",
                 language: Optional[str] = "en", vocabulary: Optional[list[str]] = None,
                 timeout_s: float = 8.0, cooldown_s: float = 60.0,
                 clock: Callable[[], float] = time.monotonic):
        self.url = check_url(base_url).rstrip("/") + "/audio/transcriptions"
        self.api_key = api_key
        self.model = model
        self.language = language
        self.prompt = ", ".join(vocabulary or [])[:800]  # spelling hints for names and terms
        self.timeout_s = timeout_s
        self.cooldown_s = cooldown_s
        self.clock = clock
        self._skip_until = 0.0

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        return self.transcribe_detailed(audio, sample_rate).text

    def transcribe_detailed(self, audio: np.ndarray, sample_rate: int) -> Transcript:
        now = self.clock()
        if now < self._skip_until:
            raise TranscriptionError(f"cloud skipped for {self._skip_until - now:.0f} s after a failure")
        try:
            text = self._post(audio, sample_rate)
        except TranscriptionError:
            self._skip_until = self.clock() + self.cooldown_s
            raise
        self._skip_until = 0.0
        return Transcript(text)

    def _post(self, audio: np.ndarray, sample_rate: int) -> str:
        fields = {"model": self.model, "response_format": "json", "temperature": "0"}
        if self.language:
            fields["language"] = self.language
        if self.prompt:
            fields["prompt"] = self.prompt
        body, ctype = multipart(fields, "file", "speech.wav", wav_bytes(audio, sample_rate))
        req = urllib.request.Request(self.url, data=body, method="POST",
                                     headers={"Content-Type": ctype, "Accept": "application/json"})
        if self.api_key:
            req.add_header("Authorization", f"Bearer {self.api_key}")
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:200]
            except Exception:
                pass
            raise TranscriptionError(f"cloud HTTP {e.code}: {detail}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise TranscriptionError(f"cloud unreachable: {getattr(e, 'reason', e)}") from e
        except ValueError as e:
            raise TranscriptionError("cloud sent a reply that is not JSON") from e
        text = payload.get("text") if isinstance(payload, dict) else None
        if not isinstance(text, str):
            raise TranscriptionError("cloud reply has no text")
        log.info("cloud transcription in %.0f ms (%s)", (time.perf_counter() - t0) * 1000, self.model)
        return text.strip()
