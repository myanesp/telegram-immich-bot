# Telegram to Immich Bot

[![GitHub](https://badgen.net/badge/icon/github?icon=github&label)](https://github.com/myanesp/telegram-immich-bot)
[![Docker](https://badgen.net/badge/icon/docker?icon=docker&label)](https://hub.docker.com/r/myanesp/telegram-immich-bot)
[![Docker Pulls](https://badgen.net/docker/pulls/myanesp/telegram-immich-bot?icon=docker&label=pulls)](https://hub.docker.com/r/myanesp/telegram-immich-bot)
[![Last Commit](https://img.shields.io/github/last-commit/myanesp/telegram-immich-bot)](https://github.com/myanesp/telegram-immich-bot)
[![License](https://badgen.net/github/license/myanesp/telegram-immich-bot)](LICENSE)
[![Project Status: Active](https://www.repostatus.org/badges/latest/active.svg)](https://www.repostatus.org/#active)

## Why?

This Docker container provides a simple way to automatically upload files from Telegram to your Immich photo management system. It runs as a Telegram user client, so it can listen to Saved Messages or a configured chat/channel.

- Images and photos sent without compression that your relatives send you via Telegram
- Automatically backing up photos/videos sent to Saved Messages or a Telegram channel
- Creating a simple upload pipeline for your personal media

## Features

- ✅ Automatic file uploads from Telegram to Immich
- ✅ Processes uploads sequentially in Telegram message order
- ✅ Supports photos, GIFs/animations, videos, and Immich-supported media documents
- ✅ Shows upload progress with size, elapsed time, and ETA for streamed uploads
- ✅ Preserves original file metadata where available
- ✅ Listens to Saved Messages by default, or a configured chat/channel
- ✅ Optional sender restriction control
- ✅ Optional custom access-control header for protected Immich deployments
- ✅ Simple configuration via environment variables

## How to Run

1. **Set up Telegram API credentials**:
   - Create an app at [my.telegram.org](https://my.telegram.org)
   - Note your `api_id` and `api_hash`
   - Use a persistent session file or a Telethon string session

2. **Configure your Immich instance**:
   - Ensure your Immich API is accessible from the host
   - Generate an API key from your Immich settings

3. **Run the container and send a file to the configured chat!**
This image is available both on [Docker Hub](https://hub.docker.com/r/myanesp/telegram-immich-bot) and [GitHub Container Registry](https://github.com/myanesp/telegram-immich-bot), so you're free to choose from which one you're going to download the image. Edit the following docker compose/docker run command to match your needs and you are ready to go. Send images as files/documents when you want Telegram to preserve the original file and metadata.

### Run with Docker Compose

```yaml
services:
  telegram-immich-bot:
    image: ghcr.io/myanesp/telegram-immich-bot:latest # or myanesp/telegram-immich-bot
    container_name: telegram-immich-bot
    restart: unless-stopped
    environment:
      - IMMICH_API_URL=https://immich.tld
      - IMMICH_API_KEY=xxxxxxxxxx
      - "IMMICH_ACCESS_CONTROL_HEADER=Header-Name: header-value"
      - CALCULATE_HASH_BEFORE_UPLOAD=false
      - CLEANUP_REPLIES_AFTER=5
      - TELEGRAM_API_ID=123456
      - TELEGRAM_API_HASH=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
      - TELEGRAM_SESSION_FILE=/data/telegram-immich-bot
      - TELEGRAM_LISTEN_CHANNEL=me
      - TZ=Europe/Madrid
    volumes:
      - ./data:/data
```
### Run with Docker run

```yaml
docker run -d \
  --name telegram-immich-bot \
  --restart unless-stopped \
  -v ./data:/data \
  -e TELEGRAM_API_ID=your_telegram_api_id \
  -e TELEGRAM_API_HASH=your_telegram_api_hash \
  -e TELEGRAM_SESSION_FILE=/data/telegram-immich-bot \
  -e TELEGRAM_LISTEN_CHANNEL=me \
  -e IMMICH_API_URL=http://your-immich-instance \
  -e IMMICH_API_KEY=your_immich_api_key \
  -e IMMICH_ACCESS_CONTROL_HEADER="Header-Name: header-value" \
  -e CALCULATE_HASH_BEFORE_UPLOAD=false \
  -e CLEANUP_REPLIES_AFTER=5 \
  ghcr.io/myanesp/telegram-immich-bot:latest # or myanesp/telegram-immich-bot
```

## Environment Variables

| VARIABLE | MANDATORY | DESCRIPTION | DEFAULT |
|----------|:---------:|-------------------------------------------------------------|---------|
| TELEGRAM_API_ID | ✅ | Telegram API ID from `my.telegram.org` | - |
| TELEGRAM_API_HASH | ✅ | Telegram API hash from `my.telegram.org` | - |
| TELEGRAM_PHONE | ❌ | Phone number used only for interactive first-run session creation when no authorized session exists. | - |
| TELEGRAM_SESSION | ❌ | Telethon string session. If set, this is used instead of `TELEGRAM_SESSION_FILE`. | - |
| TELEGRAM_SESSION_FILE | ❌ | Path/name for the Telethon session file. Mount this path as a volume for Docker. | `telegram-immich-bot` |
| TELEGRAM_LISTEN_CHANNEL | ❌ | Chat/channel to listen to. Use `me` for Saved Messages, a username, invite-resolved entity, or numeric chat/channel ID. | `me` |
| IMMICH_API_URL | ✅ | Full URL to your Immich server or API endpoint (e.g., `http://your-immich-instance:2283` or `http://your-immich-instance:2283/api`) | - |
| IMMICH_API_KEY | ✅ | API key for authenticating with your Immich instance | - |
| IMMICH_ACCESS_CONTROL_HEADER | ❌ | Optional extra header for Immich instances behind an access-control proxy, formatted as `Header-Name: header-value` | - |
| CALCULATE_HASH_BEFORE_UPLOAD | ❌ | Calculate SHA1 locally and send `x-immich-checksum` before upload. When disabled, files are streamed from Telegram to Immich without local buffering. | `false` |
| MEDIA_CACHE_THRESHOLD | ❌ | Only used when `CALCULATE_HASH_BEFORE_UPLOAD=true`. Hash-first uploads larger than this are downloaded to a temporary file instead of memory. Supports `KB`, `MB`, `GB`; set `-1` to never cache to disk. | `100M` |
| CLEANUP_REPLIES_AFTER | ❌ | Delete non-error client replies after this many seconds. Error replies are kept. Set `-1` to keep all replies. | `5` |
| ALLOWED_USER_IDS | ❌ | Optional comma-separated list of Telegram sender user IDs allowed to trigger uploads. Leave unset to allow all senders in the listened chat. | - |

## Session setup

For unattended use, the container expects an already-authorized Telethon session.

To use a session file, create it once outside the container with the same `TELEGRAM_API_ID` and `TELEGRAM_API_HASH`, then mount it at `TELEGRAM_SESSION_FILE`. If your file is named `telegram-immich-bot.session`, configure `TELEGRAM_SESSION_FILE=telegram-immich-bot` or `/data/telegram-immich-bot` without the `.session` suffix.

Alternatively, set `TELEGRAM_SESSION` to a pre-generated Telethon string session.

You can also create the session file interactively by running the container with `TELEGRAM_PHONE` and an attached terminal. Telethon will prompt for the login code and save the authorized session file to `TELEGRAM_SESSION_FILE`. After that first run, remove `TELEGRAM_PHONE` and run the container normally with the mounted session file.

## Planned features

- [ ] Multiarch support
- [ ] Multilingual support
- [ ] Reduce Docker image size
