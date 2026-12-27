import pytest
from sprite.client import UltronClient, UltronError


def test_health(base_url):
    assert UltronClient(base_url, 5).health()["status"] == "ok"


def test_default_model(base_url):
    assert UltronClient(base_url, 5).default_model() == "fake-model"


def test_chat(base_url):
    out = UltronClient(base_url, 5).chat(
        [{"role": "user", "content": "hi"}]
    )
    assert out == "Hello"


def test_stream(base_url):
    chunks = list(UltronClient(base_url, 5).chat(
        [{"role": "user", "content": "hi"}], stream=True,
    ))
    assert "".join(chunks) == "Hello"


def test_unreachable_raises():
    with pytest.raises(UltronError):
        UltronClient("http://127.0.0.1:1", 1).health()
