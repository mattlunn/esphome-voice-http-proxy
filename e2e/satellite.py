"""A pretend voice satellite: the device's side of ESPHome's encrypted native API.

Follows the firmware where the proxy depends on it: wake words are only reported to the
connection subscribed to the voice assistant, the microphone streams until the proxy says
the command has ended, and an announcement only finishes once its audio has been fetched.
"""

import asyncio
import base64
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx
from aioesphomeapi import VoiceAssistantEventType, VoiceAssistantFeature, api_pb2
from aioesphomeapi.core import MESSAGE_TYPE_TO_PROTO
from noise.connection import NoiseConnection

MESSAGE_TYPES = {proto: number for number, proto in MESSAGE_TYPE_TO_PROTO.items()}
WAKE_WORDS = {"okay_nabu": "Okay Nabu", "alexa": "Alexa"}
FEATURES = (
    VoiceAssistantFeature.VOICE_ASSISTANT
    | VoiceAssistantFeature.API_AUDIO
    | VoiceAssistantFeature.TIMERS
    | VoiceAssistantFeature.ANNOUNCE
)
# 32 ms of 16 kHz, 16-bit mono audio.
CHUNK_BYTES = 1024
CHUNK_SECONDS = 0.032


class Satellite:
    """Runs in its own thread, so tests can be plain functions."""

    def __init__(self, port: int, encryption_key: str) -> None:
        self._port = port
        self._key = base64.b64decode(encryption_key)
        self._loop = asyncio.new_event_loop()
        self._connection: _Connection | None = None
        self.active_wake_words = ["okay_nabu"]
        self.events: list[tuple[VoiceAssistantEventType, dict[str, str]]] = []
        self.timer_events: list[Any] = []
        self.announcements: list[Any] = []
        self.played: list[bytes] = []

    def start(self) -> None:
        threading.Thread(target=self._loop.run_forever, daemon=True).start()
        self._run(asyncio.start_server(self._accept, "0.0.0.0", self._port))

    def say(self, audio: bytes, wake_word: str) -> None:
        """Hears the wake word, then streams the audio followed by silence."""
        self._run(self._require_connection().say(audio, wake_word))

    def drop_connection(self) -> None:
        self._loop.call_soon_threadsafe(self._require_connection().writer.close)

    def event_data(self, event_type: VoiceAssistantEventType) -> dict[str, str] | None:
        return next((data for each, data in self.events if each == event_type), None)

    def _run(self, coroutine: Any) -> Any:
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop).result(30)

    def _require_connection(self) -> _Connection:
        assert self._connection is not None, "The proxy isn't connected"
        return self._connection

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        connection = _Connection(self, reader, writer)

        try:
            await connection.handshake(self._key)
            self._connection = connection
            await connection.serve()
        except asyncio.IncompleteReadError, ConnectionError:
            pass
        finally:
            connection.listening = False
            writer.close()

            if self._connection is connection:
                self._connection = None


class _Connection:
    def __init__(
        self, satellite: Satellite, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._satellite = satellite
        self._reader = reader
        self.writer = writer
        self._subscribed = False
        self._stream_ready = asyncio.Event()
        self._tasks: set[asyncio.Task[None]] = set()
        self.listening = False

    async def handshake(self, key: bytes) -> None:
        self._noise = NoiseConnection.from_name(b"Noise_NNpsk0_25519_ChaChaPoly_SHA256")
        self._noise.set_as_responder()
        self._noise.set_psks(key)
        self._noise.set_prologue(b"NoiseAPIInit\x00\x00")
        self._noise.start_handshake()

        await self._read_frame()
        self._write_frame(b"\x01e2e-satellite\x00")
        self._noise.read_message((await self._read_frame())[1:])
        self._write_frame(b"\x00" + self._noise.write_message())

    async def serve(self) -> None:
        while True:
            packet = self._noise.decrypt(await self._read_frame())
            proto = MESSAGE_TYPE_TO_PROTO[int.from_bytes(packet[:2])]
            self._handle(proto.FromString(packet[4:]))

    async def say(self, audio: bytes, wake_word: str) -> None:
        self._stream_ready.clear()
        self.listening = True
        self._send(
            api_pb2.VoiceAssistantRequest(
                start=True, conversation_id="e2e-conversation", wake_word_phrase=wake_word
            )
        )
        await asyncio.wait_for(self._stream_ready.wait(), 10)

        position = 0
        deadline = time.monotonic() + 30

        while self.listening and time.monotonic() < deadline:
            chunk = audio[position : position + CHUNK_BYTES].ljust(CHUNK_BYTES, b"\x00")
            self._send(api_pb2.VoiceAssistantAudio(data=chunk))
            position += CHUNK_BYTES
            await asyncio.sleep(CHUNK_SECONDS)

        assert not self.listening, "The proxy never ended the command"

    def _handle(self, message: Any) -> None:
        match message:
            case api_pb2.HelloRequest():
                self._send(
                    api_pb2.HelloResponse(
                        api_version_major=1, api_version_minor=14, name="e2e-satellite"
                    )
                )
            case api_pb2.DeviceInfoRequest():
                self._send(
                    api_pb2.DeviceInfoResponse(
                        name="e2e-satellite",
                        friendly_name="E2E Satellite",
                        mac_address="02:00:00:00:00:01",
                        voice_assistant_feature_flags=FEATURES,
                    )
                )
            case api_pb2.PingRequest():
                self._send(api_pb2.PingResponse())
            case api_pb2.DisconnectRequest():
                self._send(api_pb2.DisconnectResponse())
                self.writer.close()
            case api_pb2.SubscribeVoiceAssistantRequest():
                self._subscribed = message.subscribe
            case api_pb2.VoiceAssistantConfigurationRequest():
                self._send(self._configuration())
            case api_pb2.VoiceAssistantSetConfiguration():
                self._satellite.active_wake_words = list(message.active_wake_words)
            case api_pb2.VoiceAssistantResponse():
                # Port 0 asks for the audio over this connection.
                assert message.port == 0 and not message.error
                self._stream_ready.set()
            case api_pb2.VoiceAssistantEventResponse():
                self._voice_event(
                    VoiceAssistantEventType(message.event_type),
                    {each.name: each.value for each in message.data},
                )
            case api_pb2.VoiceAssistantTimerEventResponse():
                self._satellite.timer_events.append(message)
            case api_pb2.VoiceAssistantAnnounceRequest():
                self._satellite.announcements.append(message)
                self._play(
                    message.media_id,
                    lambda success: self._send(
                        api_pb2.VoiceAssistantAnnounceFinished(success=success)
                    ),
                )

    def _configuration(self) -> Any:
        if not self._subscribed:
            return api_pb2.VoiceAssistantConfigurationResponse()

        return api_pb2.VoiceAssistantConfigurationResponse(
            available_wake_words=[
                api_pb2.VoiceAssistantWakeWord(id=id, wake_word=phrase)
                for id, phrase in WAKE_WORDS.items()
            ],
            active_wake_words=self._satellite.active_wake_words,
            max_active_wake_words=2,
        )

    def _voice_event(self, event_type: VoiceAssistantEventType, data: dict[str, str]) -> None:
        if event_type in (
            VoiceAssistantEventType.VOICE_ASSISTANT_STT_VAD_END,
            VoiceAssistantEventType.VOICE_ASSISTANT_ERROR,
        ):
            self.listening = False
        elif event_type == VoiceAssistantEventType.VOICE_ASSISTANT_TTS_END:
            self._play(data["url"])

        self._satellite.events.append((event_type, data))

    def _play(self, url: str, finished: Callable[[bool], None] = lambda _: None) -> None:
        async def play() -> None:
            async with httpx.AsyncClient() as client:
                response = await client.get(url)

            if response.is_success:
                self._satellite.played.append(response.content)

            finished(response.is_success)

        task = asyncio.create_task(play())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _send(self, message: Any) -> None:
        data = message.SerializeToString()
        header = MESSAGE_TYPES[type(message)].to_bytes(2) + len(data).to_bytes(2)
        self._write_frame(self._noise.encrypt(header + data))

    async def _read_frame(self) -> bytes:
        header = await self._reader.readexactly(3)
        assert header[0] == 1, "The proxy isn't using encryption"
        return await self._reader.readexactly(int.from_bytes(header[1:]))

    def _write_frame(self, frame: bytes) -> None:
        self.writer.write(b"\x01" + len(frame).to_bytes(2) + frame)
