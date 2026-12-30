from pydantic_settings import BaseSettings, SettingsConfigDict

# Used for guests and accounts without a city; default_lat and default_lon below are its coordinates.
DEFAULT_CITY = "Bengaluru"


class Settings(BaseSettings):
    app_name: str = "NEXBUY"
    environment: str = "development"
    database_url: str = "sqlite:///./nexbuy.db"
    jwt_secret: str = "change-this-in-production"
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 7 * 24 * 60  # 7 days; a new password ends every older sign-in at once
    quickcommerce_base_url: str = "https://api.quickcommerceapi.com"
    quickcommerce_api_key: str = ""
    openai_api_key: str = ""
    # Store API credits are limited, so a search reply is reused for a day.
    cache_expire_minutes: int = 1440
    # Saved prices younger than this answer a search at once, without a store API call (which takes
    # several seconds and costs credits). The page shows the date and offers "Get live prices".
    saved_results_max_age_hours: int = 168
    saved_results_first: bool = True
    # Credit guard: live searches stop when this many credits are left, or after this many calls a day (0: no daily limit).
    api_credit_reserve: int = 10
    api_daily_call_limit: int = 0
    # "Get live prices" for the same search at most once in this many hours.
    live_refresh_cooldown_hours: int = 6
    # The midnight re-search of watched products spends credits, so it is off unless switched on.
    nightly_refresh_enabled: bool = False
    nightly_refresh_max_queries: int = 3
    default_lat: float = 12.9716
    default_lon: float = 77.5946

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
