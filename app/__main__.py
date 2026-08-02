import aiohttp
import uvloop
from loguru import logger

from .client import Client


async def main():
    async with (
        aiohttp.ClientSession() as session,
    ):
        client = Client(session=session)
        try:
            await client.start()
        finally:
            await client.close()


if __name__ == "__main__":
    try:
        uvloop.run(main())
    except KeyboardInterrupt:
        logger.info("Shut Down.")
    except Exception:
        logger.exception("")
