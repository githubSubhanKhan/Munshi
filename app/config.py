"""Application settings, read from environment variables and the .env file."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # utf-8-sig also accepts a .env saved with a byte order mark, which some Windows editors add.
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8-sig", extra="ignore")

    log_level: str = "INFO"

    # Shown to customers in the greeting and the menu, and given to the model. Left empty, replies
    # leave the name out.
    restaurant_name: str = ""

    # WhatsApp Cloud API, used only by app/webhook.
    whatsapp_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_verify_token: str = ""
    whatsapp_app_secret: str = ""
    whatsapp_api_version: str = "v27.0"

    # Google Sheets, used only by app/sheets.
    google_sheets_credentials_path: str = "credentials/service_account.json"
    google_sheet_id: str = ""
    # Name of the tab that holds the menu.
    google_sheets_menu_tab: str = "Menu"
    # How long menu data read from the sheet is reused before the sheet is read again.
    menu_cache_seconds: float = 30.0
    # Name of the tab confirmed orders are written to. Created by the app if the sheet has no such tab.
    google_sheets_orders_tab: str = "Orders"
    # Order times in the orders tab are written in this time zone.
    restaurant_timezone: str = "Asia/Karachi"

    # Language model (Google Gemini), used only by app/nlp.
    llm_api_key: str = ""
    llm_model: str = "gemini-3.5-flash-lite"
    llm_timeout_seconds: float = 20.0

    # Restaurant side order alerts, used only by app/notify. The WhatsApp numbers that are told about each
    # new order, country code first (for example 923001234567), separated by commas. Left empty, no
    # alerts are sent.
    order_alert_numbers: str = ""
    # The message template Meta approved for order alerts. Left empty, alerts go out as plain text, which
    # WhatsApp delivers only to a number that messaged the bot in the last 24 hours.
    order_alert_template: str = ""
    # The message template Meta approved for telling the restaurant that a customer needs a person, sent
    # to the same numbers. Left empty, these go out as plain text, with the same 24 hour limit.
    handoff_alert_template: str = ""
    # The language code of both templates, as Meta shows it: en for English, en_US for English (US).
    order_alert_template_language: str = "en"

    # Session store, used only by app/session. Left empty, sessions are kept in process memory.
    redis_url: str = ""
    # A customer's cart and recent messages are forgotten after this long without a message.
    session_ttl_seconds: float = 2 * 3600


@lru_cache
def get_settings() -> Settings:
    return Settings()
