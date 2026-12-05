"""Security pass before publishing: API key storage, gateway address check, no key names in logs."""

from __future__ import annotations

import json
import logging

import pytest

from ptt_dictation.cloud import CloudTranscriber, check_url
from ptt_dictation.config import Config
from ptt_dictation.edit import EditError, rewrite
from ptt_dictation.hotkey import ChordTracker, _describe_keys
from ptt_dictation.settings_ui import save_config


def test_key_from_old_config_moves_to_vault(tmp_path, _fake_vault):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"cloud_api_key": "sk-old"}), encoding="utf-8")
    cfg = Config.load(p)
    assert cfg.cloud_api_key == "sk-old"
    assert _fake_vault.value == "sk-old"
    assert json.loads(p.read_text(encoding="utf-8"))["cloud_api_key"] == ""
    assert Config.load(p).cloud_api_key == "sk-old"  # read back from the vault


def test_settings_save_puts_key_in_vault_not_file(tmp_path, _fake_vault):
    p = tmp_path / "config.json"
    save_config(p, {"cloud_api_key": "sk-new", "cloud_url": "http://127.0.0.1:31415/v1"})
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["cloud_api_key"] == "" and data["cloud_url"].startswith("http://")
    assert _fake_vault.value == "sk-new"
    save_config(p, {"cloud_api_key": ""})  # clearing the field removes it
    assert _fake_vault.value == ""


def test_key_stays_in_file_when_vault_unavailable(tmp_path, monkeypatch):
    from ptt_dictation import credstore

    monkeypatch.setattr(credstore, "store", credstore.MemoryStore())
    p = tmp_path / "config.json"
    save_config(p, {"cloud_api_key": "sk-x"})
    assert json.loads(p.read_text(encoding="utf-8"))["cloud_api_key"] == "sk-x"


@pytest.mark.parametrize("url", ["file:///C:/Windows/win.ini", "ftp://host/v1", "127.0.0.1:31415/v1", ""])
def test_only_http_gateway_addresses(url):
    with pytest.raises(ValueError):
        check_url(url)
    with pytest.raises(ValueError):
        CloudTranscriber(url, "k")
    with pytest.raises(EditError, match="http"):
        rewrite("shorter", "some text", url, "k", ["m"])


def test_http_and_https_accepted():
    assert check_url(" https://api.example.com/v1 ") == "https://api.example.com/v1"
    CloudTranscriber("http://127.0.0.1:31415/v1", "k")


def test_log_never_names_typed_letters(caplog):
    assert _describe_keys({"ctrl_r", "c", "x"}) == "ctrl_r, 2 other keys"
    t = ChordTracker(["ctrl_r"], "esc", ["alt", "shift", "v"], lambda: None, lambda: None,
                     lambda: None, lambda: None, lambda: None, tap_only=True)
    with caplog.at_level(logging.INFO):
        t.press("ctrl_r"), t.press("q"), t.release("ctrl_r")
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "1 other key" in text and "'q'" not in text and " q" not in text
