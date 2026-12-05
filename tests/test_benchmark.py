"""Benchmark scoring: normalization, per-session WER, and the WAV round trip."""

import json

import numpy as np

from ptt_dictation.benchmark import SENTENCES, load_wav, normalize, save_wav, score_session, wer


def test_normalize_treats_spoken_and_written_numbers_alike():
    assert normalize("around one thirty") == normalize("around 1:30")
    assert normalize("dropped by twelve percent") == normalize("dropped by 12%")
    assert normalize("12 per cent") == normalize("twelve percent")
    assert normalize("by Friday at three.") == normalize("by Friday at 3")
    assert normalize("I'll call") == normalize("Ill call")


def test_score_session_counts_word_errors(tmp_path):
    (tmp_path / "session.json").write_text(json.dumps({"mic": "x", "sentences": ["Yes.", "See you then."]}))
    save_wav(tmp_path / "01.wav", np.zeros(16000, np.float32))
    save_wav(tmp_path / "02.wav", np.zeros(16000, np.float32))
    answers = iter(["yes", "see you than"])
    results = score_session(tmp_path, lambda a, sr: next(answers))
    assert [r.edits for r in results] == [0, 1]
    assert wer(results) == 1 / 4


def test_missing_recordings_are_skipped(tmp_path):
    (tmp_path / "session.json").write_text(json.dumps({"mic": "x", "sentences": ["One.", "Two."]}))
    save_wav(tmp_path / "02.wav", np.zeros(1600, np.float32))
    assert [r.index for r in score_session(tmp_path, lambda a, sr: "two")] == [2]


def test_wav_round_trip(tmp_path):
    a = (np.sin(np.linspace(0, 100, 16000)) * 0.5).astype(np.float32)
    save_wav(tmp_path / "a.wav", a)
    b, sr = load_wav(tmp_path / "a.wav")
    assert sr == 16000 and np.max(np.abs(a - b)) < 1e-3


def test_sentence_set_mixes_lengths():
    lengths = [len(s.split()) for s in SENTENCES]
    assert min(lengths) == 1 and max(lengths) >= 12 and len(SENTENCES) == 15
