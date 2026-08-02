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

from app.settings import settings

from .base import Base


class ContentType(StrEnum):
    IMAGE = "IMAGE"
    VIDEO = "VIDEO"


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
        """Converts a hex phash string to a 64-bit binary string."""
        return bin(int(image_hash, 16))[2:].zfill(64)

    @hybrid_property
    def phash(self) -> ImageHash:  # type: ignore
        """Instance-level: converts bit string from DB to ImageHash object."""
        if self._phash is None:
            raise AttributeError("phash is not set")
        # Ensure 16 hex characters with zero padding
        hex_str = f"{int(str(self._phash), 2):016x}"
        return hex_to_hash(hex_str)

    @phash.inplace.expression  # type: ignore
    @classmethod
    def phash(cls):  # type: ignore
        """Class-level: allows you to use Meme.phash in queries/upserts."""
        return cls._phash

    @classmethod
    async def get_by_phash(
        cls,
        session: AsyncSession,
        phash_value: str,
        content_type: ContentType,
        guild_id: int,
        hamming_threshold: int = settings.MAX_HAMMING_DISTANCE,
    ) -> Meme | None:
        """Searches for a meme using the HNSW index with the bit hamming operator."""
        await session.execute(text("SET LOCAL hnsw.ef_search = 100"))
        
        target_bit = cast(cls._to_bit_string(phash_value), BIT(64))
        
        # Operator-based distance to hit the HNSW index
        distance_expr = cls._phash.op("<~>")(target_bit).label("distance")

        closest_stmt = (
            select(cls, distance_expr)
            .where(cls.guild_id == guild_id)
            .where(cls.content_type == content_type)
            .order_by(distance_expr)
            .limit(1)
        )
        
        result = await session.execute(closest_stmt)
        row = result.first()
        
        if row is not None:
            closest_meme, distance = row
            if distance <= hamming_threshold:
                return closest_meme
        return None

    @classmethod
    async def upsert(
        cls,
        session: AsyncSession,
        phash_value: str,
        content_type: ContentType,
        msg: discord.Message,
    ) -> Meme:
        """
        Upserts a meme into the database. If a meme with the same perceptual hash, content type, and guild ID already exists,
            it will update the created_at timestamp to the earliest of the existing and new timestamps.
        Returns the Meme object that was inserted or updated.
        """
        stmt = (
            insert(Meme)
            .values(
                _phash=cls._to_bit_string(phash_value),
                created_at=msg.created_at.astimezone(UTC),
                guild_id=msg.guild.id if msg.guild else 0,
                channel_id=msg.channel.id,
                message_id=msg.id,
                content_type=content_type,
            )
            .on_conflict_do_update(
                index_elements=[cls.content_type, cls.guild_id, cls._phash],
                set_={"created_at": func.least(cls.created_at, text("EXCLUDED.created_at"))},
            )
            .returning(cls)
        )
        result = await session.execute(stmt)
        return result.scalar_one()


class ImageMeme(Meme):
    __mapper_args__ = {
        "polymorphic_identity": ContentType.IMAGE,
    }


class VideoMeme(Meme):
    __mapper_args__ = {
        "polymorphic_identity": ContentType.VIDEO,
    }
