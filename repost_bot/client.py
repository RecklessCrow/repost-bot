import asyncio
import gc

import discord
from aiohttp import ClientSession
from loguru import logger

from .loguru_interceptor import InterceptHandler
from .processor import MessageProcessor
from .settings import settings

# Route discord.py internal logs through Loguru
discord.utils.setup_logging(handler=InterceptHandler())


class Client(discord.Client):
    def __init__(self, session: ClientSession, **options) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents, max_messages=50, **options)
        self.processor = MessageProcessor(session)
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
                await self.processor.process_channel(channel)
        self.caught_up = True
        logger.info("Caught up!")
        gc.collect()        
        logger.debug("Garbage collection complete.")

    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or not isinstance(message.channel, discord.TextChannel):
            return
        
        logging_prefix = f"[{message.guild.name}] [{message.channel.name}]"

        if message.author.bot:
            logger.trace(f"{logging_prefix} Skipping message from self...")
            return        

        try:
            meme, duplicate = await self.processor(message)

            if not duplicate:
                logger.info(f"{logging_prefix} New meme tracked from user {message.author} ({message.id}).")
                return
            if not meme:
                return
            if self.caught_up:
                await self.processor.set_last_scanned_time()

            logger.info(f"{logging_prefix} Duplicate meme detected from user {message.author} ({message.id}).")

            timestamp = int(meme.created_at.timestamp())
            msg = f"First seen <t:{timestamp}:{settings.TIME_TYPE}>."

            try:
                og_channel = message.guild.get_channel(meme.channel_id)
                if isinstance(og_channel, discord.TextChannel):
                    og_message = await og_channel.fetch_message(meme.message_id)
                    msg = f"{msg}\nOriginal: {og_message.jump_url}."
            except discord.HTTPException:
                # Target message or channel was deleted, or bot lost permissions to view it
                msg = f"{msg}\n*Original message could not be fetched (likely deleted or hidden).* "

            await message.add_reaction("♻️")
            await message.reply(msg)

        except Exception:
            logger.exception(f"{logging_prefix} Critical error processing message {message.id}:")
