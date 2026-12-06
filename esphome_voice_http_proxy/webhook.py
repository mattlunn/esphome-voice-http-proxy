from typing import Any

import httpx


class Webhook:
    def __init__(
        self, client: httpx.AsyncClient, url: str, token: str | None, timeout: float
    ) -> None:
        self._client = client
        self._url = url
        self._headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._timeout = timeout

    async def send(self, event: dict[str, Any]) -> dict[str, Any]:
        response = await self._client.post(
            self._url, json=event, headers=self._headers, timeout=self._timeout
        )

        response.raise_for_status()

        if not response.content:
            return {}

        return response.json()
