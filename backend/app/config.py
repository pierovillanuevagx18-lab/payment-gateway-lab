from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PAY_")

    database_url: str = "sqlite:///./payments.db"
    # Demo value only. Set PAY_WEBHOOK_SECRET in any shared environment.
    webhook_secret: str = "demo-secret"
    webhook_tolerance_seconds: int = 300
    max_attempts: int = 3
    backoff_seconds: float = 0.2
    cors_origins: list[str] = ["http://localhost:5173"]


settings = Settings()
