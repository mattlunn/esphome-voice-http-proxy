import logging
import secrets
from contextlib import asynccontextmanager
from typing import Annotated, Literal

import httpx
from aioesphomeapi import APIClient, APIConnectionError
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, model_validator

from .arbiter import Arbiter
from .media import MediaStore
from .satellite import InvalidWakeWord, NotConnected, Satellite, Unsupported
from .settings import Settings
from .speech import Speech
from .webhook import Webhook

logger = logging.getLogger(__name__)


class Unauthorized(Exception):
    pass


class UnknownSatellite(Exception):
    pass


STATUS_CODES: dict[type[Exception], int] = {
    Unauthorized: 401,
    UnknownSatellite: 404,
    InvalidWakeWord: 422,
    ValueError: 422,
    Unsupported: 501,
    NotConnected: 503,
    APIConnectionError: 503,
    TimeoutError: 504,
}


class AnnounceRequest(BaseModel):
    text: str | None = None
    media_url: str | None = None
    preannounce_media_url: str | None = None
    start_conversation: bool = False
    voice: str | None = None

    @model_validator(mode="after")
    def needs_something_to_play(self) -> AnnounceRequest:
        if not self.text and not self.media_url:
            raise ValueError("Give text, media_url, or both")

        return self


class TimerRequest(BaseModel):
    event: Literal["started", "updated", "cancelled", "finished"]
    name: str | None = None
    total_seconds: int = Field(ge=0)
    seconds_left: int = Field(ge=0)
    is_active: bool = True


class WakeWordsRequest(BaseModel):
    active: list[str]


def create_app(settings: Settings, satellites: dict[str, Satellite], media: MediaStore) -> FastAPI:
    bearer = HTTPBearer(auto_error=False)

    def authorize(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> None:
        if settings.api_token is None:
            return

        if credentials is None or not secrets.compare_digest(
            credentials.credentials, settings.api_token
        ):
            raise Unauthorized()

    def satellite(satellite_id: str) -> Satellite:
        if satellite_id not in satellites:
            raise UnknownSatellite(f"No satellite called {satellite_id}")

        return satellites[satellite_id]

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        for each in satellites.values():
            await each.start()

        yield

        for each in satellites.values():
            await each.stop()

    app = FastAPI(title="ESPHome Voice HTTP Proxy", lifespan=lifespan)

    @app.exception_handler(Exception)
    async def handle_error(_: Request, error: Exception) -> JSONResponse:
        status = next((code for cls, code in STATUS_CODES.items() if isinstance(error, cls)), 500)

        if status == 500:
            logger.exception("Request failed", exc_info=error)

        headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None

        return JSONResponse(
            {"error": {"type": type(error).__name__, "detail": str(error)}},
            status_code=status,
            headers=headers,
        )

    for cls in STATUS_CODES:
        app.add_exception_handler(cls, handle_error)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/media/{name}")
    def get_media(name: str) -> Response:
        wav = media.get(name)

        if wav is None:
            return Response(status_code=404)

        return Response(wav, media_type="audio/wav")

    authorized = [Depends(authorize)]

    @app.get("/satellites", dependencies=authorized)
    def list_satellites() -> list[dict]:
        return [each.state() for each in satellites.values()]

    @app.get("/satellites/{satellite_id}", dependencies=authorized)
    def get_satellite(satellite_id: str) -> dict:
        return satellite(satellite_id).state()

    @app.post("/satellites/{satellite_id}/announce", dependencies=authorized)
    async def announce(satellite_id: str, body: AnnounceRequest) -> dict:
        success = await satellite(satellite_id).announce(
            body.text,
            body.media_url,
            body.preannounce_media_url,
            body.start_conversation,
            body.voice,
        )

        return {"success": success}

    @app.post("/satellites/{satellite_id}/timers/{timer_id}", dependencies=authorized)
    def timer(satellite_id: str, timer_id: str, body: TimerRequest) -> dict:
        satellite(satellite_id).timer_event(
            timer_id, body.event, body.name, body.total_seconds, body.seconds_left, body.is_active
        )

        return {}

    @app.put("/satellites/{satellite_id}/wake-words", dependencies=authorized)
    async def set_wake_words(satellite_id: str, body: WakeWordsRequest) -> dict:
        target = satellite(satellite_id)

        if not target.connected:
            raise NotConnected(f"{satellite_id} isn't connected")

        await target.set_wake_words(body.active)

        return target.state()

    return app


def main() -> FastAPI:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

    settings = Settings.from_env()
    media = MediaStore(settings.public_url)
    speech = Speech(settings.stt_uri, settings.tts_uri, settings.tts_voice, settings.language)
    webhook = Webhook(
        httpx.AsyncClient(),
        settings.webhook_url,
        settings.webhook_token,
        settings.webhook_timeout_seconds,
    )
    arbiter = Arbiter()
    satellites = {
        config.id: Satellite(
            config,
            APIClient(
                config.host,
                config.port,
                None,
                noise_psk=config.encryption_key,
                client_info="esphome-voice-http-proxy",
            ),
            speech,
            webhook,
            media,
            arbiter,
            settings.max_command_seconds,
            settings.announce_timeout_seconds,
        )
        for config in settings.satellites
    }

    return create_app(settings, satellites, media)
