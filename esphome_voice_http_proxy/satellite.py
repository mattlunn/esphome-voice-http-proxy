import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from typing import Any, Protocol

from aioesphomeapi import (
    APIClient,
    ReconnectLogic,
    VoiceAssistantAudioSettings,
    VoiceAssistantEventType,
    VoiceAssistantFeature,
    VoiceAssistantTimerEventType,
)

from .arbiter import Arbiter
from .media import MediaStore
from .settings import SatelliteConfig

logger = logging.getLogger(__name__)

TIMER_EVENTS = {
    "started": VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_STARTED,
    "updated": VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_UPDATED,
    "cancelled": VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_CANCELLED,
    "finished": VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_FINISHED,
}


class NotConnected(Exception):
    pass


class Unsupported(Exception):
    pass


class InvalidWakeWord(Exception):
    pass


class SpeechService(Protocol):
    async def transcribe(self, audio: AsyncIterator[bytes]) -> str: ...

    async def synthesize(self, text: str, voice_name: str | None = None) -> bytes: ...


class WebhookService(Protocol):
    async def send(self, event: dict[str, Any]) -> dict[str, Any]: ...


class Satellite:
    def __init__(
        self,
        config: SatelliteConfig,
        client: APIClient,
        speech: SpeechService,
        webhook: WebhookService,
        media: MediaStore,
        arbiter: Arbiter,
        max_command_seconds: float,
        announce_timeout_seconds: float,
    ) -> None:
        self.config = config
        self._client = client
        self._speech = speech
        self._webhook = webhook
        self._media = media
        self._arbiter = arbiter
        self._max_command_seconds = max_command_seconds
        self._announce_timeout_seconds = announce_timeout_seconds
        self._reconnect: ReconnectLogic | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._pipeline: asyncio.Task[None] | None = None
        self._audio: asyncio.Queue[bytes | None] | None = None
        self._background: set[asyncio.Task[Any]] = set()
        self.connected = False
        self.name: str | None = None
        self.features = 0
        self.available_wake_words: list[dict[str, str]] = []
        self.active_wake_words: list[str] = []
        self.max_active_wake_words = 0

    async def start(self) -> None:
        self._reconnect = ReconnectLogic(
            client=self._client,
            on_connect=self.on_connect,
            on_disconnect=self.on_disconnect,
            name=self.config.host,
        )
        await self._reconnect.start()

    async def stop(self) -> None:
        if self._reconnect is not None:
            await self._reconnect.stop()

        await self._client.disconnect()

    def state(self) -> dict[str, Any]:
        return {
            "id": self.config.id,
            "host": self.config.host,
            "connected": self.connected,
            "name": self.name,
            "timers": bool(self.features & VoiceAssistantFeature.TIMERS),
            "announce": bool(self.features & VoiceAssistantFeature.ANNOUNCE),
            "available_wake_words": self.available_wake_words,
            "active_wake_words": self.active_wake_words,
            "max_active_wake_words": self.max_active_wake_words,
        }

    async def on_connect(self) -> None:
        info = await self._client.device_info()

        self.name = info.friendly_name or info.name
        self.features = info.voice_assistant_feature_flags_compat(self._client.api_version)

        if not self.features & VoiceAssistantFeature.API_AUDIO:
            logger.error("%s can't stream audio over the API, so can't be used", self.config.id)
            return

        # ESPHome only reports wake words to the connection subscribed to its voice assistant.
        self._unsubscribe = self._client.subscribe_voice_assistant(
            handle_start=self.handle_start,
            handle_stop=self.handle_stop,
            handle_audio=self.handle_audio,
        )

        await self._load_wake_words()

        if self.config.wake_word and self.active_wake_words != [self.config.wake_word]:
            try:
                await self.set_wake_words([self.config.wake_word])
            except InvalidWakeWord as error:
                logger.error("Can't set the configured wake word: %s", error)

        self.connected = True
        logger.info("%s connected", self.config.id)
        self._notify({"event": "connected"})

    async def on_disconnect(self, expected_disconnect: bool) -> None:
        was_connected = self.connected

        self.connected = False
        self._unsubscribe = None
        self._cancel_pipeline()

        if was_connected:
            logger.info("%s disconnected", self.config.id)
            self._notify({"event": "disconnected"})

    async def handle_start(
        self,
        conversation_id: str,
        flags: int,
        audio_settings: VoiceAssistantAudioSettings,
        wake_word_phrase: str | None,
    ) -> int | None:
        self._cancel_pipeline()
        self._audio = asyncio.Queue()
        self._pipeline = asyncio.create_task(
            self._run_pipeline(conversation_id, wake_word_phrase, self._audio)
        )

        # 0 asks the device to stream its audio over the API connection.
        return 0

    async def handle_audio(self, data: bytes, data2: bytes | None = None) -> None:
        if self._audio is not None:
            self._audio.put_nowait(data)

    async def handle_stop(self, abort: bool) -> None:
        if abort:
            self._cancel_pipeline()
            self._event(VoiceAssistantEventType.VOICE_ASSISTANT_RUN_END)
        elif self._audio is not None:
            self._audio.put_nowait(None)

    async def announce(
        self,
        text: str | None,
        media_url: str | None,
        preannounce_media_url: str | None,
        start_conversation: bool,
        voice: str | None = None,
    ) -> bool:
        self._require(VoiceAssistantFeature.ANNOUNCE)

        if media_url is None:
            if not text:
                raise ValueError("An announcement needs text or a media_url")

            media_url = self._media.add(await self._speech.synthesize(text, voice))

        finished = await self._client.send_voice_assistant_announcement_await_response(
            media_id=media_url,
            timeout=self._announce_timeout_seconds,
            text=text or "",
            preannounce_media_id=preannounce_media_url or "",
            start_conversation=start_conversation,
        )

        return finished.success

    def timer_event(
        self,
        timer_id: str,
        event: str,
        name: str | None,
        total_seconds: int,
        seconds_left: int,
        is_active: bool,
    ) -> None:
        self._require(VoiceAssistantFeature.TIMERS)
        self._client.send_voice_assistant_timer_event(
            TIMER_EVENTS[event], timer_id, name, total_seconds, seconds_left, is_active
        )

    async def set_wake_words(self, wake_word_ids: list[str]) -> None:
        available = {wake_word["id"] for wake_word in self.available_wake_words}
        unknown = [wake_word for wake_word in wake_word_ids if wake_word not in available]

        if unknown:
            raise InvalidWakeWord(
                f"{', '.join(unknown)} isn't on {self.config.id}; "
                f"it has {', '.join(sorted(available))}"
            )

        if len(wake_word_ids) > self.max_active_wake_words:
            raise InvalidWakeWord(
                f"{self.config.id} can only listen for {self.max_active_wake_words} at once"
            )

        await self._client.set_voice_assistant_configuration(wake_word_ids)
        self.active_wake_words = list(wake_word_ids)

    async def _load_wake_words(self) -> None:
        config = await self._client.get_voice_assistant_configuration(timeout=5)

        self.available_wake_words = [
            {"id": wake_word.id, "wake_word": wake_word.wake_word}
            for wake_word in config.available_wake_words
        ]
        self.active_wake_words = list(config.active_wake_words)
        self.max_active_wake_words = config.max_active_wake_words

    async def _run_pipeline(
        self,
        conversation_id: str,
        wake_word: str | None,
        audio: asyncio.Queue[bytes | None],
    ) -> None:
        self._event(VoiceAssistantEventType.VOICE_ASSISTANT_RUN_START)

        if wake_word is not None:
            self._notify({"event": "wake", "wake_word": wake_word})

        try:
            await self._converse(conversation_id, wake_word, audio)
        except asyncio.CancelledError:
            raise
        except _PipelineError as error:
            logger.warning("%s: %s", self.config.id, error.message)
            self._event(
                VoiceAssistantEventType.VOICE_ASSISTANT_ERROR,
                {"code": error.code, "message": error.message},
            )
        except Exception:
            logger.exception("%s: voice pipeline failed", self.config.id)
            self._event(
                VoiceAssistantEventType.VOICE_ASSISTANT_ERROR,
                {"code": "pipeline-failed", "message": "Something went wrong"},
            )

        self._event(VoiceAssistantEventType.VOICE_ASSISTANT_RUN_END)

    async def _converse(
        self,
        conversation_id: str,
        wake_word: str | None,
        audio: asyncio.Queue[bytes | None],
    ) -> None:
        self._event(VoiceAssistantEventType.VOICE_ASSISTANT_STT_START)

        # Only a wake word can be heard by several satellites, unlike a button or a follow-up.
        hearing = self._arbiter.start(self.config.id) if wake_word is not None else None

        async def chunks() -> AsyncIterator[bytes]:
            while (chunk := await audio.get()) is not None:
                if hearing is not None:
                    hearing.add(chunk)

                yield chunk

        try:
            text = await asyncio.wait_for(
                self._speech.transcribe(chunks()), self._max_command_seconds
            )
        except Exception as error:
            self._event(VoiceAssistantEventType.VOICE_ASSISTANT_STT_VAD_END)

            if isinstance(error, TimeoutError):
                raise _PipelineError("stt-timeout", "Took too long to hear a command") from error

            raise _PipelineError("stt-failed", f"Speech-to-text failed: {error}") from error

        if hearing is not None:
            self._arbiter.report(hearing)

        # Tells the device to stop streaming the microphone and wait for a reply, so it mustn't be
        # sent when the device has cancelled the command.
        self._event(VoiceAssistantEventType.VOICE_ASSISTANT_STT_VAD_END)
        self._event(VoiceAssistantEventType.VOICE_ASSISTANT_STT_END, {"text": text})

        if not text.strip():
            raise _PipelineError("stt-no-text-recognized", "No speech recognised")

        self._event(VoiceAssistantEventType.VOICE_ASSISTANT_INTENT_START)

        try:
            reply = await self._webhook.send(
                {
                    "event": "command",
                    "satellite": self.config.id,
                    "text": text,
                    "conversation_id": conversation_id,
                    "wake_word": wake_word,
                }
            )
        except Exception as error:
            raise _PipelineError("intent-failed", f"Webhook failed: {error}") from error

        speech = str(reply.get("speech") or "")
        continue_conversation = bool(reply.get("continue_conversation"))

        self._event(
            VoiceAssistantEventType.VOICE_ASSISTANT_INTENT_END,
            {
                "conversation_id": conversation_id,
                "continue_conversation": "1" if continue_conversation else "0",
                "speech": speech,
            },
        )

        if not speech:
            return

        self._event(VoiceAssistantEventType.VOICE_ASSISTANT_TTS_START, {"text": speech})

        try:
            url = self._media.add(await self._speech.synthesize(speech))
        except Exception as error:
            raise _PipelineError("tts-failed", f"Text-to-speech failed: {error}") from error

        self._event(VoiceAssistantEventType.VOICE_ASSISTANT_TTS_END, {"url": url})

    def _event(
        self, event_type: VoiceAssistantEventType, data: dict[str, str] | None = None
    ) -> None:
        self._client.send_voice_assistant_event(event_type, data or {})

    def _notify(self, event: dict[str, Any]) -> None:
        async def send() -> None:
            try:
                await self._webhook.send({**event, "satellite": self.config.id})
            except Exception:
                logger.warning(
                    "%s: %s webhook failed", self.config.id, event["event"], exc_info=True
                )

        task = asyncio.create_task(send())
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _cancel_pipeline(self) -> None:
        if self._pipeline is not None:
            self._pipeline.cancel()
            self._pipeline = None

        self._audio = None

    def _require(self, feature: VoiceAssistantFeature) -> None:
        if not self.connected:
            raise NotConnected(f"{self.config.id} isn't connected")

        if not self.features & feature:
            raise Unsupported(f"{self.config.id} doesn't support {feature.name.lower()}")


class _PipelineError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
