import asyncio
import os
from asyncio import Semaphore
from concurrent.futures import ProcessPoolExecutor
from contextlib import nullcontext
from io import BytesIO

import av
import discord
from aiohttp import ClientSession
from imagehash import phash
from loguru import logger
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession
from yarl import URL

from repost_bot.database import ChannelScanStatus, Meme, Session, Upsert

# --- Top-Level Functions for ProcessPoolExecutor ---
# These functions must live at the top-level of the module to be picklable.


def _hash_image_worker(data: bytes) -> str:
    """Processes image in worker process and returns the hash as a string."""
    with Image.open(BytesIO(data)) as img:
        return str(phash(img))


def _hash_video_worker(data: bytes, fps: int = 1, max_frames: int = 32) -> str:
    """Decodes video from bytes in worker process and returns the composite hash string."""
    frames = []
    # Open PyAV directly from memory bytes
    with av.open(BytesIO(data), "r") as container:
        if not container.streams.video:
            raise ValueError("No video stream found in attachment")

        stream = container.streams.video[0]
        rate = float(stream.average_rate or 24)
        interval = max(1, round(rate / fps))

        for i, frame in enumerate(container.decode(stream)):
            if i % interval == 0:
                frames.append(frame.to_image().resize((64, 64)))
            if len(frames) >= max_frames:
                break

    if not frames:
        raise ValueError("No frames decoded")

    n = len(frames)
    cols = min(n, 8)
    rows = (n + cols - 1) // cols
    grid = Image.new("RGB", (64 * cols, 64 * rows))
    for i, frame in enumerate(frames):
        grid.paste(frame, (i % cols * 64, i // cols * 64))

    return str(phash(grid))


class MessageProcessor:
    # Set up domains cleanly using a tuple for easy .startswith / .endswith validation
    IGNORED_DOMAINS = ("tenor.com", "giphy.com", "youtube.com", "googleusercontent.com", "spotify.com", "amazon.com")
    HEADERS = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/91.0.4472.124 Safari/537.36"
    }

    # True multi-core execution for heavy media hashing
    _cpu_executor = ProcessPoolExecutor(max_tasks_per_child=5)

    def __init__(self, session: ClientSession | None = None) -> None:
        self._external_session = session is not None
        self.http_session = session or ClientSession(headers=self.HEADERS)

        # Semaphore protects network/database pool saturation
        max_concurrency = min(32, (os.cpu_count() or 4) * 2)
        self.semaphore = Semaphore(max_concurrency)

    async def close(self):
        if not self._external_session:
            await self.http_session.close()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()

    async def set_last_scanned_time(self):
        async with Session() as session:
            await ChannelScanStatus.set_last_scanned_time(session, channel.id)

    async def process_channel(self, channel: discord.TextChannel):
        try:
            async with Session() as session:
                before = await ChannelScanStatus.get_last_scanned_time(session, channel.id)

            async with asyncio.TaskGroup() as tg:
                async for msg in channel.history(before=before):
                    tg.create_task(self(msg, session=None))

            await self.set_last_scanned_time()
        except* discord.Forbidden:
            logger.warning(f"No access to #{channel.name} in {channel.guild.name}, skipping")
        except* Exception:
            logger.exception("Error in process_channel")

    async def __call__(self, msg: discord.Message, session: AsyncSession | None = None) -> tuple[Meme | None, bool]:  # noqa: PLR0912
        meme = None
        is_dup = False

        if msg.guild is None:
            return meme, is_dup

        session_ctx = nullcontext(session) if session else Session()

        async with self.semaphore, session_ctx as s:
            # --- 1. Process Attachments ---
            for attachment in msg.attachments:
                try:
                    url = attachment.proxy_url or attachment.url
                    content_type = attachment.content_type
                    if self._is_ignored_url(url):
                        continue

                    if content_type is None:
                        content_type = await self.get_content_type(url)

                    if "image" in content_type or "gif" in content_type:
                        phash_val = await self.hash_image(url)
                        _meme, _is_dup = await Meme.upsert(s, Upsert(msg=msg, img_hash=phash_val))
                        if _is_dup:
                            meme, is_dup = _meme, _is_dup

                    elif "video" in content_type:
                        phash_val = await self.hash_video(url)
                        _meme, _is_dup = await Meme.upsert(s, Upsert(msg=msg, vid_hash=phash_val))
                        if _is_dup:
                            meme, is_dup = _meme, _is_dup

                except Exception:
                    logger.trace(f"Error while processing attachment in msg={msg.id}")

            # --- 2. Process Embeds ---
            for embed in msg.embeds:
                if embed.type == "gifv":
                    continue

                for image in filter(None, (embed.image, embed.thumbnail)):
                    url = image.proxy_url or image.url
                    if not url or self._is_ignored_url(url):
                        continue
                    try:
                        content_type = await self.get_content_type(url)
                        if "image" in content_type or "gif" in content_type:
                            phash_val = await self.hash_image(url)
                            _meme, _is_dup = await Meme.upsert(s, Upsert(msg=msg, img_hash=phash_val))
                            if _is_dup:
                                meme, is_dup = _meme, _is_dup
                    except Exception:
                        logger.trace(f"Error processing embed image in msg={msg.id}")

                if embed.video and embed.video.proxy_url:
                    url = embed.video.proxy_url
                    if not self._is_ignored_url(url):
                        try:
                            phash_val = await self.hash_video(url)
                            _meme, _is_dup = await Meme.upsert(s, Upsert(msg=msg, vid_hash=phash_val))
                            if _is_dup:
                                meme, is_dup = _meme, _is_dup
                        except Exception:
                            logger.trace(f"Error processing embed video in msg={msg.id}")

        return meme, is_dup

    def _is_ignored_url(self, url: str) -> bool:
        host = URL(url).host or ""
        return any(host == d or host.endswith(f".{d}") for d in self.IGNORED_DOMAINS)

    async def get_content_type(self, url: str) -> str:
        async with self.http_session.head(url) as response:
            response.raise_for_status()
            return response.headers.get("content-type", "")

    async def hash_image(self, url: str) -> str:
        """Downloads image data asynchronously and passes hashing off to the ProcessPool."""
        loop = asyncio.get_running_loop()
        async with self.http_session.get(url) as response:
            response.raise_for_status()
            data = await response.read()
            # Receive the serializable string from worker
            return await loop.run_in_executor(self._cpu_executor, _hash_image_worker, data)

    async def hash_video(self, url: str, fps: int = 1, max_frames: int = 32) -> str:
        """Downloads video bytes asynchronously and runs PyAV decoding in the ProcessPool."""
        loop = asyncio.get_running_loop()
        async with self.http_session.get(url) as response:
            response.raise_for_status()
            data = await response.read()
            return await loop.run_in_executor(self._cpu_executor, _hash_video_worker, data, fps, max_frames)
