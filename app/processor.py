import asyncio
import mimetypes
from concurrent.futures import ProcessPoolExecutor
from io import BytesIO

import discord
from imagehash import phash
from loguru import logger
from PIL import Image

from app.database import ChannelScanStatus, ContentType, Meme, Session


def is_ignored_url(url: str) -> bool:
    """Check if the URL should be ignored based on its file extension."""
    IGNORED_DOMAINS = ("tenor.com", "giphy.com", "youtube.com", "googleusercontent.com", "spotify.com", "amazon.com")
    return any(domain in url for domain in IGNORED_DOMAINS)


async def _hash_image_bytes(data: bytes, executor: ProcessPoolExecutor | None = None) -> str:
    """
    Perceptual hashing of an image using the phash algorithm.
    This function is intended to be run in a separate process.
    """

    def _hash_image(data: bytes) -> str:
        with Image.open(BytesIO(data)) as img:
            return str(phash(img))

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(executor, _hash_image, data)


async def hash_image(url: str, executor: ProcessPoolExecutor | None = None) -> str:
    """Gets the image from the URL and returns its perceptual hash."""
    cmd = [
        "curl",
        "-H",
        "User-Agent: "
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/91.0.4472.124 Safari/537.36",
        "-s",  # Silent mode
        "-L",  # Follow redirects
        url,
    ]
    process = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        raise RuntimeError(f"curl failed with error: {stderr.decode()}")
    return await _hash_image_bytes(stdout, executor)


async def hash_video(url: str, executor: ProcessPoolExecutor | None = None) -> str:
    """Extracts the first frame from a video stream and returns its perceptual hash."""
    cmd = [
        "ffmpeg",
        "-ss",
        "0",  # Fast seek to start
        "-i",
        url,  # Input stream URL
        "-vframes",
        "1",  # Extract exactly 1 frame
        "-f",
        "image2pipe",  # Output format as pipe-able image
        "-vcodec",
        "mjpeg",  # Encode output frame as JPEG
        "pipe:1",  # Redirect output to stdout
    ]
    process = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        raise RuntimeError(f"FFmpeg failed with error: {stderr.decode()}")
    return await _hash_image_bytes(stdout, executor)


async def process_channel(channel: discord.TextChannel):
    try:
        async with Session() as session:
            before = await ChannelScanStatus.get_last_scanned_time(session, channel.id)

        async with asyncio.TaskGroup() as tg:
            async for msg in channel.history(before=before):
                tg.create_task(process_message(msg))

        async with Session() as session:
            await ChannelScanStatus.set_last_scanned_time(session, channel.id)
    except* discord.Forbidden:
        logger.warning(f"No access to #{channel.name} in {channel.guild.name}, skipping")
    except* Exception:
        logger.exception("Error in process_channel")


async def get_hash_content_type(url: str) -> tuple[str, ContentType] | None:
    """Fetches the content type of a URL and returns its hash and content type."""
    if is_ignored_url(url):
        return None
    content_type = mimetypes.guess_type(url)[0]
    if content_type is None:
        logger.warning(f"Could not determine content type for {url}")
        return None
    if "image" in content_type or "gif" in content_type:
        phash_val = await hash_image(url)
        content_type_enum = ContentType.IMAGE
    elif "video" in content_type:
        phash_val = await hash_video(url)
        content_type_enum = ContentType.VIDEO
    else:
        logger.warning(f"Unsupported content type: {content_type}")
        return None

    return phash_val, content_type_enum


async def process_message(message: discord.Message):
    async with Session() as session:
        # 1. Process attachments
        for attachment in message.attachments:
            url = attachment.proxy_url or attachment.url
            try:
                val = await get_hash_content_type(url)
                if val:
                    phash_val, content_type = val
                    await Meme.upsert(session, phash_val, content_type, message)
                    await session.commit()
            except Exception:
                continue  # Ignore errors for individual attachments

        # 2. Process embeds
        for embed in message.embeds:
            if embed.type == "gifv":
                continue

            if embed.image and embed.image.url:
                url = embed.image.proxy_url or embed.image.url
                content_type = ContentType.IMAGE
            elif embed.thumbnail and embed.thumbnail.url:
                url = embed.thumbnail.proxy_url or embed.thumbnail.url
                content_type = ContentType.IMAGE
            elif embed.video and embed.video.proxy_url:
                url = embed.video.proxy_url
                content_type = ContentType.VIDEO
            else:
                continue

            try:
                phash_val = (
                    await hash_image(url)
                    if content_type == ContentType.IMAGE
                    else await hash_video(url)
                )
                await Meme.upsert(session, phash_val, content_type, message)
                await session.commit()
            except Exception:
                continue  # Ignore errors for individual embeds
