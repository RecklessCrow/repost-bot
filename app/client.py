import asyncio
import gc

import discord
from loguru import logger

from . import processor
from .database import ContentType, Meme, Session
from .loguru_interceptor import InterceptHandler
from .settings import settings

# Route discord.py internal logs through Loguru
discord.utils.setup_logging(handler=InterceptHandler())


class Client(discord.Client):
    def __init__(self, **options) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents, max_messages=50, **options)
        self.caught_up = False

    async def start(self, token: str | None = None, *, reconnect: bool = True) -> None:
        token = token or settings.TOKEN
        return await super().start(token=token, reconnect=reconnect)

    async def on_ready(self) -> None:
        if not self.user:
            logger.info("Ready but no user?")
        else:
            logger.info(f"Logged in as {self.user} (ID: {self.user.id}) | Ready!")
        if not self.caught_up:
            asyncio.create_task(self.catch_up_backlog())

    async def catch_up_backlog(self) -> None:
        logger.info("Starting backlog check for all text channels...")
        for guild in self.guilds:
            for channel in guild.text_channels:
                await processor.process_channel(channel)
        self.caught_up = True
        logger.info("Caught up!")
        gc.collect()
        logger.debug("Garbage collection complete.")

    async def _process_media(
        self,
        session,
        phash_val: str,
        content_type: ContentType,
        message: discord.Message,
        logging_prefix: str,
    ) -> None:
        """Helper to query, handle duplicates, and store new meme records."""
        if not phash_val or not message.guild:
            return

        meme = await Meme.get_by_phash(session, phash_val, content_type, message.guild.id)
        if meme:
            await self.on_duplicate_meme(meme, message, logging_prefix)
        else:
            await Meme.upsert(session, phash_val, content_type, message)
            await session.commit()  # Ensure state is updated for subsequent media items
            logger.info(f"{logging_prefix} New meme tracked from user {message.author} ({message.id}).")

    async def on_duplicate_meme(self, meme: Meme, message: discord.Message, logging_prefix: str) -> None:
        logger.info(f"{logging_prefix} Duplicate meme detected from user {message.author} ({message.id}).")

        timestamp = int(meme.created_at.timestamp())
        msg = f"First seen <t:{timestamp}:{settings.TIME_TYPE}>."

        if message.guild:
            # Fallback URL construction in case channel/message fetch fails
            jump_url = f"https://discord.com/channels/{message.guild.id}/{meme.channel_id}/{meme.message_id}"

            og_channel = message.guild.get_channel_or_thread(meme.channel_id)
            if isinstance(og_channel, (discord.TextChannel, discord.Thread)):
                try:
                    og_message = await og_channel.fetch_message(meme.message_id)
                    jump_url = og_message.jump_url
                except discord.NotFound, discord.Forbidden, discord.HTTPException:
                    pass

            msg = f"{msg}\nOriginal: {jump_url}"

        await message.add_reaction("♻️")
        await message.reply(msg)

    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or not isinstance(message.channel, (discord.TextChannel, discord.Thread)):
            return

        logging_prefix = f"[{message.guild.name}] [{message.channel.name}]"

        if message.author.bot:
            logger.trace(f"{logging_prefix} Skipping message from bot {message.author} ({message.id}).")
            return

        async with Session() as session:
            # 1. Process attachments
            for attachment in message.attachments:
                url = attachment.proxy_url or attachment.url
                try:
                    val = await processor.get_hash_content_type(url)
                    if val:
                        phash_val, content_type = val
                        await self._process_media(session, phash_val, content_type, message, logging_prefix)
                except Exception:
                    logger.exception(f"{logging_prefix} Error processing attachment {url}:")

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
                        await processor.hash_image(url)
                        if content_type == ContentType.IMAGE
                        else await processor.hash_video(url)
                    )
                    await self._process_media(session, phash_val, content_type, message, logging_prefix)
                except Exception:
                    logger.exception(f"{logging_prefix} Error processing embed media {url}:")
