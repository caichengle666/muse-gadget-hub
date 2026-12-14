import io
import sys

import pytest

import token_wizard
from musegadget import config, network

TOKEN = "mgst_" + "A" * 43


@pytest.fixture
def clean_proxy(monkeypatch):
    for name in ("https_proxy", "HTTPS_PROXY", "http_proxy"):
        monkeypatch.delenv(name, raising=False)


def test_apply_proxy_order(tmp_path, monkeypatch, clean_proxy):
    assert network.apply_proxy("", tmp_path) == ""
    (tmp_path / "proxy.txt").write_text("\ufeff# office proxy\n\nhttp://10.0.0.1:7890\n",
                                        encoding="utf-8")
    assert network.apply_proxy("", tmp_path) == "http://10.0.0.1:7890"
    assert network.apply_proxy("http://1.2.3.4:8080", tmp_path) == "http://1.2.3.4:8080"
    assert network._proxy() == ("1.2.3.4", 8080)


def test_apply_proxy_env_fallback(tmp_path, monkeypatch, clean_proxy):
    monkeypatch.setenv("HTTPS_PROXY", "http://env:3128")
    assert network.apply_proxy("", tmp_path) == "http://env:3128"


def test_valid_token():
    assert token_wizard.valid_token(TOKEN)
    assert not token_wizard.valid_token(TOKEN[:-1])
    assert not token_wizard.valid_token("mgst_" + "!" * 43)


def test_token_file_saved(state, tmp_path):
    source = tmp_path / "tok.txt"
    source.write_text(TOKEN + "\n")
    assert token_wizard.ensure_sdk_token(state, str(source)) == TOKEN
    assert config.sdk_token(state) == TOKEN
    source.write_text("bad")
    with pytest.raises(ValueError):
        token_wizard.ensure_sdk_token(state, str(source))


def test_no_stdin_under_pythonw(state, monkeypatch):
    monkeypatch.setattr(sys, "stdin", None)
    assert token_wizard.ensure_sdk_token(state, prompt=True) is None


def test_no_prompt_off_tty(state, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert token_wizard.ensure_sdk_token(state, prompt=True) is None


def test_env_token(state, monkeypatch):
    monkeypatch.setenv("MUSEGADGET_SDK_TOKEN", TOKEN)
    assert token_wizard.ensure_sdk_token(state, prompt=False) == TOKEN
    monkeypatch.setenv("MUSEGADGET_SDK_TOKEN", "junk")
    with pytest.raises(ValueError):
        config.sdk_token(state)
