import asyncio

import pytest
from aioesphomeapi import VoiceAssistantAudioSettings, VoiceAssistantFeature

from esphome_voice_http_proxy.satellite import InvalidWakeWord, NotConnected, Unsupported

from .conftest import settle

pytestmark = pytest.mark.anyio


async def speak(satellite, wake_word="Alexa", chunks=(b"\x01\x02", b"\x03\x04")):
    port = await satellite.handle_start(
        "conversation-1", 0, VoiceAssistantAudioSettings(), wake_word
    )

    for chunk in chunks:
        await satellite.handle_audio(chunk)

    await satellite.handle_stop(False)
    await satellite._pipeline
    await settle()

    return port


async def test_connect_subscribes_and_reports(make_satellite, client, webhook):
    satellite = make_satellite()

    await satellite.on_connect()
    await settle()

    assert satellite.connected
    assert client.handlers is not None
    assert webhook.events == [{"event": "connected", "satellite": "kitchen"}]
    assert satellite.state()["active_wake_words"] == ["okay_nabu"]


async def test_connect_sets_the_configured_wake_word(make_satellite, client):
    satellite = make_satellite(wake_word="alexa")

    await satellite.on_connect()

    assert client.configured_wake_words == [["alexa"]]
    assert satellite.active_wake_words == ["alexa"]


async def test_connect_skips_an_unknown_configured_wake_word(make_satellite, client):
    satellite = make_satellite(wake_word="hey_siri")

    await satellite.on_connect()

    assert satellite.connected
    assert client.configured_wake_words == []


async def test_connect_without_api_audio_is_not_used(make_satellite, client):
    client.features = VoiceAssistantFeature.VOICE_ASSISTANT
    satellite = make_satellite()

    await satellite.on_connect()

    assert not satellite.connected
    assert client.handlers is None


async def test_disconnect_reports_once(make_satellite, webhook):
    satellite = make_satellite()

    await satellite.on_connect()
    await satellite.on_disconnect(False)
    await satellite.on_disconnect(False)
    await settle()

    assert [event["event"] for event in webhook.events] == ["connected", "disconnected"]


async def test_command_runs_the_whole_pipeline(make_satellite, client, speech, webhook):
    satellite = make_satellite()

    await satellite.on_connect()
    port = await speak(satellite)

    assert port == 0
    assert speech.heard == [b"\x01\x02", b"\x03\x04"]
    assert client.event_names() == [
        "RUN_START",
        "STT_START",
        "STT_VAD_END",
        "STT_END",
        "INTENT_START",
        "INTENT_END",
        "TTS_START",
        "TTS_END",
        "RUN_END",
    ]
    assert client.event_data("STT_END") == {"text": "turn the lights on"}
    assert client.event_data("INTENT_END") == {
        "conversation_id": "conversation-1",
        "continue_conversation": "0",
        "speech": "Done",
    }
    assert client.event_data("TTS_END")["url"].startswith("http://proxy.example:8000/media/")
    assert speech.spoken == ["Done"]
    assert {"event": "wake", "wake_word": "Alexa", "satellite": "kitchen"} in webhook.events
    assert {
        "event": "command",
        "satellite": "kitchen",
        "text": "turn the lights on",
        "conversation_id": "conversation-1",
        "wake_word": "Alexa",
    } in webhook.events


async def test_reply_audio_is_served_from_the_media_url(make_satellite, client, media):
    satellite = make_satellite()

    await satellite.on_connect()
    await speak(satellite)

    name = client.event_data("TTS_END")["url"].rsplit("/", 1)[1]

    assert media.get(name) == b"RIFFDone"


async def test_continue_conversation_is_passed_on(make_satellite, client, webhook):
    webhook.reply = {"speech": "Which room?", "continue_conversation": True}
    satellite = make_satellite()

    await satellite.on_connect()
    await speak(satellite)

    assert client.event_data("INTENT_END")["continue_conversation"] == "1"


async def test_no_speech_reply_skips_text_to_speech(make_satellite, client, speech, webhook):
    webhook.reply = {}
    satellite = make_satellite()

    await satellite.on_connect()
    await speak(satellite)

    assert "TTS_START" not in client.event_names()
    assert client.event_names()[-1] == "RUN_END"
    assert speech.spoken == []


async def test_no_wake_word_sends_no_wake_event(make_satellite, webhook):
    satellite = make_satellite()

    await satellite.on_connect()
    await speak(satellite, wake_word=None)

    assert [event["event"] for event in webhook.events] == ["connected", "command"]


async def test_nothing_heard_is_an_error(make_satellite, client, speech, webhook):
    speech.transcript = "  "
    satellite = make_satellite()

    await satellite.on_connect()
    await speak(satellite)

    assert client.event_names()[-2:] == ["ERROR", "RUN_END"]
    assert client.event_data("ERROR")["code"] == "stt-no-text-recognized"
    assert "command" not in [event["event"] for event in webhook.events]


async def test_speech_to_text_failure_is_an_error(make_satellite, client, speech):
    speech.transcribe_error = ConnectionRefusedError("refused")
    satellite = make_satellite()

    await satellite.on_connect()
    await speak(satellite)

    assert client.event_data("ERROR")["code"] == "stt-failed"
    assert client.event_names()[-1] == "RUN_END"


async def test_webhook_failure_is_an_error(make_satellite, client, webhook):
    webhook.error = ConnectionRefusedError("refused")
    satellite = make_satellite()

    await satellite.on_connect()
    await speak(satellite)

    assert client.event_data("ERROR")["code"] == "intent-failed"
    assert "TTS_START" not in client.event_names()


async def test_a_command_that_never_ends_times_out(make_satellite, client):
    satellite = make_satellite(max_command_seconds=0.05)

    await satellite.on_connect()
    await satellite.handle_start("conversation-1", 0, VoiceAssistantAudioSettings(), "Alexa")
    await satellite.handle_audio(b"\x01\x02")
    await satellite._pipeline

    assert client.event_data("ERROR")["code"] == "stt-timeout"


async def test_abort_cancels_the_pipeline(make_satellite, client, webhook):
    satellite = make_satellite()

    await satellite.on_connect()
    await satellite.handle_start("conversation-1", 0, VoiceAssistantAudioSettings(), "Alexa")

    pipeline = satellite._pipeline

    await satellite.handle_stop(True)

    with pytest.raises(asyncio.CancelledError):
        await pipeline

    assert "command" not in [event["event"] for event in webhook.events]


async def test_abort_while_listening_tells_the_satellite_it_has_finished(make_satellite, client):
    satellite = make_satellite()

    await satellite.on_connect()
    await satellite.handle_start("conversation-1", 0, VoiceAssistantAudioSettings(), "Alexa")
    await settle()
    await satellite.handle_stop(True)
    await settle()

    assert client.event_names() == ["RUN_START", "STT_START", "RUN_END"]


async def test_announce_text(make_satellite, client, speech):
    satellite = make_satellite()

    await satellite.on_connect()

    assert await satellite.announce("Someone's at the door", None, None, False)
    assert speech.spoken == ["Someone's at the door"]
    assert client.announcements[0]["media_id"].startswith("http://proxy.example:8000/media/")
    assert client.announcements[0]["text"] == "Someone's at the door"


async def test_announce_in_another_voice(make_satellite, speech):
    satellite = make_satellite()

    await satellite.on_connect()
    await satellite.announce("Hallo", None, None, False, "de_DE-kerstin-medium")

    assert speech.voices == ["de_DE-kerstin-medium"]


async def test_replies_use_the_default_voice(make_satellite, speech):
    satellite = make_satellite()

    await satellite.on_connect()
    await speak(satellite)

    assert speech.voices == [None]


async def test_announce_media_url_skips_text_to_speech(make_satellite, client, speech):
    satellite = make_satellite()

    await satellite.on_connect()
    await satellite.announce(None, "http://example.com/chime.flac", None, False)

    assert speech.spoken == []
    assert client.announcements[0]["media_id"] == "http://example.com/chime.flac"


async def test_announce_needs_a_connection(make_satellite):
    with pytest.raises(NotConnected):
        await make_satellite().announce("Hello", None, None, False)


async def test_announce_needs_the_feature(make_satellite, client):
    client.features = VoiceAssistantFeature.VOICE_ASSISTANT | VoiceAssistantFeature.API_AUDIO
    satellite = make_satellite()

    await satellite.on_connect()

    with pytest.raises(Unsupported):
        await satellite.announce("Hello", None, None, False)


async def test_timer_event(make_satellite, client):
    satellite = make_satellite()

    await satellite.on_connect()
    satellite.timer_event("timer-1", "started", "pasta", 600, 600, True)

    event_type, timer_id, name, total, left, active = client.timer_events[0]

    assert event_type.name == "VOICE_ASSISTANT_TIMER_STARTED"
    assert (timer_id, name, total, left, active) == ("timer-1", "pasta", 600, 600, True)


async def test_set_wake_words_rejects_unknown_ones(make_satellite):
    satellite = make_satellite()

    await satellite.on_connect()

    with pytest.raises(InvalidWakeWord):
        await satellite.set_wake_words(["hey_siri"])


async def test_set_wake_words_rejects_too_many(make_satellite):
    satellite = make_satellite()

    await satellite.on_connect()

    with pytest.raises(InvalidWakeWord):
        await satellite.set_wake_words(["okay_nabu", "alexa", "hey_jarvis"])
