import asyncio
import io
import wave

import pytest
from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.event import async_read_event, async_write_event
from wyoming.tts import Synthesize

from esphome_voice_http_proxy.speech import Speech

pytestmark = pytest.mark.anyio


async def serve(handler):
    async def on_connection(reader, writer):
        await handler(reader, writer)
        writer.close()

    server = await asyncio.start_server(on_connection, "127.0.0.1", 0)

    return server, f"tcp://127.0.0.1:{server.sockets[0].getsockname()[1]}"


async def test_transcribe_streams_audio_and_returns_the_transcript():
    received = []

    async def stt(reader, writer):
        while (event := await async_read_event(reader)) is not None:
            received.append(event.type)

            if Transcribe.is_type(event.type):
                assert Transcribe.from_event(event).language == "en"

            if AudioStop.is_type(event.type):
                await async_write_event(Transcript(text="set a timer").event(), writer)
                return

    server, uri = await serve(stt)

    async def audio():
        yield b"\x00\x01"
        yield b"\x02\x03"

    async with server:
        text = await Speech(uri, uri, None, "en").transcribe(audio())

    assert text == "set a timer"
    assert received == ["transcribe", "audio-start", "audio-chunk", "audio-chunk", "audio-stop"]


async def test_synthesize_returns_a_wav():
    async def tts(reader, writer):
        event = await async_read_event(reader)

        assert Synthesize.from_event(event).voice.name == "en_GB-test"

        await async_write_event(AudioStart(rate=22050, width=2, channels=1).event(), writer)
        await async_write_event(
            AudioChunk(rate=22050, width=2, channels=1, audio=b"\x01\x00" * 100).event(), writer
        )
        await async_write_event(AudioStop().event(), writer)

    server, uri = await serve(tts)

    async with server:
        wav = await Speech(uri, uri, "en_GB-test", "en").synthesize("Hello")

    with wave.open(io.BytesIO(wav)) as audio:
        assert audio.getframerate() == 22050
        assert audio.getnframes() == 100


async def test_synthesize_can_use_another_voice():
    voices = []

    async def tts(reader, writer):
        event = await async_read_event(reader)
        voices.append(Synthesize.from_event(event).voice.name)

        await async_write_event(AudioStart(rate=22050, width=2, channels=1).event(), writer)
        await async_write_event(AudioStop().event(), writer)

    server, uri = await serve(tts)

    async with server:
        await Speech(uri, uri, "en_GB-test", "en").synthesize("Hallo", "de_DE-test")

    assert voices == ["de_DE-test"]
