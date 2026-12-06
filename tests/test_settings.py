import json

import pytest

from esphome_voice_http_proxy.settings import Settings

ENV = {
    "SATELLITES": json.dumps(
        [
            {"id": "kitchen", "host": "192.0.2.10", "wake_word": "alexa"},
            {"id": "office", "host": "192.0.2.11", "port": 6054, "encryption_key": "own-key"},
        ]
    ),
    "ENCRYPTION_KEY": "shared-key",
    "STT_URI": "tcp://stt:10300",
    "TTS_URI": "tcp://tts:10200",
    "PUBLIC_URL": "http://proxy.example:8000/",
    "WEBHOOK_URL": "http://app.example/webhook",
}


def test_from_env():
    settings = Settings.from_env(ENV)
    kitchen, office = settings.satellites

    assert (kitchen.port, kitchen.encryption_key) == (6053, "shared-key")
    assert kitchen.wake_word == "alexa"
    assert (office.port, office.encryption_key) == (6054, "own-key")
    assert office.wake_word is None
    assert settings.public_url == "http://proxy.example:8000"
    assert settings.api_token is None
    assert settings.language == "en"


def test_duplicate_ids_are_rejected():
    satellites = json.dumps([{"id": "kitchen", "host": "a"}, {"id": "kitchen", "host": "b"}])

    with pytest.raises(ValueError):
        Settings.from_env({**ENV, "SATELLITES": satellites})
