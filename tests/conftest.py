import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from aioesphomeapi import VoiceAssistantFeature

from esphome_voice_http_proxy.arbiter import Arbiter
from esphome_voice_http_proxy.media import MediaStore
from esphome_voice_http_proxy.satellite import Satellite
from esphome_voice_http_proxy.settings import SatelliteConfig

ALL_FEATURES = (
    VoiceAssistantFeature.VOICE_ASSISTANT
    | VoiceAssistantFeature.API_AUDIO
    | VoiceAssistantFeature.TIMERS
    | VoiceAssistantFeature.ANNOUNCE
)


class FakeClient:
    api_version = None

    def __init__(self, features: int = ALL_FEATURES) -> None:
        self.features = features
        self.events: list[tuple[Any, dict[str, str]]] = []
        self.timer_events: list[tuple] = []
        self.announcements: list[dict[str, Any]] = []
        self.configured_wake_words: list[list[str]] = []
        self.handlers: dict[str, Any] | None = None
        self.active_wake_words = ["okay_nabu"]

    async def device_info(self) -> SimpleNamespace:
        return SimpleNamespace(
            name="voice-pe-abc123",
            friendly_name="Voice PE",
            voice_assistant_feature_flags_compat=lambda _: self.features,
        )

    async def get_voice_assistant_configuration(self, timeout: float) -> SimpleNamespace:
        if self.handlers is None:
            return SimpleNamespace(
                available_wake_words=[], active_wake_words=[], max_active_wake_words=0
            )

        return SimpleNamespace(
            available_wake_words=[
                SimpleNamespace(id="okay_nabu", wake_word="Okay Nabu"),
                SimpleNamespace(id="alexa", wake_word="Alexa"),
                SimpleNamespace(id="hey_jarvis", wake_word="Hey Jarvis"),
            ],
            active_wake_words=list(self.active_wake_words),
            max_active_wake_words=2,
        )

    async def set_voice_assistant_configuration(self, active_wake_words: list[str]) -> None:
        self.configured_wake_words.append(active_wake_words)
        self.active_wake_words = active_wake_words

    def subscribe_voice_assistant(self, **handlers: Any):
        self.handlers = handlers

        return lambda: None

    def send_voice_assistant_event(self, event_type: Any, data: dict[str, str]) -> None:
        self.events.append((event_type, data))

    def send_voice_assistant_timer_event(self, *args: Any) -> None:
        self.timer_events.append(args)

    async def send_voice_assistant_announcement_await_response(self, **kwargs: Any):
        self.announcements.append(kwargs)

        return SimpleNamespace(success=True)

    async def disconnect(self) -> None:
        pass

    def event_names(self) -> list[str]:
        return [event_type.name.removeprefix("VOICE_ASSISTANT_") for event_type, _ in self.events]

    def event_data(self, name: str) -> dict[str, str]:
        return next(
            data for event_type, data in self.events if event_type.name == f"VOICE_ASSISTANT_{name}"
        )


class FakeSpeech:
    def __init__(self) -> None:
        self.transcript = "turn the lights on"
        self.heard: list[bytes] = []
        self.spoken: list[str] = []
        self.voices: list[str | None] = []
        self.transcribe_error: Exception | None = None

    async def transcribe(self, audio: AsyncIterator[bytes]) -> str:
        async for chunk in audio:
            self.heard.append(chunk)

        if self.transcribe_error is not None:
            raise self.transcribe_error

        return self.transcript

    async def synthesize(self, text: str, voice_name: str | None = None) -> bytes:
        self.spoken.append(text)
        self.voices.append(voice_name)

        return b"RIFF" + text.encode()


class FakeWebhook:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.reply: dict[str, Any] = {"speech": "Done"}
        self.error: Exception | None = None

    async def send(self, event: dict[str, Any]) -> dict[str, Any]:
        self.events.append(event)

        if self.error is not None and event["event"] == "command":
            raise self.error

        return self.reply if event["event"] == "command" else {}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def client() -> FakeClient:
    return FakeClient()


@pytest.fixture
def speech() -> FakeSpeech:
    return FakeSpeech()


@pytest.fixture
def webhook() -> FakeWebhook:
    return FakeWebhook()


@pytest.fixture
def media() -> MediaStore:
    return MediaStore("http://proxy.example:8000")


@pytest.fixture
def arbiter() -> Arbiter:
    return Arbiter()


@pytest.fixture
def make_satellite(client, speech, webhook, media, arbiter):
    def make(
        wake_word: str | None = None, max_command_seconds: float = 5, satellite_id: str = "kitchen"
    ) -> Satellite:
        return Satellite(
            SatelliteConfig(
                id=satellite_id,
                host="192.0.2.10",
                port=6053,
                encryption_key=None,
                wake_word=wake_word,
            ),
            client,
            speech,
            webhook,
            media,
            arbiter,
            max_command_seconds=max_command_seconds,
            announce_timeout_seconds=30,
        )

    return make


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)
