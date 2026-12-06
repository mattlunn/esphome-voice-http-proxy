import json
import os
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class SatelliteConfig:
    id: str
    host: str
    port: int
    encryption_key: str | None
    wake_word: str | None


@dataclass(frozen=True)
class Settings:
    satellites: list[SatelliteConfig]
    stt_uri: str
    tts_uri: str
    tts_voice: str | None
    language: str
    public_url: str
    webhook_url: str
    webhook_token: str | None
    webhook_timeout_seconds: float
    api_token: str | None
    max_command_seconds: float
    announce_timeout_seconds: float

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> Settings:
        default_key = env.get("ENCRYPTION_KEY") or None

        satellites = [
            SatelliteConfig(
                id=entry["id"],
                host=entry["host"],
                port=int(entry.get("port", 6053)),
                encryption_key=entry.get("encryption_key", default_key),
                wake_word=entry.get("wake_word"),
            )
            for entry in json.loads(env["SATELLITES"])
        ]

        ids = [satellite.id for satellite in satellites]

        if len(ids) != len(set(ids)):
            raise ValueError("Each satellite in SATELLITES needs a different id")

        return cls(
            satellites=satellites,
            stt_uri=env["STT_URI"],
            tts_uri=env["TTS_URI"],
            tts_voice=env.get("TTS_VOICE") or None,
            language=env.get("LANGUAGE", "en"),
            public_url=env["PUBLIC_URL"].rstrip("/"),
            webhook_url=env["WEBHOOK_URL"],
            webhook_token=env.get("WEBHOOK_TOKEN") or None,
            webhook_timeout_seconds=float(env.get("WEBHOOK_TIMEOUT_SECONDS", "15")),
            api_token=env.get("API_TOKEN") or None,
            max_command_seconds=float(env.get("MAX_COMMAND_SECONDS", "15")),
            announce_timeout_seconds=float(env.get("ANNOUNCE_TIMEOUT_SECONDS", "120")),
        )
