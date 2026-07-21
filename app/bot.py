import os
import requests
from datetime import datetime, timezone
from telegram import Update
from telegram.ext import Application, MessageHandler, filters, ContextTypes, CommandHandler
from PIL import Image, UnidentifiedImageError
from PIL.ExifTags import TAGS
import hashlib
import logging
import mimetypes
import asyncio
import threading
import time
import tempfile
from io import BytesIO
from urllib.parse import urlsplit, urlunsplit

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)

BOT_NAME = "Telegram to Immich Bot"
BOT_VERSION = "0.8"

def validate_config():
    """Validate required environment variables."""
    missing_vars = []

    if not TELEGRAM_BOT_TOKEN:
        missing_vars.append("TELEGRAM_BOT_TOKEN")
    if not IMMICH_API_KEY:
        missing_vars.append("IMMICH_API_KEY")
    if not IMMICH_API_URL:
        missing_vars.append("IMMICH_API_URL")

    if not ALLOWED_USER_IDS:
        missing_vars.append("ALLOWED_USER_IDS")

    if missing_vars:
        raise ValueError(f"Missing required environment variables: {', '.join(missing_vars)}")

IMMICH_API_URL = os.getenv("IMMICH_API_URL", "http://your-immich-instance.ltd/api")
IMMICH_API_KEY = os.getenv("IMMICH_API_KEY")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
IMMICH_ACCESS_CONTROL_HEADER = os.getenv("IMMICH_ACCESS_CONTROL_HEADER")
MEDIA_CACHE_THRESHOLD = os.getenv("MEDIA_CACHE_THRESHOLD", "100M")

allowed_user_ids = os.getenv("ALLOWED_USER_IDS")
if not allowed_user_ids:
    raise ValueError("ALLOWED_USER_IDS environment variable is required")

ALLOWED_USER_IDS = [int(user_id.strip()) for user_id in allowed_user_ids.split(",") if user_id.strip()]
validate_config()

def normalize_immich_api_url(url):
    """Accept either an Immich server URL or an Immich API URL."""
    normalized_url = url.rstrip("/")
    parsed_url = urlsplit(normalized_url)
    path = parsed_url.path.rstrip("/")

    if path.endswith("/api") or path == "/api":
        return normalized_url

    api_path = f"{path}/api" if path else "/api"
    return urlunsplit((parsed_url.scheme, parsed_url.netloc, api_path, parsed_url.query, parsed_url.fragment))

IMMICH_API_URL = normalize_immich_api_url(IMMICH_API_URL)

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
SUPPORTED_EXTENSIONS = SUPPORTED_IMAGE_EXTENSIONS + SUPPORTED_VIDEO_EXTENSIONS
SUPPORTED_FILE_TYPES = (
    "Images: AVIF, BMP, GIF, HEIC, HEIF, JP2, JPEG, JPEG XL, MPO, PNG, PSD, RAW, RW2, SVG, TIFF, WEBP\n"
    "Videos: 3GP, AVI, FLV, M4V, MKV, MTS, M2TS, M2T, TS, MP4, MPEG, MXF, MOV, WEBM, WMV"
)

IMMICH_ACCESS_CONTROL_HEADER_NAME = None
IMMICH_ACCESS_CONTROL_HEADER_VALUE = None
if IMMICH_ACCESS_CONTROL_HEADER:
    if ":" not in IMMICH_ACCESS_CONTROL_HEADER:
        raise ValueError("IMMICH_ACCESS_CONTROL_HEADER must use the format 'Header-Name: header-value'")
    IMMICH_ACCESS_CONTROL_HEADER_NAME, IMMICH_ACCESS_CONTROL_HEADER_VALUE = [
        part.strip() for part in IMMICH_ACCESS_CONTROL_HEADER.split(":", 1)
    ]
    if not IMMICH_ACCESS_CONTROL_HEADER_NAME or not IMMICH_ACCESS_CONTROL_HEADER_VALUE:
        raise ValueError("IMMICH_ACCESS_CONTROL_HEADER must include a non-empty header name and value")

def get_file_type(file_path):
    """Determine file type based on extension and MIME type."""
    ext = os.path.splitext(file_path)[1].lower()
    mime_type, _ = mimetypes.guess_type(file_path)

    if ext in SUPPORTED_IMAGE_EXTENSIONS:
        return "image"
    elif ext in SUPPORTED_VIDEO_EXTENSIONS:
        return "video"
    elif mime_type and mime_type.startswith('video/'):
        return "video"
    elif mime_type and mime_type.startswith('image/'):
        return "image"
    return "other"

def get_immich_headers(extra_headers=None):
    """Build Immich request headers, including optional reverse-proxy access control."""
    headers = {'x-api-key': IMMICH_API_KEY}
    if IMMICH_ACCESS_CONTROL_HEADER_NAME:
        headers[IMMICH_ACCESS_CONTROL_HEADER_NAME] = IMMICH_ACCESS_CONTROL_HEADER_VALUE
    if extra_headers:
        headers.update(extra_headers)
    return headers

def is_user_allowed(user_id):
    """Check if a user is allowed to upload files. If not set, all users can upload files"""
    if not ALLOWED_USER_IDS:
        return True
    return user_id in ALLOWED_USER_IDS

async def reply_to_message(update, text):
    """Send a text response as an explicit reply to the triggering message."""
    message = update.effective_message
    if not message:
        return
    return await message.reply_text(
        text,
        reply_to_message_id=message.message_id,
        allow_sending_without_reply=True
    )

async def edit_status_message(status_message, text):
    """Edit a status message when possible."""
    if not status_message:
        return
    try:
        await status_message.edit_text(text)
    except Exception as e:
        logger.error(f"Failed to edit status message: {e}")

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
        raise ValueError(f"Invalid MEDIA_CACHE_THRESHOLD value: {value}") from e

    if size < 0:
        raise ValueError("MEDIA_CACHE_THRESHOLD must be -1 or a non-negative size")
    return int(size * units[unit])

MEDIA_CACHE_THRESHOLD_BYTES = parse_size_to_bytes(MEDIA_CACHE_THRESHOLD)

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

def format_iso_date(dt):
    """Format datetime as ISO 8601 with Z timezone."""
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

def get_image_metadata_from_image(img, fallback_created_at):
    """Extract Immich timestamps from an opened image."""
    exif_data = img._getexif() or {}
    metadata = {TAGS.get(tag, tag): value for tag, value in exif_data.items()}

    if 'DateTimeOriginal' in metadata:
        created_at = datetime.strptime(metadata['DateTimeOriginal'], '%Y:%m:%d %H:%M:%S')
    elif 'DateTime' in metadata:
        created_at = datetime.strptime(metadata['DateTime'], '%Y:%m:%d %H:%M:%S')
    else:
        created_at = fallback_created_at

    return format_iso_date(created_at), format_iso_date(datetime.now(timezone.utc))

def get_image_metadata(file_path):
    """Extract metadata from image files."""
    try:
        with Image.open(file_path) as img:
            fallback_created_at = datetime.fromtimestamp(os.path.getmtime(file_path), timezone.utc)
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
        created_at = datetime.fromtimestamp(os.path.getmtime(file_path), timezone.utc)
    except Exception:
        created_at = datetime.now(timezone.utc)
    return format_iso_date(created_at), format_iso_date(datetime.now(timezone.utc))

def get_created_and_modified_at_from_bytes(data, file_type):
    """Return Immich timestamps for an in-memory asset."""
    if file_type == "image":
        return get_image_metadata_from_bytes(data)

    now = datetime.now(timezone.utc)
    return format_iso_date(now), format_iso_date(now)

def post_asset_to_immich(file_name, file_size, file_created_at, file_modified_at, checksum, file_content=None, file_path=None):
    """Post an asset to Immich from memory or from a temporary file."""
    data = {
        'deviceAssetId': f"{file_name}-{file_size}",
        'deviceId': 'telegram-bot-device',
        'fileCreatedAt': file_created_at,
        'fileModifiedAt': file_modified_at,
        'isFavorite': 'false',
        'visibility': 'timeline'
    }
    headers = get_immich_headers({'x-immich-checksum': checksum})

    if file_path:
        with open(file_path, 'rb') as f:
            files = {'assetData': (file_name, f)}
            return requests.post(f"{IMMICH_API_URL}/assets", headers=headers, files=files, data=data)

    files = {'assetData': (file_name, BytesIO(file_content))}
    return requests.post(f"{IMMICH_API_URL}/assets", headers=headers, files=files, data=data)

async def upload_media(update, context, file_id, file_name, file_type, telegram_file_size=None):
    """Download a Telegram file and upload it to Immich."""
    temp_file_path = None
    status_message = await reply_to_message(
        update,
        f"⏳ Uploading {file_name} ({format_file_size(telegram_file_size)})..."
    )

    try:
        file = await context.bot.get_file(file_id)
        file_size = telegram_file_size or file.file_size
        cache_to_disk = should_cache_to_disk(file_size)

        logger.info(
            f"Downloading {file_type} {file_name} from Telegram "
            f"({format_file_size(file_size)}, cache_to_disk={cache_to_disk})"
        )

        if cache_to_disk:
            suffix = f"_{os.path.basename(file_name)}"
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as temp_file:
                temp_file_path = temp_file.name

            await file.download_to_drive(temp_file_path)
            if not os.path.exists(temp_file_path):
                logger.error(f"Failed to download {file_name} from Telegram")
                await edit_status_message(status_message, f"❌ Failed to download {file_name}.")
                return

            file_size = os.path.getsize(temp_file_path)
            file_created_at, file_modified_at = get_created_and_modified_at(temp_file_path, file_type)
            checksum = calculate_sha1(temp_file_path)
            logger.info(f"Uploading cached file {file_name} to Immich")
            response = await asyncio.to_thread(
                post_asset_to_immich,
                file_name,
                file_size,
                file_created_at,
                file_modified_at,
                checksum,
                file_path=temp_file_path
            )
        else:
            file_content = await file.download_as_bytearray()
            file_size = len(file_content)
            file_created_at, file_modified_at = get_created_and_modified_at_from_bytes(file_content, file_type)
            checksum = calculate_sha1_from_bytes(file_content)
            logger.info(f"Uploading in-memory file {file_name} to Immich")
            response = await asyncio.to_thread(
                post_asset_to_immich,
                file_name,
                file_size,
                file_created_at,
                file_modified_at,
                checksum,
                file_content=file_content
            )

        logger.info(f"Processing {file_type} file: {file_name} ({file_size} bytes)")
        logger.info(f"Calculated checksum {checksum} for file {file_name}")

        if response.status_code in (200, 201):
            response_data = response.json()
            if response.status_code == 200 and response_data.get('status') == 'duplicate':
                logger.info(f"File {file_name} is a duplicate in Immich")
                await edit_status_message(status_message, f"ℹ️ File {file_name} already exists in Immich ({format_file_size(file_size)}).")
            else:
                logger.info(f"Successfully uploaded file {file_name} to Immich")
                await edit_status_message(status_message, f"✅ File {file_name} uploaded successfully ({format_file_size(file_size)}).")
        else:
            logger.error(f"Failed to upload file {file_name} to Immich. Status code: {response.status_code}, Response: {response.text}")
            await edit_status_message(status_message, f"❌ Failed to upload {file_name} ({format_file_size(file_size)}). Error: {response.text}")

    except UnidentifiedImageError:
        logger.error(f"Could not identify image file: {file_name}")
        await edit_status_message(status_message, "⚠️ Could not process this image file. It might be corrupted or in an unsupported format.")
    except Exception as e:
        logger.error(f"Error processing file {file_name}: {str(e)}", exc_info=True)
        await edit_status_message(status_message, f"❌ Failed to upload {file_name}. Error: {str(e)}")
    finally:
        if temp_file_path and os.path.exists(temp_file_path):
            os.remove(temp_file_path)
            logger.info(f"Cleaned up temporary file: {temp_file_path}")

def filename_from_media(file_id, default_extension, file_name=None, mime_type=None):
    """Build a stable filename for Telegram media that may not carry one."""
    if file_name:
        return file_name
    extension = mimetypes.guess_extension(mime_type or "") or default_extension
    return f"{file_id}{extension}"

async def get_immich_status():
    """Check Immich server status and user info."""
    immich_status = "❌ Disconnected"
    user_info = "Unknown user"

    try:
        ping_response = requests.get(
            f"{IMMICH_API_URL}/server/ping",
            headers=get_immich_headers(),
            timeout=5
        )

        if ping_response.status_code == 200:
            immich_status = f"✅ Connected to Immich ({IMMICH_API_URL})"

            # If reachable, get user info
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
        else:
            immich_status = f"❌ Server ping failed (HTTP {ping_response.status_code})"

    except Exception as e:
        logger.error(f"Failed to connect to Immich: {e}")
        immich_status = f"❌ Connection failed: {str(e)}"

    return immich_status, user_info

async def send_startup_message(application: Application):
    """Send startup message to all allowed users when container starts."""
    immich_status, user_info = await get_immich_status()

    startup_message = (
        f"🤖 {BOT_NAME} v{BOT_VERSION} has started!\n\n"
        f"{immich_status}\n"
        f"Logged in as {user_info}\n\n"
        "Bot is ready to receive your files."
    )

    logger.info(f"Sending startup messages to {len(ALLOWED_USER_IDS)} allowed users")

    for user_id in ALLOWED_USER_IDS:
        try:
            await application.bot.send_message(
                chat_id=user_id,
                text=startup_message
            )
            logger.info(f"Successfully sent startup message to user {user_id}")
        except Exception as e:
            logger.error(f"Failed to send startup message to user {user_id}: {e}")

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Send a help message with Immich connection status."""
    immich_status, user_info = await get_immich_status()

    help_message = (
        f"ℹ️ {BOT_NAME} v{BOT_VERSION}\n\n"
        f"{immich_status}\n"
        f"Logged in as {user_info}\n\n"
        "Available commands:\n"
        "/help - Show this help message\n"
        "/version - Show bot version\n"
        "/files - Show supported file types\n\n"
        "Send me files and I'll upload them to your Immich instance!"
    )

    await reply_to_message(update, help_message)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Alias for help command."""
    await help_command(update, context)

async def version(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Send the bot version when the command /version is issued."""
    await reply_to_message(update, f"📋 {BOT_NAME} version: {BOT_VERSION}")

async def files(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Send supported file types when the command /files is issued."""
    await reply_to_message(update, f"📄 Supported file types:\n{SUPPORTED_FILE_TYPES}")

async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle document uploads with improved logging."""
    user_id = update.message.from_user.id
    username = update.message.from_user.username or update.message.from_user.first_name
    document = update.message.document
    file_name = filename_from_media(document.file_id, ".bin", document.file_name, document.mime_type)

    logger.info(f"Processing file upload from user {username} (ID: {user_id}): {file_name}")

    if not is_user_allowed(user_id):
        logger.warning(f"Unauthorized upload attempt by user {username} (ID: {user_id})")
        await reply_to_message(update, "❌ You are not authorized to use this bot.")
        return

    file_type = get_file_type(file_name)
    if file_type == "other":
        logger.warning(f"User {username} (ID: {user_id}) attempted to upload unsupported file type: {file_name}")
        await reply_to_message(update, "❌ Unsupported file type. Only images and videos are currently supported.")
        return

    await upload_media(update, context, document.file_id, file_name, file_type, document.file_size)

async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle photo uploads (when users send pictures as photos)."""
    user_id = update.message.from_user.id
    username = update.message.from_user.username or update.message.from_user.first_name
    photo = update.message.photo[-1]
    file_id = photo.file_id
    file_name = f"photo_{file_id}.jpg"

    logger.info(f"Processing photo upload from user {username} (ID: {user_id})")

    # Check user permission
    if not is_user_allowed(user_id):
        logger.warning(f"Unauthorized photo upload attempt by user {username} (ID: {user_id})")
        await reply_to_message(update, "❌ You are not authorized to use this bot.")
        return

    await upload_media(update, context, file_id, file_name, "image", photo.file_size)

async def handle_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle Telegram video uploads."""
    user_id = update.message.from_user.id
    username = update.message.from_user.username or update.message.from_user.first_name
    video = update.message.video
    file_name = filename_from_media(video.file_id, ".mp4", video.file_name, video.mime_type)

    logger.info(f"Processing video upload from user {username} (ID: {user_id}): {file_name}")

    if not is_user_allowed(user_id):
        logger.warning(f"Unauthorized video upload attempt by user {username} (ID: {user_id})")
        await reply_to_message(update, "❌ You are not authorized to use this bot.")
        return

    await upload_media(update, context, video.file_id, file_name, "video", video.file_size)

async def handle_animation(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle Telegram animations, including GIF-style media."""
    user_id = update.message.from_user.id
    username = update.message.from_user.username or update.message.from_user.first_name
    animation = update.message.animation
    file_name = filename_from_media(animation.file_id, ".mp4", animation.file_name, animation.mime_type)
    file_type = get_file_type(file_name)
    if file_type == "other":
        file_type = "video"

    logger.info(f"Processing animation upload from user {username} (ID: {user_id}): {file_name}")

    if not is_user_allowed(user_id):
        logger.warning(f"Unauthorized animation upload attempt by user {username} (ID: {user_id})")
        await reply_to_message(update, "❌ You are not authorized to use this bot.")
        return

    await upload_media(update, context, animation.file_id, file_name, file_type, animation.file_size)

async def handle_unsupported_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Reply to messages that the bot cannot upload."""
    message = update.effective_message
    user = update.effective_user

    if not message:
        return

    username = "unknown"
    if user:
        username = user.username or user.first_name or str(user.id)
        if not is_user_allowed(user.id):
            logger.warning(f"Unauthorized unsupported message attempt by user {username} (ID: {user.id})")
            await reply_to_message(update, "❌ You are not authorized to use this bot.")
            return

    if message.text and message.text.startswith("/"):
        logger.info(f"Unknown command from user {username}: {message.text}")
        await reply_to_message(update, "❌ Unknown command. Use /help to see available commands.")
        return

    logger.info(f"Unsupported message from user {username}. Message ID: {message.message_id}")
    await reply_to_message(
        update,
        "❌ I couldn't upload this message. Send a supported photo, video, GIF/animation, or media file as a document. Use /files to see supported file types."
    )

def main():
    """Start the bot with command handlers."""
    try:
        validate_config()

        logging.basicConfig(
            format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            level=logging.INFO
        )
        logging.getLogger("httpx").setLevel(logging.WARNING)

        application = Application.builder().token(TELEGRAM_BOT_TOKEN).concurrent_updates(True).build()

        application.add_handler(CommandHandler("start", start))
        application.add_handler(CommandHandler("help", help_command))
        application.add_handler(CommandHandler("version", version))
        application.add_handler(CommandHandler("files", files))
        application.add_handler(MessageHandler(filters.Document.ALL, handle_document))
        application.add_handler(MessageHandler(filters.PHOTO, handle_photo))
        application.add_handler(MessageHandler(filters.VIDEO, handle_video))
        application.add_handler(MessageHandler(filters.ANIMATION, handle_animation))
        application.add_handler(MessageHandler(filters.ALL, handle_unsupported_message))

        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

        if loop.is_running():
            asyncio.create_task(send_startup_message(application))
        else:
            loop.run_until_complete(send_startup_message(application))

        logger.info(f"{BOT_NAME} v{BOT_VERSION} started successfully")
        logger.info(f"Allowed users: {ALLOWED_USER_IDS}")

        application.run_polling(allowed_updates=Update.ALL_TYPES)

    except Exception as e:
        logger.error(f"Failed to start bot: {e}")
        raise

if __name__ == '__main__':
    main()
