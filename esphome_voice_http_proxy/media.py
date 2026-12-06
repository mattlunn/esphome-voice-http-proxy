import secrets
import time


class MediaStore:
    def __init__(self, public_url: str, ttl_seconds: float = 600) -> None:
        self._public_url = public_url
        self._ttl_seconds = ttl_seconds
        self._files: dict[str, tuple[float, bytes]] = {}

    def add(self, wav: bytes) -> str:
        now = time.monotonic()
        self._files = {
            name: entry for name, entry in self._files.items() if entry[0] > now
        }

        name = f"{secrets.token_urlsafe(16)}.wav"
        self._files[name] = (now + self._ttl_seconds, wav)

        return f"{self._public_url}/media/{name}"

    def get(self, name: str) -> bytes | None:
        entry = self._files.get(name)

        if entry is None or entry[0] <= time.monotonic():
            return None

        return entry[1]
