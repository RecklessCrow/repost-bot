import asyncio
import warnings

import discord
from loguru import logger
from tqdm.asyncio import tqdm

from repost_bot.database import Session
from repost_bot.processor import MessageProcessor
from repost_bot.settings import settings

warnings.filterwarnings("ignore", category=DeprecationWarning)


started = asyncio.Event()
intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)


async def process_channel(channel):
    async with MessageProcessor() as processor, Session() as session:
        limit = 2**16
        pbar = tqdm(
            channel.history(limit=limit),
            total=limit,
            desc=f"Processing {channel.guild.name} #{channel.name}",
            unit="msg",
        )

        try:
            async with asyncio.TaskGroup() as tg:
                async for message in pbar:
                    tg.create_task(processor(message, session))
        except* discord.Forbidden:
            logger.warning(f"No access to #{channel.name} in {channel.guild.name}, skipping")
        except* Exception:
            logger.exception("Error in process_channel")


async def process_guilds():
    started.set()
    try:
        for guild in client.guilds:
            for channel in guild.text_channels:
                await process_channel(channel)
        logger.info("Finished processing all messages. Shutting down bot...")
        await client.close()
    except Exception:
        logger.exception("Fatal error in process_guild")
        await client.close()


@client.event
async def on_ready():
    if started.is_set():
        return

    asyncio.create_task(process_guilds(), name="process_guilds")


if __name__ == "__main__":
    from uvloop import run

    async def main():
        try:
            await client.start(settings.TOKEN)
        except KeyboardInterrupt:
            logger.info("Shut Down.")
        except Exception:
            logger.exception("")
        finally:
            await client.close()

    run(main())
