from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    secret_key: str
    database_url: str = ""
    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    qdrant_host: str = "localhost"
    qdrant_port: int = 6333
    qdrant_api_key: str = ""
    gmail_client_id: str = ""
    gmail_client_secret: str = ""
    gmail_redirect_uri: str = "http://localhost:8000/api/oauth/gmail/callback"
    microsoft_client_id: str = ""
    microsoft_client_secret: str = ""
    microsoft_redirect_uri: str = "http://localhost:8000/api/oauth/outlook/callback"
    frontend_url: str = "http://localhost:5173"
    auto_sync_interval_minutes: int = Field(default=15, ge=15)
    auto_sync_on_startup: bool = True

settings = Settings()
if len(settings.secret_key) < 16:
    raise RuntimeError("SECRET_KEY must be set in backend/.env (16+ characters)")
