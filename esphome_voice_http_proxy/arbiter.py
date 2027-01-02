import logging
import math
import time
from array import array
from collections.abc import Callable

from .speech import RATE, WIDTH

logger = logging.getLogger(__name__)

# Echos running hassmic first choose between themselves, which can delay their wake by up to 1s.
SAME_COMMAND_SECONDS = 1.5

FRAME_BYTES = RATE // 50 * WIDTH
FULL_SCALE = 32768
SILENCE_DB = -96.0


class Hearing:
    """How clearly one satellite is hearing a command."""

    def __init__(self, satellite: str, woke_at: float) -> None:
        self.satellite = satellite
        self.woke_at = woke_at
        self._pending = bytearray()
        self._frames: list[float] = []

    def add(self, chunk: bytes) -> None:
        self._pending += chunk

        while len(self._pending) >= FRAME_BYTES:
            self._frames.append(_decibels(bytes(self._pending[:FRAME_BYTES])))
            del self._pending[:FRAME_BYTES]

    @property
    def speech_db(self) -> float:
        return self._percentile(0.9)

    @property
    def noise_db(self) -> float:
        return self._percentile(0.1)

    @property
    def score(self) -> float:
        # Relative to the satellite's own background noise, so a microphone with more gain doesn't
        # score higher for it.
        return self.speech_db - self.noise_db

    def __str__(self) -> str:
        return (
            f"{self.satellite} {self.score:.1f} dB "
            f"(speech {self.speech_db:.1f}, noise {self.noise_db:.1f})"
        )

    def _percentile(self, fraction: float) -> float:
        if not self._frames:
            return SILENCE_DB

        return sorted(self._frames)[int(fraction * (len(self._frames) - 1))]


class Arbiter:
    """Logs which satellite heard a command best, when several heard it. Every one is answered."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._latest: dict[str, Hearing] = {}

    def start(self, satellite: str) -> Hearing:
        hearing = Hearing(satellite, self._clock())
        self._latest[satellite] = hearing

        return hearing

    def report(self, hearing: Hearing) -> None:
        rivals = [
            other
            for other in self._latest.values()
            if other.satellite != hearing.satellite
            and abs(other.woke_at - hearing.woke_at) <= SAME_COMMAND_SECONDS
        ]

        if not rivals:
            logger.info("Heard by %s", hearing)
            return

        best = max([hearing, *rivals], key=lambda each: each.score)

        logger.info(
            "Heard by %s; also by %s; best is %s",
            hearing,
            ", ".join(
                f"{rival}, woken {rival.woke_at - hearing.woke_at:+.2f}s" for rival in rivals
            ),
            best.satellite,
        )


def _decibels(frame: bytes) -> float:
    samples = array("h", frame)
    mean_square = sum(sample * sample for sample in samples) / len(samples)

    if mean_square == 0:
        return SILENCE_DB

    return 10 * math.log10(mean_square / FULL_SCALE**2)
