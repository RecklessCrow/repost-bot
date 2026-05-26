from enum import StrEnum
from functools import cached_property

from pydantic import PostgresDsn, computed_field
from pydantic_settings import BaseSettings


class MarkdownTimeTypeEnum(StrEnum):
    SHORT_TIME = "t"
    LONG_TIME = "T"
    SHORT_DATE = "d"
    LONG_DATE = "D"
    SHORT_DATETIME = "f"
    LONG_DATETIME = "F"
    RELATIVE_TIME = "R"


class Settings(BaseSettings):
    """Configuration settings for the Discord bot. Reads values from environment variables."""

    TOKEN: str
    """Discord bot token for authentication."""
    MAX_HAMMING_DISTANCE: int = 4
    """Maximum Hamming distance for considering two hashes as similar"""
    MIN_VIDEO_MATCH_RATIO: float = 0.4
    """Minimum ratio of matching segments for videos to be considered a match"""
    TIME_TYPE: MarkdownTimeTypeEnum = MarkdownTimeTypeEnum.RELATIVE_TIME
    """Default time format for displaying timestamps in Discord messages"""
    REQUEST_TIMEOUT: int = 15
    """Timeout in seconds for HTTP requests when fetching content for hashing"""

    POSTGRES_HOST: str
    POSTGRES_PORT: int = 5432
    POSTGRES_USER: str
    POSTGRES_PASSWORD: str
    POSTGRES_DB: str

    @computed_field
    @cached_property
    def POSTGRES_URL(self) -> str:
        """Construct the PostgreSQL database URL from individual components."""
        return str(
            PostgresDsn.build(
                scheme="postgresql",
                username=self.POSTGRES_USER,
                password=self.POSTGRES_PASSWORD,
                host=self.POSTGRES_HOST,
                port=self.POSTGRES_PORT,
                path=self.POSTGRES_DB,
            )
        )

    @computed_field
    @cached_property
    def ENGINE_URL(self) -> str:
        """Construct the PostgreSQL database URL from individual components."""
        return self.POSTGRES_URL.replace("postgresql", "postgresql+psycopg")


settings = Settings()  # type: ignore[call-arg]

if __name__ == "__main__":
    from loguru import logger

    logger.info(f"Loaded settings: {settings.model_dump_json(indent=2)}")
