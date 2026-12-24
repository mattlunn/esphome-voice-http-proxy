"""Runs the built image against real speech servers and a pretend satellite and app."""

import asyncio
import difflib
import io
import wave

import httpx
from aioesphomeapi import VoiceAssistantEventType as Event
from aioesphomeapi import VoiceAssistantTimerEventType

from esphome_voice_http_proxy.speech import Speech

from .conftest import wait_for

# The same servers the proxy uses, to speak commands and to check what was said back.
speech = Speech("tcp://localhost:20300", "tcp://localhost:20200", None, "en")


def pcm(wav: bytes) -> bytes:
    with wave.open(io.BytesIO(wav)) as audio:
        assert (audio.getframerate(), audio.getsampwidth(), audio.getnchannels()) == (16000, 2, 1)
        return audio.readframes(audio.getnframes())


def speak(text: str) -> bytes:
    return pcm(asyncio.run(speech.synthesize(text)))


def sounds_like(heard: str, said: str) -> bool:
    """Close enough: speech-to-text can hear "light" as "lights", or punctuate differently."""
    return difflib.SequenceMatcher(None, heard.lower(), said.lower()).ratio() > 0.8


def listen(wav: bytes) -> str:
    async def chunks():
        yield pcm(wav)

    return asyncio.run(asyncio.wait_for(speech.transcribe(chunks()), 30))


def run_command(satellite, webhook) -> None:
    webhook.reply = {"speech": "The kitchen light is on.", "continue_conversation": True}

    satellite.say(speak("Turn on the kitchen light."), wake_word="Alexa")
    wait_for("the reply to play", lambda: satellite.played)
    wait_for(
        "the run to end", lambda: satellite.event_data(Event.VOICE_ASSISTANT_RUN_END) is not None
    )

    assert satellite.event_data(Event.VOICE_ASSISTANT_ERROR) is None
    [command] = webhook.named("command")
    assert sounds_like(command["text"], "Turn on the kitchen light.")
    assert command["satellite"] == "e2e"
    assert command["wake_word"] == "Alexa"
    assert command["conversation_id"] == "e2e-conversation"
    assert sounds_like(listen(satellite.played[0]), "The kitchen light is on.")


def test_api_needs_the_token(api):
    assert httpx.get(api.base_url.join("/satellites")).status_code == 401


def test_satellite_is_connected_with_its_configured_wake_word(api, satellite):
    [state] = api.get("/satellites").raise_for_status().json()

    assert state["connected"] and state["timers"] and state["announce"]
    assert state["name"] == "E2E Satellite"
    assert {each["id"] for each in state["available_wake_words"]} == {"okay_nabu", "alexa"}
    assert state["active_wake_words"] == ["alexa"]
    assert satellite.active_wake_words == ["alexa"]


def test_command_is_heard_and_answered(satellite, webhook):
    run_command(satellite, webhook)

    assert [each["wake_word"] for each in webhook.named("wake")] == ["Alexa"]
    assert satellite.event_data(Event.VOICE_ASSISTANT_INTENT_END)["continue_conversation"] == "1"


def test_announcement_is_played(api, satellite):
    response = api.post("/satellites/e2e/announce", json={"text": "Dinner is ready."})

    assert response.json() == {"success": True}
    assert sounds_like(listen(satellite.played[0]), "Dinner is ready.")


def test_timer_reaches_the_satellite(api, satellite):
    api.post(
        "/satellites/e2e/timers/timer-1",
        json={"event": "started", "name": "pasta", "total_seconds": 600, "seconds_left": 600},
    ).raise_for_status()

    [timer] = wait_for("the timer", lambda: satellite.timer_events)
    assert timer.event_type == VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_STARTED
    assert (timer.timer_id, timer.name, timer.total_seconds) == ("timer-1", "pasta", 600)


def test_wake_word_can_be_changed(api, satellite):
    try:
        api.put("/satellites/e2e/wake-words", json={"active": ["okay_nabu"]}).raise_for_status()
        wait_for("the wake word", lambda: satellite.active_wake_words == ["okay_nabu"])
    finally:
        api.put("/satellites/e2e/wake-words", json={"active": ["alexa"]})


def test_reconnects_after_a_dropped_connection(satellite, webhook):
    satellite.drop_connection()
    wait_for("the disconnection", lambda: webhook.named("disconnected"))
    wait_for("the reconnection", lambda: webhook.named("connected"), timeout_seconds=90)
    webhook.events.clear()

    run_command(satellite, webhook)
