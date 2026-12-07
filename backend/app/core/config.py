import sys
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Firebase Admin SDK — provide either the full JSON key or individual fields
    FIREBASE_SERVICE_ACCOUNT_KEY: str = ""
    FIREBASE_PROJECT_ID: str = ""
    FIREBASE_PRIVATE_KEY: str = ""
    FIREBASE_CLIENT_EMAIL: str = ""

    # Authentica OTP service
    AUTHINTICA_API_KEY: str = ""
    AUTHINTICA_API_URL: str = "https://api.authentica.sa/v1/"

    # CORS — stored as a plain string, split at startup
    CORS_ORIGINS_STR: str = "http://localhost:3000"

    # Email (Gmail SMTP)
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    EMAIL_FROM: str = ""

    # Cloudinary — file storage (PDFs, images, documents)
    CLOUDINARY_CLOUD_NAME: str = ""
    CLOUDINARY_API_KEY: str = ""
    CLOUDINARY_API_SECRET: str = ""

    # Public app URL — used in email links
    APP_URL: str = "http://localhost:3000"

    # Google Gemini — AI claim analysis (Sprint 3)
    GEMINI_API_KEY: str = ""
    LLM_MODEL: str = "gemini-3.1-flash-lite"
    LLM_TEMPERATURE: float = 0.0
    LLM_SEED: int = 7
    LLM_MAX_TOKENS: int = 8192
    MAX_PDF_SIZE_MB: int = 20
    ANALYSIS_TIMEOUT_SECONDS: int = 300

    # Render keep-alive — Render sets RENDER_EXTERNAL_URL automatically on deploy
    RENDER_EXTERNAL_URL: str = ""
    KEEP_ALIVE_INTERVAL_SECONDS: int = 13 * 60

    @property
    def CORS_ORIGINS(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS_STR.split(",") if o.strip()]


settings = Settings()

# Startup diagnostics — visible in the uvicorn terminal
print(f"[Config] Firebase project : {settings.FIREBASE_PROJECT_ID or '(not set)'}", file=sys.stderr)
print(f"[Config] CORS origins      : {settings.CORS_ORIGINS}", file=sys.stderr)
print(f"[Config] Authentica key    : {'(set) first 6 chars: ' + settings.AUTHINTICA_API_KEY[:6] if settings.AUTHINTICA_API_KEY else '(not set)'}", file=sys.stderr)
print(f"[Config] Gemini API key    : {'(set)' if settings.GEMINI_API_KEY else '(not set — AI analysis will fail)'}", file=sys.stderr)
print(f"[Config] LLM model         : {settings.LLM_MODEL}", file=sys.stderr)
