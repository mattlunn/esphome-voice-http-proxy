import base64
import os
import secrets
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest

from .satellite import Satellite
from .webhook import WebhookApp

COMPOSE = ["docker", "compose", "-f", str(Path(__file__).parent / "compose.yaml")]
ENCRYPTION_KEY = base64.b64encode(secrets.token_bytes(32)).decode()
WEBHOOK_TOKEN = secrets.token_hex(32)
API_TOKEN = secrets.token_hex(32)


def wait_for[T](what: str, check: Callable[[], T], timeout_seconds: float = 30) -> T:
    deadline = time.monotonic() + timeout_seconds

    while time.monotonic() < deadline:
        if result := check():
            return result

        time.sleep(0.1)

    pytest.fail(f"Timed out waiting for {what}")


@pytest.fixture(scope="session")
def satellite() -> Satellite:
    satellite = Satellite(16053, ENCRYPTION_KEY)
    satellite.start()
    return satellite


@pytest.fixture(scope="session")
def webhook() -> WebhookApp:
    webhook = WebhookApp(18080, WEBHOOK_TOKEN)
    webhook.start()
    return webhook


@pytest.fixture(scope="session")
def api(
    request: pytest.FixtureRequest, satellite: Satellite, webhook: WebhookApp
) -> Iterator[httpx.Client]:
    """The proxy's API, once everything is running and the satellite is connected."""
    env = os.environ | {
        "ENCRYPTION_KEY": ENCRYPTION_KEY,
        "WEBHOOK_TOKEN": WEBHOOK_TOKEN,
        "API_TOKEN": API_TOKEN,
    }

    started = False

    try:
        subprocess.run([*COMPOSE, "up", "--detach", "--wait"], env=env, check=True)

        with httpx.Client(
            base_url="http://localhost:18000",
            headers={"Authorization": f"Bearer {API_TOKEN}"},
            timeout=60,
        ) as client:
            wait_for("the satellite to connect", lambda: webhook.named("connected"))
            started = True
            yield client
    finally:
        # The logs are only useful, and only shown, when something went wrong.
        capture = request.config.pluginmanager.getplugin("capturemanager")

        with capture.global_and_fixture_disabled():
            if request.session.testsfailed or not started:
                subprocess.run([*COMPOSE, "logs", "--no-color"], env=env)

            subprocess.run([*COMPOSE, "down", "--volumes"], env=env, capture_output=True)


@pytest.fixture(autouse=True)
def forget_earlier_tests(api: httpx.Client, satellite: Satellite, webhook: WebhookApp) -> None:
    for recorded in (
        satellite.events,
        satellite.timer_events,
        satellite.announcements,
        satellite.played,
        webhook.events,
    ):
        recorded.clear()
