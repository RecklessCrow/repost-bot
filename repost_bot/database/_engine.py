from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ..settings import settings

engine = create_async_engine(settings.ENGINE_URL, future=True, echo=False)

Session = async_sessionmaker(engine, expire_on_commit=False)
