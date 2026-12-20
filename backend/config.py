from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "NEXBUY"
    environment: str = "development"
    database_url: str = "sqlite:///./nexbuy.db"
    jwt_secret: str = "change-this-in-production"
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 60
    quickcommerce_base_url: str = "https://api.quickcommerceapi.com"
    quickcommerce_api_key: str = ""
    openai_api_key: str = ""
    cache_expire_minutes: int = 15
    default_lat: float = 12.9716
    default_lon: float = 77.5946

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
