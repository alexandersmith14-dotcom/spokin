"""Cloud accuracy mode against a stand-in OpenAI-compatible server."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np
import pytest

from ptt_dictation.cloud import CloudTranscriber
from ptt_dictation.ports import TranscriptionError
from ptt_dictation.settings_ui import cloud_changes
from ptt_dictation.transcriber import FallbackTranscriber


class Server:
    def __init__(self):
        self.requests = []
        self.reply = (200, {"text": " Hello from the cloud. "})
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                server.requests.append((self.path, dict(self.headers), body))
                code, payload = server.reply
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()


@pytest.fixture
def server():
    s = Server()
    yield s
    s.close()


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


class Local:
    calls = 0

    def transcribe(self, audio, sr):
        self.calls += 1
        return "local text"


AUDIO = np.zeros(8000, np.float32)


def test_sends_standard_request(server):
    c = CloudTranscriber(server.url, "secret", "whisper-large-v3", "en", ["Zentrix", "FinCEN"])
    assert c.transcribe(AUDIO, 16000) == "Hello from the cloud."
    path, headers, body = server.requests[0]
    assert path == "/v1/audio/transcriptions"
    assert headers["Authorization"] == "Bearer secret"
    assert b'name="model"\r\n\r\nwhisper-large-v3' in body
    assert b'name="prompt"\r\n\r\nZentrix, FinCEN' in body
    assert b"RIFF" in body and b'filename="speech.wav"' in body


def test_http_error_falls_back_to_local_and_cools_down(server):
    server.reply = (429, {"error": "rate limited"})
    clock, local = Clock(), Local()
    cloud = CloudTranscriber(server.url, clock=clock, cooldown_s=60)
    chain = FallbackTranscriber(cloud, local)
    assert chain.transcribe(AUDIO, 16000) == "local text"
    assert len(server.requests) == 1
    server.reply = (200, {"text": "back"})
    assert chain.transcribe(AUDIO, 16000) == "local text"  # still cooling down: cloud not even tried
    assert len(server.requests) == 1
    clock.t += 61
    assert chain.transcribe(AUDIO, 16000) == "back"


def test_unreachable_and_bad_replies_raise(server):
    with pytest.raises(TranscriptionError, match="unreachable"):
        CloudTranscriber("http://127.0.0.1:9/v1", timeout_s=1).transcribe(AUDIO, 16000)
    server.reply = (200, b"not json")
    with pytest.raises(TranscriptionError, match="not JSON"):
        CloudTranscriber(server.url).transcribe(AUDIO, 16000)
    server.reply = (200, {"nope": 1})
    with pytest.raises(TranscriptionError, match="no text"):
        CloudTranscriber(server.url).transcribe(AUDIO, 16000)


def test_cloud_settings_validation():
    assert cloud_changes(True, " http://localhost:3001/v1 ", " k ", "")["cloud_model"] == "whisper-large-v3"
    assert cloud_changes(False, "", "", "m")["cloud_transcription"] is False
    with pytest.raises(ValueError):
        cloud_changes(True, "localhost:3001", "", "")
