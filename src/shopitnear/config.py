from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SHOPITNEAR_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    database_url: str = Field(
        validation_alias=AliasChoices("SHOPITNEAR_DATABASE_URL", "DATABASE_URL")
    )
    session_secret: str = Field(min_length=32)
    demo_invite: str | None = None
    demo_password: str | None = None
    local_demo: bool = False

    @field_validator("database_url")
    @classmethod
    def select_postgres_driver(cls, url: str) -> str:
        scheme, separator, address = url.partition("://")
        if separator and scheme in {"postgres", "postgresql"}:
            return f"postgresql+psycopg://{address}"
        return url
