FROM python:3.15-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /bin/uv

RUN useradd --system --uid 1000 esphome && mkdir /app && chown esphome /app
USER esphome

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_CACHE_DIR=/tmp/uv-cache

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-cache

COPY esphome_voice_http_proxy ./esphome_voice_http_proxy

ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000

HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"

CMD ["uvicorn", "esphome_voice_http_proxy.app:main", "--factory", "--host", "0.0.0.0", "--port", "8000"]
