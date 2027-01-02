import logging
from array import array

import pytest
from aioesphomeapi import VoiceAssistantAudioSettings

from esphome_voice_http_proxy.arbiter import SILENCE_DB, Arbiter

from .conftest import settle


class Clock:
    now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def timed(clock, caplog):
    caplog.set_level(logging.INFO)

    return Arbiter(clock)


def tone(amplitude: int, frames: int) -> bytes:
    return array("h", [amplitude, -amplitude] * (160 * frames)).tobytes()


def hear(hearing, noise: int, speech: int) -> None:
    hearing.add(tone(noise, 20) + tone(speech, 40))


def test_levels_are_relative_to_full_scale(timed):
    hearing = timed.start("kitchen")
    hear(hearing, noise=33, speech=3277)

    assert hearing.noise_db == pytest.approx(-60, abs=0.1)
    assert hearing.speech_db == pytest.approx(-20, abs=0.1)
    assert hearing.score == pytest.approx(40, abs=0.1)


def test_chunks_of_any_size_score_the_same(timed):
    audio = tone(33, 20) + tone(3277, 40)
    whole, pieces = timed.start("kitchen"), timed.start("hall")
    whole.add(audio)

    for start in range(0, len(audio), 333):
        pieces.add(audio[start : start + 333])

    assert pieces.score == whole.score


def test_nothing_or_silence_scores_zero(timed):
    nothing, silence = timed.start("kitchen"), timed.start("hall")
    silence.add(tone(0, 10))

    assert nothing.score == silence.score == 0
    assert silence.speech_db == SILENCE_DB


def test_gain_does_not_make_a_satellite_best(timed, clock, caplog):
    near = timed.start("near")
    clock.now += 0.9
    far = timed.start("far")
    hear(near, noise=10, speech=1000)
    hear(far, noise=300, speech=3000)

    timed.report(far)

    assert "best is near" in caplog.text
    assert "woken -0.90s" in caplog.text


def test_wakes_far_apart_are_separate_commands(timed, clock, caplog):
    timed.start("kitchen")
    clock.now += 1.6
    timed.report(timed.start("hall"))

    assert "Heard by hall" in caplog.text
    assert "kitchen" not in caplog.text


@pytest.mark.anyio
async def test_both_satellites_are_still_answered(make_satellite, webhook, caplog):
    caplog.set_level(logging.INFO)
    satellites = [make_satellite(satellite_id=each) for each in ("kitchen", "hall")]

    for satellite in satellites:
        await satellite.handle_start("conversation", 0, VoiceAssistantAudioSettings(), "Alexa")

    await settle()

    for satellite in satellites:
        await satellite.handle_audio(tone(1000, 5))
        await satellite.handle_stop(False)
        await satellite._pipeline

    commands = [each["satellite"] for each in webhook.events if each["event"] == "command"]

    assert commands == ["kitchen", "hall"]
    assert "also by hall" in caplog.text
    assert "also by kitchen" in caplog.text


@pytest.mark.anyio
async def test_a_command_without_a_wake_word_is_not_compared(make_satellite, caplog):
    caplog.set_level(logging.INFO)
    satellite = make_satellite()

    await satellite.handle_start("conversation", 0, VoiceAssistantAudioSettings(), None)
    await satellite.handle_stop(False)
    await satellite._pipeline

    assert "Heard by" not in caplog.text
