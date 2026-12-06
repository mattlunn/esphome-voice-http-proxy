import asyncio
import io
import wave
from collections.abc import AsyncIterator

from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.client import AsyncClient
from wyoming.tts import Synthesize, SynthesizeVoice
from wyoming.vad import VoiceStopped

# What ESPHome voice satellites stream: 16 kHz, 16-bit, mono.
RATE = 16000
WIDTH = 2
CHANNELS = 1


class SpeechError(Exception):
    pass


class Speech:
    def __init__(self, stt_uri: str, tts_uri: str, voice: str | None, language: str) -> None:
        self._stt_uri = stt_uri
        self._tts_uri = tts_uri
        self._voice = voice
        self._language = language

    async def transcribe(self, audio: AsyncIterator[bytes]) -> str:
        async with AsyncClient.from_uri(self._stt_uri) as client:
            await client.write_event(Transcribe(language=self._language).event())
            await client.write_event(AudioStart(rate=RATE, width=WIDTH, channels=CHANNELS).event())

            async def send_audio() -> None:
                async for chunk in audio:
                    await client.write_event(
                        AudioChunk(rate=RATE, width=WIDTH, channels=CHANNELS, audio=chunk).event()
                    )

                await client.write_event(AudioStop().event())

            sender = asyncio.create_task(send_audio())

            try:
                while True:
                    event = await client.read_event()

                    if event is None:
                        raise SpeechError("Speech-to-text server closed the connection")

                    if Transcript.is_type(event.type):
                        return Transcript.from_event(event).text

                    if VoiceStopped.is_type(event.type):
                        sender.cancel()
                        await client.write_event(AudioStop().event())
            finally:
                sender.cancel()

    async def synthesize(self, text: str, voice_name: str | None = None) -> bytes:
        name = voice_name or self._voice
        voice = SynthesizeVoice(name=name) if name else None
        output = io.BytesIO()
        wav: wave.Wave_write | None = None

        async with AsyncClient.from_uri(self._tts_uri) as client:
            await client.write_event(Synthesize(text=text, voice=voice).event())

            while True:
                event = await client.read_event()

                if event is None:
                    raise SpeechError("Text-to-speech server closed the connection")

                if AudioStart.is_type(event.type):
                    start = AudioStart.from_event(event)
                    wav = wave.open(output, "wb")
                    wav.setframerate(start.rate)
                    wav.setsampwidth(start.width)
                    wav.setnchannels(start.channels)
                elif AudioChunk.is_type(event.type) and wav is not None:
                    wav.writeframes(AudioChunk.from_event(event).audio)
                elif AudioStop.is_type(event.type):
                    break

        if wav is None:
            raise SpeechError("Text-to-speech server sent no audio")

        wav.close()

        return output.getvalue()
