# ESPHome Voice HTTP Proxy

Use ESPHome voice satellites, like the [Home Assistant Voice Preview Edition](https://www.home-assistant.io/voice-pe/), with your own app instead of Home Assistant.

The proxy connects to each satellite over the [ESPHome native API](https://esphome.io/components/api/), the same way Home Assistant does, using [aioesphomeapi](https://github.com/esphome/aioesphomeapi). When someone says the wake word, it streams their speech to a [Wyoming](https://github.com/OHF-Voice/wyoming) speech-to-text server, sends the text to your app's webhook, and speaks your reply with a Wyoming text-to-speech server. Your app only ever deals in text, over HTTP.

It also gives you an HTTP API to make a satellite speak (announcements), drive its timer display, and change its wake word.

Not affiliated with Home Assistant, Nabu Casa or ESPHome.

## How a command flows

1. The satellite hears its wake word, on the device itself. The proxy sends your webhook a `wake` event.
2. The satellite streams the speech that follows. The proxy passes it to the speech-to-text server, which ends the command when the speaker goes quiet.
3. The proxy sends your webhook a `command` event with the text. You do whatever it asks, and reply with what to say.
4. The proxy turns your reply into audio with the text-to-speech server and serves it at `PUBLIC_URL`, where the satellite fetches and plays it.

The satellite's LEDs follow each step, exactly as they do with Home Assistant.

## Running

```yaml
services:
  esphome-voice-http-proxy:
    image: mattlunn/esphome-voice-http-proxy:1
    restart: unless-stopped
    environment:
      SATELLITES: |
        [
          {"id": "kitchen", "host": "192.168.1.50", "wake_word": "okay_nabu"},
          {"id": "office", "host": "192.168.1.51"}
        ]
      ENCRYPTION_KEY: your-api-encryption-key
      STT_URI: tcp://whisper:10300
      TTS_URI: tcp://piper:10200
      TTS_VOICE: en_GB-jenny_dioco-medium
      PUBLIC_URL: http://192.168.1.10:8000
      WEBHOOK_URL: http://your-app:8080/voice
      WEBHOOK_TOKEN: a-long-random-string
      API_TOKEN: another-long-random-string
    ports:
      - 8000:8000

  whisper:
    image: rhasspy/wyoming-whisper
    restart: unless-stopped
    command: --language en --vad-endpointing 0.7
    volumes:
      - whisper:/data

  piper:
    image: rhasspy/wyoming-piper
    restart: unless-stopped
    command: --voice en_GB-jenny_dioco-medium
    volumes:
      - piper:/data

volumes:
  whisper:
  piper:
```

Interactive API docs are served at `/docs`.

### Things to know

- **The speech-to-text server must end commands itself.** The proxy doesn't detect when someone has stopped talking; it waits for the transcript. `wyoming-whisper` does this with `--vad-endpointing <seconds of silence>`. Without it, every command runs until `MAX_COMMAND_SECONDS`. With `--language en`, `wyoming-whisper` uses NVIDIA's Parakeet model rather than Whisper by default, which is much faster and more accurate for short commands.
- **Satellites must be able to reach `PUBLIC_URL`.** They fetch the reply audio from it, so it's an address on your LAN, not `localhost`, and port 8000 has to be published. Audio files are served without the API token, under unguessable names that expire after 10 minutes.
- **Use IP addresses (or DHCP reservations) for `host`.** `.local` names need mDNS, which doesn't cross Docker's default bridge network. Either use IPs, or run the proxy with `network_mode: host`.
- **The satellite needs an API encryption key you know.** Home Assistant normally sets one when it adopts a device. Without Home Assistant, flash your own ESPHome config with `api: encryption: key:` set, and `reboot_timeout: 0s` so it doesn't reboot when nothing is connected. For the Voice PE, that's the official config as a [package](https://esphome.io/components/packages/) plus your own `wifi`, `api` and `ota` sections.
- **Every satellite that hears the wake word answers.** When several wake within 1.5 seconds of each other, the proxy logs which heard the command most clearly over its own background noise, but doesn't act on it yet.
- **Wake words are the ones in the satellite's firmware.** `GET /satellites/{id}` lists them. The Voice PE's official firmware has `okay_nabu`, `hey_jarvis` and `hey_mycroft`; ESPHome's [model repository](https://github.com/esphome/micro-wake-word-models) has others, such as `alexa`, which you can add to `micro_wake_word: models:` in your own config.

### Versions

Releases follow [semantic versioning](https://semver.org), and each is published to Docker Hub under several tags:

| Tag | Points to |
|---|---|
| `1.0.1` | That exact release. |
| `1` | The newest `1.x.x` release. Gets fixes and new features, but never breaking changes. |
| `latest` | The newest release of all, including major versions with breaking changes. |

### Configuration

| Variable | Required | Default | |
|---|---|---|---|
| `SATELLITES` | ✔ | | A JSON list of satellites. Each has an `id` (your name for it, used in the API and webhooks), a `host`, and optionally a `port` (default `6053`), an `encryption_key` (default `ENCRYPTION_KEY`) and a `wake_word` id to set whenever it connects. |
| `ENCRYPTION_KEY` | | | The API encryption key for satellites that don't set their own. |
| `STT_URI` | ✔ | | Wyoming speech-to-text server, e.g. `tcp://whisper:10300`. |
| `TTS_URI` | ✔ | | Wyoming text-to-speech server, e.g. `tcp://piper:10200`. |
| `TTS_VOICE` | | the server's default | |
| `LANGUAGE` | | `en` | Sent to the speech-to-text server. |
| `PUBLIC_URL` | ✔ | | How satellites reach the proxy, e.g. `http://192.168.1.10:8000`. |
| `WEBHOOK_URL` | ✔ | | Where events are POSTed. |
| `WEBHOOK_TOKEN` | | | Sent as `Authorization: Bearer <WEBHOOK_TOKEN>` with each event. |
| `WEBHOOK_TIMEOUT_SECONDS` | | `15` | How long to wait for your app to answer a command. |
| `API_TOKEN` | | | When set, every endpoint except `/health` and `/media` requires `Authorization: Bearer <API_TOKEN>`. |
| `MAX_COMMAND_SECONDS` | | `15` | Gives up on a command that hasn't been transcribed by then. |
| `ANNOUNCE_TIMEOUT_SECONDS` | | `120` | How long an announcement request waits for the satellite to finish playing. |

## Webhook

Every event is a `POST` to `WEBHOOK_URL` with a JSON body. Every event has `event` and `satellite` (its `id`).

| `event` | Other fields | Your response |
|---|---|---|
| `connected` | | Ignored. |
| `disconnected` | | Ignored. |
| `wake` | `wake_word`: the phrase heard, e.g. `"Okay Nabu"` | Ignored. Sent as the satellite starts listening, without waiting for your answer, so you can do things like turn music down. |
| `command` | `text`, `conversation_id`, `wake_word` (`null` when started another way, e.g. the button or a follow-up) | `{"speech": "Done", "continue_conversation": false}`. Both are optional: no `speech` means nothing is said, and `continue_conversation: true` makes the satellite listen for a reply without the wake word. |

If the `command` request fails or times out, the satellite shows its error state.

## API

| Endpoint | |
|---|---|
| `GET /health` | `{"status": "ok"}`. |
| `GET /satellites` | Every satellite: `connected`, whether it supports `timers` and `announce`, its `available_wake_words`, `active_wake_words` and `max_active_wake_words`. |
| `GET /satellites/{id}` | One satellite, as above. |
| `POST /satellites/{id}/announce` | `{"text": "Dinner's ready"}` speaks text, in `voice` if given (any voice the text-to-speech server has, e.g. `de_DE-kerstin-medium`), otherwise `TTS_VOICE`; `{"media_url": "..."}` plays audio instead. Also takes `preannounce_media_url` (a chime to play first) and `start_conversation` (listen for a reply afterwards). Returns `{"success": true}` once it has finished playing. |
| `POST /satellites/{id}/timers/{timer_id}` | `{"event": "started", "name": "pasta", "total_seconds": 600, "seconds_left": 600, "is_active": true}`. `event` is `started`, `updated`, `cancelled` or `finished`. The satellite shows timers and rings on `finished`; your app keeps time. |
| `PUT /satellites/{id}/wake-words` | `{"active": ["okay_nabu"]}`. Returns the satellite. |

Errors are `{"error": {"type": "...", "detail": "..."}}` with a `4xx` or `5xx` status: `401` without the token, `404` for an unknown satellite, `422` for an invalid body or wake word, `501` when the satellite doesn't support the request, and `503` when it isn't connected.

## Development

Needs [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run ruff check && uv run ruff format --check
uv run pytest
```

### End-to-end test

This runs the built image with real `wyoming-whisper` and `wyoming-piper` servers, a pretend satellite that speaks ESPHome's encrypted native API, and a pretend app to receive the webhook. It speaks a command and checks that the app gets the text and the satellite plays the reply, then tries announcements, timers, wake words and reconnecting. It needs Docker, and no satellite.

```sh
docker build -t esphome-voice-http-proxy:e2e .
uv run pytest e2e
```

CI runs it on every pull request, and the Release workflow runs it before publishing. It doesn't cover what only a real device can show, such as hearing its wake word or playing audio.

### Dependencies

[Renovate](https://docs.renovatebot.com) runs daily from `.github/workflows/renovate.yml`, using `renovate.json`, and opens pull requests once an update is 2 days old. It merges minor and patch updates itself, on a later run, if the required checks pass, which include the end-to-end test. Major updates are left to review. Merged updates ship with the next weekly release.

### Releasing

Merging to `main` doesn't release anything straight away. Each pull request needs exactly one of these labels, which a check enforces:

| Label | Release |
|---|---|
| `release:major` | Breaking changes: `1.4.2` → `2.0.0` |
| `release:minor` | New features: `1.4.2` → `1.5.0` |
| `release:patch` | Fixes and dependency upgrades: `1.4.2` → `1.4.3` |
| `release:none` | Doesn't need a release (docs, CI). Picked up by the next one. |

The **Release** workflow releases everything merged to `main` every Thursday at 18:00, if anything needs it. To release sooner, run it by hand (Actions → Release → Run workflow). It bumps the newest `vX.Y.Z` tag by the largest label among the pull requests merged since that release, runs the unit and end-to-end tests, pushes the Docker tags, and creates a GitHub release with notes generated from their titles, grouped by label (see `.github/release.yml`). The `version` in `pyproject.toml` isn't used. Renovate labels its own pull requests.

It fails, naming the culprit, if a commit on `main` has no merged pull request or a pull request doesn't have exactly one label. Labels are read at the time, so correct one on the merged pull request and run it again. For a commit that was pushed straight to `main`, run it with the version to publish. Merge commits and squash merges both work. Don't combine pull requests into another one, as only the outer one's label counts.
