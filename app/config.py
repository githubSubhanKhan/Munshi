"""Application settings, read from environment variables and the .env file."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # utf-8-sig also accepts a .env saved with a byte order mark, which some Windows editors add.
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8-sig", extra="ignore")

    log_level: str = "INFO"

    # WhatsApp Cloud API, used only by app/webhook.
    whatsapp_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_verify_token: str = ""
    whatsapp_app_secret: str = ""
    whatsapp_api_version: str = "v27.0"


@lru_cache
def get_settings() -> Settings:
    return Settings()
