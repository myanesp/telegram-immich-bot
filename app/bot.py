import asyncio
import hashlib
import logging
import mimetypes
import os
import tempfile
from datetime import datetime, timezone
from io import BytesIO
from typing import Mapping
from urllib.parse import urlsplit, urlunsplit

import httpx
import requests
from PIL import Image
from PIL.ExifTags import TAGS
from telethon import TelegramClient, events
from telethon.sessions import StringSession

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)

APP_NAME = "Telegram to Immich Client"
APP_VERSION = "0.9"

IMMICH_API_URL = os.getenv(
    "IMMICH_API_URL", "http://your-immich-instance.ltd/api")
IMMICH_API_KEY = os.getenv("IMMICH_API_KEY")
IMMICH_ACCESS_CONTROL_HEADER = os.getenv("IMMICH_ACCESS_CONTROL_HEADER")
TELEGRAM_API_ID = os.getenv("TELEGRAM_API_ID")
TELEGRAM_API_HASH = os.getenv("TELEGRAM_API_HASH")
TELEGRAM_PHONE = os.getenv("TELEGRAM_PHONE")
TELEGRAM_SESSION = os.getenv("TELEGRAM_SESSION")
TELEGRAM_SESSION_FILE = os.getenv(
    "TELEGRAM_SESSION_FILE", "telegram-immich-bot")
TELEGRAM_LISTEN_CHANNEL = os.getenv("TELEGRAM_LISTEN_CHANNEL", "me")
ALLOWED_USER_IDS_RAW = os.getenv("ALLOWED_USER_IDS")
MEDIA_CACHE_THRESHOLD = os.getenv("MEDIA_CACHE_THRESHOLD", "100M")
CALCULATE_HASH_BEFORE_UPLOAD = os.getenv(
    "CALCULATE_HASH_BEFORE_UPLOAD", "false")
CLEANUP_REPLIES_AFTER = os.getenv("CLEANUP_REPLIES_AFTER", "5")

SUPPORTED_IMAGE_EXTENSIONS = (
    '.avif', '.bmp', '.gif', '.heic', '.heif', '.jp2', '.jpeg', '.jpg', '.jpe',
    '.insp', '.jxl', '.mpo', '.png', '.psd', '.raw', '.rw2', '.svg', '.tif',
    '.tiff', '.webp'
)
SUPPORTED_VIDEO_EXTENSIONS = (
    '.3gp', '.3gpp', '.avi', '.flv', '.m4v', '.mkv', '.mts', '.m2ts', '.m2t',
    '.ts', '.mp4', '.insv', '.mpg', '.mpe', '.mpeg', '.mxf', '.mov', '.webm',
    '.wmv'
)
SUPPORTED_FILE_TYPES = (
    "Images: AVIF, BMP, GIF, HEIC, HEIF, JP2, JPEG, JPEG XL, MPO, PNG, PSD, RAW, RW2, SVG, TIFF, WEBP\n"
    "Videos: 3GP, AVI, FLV, M4V, MKV, MTS, M2TS, M2T, TS, MP4, MPEG, MXF, MOV, WEBM, WMV"
)
OWN_REPLY_PREFIXES = ("⏳", "✅", "❌", "ℹ️", "📋", "📄")


def validate_config():
    """Validate required environment variables."""
    missing_vars = []
    if not IMMICH_API_KEY:
        missing_vars.append("IMMICH_API_KEY")
    if not IMMICH_API_URL:
        missing_vars.append("IMMICH_API_URL")
    if not TELEGRAM_API_ID:
        missing_vars.append("TELEGRAM_API_ID")
    if not TELEGRAM_API_HASH:
        missing_vars.append("TELEGRAM_API_HASH")

    if missing_vars:
        raise ValueError(
            f"Missing required environment variables: {', '.join(missing_vars)}")


def normalize_immich_api_url(url):
    """Accept either an Immich server URL or an Immich API URL."""
    normalized_url = url.rstrip("/")
    parsed_url = urlsplit(normalized_url)
    path = parsed_url.path.rstrip("/")
    if path.endswith("/api") or path == "/api":
        return normalized_url

    api_path = f"{path}/api" if path else "/api"
    return urlunsplit((parsed_url.scheme, parsed_url.netloc, api_path, parsed_url.query, parsed_url.fragment))


def parse_bool(value):
    """Parse common environment variable boolean strings."""
    return str(value).strip().lower() in ("1", "true", "yes", "y", "on")


def parse_size_to_bytes(value):
    """Parse human-readable byte sizes such as 10KB, 5MB, 10GB, or -1."""
    if value is None or str(value).strip() == "":
        return -1

    text = str(value).strip().upper()
    if text == "-1":
        return -1

    units = {
        "B": 1,
        "K": 1024,
        "KB": 1024,
        "M": 1024 ** 2,
        "MB": 1024 ** 2,
        "G": 1024 ** 3,
        "GB": 1024 ** 3,
        "T": 1024 ** 4,
        "TB": 1024 ** 4,
    }

    number = text
    unit = "B"
    for candidate in sorted(units, key=len, reverse=True):
        if text.endswith(candidate) and text != candidate:
            number = text[:-len(candidate)].strip()
            unit = candidate
            break

    try:
        size = float(number)
    except ValueError as e:
        raise ValueError(
            f"Invalid MEDIA_CACHE_THRESHOLD value: {value}") from e

    if size < 0:
        raise ValueError(
            "MEDIA_CACHE_THRESHOLD must be -1 or a non-negative size")
    return int(size * units[unit])


validate_config()
IMMICH_API_URL = normalize_immich_api_url(IMMICH_API_URL)
TELEGRAM_API_ID = int(TELEGRAM_API_ID)
CALCULATE_HASH_BEFORE_UPLOAD = parse_bool(CALCULATE_HASH_BEFORE_UPLOAD)
MEDIA_CACHE_THRESHOLD_BYTES = parse_size_to_bytes(
    MEDIA_CACHE_THRESHOLD) if CALCULATE_HASH_BEFORE_UPLOAD else -1
CLEANUP_REPLIES_AFTER_SECONDS = int(CLEANUP_REPLIES_AFTER)
if CLEANUP_REPLIES_AFTER_SECONDS < -1:
    raise ValueError("CLEANUP_REPLIES_AFTER must be -1 or a non-negative number of seconds")
ALLOWED_USER_IDS = (
    [int(user_id.strip())
     for user_id in ALLOWED_USER_IDS_RAW.split(",") if user_id.strip()]
    if ALLOWED_USER_IDS_RAW else []
)

IMMICH_ACCESS_CONTROL_HEADER_NAME = None
IMMICH_ACCESS_CONTROL_HEADER_VALUE = None
if IMMICH_ACCESS_CONTROL_HEADER:
    if ":" not in IMMICH_ACCESS_CONTROL_HEADER:
        raise ValueError(
            "IMMICH_ACCESS_CONTROL_HEADER must use the format 'Header-Name: header-value'")
    IMMICH_ACCESS_CONTROL_HEADER_NAME, IMMICH_ACCESS_CONTROL_HEADER_VALUE = [
        part.strip() for part in IMMICH_ACCESS_CONTROL_HEADER.split(":", 1)
    ]
    if not IMMICH_ACCESS_CONTROL_HEADER_NAME or not IMMICH_ACCESS_CONTROL_HEADER_VALUE:
        raise ValueError(
            "IMMICH_ACCESS_CONTROL_HEADER must include a non-empty header name and value")


def get_immich_headers(extra_headers=None) -> Mapping[str, str]:
    """Build Immich request headers, including optional reverse-proxy access control."""
    headers =  {'x-api-key': IMMICH_API_KEY}
    if IMMICH_ACCESS_CONTROL_HEADER_NAME:
        headers[IMMICH_ACCESS_CONTROL_HEADER_NAME] = IMMICH_ACCESS_CONTROL_HEADER_VALUE
    if extra_headers:
        headers.update(extra_headers)
    return headers


def should_cache_to_disk(file_size):
    """Return whether this file should be downloaded to a temporary file."""
    return MEDIA_CACHE_THRESHOLD_BYTES >= 0 and file_size is not None and file_size > MEDIA_CACHE_THRESHOLD_BYTES


def format_file_size(size):
    """Format byte counts for user-facing status messages."""
    if size is None:
        return "unknown size"

    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024


def format_duration(seconds):
    """Format durations for upload progress messages."""
    if seconds is None:
        return "unknown"

    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {seconds}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m"


def format_iso_date(dt):
    """Format datetime as ISO 8601 with Z timezone."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def get_file_type(file_name, mime_type=None):
    """Determine file type based on extension and MIME type."""
    ext = os.path.splitext(file_name or "")[1].lower()
    guessed_mime_type, _ = mimetypes.guess_type(file_name or "")
    mime_type = mime_type or guessed_mime_type

    if ext in SUPPORTED_IMAGE_EXTENSIONS:
        return "image"
    if ext in SUPPORTED_VIDEO_EXTENSIONS:
        return "video"
    if mime_type and mime_type.startswith('video/'):
        return "video"
    if mime_type and mime_type.startswith('image/'):
        return "image"
    return "other"


def get_image_metadata_from_image(img, fallback_created_at):
    """Extract Immich timestamps from an opened image."""
    exif_data = img._getexif() or {}
    metadata = {TAGS.get(tag, tag): value for tag, value in exif_data.items()}

    if 'DateTimeOriginal' in metadata:
        created_at = datetime.strptime(
            metadata['DateTimeOriginal'], '%Y:%m:%d %H:%M:%S')
    elif 'DateTime' in metadata:
        created_at = datetime.strptime(
            metadata['DateTime'], '%Y:%m:%d %H:%M:%S')
    else:
        created_at = fallback_created_at

    return format_iso_date(created_at), format_iso_date(datetime.now(timezone.utc))


def get_image_metadata(file_path):
    """Extract metadata from image files."""
    try:
        with Image.open(file_path) as img:
            fallback_created_at = datetime.fromtimestamp(
                os.path.getmtime(file_path), timezone.utc)
            return get_image_metadata_from_image(img, fallback_created_at)
    except Exception:
        now = datetime.now(timezone.utc)
        return format_iso_date(now), format_iso_date(now)


def get_image_metadata_from_bytes(data):
    """Extract metadata from an image stored in memory."""
    try:
        with Image.open(BytesIO(data)) as img:
            return get_image_metadata_from_image(img, datetime.now(timezone.utc))
    except Exception:
        now = datetime.now(timezone.utc)
        return format_iso_date(now), format_iso_date(now)


def calculate_sha1(file_path):
    """Calculate SHA1 checksum of a file."""
    sha1 = hashlib.sha1()
    with open(file_path, 'rb') as f:
        while True:
            data = f.read(65536)
            if not data:
                break
            sha1.update(data)
    return sha1.hexdigest()


def calculate_sha1_from_bytes(data):
    """Calculate SHA1 checksum from in-memory bytes."""
    return hashlib.sha1(data).hexdigest()


def get_created_and_modified_at(file_path, file_type):
    """Return Immich timestamps for a supported asset."""
    if file_type == "image":
        return get_image_metadata(file_path)

    try:
        created_at = datetime.fromtimestamp(
            os.path.getmtime(file_path), timezone.utc)
    except Exception:
        created_at = datetime.now(timezone.utc)
    return format_iso_date(created_at), format_iso_date(datetime.now(timezone.utc))


def get_created_and_modified_at_from_bytes(data, file_type):
    """Return Immich timestamps for an in-memory asset."""
    if file_type == "image":
        return get_image_metadata_from_bytes(data)

    now = datetime.now(timezone.utc)
    return format_iso_date(now), format_iso_date(now)


def get_asset_form_data(file_name, file_size, file_created_at, file_modified_at, device_asset_id=None):
    """Build Immich asset upload form fields."""
    return {
        'deviceAssetId': device_asset_id or f"{file_name}-{file_size}",
        'deviceId': 'telegram-client-device',
        'fileCreatedAt': file_created_at,
        'fileModifiedAt': file_modified_at,
        'isFavorite': 'false',
        'visibility': 'timeline'
    }


async def post_asset_to_immich_hashed(file_name, file_size, file_created_at, file_modified_at, checksum, file_content=None, file_path=None):
    """Post an asset to Immich from memory or from a temporary file."""
    data = get_asset_form_data(
        file_name, file_size, file_created_at, file_modified_at)
    headers = get_immich_headers({'x-immich-checksum': checksum})

    async with httpx.AsyncClient(timeout=None) as http_client:
        if file_path:
            with open(file_path, 'rb') as f:
                files = {'assetData': (file_name, f)}
                return await http_client.post(f"{IMMICH_API_URL}/assets", headers=headers, files=files, data=data)

        files = {'assetData': (file_name, BytesIO(file_content))}
        return await http_client.post(f"{IMMICH_API_URL}/assets", headers=headers, files=files, data=data)


def multipart_escape(value):
    """Escape values used inside multipart Content-Disposition headers."""
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def multipart_field(boundary, name, value):
    """Build one regular multipart form field."""
    return (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{multipart_escape(name)}"\r\n\r\n'
        f"{value}\r\n"
    ).encode("utf-8")


def multipart_file_header(boundary, field_name, file_name, mime_type):
    """Build the multipart header for the streamed asset file."""
    return (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{multipart_escape(field_name)}"; filename="{multipart_escape(file_name)}"\r\n'
        f"Content-Type: {mime_type or 'application/octet-stream'}\r\n\r\n"
    ).encode("utf-8")


def multipart_closing_boundary(boundary):
    """Build the closing multipart boundary."""
    return f"\r\n--{boundary}--\r\n".encode("utf-8")


async def edit_status_message(status_message, text, cleanup=False):
    """Edit a status message when possible."""
    if not status_message:
        return
    try:
        await status_message.edit(text)
        if cleanup:
            schedule_reply_cleanup(status_message)
    except Exception as e:
        logger.error(f"Failed to edit status message: {e}")


class UploadProgress:
    """Track streamed upload progress and edit a Telegram status message."""

    def __init__(self, status_message, file_name, file_size, edit_interval=5):
        self.status_message = status_message
        self.file_name = file_name
        self.file_size = file_size
        self.edit_interval = edit_interval
        self.uploaded = 0
        self.started_at = asyncio.get_running_loop().time()
        self.last_edit_at = 0
        self.last_text = None
        self.finished = False

    async def add(self, byte_count):
        """Record uploaded bytes and edit the status message when throttling allows."""
        if self.finished:
            return
        self.uploaded += byte_count
        now = asyncio.get_running_loop().time()
        if now - self.last_edit_at < self.edit_interval and self.uploaded != self.file_size:
            return

        elapsed = max(0.001, now - self.started_at)
        speed = self.uploaded / elapsed
        eta = None
        percent = None
        if self.file_size:
            remaining = max(0, self.file_size - self.uploaded)
            eta = remaining / speed if speed > 0 else None
            percent = min(100, (self.uploaded / self.file_size) * 100)

        if percent is None:
            text = (
                f"⏳ Uploading {self.file_name}\n"
                f"{format_file_size(self.uploaded)} uploaded\n"
                f"Elapsed: {format_duration(elapsed)}"
            )
        else:
            text = (
                f"⏳ Uploading {self.file_name}\n"
                f"{format_file_size(self.uploaded)} / {format_file_size(self.file_size)} ({percent:.1f}%)\n"
                f"Elapsed: {format_duration(elapsed)} | ETA: {format_duration(eta)}"
            )

        if text != self.last_text:
            await edit_status_message(self.status_message, text)
            self.last_text = text
            self.last_edit_at = now

    def finish(self):
        """Prevent further progress edits."""
        self.finished = True


async def iter_telethon_multipart(client, message, boundary, fields, file_name, mime_type, progress=None):
    """Yield multipart bytes while streaming media chunks from Telegram."""
    for name, value in fields.items():
        yield multipart_field(boundary, name, value)

    yield multipart_file_header(boundary, "assetData", file_name, mime_type)
    # Stream the media in chunks from Telethon to avoid buffering large files in memory.
    async for chunk in client.iter_download(message.media, request_size=1024 * 1024):
        if chunk:
            chunk_bytes = bytes(chunk)
            yield chunk_bytes
            if progress:
                await progress.add(len(chunk_bytes))
    yield multipart_closing_boundary(boundary)


async def post_asset_to_immich_streaming(client, message, file_name, file_size, file_created_at, file_modified_at, mime_type=None, device_asset_id=None, progress=None):
    """Stream a Telethon media message into Immich without local hashing or buffering."""
    fields = get_asset_form_data(
        file_name, file_size or "unknown", file_created_at, file_modified_at, device_asset_id)
    boundary = "telegram-immich-" + \
        hashlib.sha1(
            f"{device_asset_id}-{file_name}".encode("utf-8")).hexdigest()
    headers = get_immich_headers(
        {'Content-Type': f"multipart/form-data; boundary={boundary}"})

    async with httpx.AsyncClient(timeout=None) as http_client:
        return await http_client.post(
            f"{IMMICH_API_URL}/assets",
            headers=headers,
            content=iter_telethon_multipart(
                client, message, boundary, fields, file_name, mime_type, progress)
        )


def get_default_asset_timestamps(message):
    """Use Telegram message time as the asset creation fallback for streaming uploads."""
    created_at = message.date if message and message.date else datetime.now(
        timezone.utc)
    modified_at = datetime.now(timezone.utc)
    return format_iso_date(created_at), format_iso_date(modified_at)


def get_message_file_info(message):
    """Extract filename, MIME type, size, and coarse media type from a Telethon message."""
    file = message.file
    file_size = getattr(file, "size", None)
    mime_type = getattr(file, "mime_type", None)
    file_name = getattr(file, "name", None)
    extension = getattr(file, "ext", None)

    if not file_name:
        extension = extension or mimetypes.guess_extension(
            mime_type or "") or ".bin"
        file_name = f"telegram_{message.id}{extension}"

    file_type = get_file_type(file_name, mime_type)
    return file_name, mime_type, file_size, file_type


async def cleanup_reply_later(message):
    """Delete a client reply after the configured cleanup delay."""
    if CLEANUP_REPLIES_AFTER_SECONDS < 0 or not message:
        return
    await asyncio.sleep(CLEANUP_REPLIES_AFTER_SECONDS)
    try:
        await message.delete()
    except Exception as e:
        logger.error(f"Failed to cleanup reply message: {e}")


def schedule_reply_cleanup(message):
    """Schedule cleanup for a client reply without blocking current work."""
    if CLEANUP_REPLIES_AFTER_SECONDS < 0 or not message:
        return
    asyncio.create_task(cleanup_reply_later(message))


async def reply_with_cleanup(message, text):
    """Reply to a message and schedule cleanup of the reply."""
    reply = await message.reply(text)
    schedule_reply_cleanup(reply)
    return reply


async def upload_media(client, message, file_name, file_type, file_size=None, mime_type=None, status_message=None):
    """Upload a Telethon media message to Immich."""
    temp_file_path = None
    progress = None
    if status_message:
        await edit_status_message(status_message, f"⏳ Uploading {file_name} ({format_file_size(file_size)})...")
    else:
        status_message = await message.reply(f"⏳ Uploading {file_name} ({format_file_size(file_size)})...")

    try:
        if not CALCULATE_HASH_BEFORE_UPLOAD:
            file_created_at, file_modified_at = get_default_asset_timestamps(
                message)
            logger.info(
                f"Streaming {file_type} {file_name} from Telegram to Immich ({format_file_size(file_size)})")
            progress = UploadProgress(status_message, file_name, file_size)
            response = await post_asset_to_immich_streaming(
                client,
                message,
                file_name,
                file_size,
                file_created_at,
                file_modified_at,
                mime_type,
                f"{file_name}-{file_size or message.id}",
                progress
            )
        else:
            cache_to_disk = should_cache_to_disk(file_size)
            logger.info(
                f"Downloading and hashing {file_type} {file_name} from Telegram "
                f"({format_file_size(file_size)}, cache_to_disk={cache_to_disk})"
            )

            if cache_to_disk:
                suffix = f"_{os.path.basename(file_name)}"
                with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as temp_file:
                    temp_file_path = temp_file.name

                await client.download_media(message, file=temp_file_path)
                if not os.path.exists(temp_file_path):
                    await edit_status_message(status_message, f"❌ Failed to download {file_name}.")
                    return

                file_size = os.path.getsize(temp_file_path)
                file_created_at, file_modified_at = get_created_and_modified_at(
                    temp_file_path, file_type)
                checksum = calculate_sha1(temp_file_path)
                response = await post_asset_to_immich_hashed(
                    file_name,
                    file_size,
                    file_created_at,
                    file_modified_at,
                    checksum,
                    file_path=temp_file_path
                )
            else:
                file_content = await client.download_media(message, file=bytes)
                file_size = len(file_content)
                file_created_at, file_modified_at = get_created_and_modified_at_from_bytes(
                    file_content, file_type)
                checksum = calculate_sha1_from_bytes(file_content)
                response = await post_asset_to_immich_hashed(
                    file_name,
                    file_size,
                    file_created_at,
                    file_modified_at,
                    checksum,
                    file_content=file_content
                )

            logger.info(f"Calculated checksum {checksum} for file {file_name}")

        if response.status_code in (200, 201):
            if progress:
                progress.finish()
            response_data = response.json()
            if response.status_code == 200 and response_data.get('status') == 'duplicate':
                await edit_status_message(status_message, f"ℹ️ File {file_name} already exists in Immich ({format_file_size(file_size)}).", cleanup=True)
            else:
                await edit_status_message(status_message, f"✅ File {file_name} uploaded successfully ({format_file_size(file_size)}).", cleanup=True)
        else:
            if progress:
                progress.finish()
            logger.error(
                f"Failed to upload file {file_name} to Immich. Status code: {response.status_code}, Response: {response.text}")
            await edit_status_message(status_message, f"❌ Failed to upload {file_name} ({format_file_size(file_size)}). Error: {response.text}")

    except Exception as e:
        if progress:
            progress.finish()
        logger.error(f"Error processing file {file_name}: {e}", exc_info=True)
        if isinstance(e, httpx.HTTPError):
            await edit_status_message(
                status_message,
                f"❌ Failed to upload {file_name}: Immich or its reverse proxy closed the upload connection ({type(e).__name__})."
            )
        else:
            await edit_status_message(status_message, f"❌ Failed to upload {file_name}. Error: {e}")
    finally:
        if temp_file_path and os.path.exists(temp_file_path):
            os.remove(temp_file_path)
            logger.info(f"Cleaned up temporary file: {temp_file_path}")


async def upload_worker(client, upload_queue):
    """Process uploads sequentially in queued message order."""
    while True:
        item = await upload_queue.get()
        try:
            await upload_media(
                client,
                item["message"],
                item["file_name"],
                item["file_type"],
                item["file_size"],
                item["mime_type"],
                item["status_message"]
            )
        finally:
            upload_queue.task_done()


async def get_immich_status():
    """Check Immich server status and user info."""
    user_info = "Unknown user"
    try:
        ping_response = requests.get(
            f"{IMMICH_API_URL}/server/ping",
            headers=get_immich_headers(),
            timeout=5
        )
        if ping_response.status_code != 200:
            return f"❌ Server ping failed (HTTP {ping_response.status_code})", user_info

        try:
            user_response = requests.get(
                f"{IMMICH_API_URL}/users/me",
                headers=get_immich_headers(),
                timeout=5
            )
            if user_response.status_code == 200:
                user_data = user_response.json()
                user_info = f"👤 {user_data.get('name', 'Unknown')}"
                if user_data.get('isAdmin', False):
                    user_info += " [Admin]"
        except Exception as e:
            logger.error(f"Failed to get user info: {e}")
            user_info = "⚠️ Could not retrieve user info"

        return f"✅ Connected to Immich ({IMMICH_API_URL})", user_info
    except Exception as e:
        logger.error(f"Failed to connect to Immich: {e}")
        return f"❌ Connection failed: {e}", user_info


async def handle_command(message):
    """Handle simple text commands in the listened chat."""
    text = (message.raw_text or "").strip()
    if text in ("/start", "/help"):
        immich_status, user_info = await get_immich_status()
        await reply_with_cleanup(
            message,
            f"ℹ️ {APP_NAME} v{APP_VERSION}\n\n"
            f"{immich_status}\n"
            f"Logged in as {user_info}\n\n"
            "Available commands:\n"
            "/help - Show this help message\n"
            "/version - Show client version\n"
            "/files - Show supported file types"
        )
        return True
    if text == "/version":
        await reply_with_cleanup(message, f"📋 {APP_NAME} version: {APP_VERSION}")
        return True
    if text == "/files":
        await reply_with_cleanup(message, f"📄 Supported file types:\n{SUPPORTED_FILE_TYPES}")
        return True
    if text.startswith("/"):
        await reply_with_cleanup(message, "❌ Unknown command. Use /help to see available commands.")
        return True
    return False


def sender_allowed(sender_id):
    """Check optional sender allowlist."""
    return not ALLOWED_USER_IDS or sender_id in ALLOWED_USER_IDS


def is_own_client_reply(message):
    """Detect messages this client sent as status/help replies."""
    return bool(message.out and message.raw_text and message.raw_text.startswith(OWN_REPLY_PREFIXES))


async def resolve_listen_chat(client):
    """Resolve the configured Telegram chat. Defaults to Saved Messages."""
    value = (TELEGRAM_LISTEN_CHANNEL or "me").strip()
    if value.lower() in ("me", "self", "saved", "saved_messages", "saved messages"):
        return "me"
    if value.lstrip("-").isdigit():
        return int(value)
    return await client.get_entity(value)


def build_client():
    """Create a Telethon client from a string session or session file."""
    session = StringSession(
        TELEGRAM_SESSION) if TELEGRAM_SESSION else TELEGRAM_SESSION_FILE
    return TelegramClient(session, TELEGRAM_API_ID, TELEGRAM_API_HASH, sequential_updates=True)


async def main_async():
    """Start the Telegram user client."""
    client = build_client()
    await client.connect()
    if not await client.is_user_authorized():
        if TELEGRAM_PHONE:
            logger.info("Telegram session is not authorized; starting interactive login to create the session file.")
            await client.start(phone=TELEGRAM_PHONE)
        else:
            raise RuntimeError(
                "The configured Telegram session is not authorized. "
                "Set TELEGRAM_PHONE for interactive session creation, set TELEGRAM_SESSION_FILE to an existing logged-in "
                "Telethon session file, or set TELEGRAM_SESSION."
            )

    me = await client.get_me()
    listen_chat = await resolve_listen_chat(client)
    immich_status, user_info = await get_immich_status()
    logger.info(f"{APP_NAME} v{APP_VERSION} started as Telegram user {me.id}")
    logger.info(f"Listening chat: {TELEGRAM_LISTEN_CHANNEL or 'me'}")
    logger.info(f"{immich_status}; logged in as {user_info}")
    upload_queue = asyncio.Queue()
    asyncio.create_task(upload_worker(client, upload_queue))

    @client.on(events.NewMessage(chats=listen_chat))
    async def on_new_message(event):
        message = event.message
        sender_id = event.sender_id

        if is_own_client_reply(message):
            return

        if not sender_allowed(sender_id):
            logger.warning(f"Unauthorized message from sender {sender_id}")
            await reply_with_cleanup(message, "❌ You are not authorized to use this uploader.")
            return

        if message.raw_text and await handle_command(message):
            return

        if not message.media or not message.file:
            await reply_with_cleanup(
                message,
                "❌ I couldn't upload this message. Send a supported photo, video, GIF/animation, or media file."
            )
            return

        file_name, mime_type, file_size, file_type = get_message_file_info(
            message)
        if file_type == "other":
            await reply_with_cleanup(message, "❌ Unsupported file type. Only images and videos are currently supported.")
            return

        status_message = await message.reply(f"⏳ Queued {file_name} ({format_file_size(file_size)})...")
        await upload_queue.put({
            "message": message,
            "file_name": file_name,
            "file_type": file_type,
            "file_size": file_size,
            "mime_type": mime_type,
            "status_message": status_message,
        })

    await client.run_until_disconnected()


def main():
    """Run the Telegram client."""
    asyncio.run(main_async())


if __name__ == '__main__':
    main()
