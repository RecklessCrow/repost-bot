from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import BIGINT, TIMESTAMP, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ChannelScanStatus(Base):
    __tablename__ = "channel_scan_status"

    channel_id: Mapped[int] = mapped_column(BIGINT, primary_key=True, autoincrement=False)
    last_scanned_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))

    @classmethod
    async def set_last_scanned_time(
        cls, session: AsyncSession, channel_id: int, current_time: datetime | None = None
    ) -> None:
        async with session.begin():
            if current_time is None:
                current_time = datetime.now(UTC)
            stmt = (
                insert(cls)
                .values(channel_id=channel_id, last_scanned_at=current_time)
                .on_conflict_do_update(index_elements=["channel_id"], set_={"last_scanned_at": current_time})
            )
            await session.execute(stmt)

    @classmethod
    async def get_last_scanned_time(cls, session: AsyncSession, channel_id: int) -> datetime | None:
        stmt = select(cls.last_scanned_at).where(cls.channel_id == channel_id)
        result = await session.execute(stmt)
        return result.scalar_one_or_none()
