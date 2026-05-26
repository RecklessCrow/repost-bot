from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

import discord
from imagehash import ImageHash, hex_to_hash
from sqlalchemy import Index, cast, func, select, text
from sqlalchemy.dialects.postgresql import (
    BIGINT,
    BIT,
    TIMESTAMP,
    UUID as PG_UUID,
    insert,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column

from repost_bot.settings import settings

from .base import Base


class ContentType(StrEnum):
    IMAGE = "IMAGE"
    VIDEO = "VIDEO"


@dataclass
class Upsert:
    msg: discord.Message
    img_hash: ImageHash | str | None = None
    vid_hash: ImageHash | str | None = None

    @property
    def phash(self) -> str:
        _phash = self.img_hash or self.vid_hash
        if _phash is None:
            raise AttributeError
        return str(_phash)

    @property
    def content_type(self) -> ContentType:
        if self.img_hash is not None:
            return ContentType.IMAGE
        if self.vid_hash is not None:
            return ContentType.VIDEO
        raise AttributeError

    @property
    def created_at(self) -> datetime:
        return self.msg.created_at.astimezone(UTC)

    @property
    def guild_id(self) -> int:
        return self.msg.guild.id if self.msg.guild else 0

    @property
    def channel_id(self) -> int:
        return self.msg.channel.id

    @property
    def message_id(self) -> int:
        return self.msg.id


class Meme(Base):
    __tablename__ = "meme"
    __table_args__ = (
        Index(
            "uq_guild_phash_partial",
            "content_type",
            "guild_id",
            "phash",
            unique=True,
        ),
        Index(
            "idx_meme_hash_hamming",
            "phash",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"phash": "bit_hamming_ops"},
        ),
    )
    __mapper_args__ = {
        "polymorphic_on": "content_type",
    }

    id: Mapped[UUID] = mapped_column(
        PG_UUID, primary_key=True, index=True, default=uuid4, server_default=text("gen_random_uuid()")
    )
    """Primary key."""
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    """Timestamp when the meme was first posted to this channel."""
    content_type: Mapped[ContentType]
    """Type of meme (Video or Image)"""
    guild_id: Mapped[int] = mapped_column(BIGINT)
    """Server of the meme."""
    channel_id: Mapped[int] = mapped_column(BIGINT)
    """Channel of the meme."""
    message_id: Mapped[int] = mapped_column(BIGINT)
    """Message of the meme."""
    _phash: Mapped[str] = mapped_column("phash", BIT(64))
    """Perceptual hash of the meme."""

    @staticmethod
    def _to_bit_string(image_hash: str) -> str:
        return bin(int(image_hash, 16))[2:].zfill(64)

    @hybrid_property
    def phash(self) -> ImageHash:  # type: ignore
        """Instance-level: converts bit string from DB to ImageHash object."""
        if self._phash is None:
            raise AttributeError
        return hex_to_hash(f"{int(self._phash, 2):x}")

    @phash.inplace.expression  # type: ignore
    @classmethod
    def phash(cls):  # type: ignore
        """Class-level: allows you to use Meme.phash in queries/upserts."""
        return cls._phash

    @classmethod
    async def upsert(
        cls,
        session: AsyncSession,
        values: Upsert,
        hamming_threshold: int = settings.MAX_HAMMING_DISTANCE,
    ) -> tuple[Meme, bool]:
        """
        Returns (meme, is_duplicate) where is_duplicate=True if a close match was found.
        Exact duplicates update metadata if the new message is older.
        """
        async with session.begin():
            await session.execute(text("SET LOCAL hnsw.ef_search = 100"))
            bit_string = cls._to_bit_string(values.phash)
            created_at = values.created_at
            distance = func.bit_count(cls._phash.op("#")(cast(bit_string, BIT(64)))).label("distance")
            closest_stmt = (
                select(cls, distance)
                .where(cls.guild_id == values.guild_id)
                .where(cls.content_type == values.content_type)
                .order_by("distance")
                .limit(1)
            )
            row = (await session.execute(closest_stmt)).first()

            if row is not None:
                closest_meme, distance = row
                if distance <= hamming_threshold:
                    if distance == 0 and created_at < closest_meme.created_at:
                        closest_meme.created_at = created_at
                        closest_meme.channel_id = values.channel_id
                        closest_meme.message_id = values.message_id
                    return closest_meme, True

            insert_stmt = (
                insert(Meme)
                .values(
                    _phash=bit_string,
                    created_at=created_at,
                    guild_id=values.guild_id,
                    channel_id=values.channel_id,
                    message_id=values.message_id,
                    content_type=values.content_type,
                )
                .on_conflict_do_update(
                    index_elements=[cls.content_type, cls.guild_id, cls._phash],
                    set_={"created_at": func.least(cls.created_at, text("EXCLUDED.created_at"))},
                )
                .returning(cls)
            )
            result = await session.execute(insert_stmt)
            return result.scalar_one(), False


class ImageMeme(Meme):
    __mapper_args__ = {
        "polymorphic_identity": ContentType.IMAGE,
    }


class VideoMeme(Meme):
    __mapper_args__ = {
        "polymorphic_identity": ContentType.VIDEO,
    }
