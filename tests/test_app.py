import asyncio
import dataclasses

import pytest
from fastapi.testclient import TestClient

from esphome_voice_http_proxy.app import create_app
from esphome_voice_http_proxy.settings import Settings

SETTINGS = Settings(
    satellites=[],
    stt_uri="tcp://stt:10300",
    tts_uri="tcp://tts:10200",
    tts_voice=None,
    language="en",
    public_url="http://proxy.example:8000",
    webhook_url="http://app.example/webhook",
    webhook_token=None,
    webhook_timeout_seconds=5,
    api_token="secret",
    max_command_seconds=5,
    announce_timeout_seconds=30,
)
AUTH = {"Authorization": "Bearer secret"}


@pytest.fixture
def satellite(make_satellite):
    satellite = make_satellite()

    asyncio.run(satellite.on_connect())

    return satellite


@pytest.fixture
def api(satellite, media):
    # Not used as a context manager, so the lifespan (which connects for real) doesn't run.
    return TestClient(create_app(SETTINGS, {"kitchen": satellite}, media))


def test_health_needs_no_token(api):
    assert api.get("/health").json() == {"status": "ok"}


def test_endpoints_need_the_token(api):
    response = api.get("/satellites")

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert api.get("/satellites", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_no_token_configured_means_no_auth(satellite, media):
    api = TestClient(
        create_app(dataclasses.replace(SETTINGS, api_token=None), {"kitchen": satellite}, media)
    )

    assert api.get("/satellites").status_code == 200


def test_list_satellites(api):
    [kitchen] = api.get("/satellites", headers=AUTH).json()

    assert kitchen["id"] == "kitchen"
    assert kitchen["connected"] is True
    assert kitchen["timers"] is True
    assert {"id": "alexa", "wake_word": "Alexa"} in kitchen["available_wake_words"]


def test_unknown_satellite(api):
    response = api.get("/satellites/garage", headers=AUTH)

    assert response.status_code == 404
    assert response.json()["error"]["type"] == "UnknownSatellite"


def test_announce(api, client):
    response = api.post(
        "/satellites/kitchen/announce", headers=AUTH, json={"text": "Dinner's ready"}
    )

    assert response.json() == {"success": True}
    assert client.announcements[0]["text"] == "Dinner's ready"


def test_announce_in_another_voice(api, speech):
    response = api.post(
        "/satellites/kitchen/announce",
        headers=AUTH,
        json={"text": "Hallo", "voice": "de_DE-kerstin-medium"},
    )

    assert response.json() == {"success": True}
    assert speech.voices == ["de_DE-kerstin-medium"]


def test_announce_needs_text_or_media(api):
    assert api.post("/satellites/kitchen/announce", headers=AUTH, json={}).status_code == 422


def test_announce_while_disconnected(api, satellite):
    asyncio.run(satellite.on_disconnect(False))

    response = api.post("/satellites/kitchen/announce", headers=AUTH, json={"text": "Hello"})

    assert response.status_code == 503


def test_timer(api, client):
    response = api.post(
        "/satellites/kitchen/timers/timer-1",
        headers=AUTH,
        json={"event": "finished", "name": "pasta", "total_seconds": 600, "seconds_left": 0},
    )

    assert response.status_code == 200
    assert client.timer_events[0][0].name == "VOICE_ASSISTANT_TIMER_FINISHED"


def test_timer_rejects_unknown_events(api):
    response = api.post(
        "/satellites/kitchen/timers/timer-1",
        headers=AUTH,
        json={"event": "paused", "total_seconds": 600, "seconds_left": 300},
    )

    assert response.status_code == 422


def test_set_wake_words(api, client):
    response = api.put("/satellites/kitchen/wake-words", headers=AUTH, json={"active": ["alexa"]})

    assert response.json()["active_wake_words"] == ["alexa"]
    assert client.configured_wake_words == [["alexa"]]


def test_set_unknown_wake_word(api):
    response = api.put(
        "/satellites/kitchen/wake-words", headers=AUTH, json={"active": ["hey_siri"]}
    )

    assert response.status_code == 422
    assert response.json()["error"]["type"] == "InvalidWakeWord"


def test_media_is_served_without_the_token(api, media):
    url = media.add(b"RIFFaudio")
    name = url.rsplit("/", 1)[1]
    response = api.get(f"/media/{name}")

    assert response.content == b"RIFFaudio"
    assert response.headers["content-type"] == "audio/wav"


def test_unknown_media(api):
    assert api.get("/media/nope.wav").status_code == 404
