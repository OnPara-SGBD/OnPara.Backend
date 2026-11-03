"""Configuració de l'API, llegida de variables d'entorn (vegeu docker-compose.yml)."""

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    redis_url: str = "redis://localhost:6379/0"
    database_url: str = "postgresql://onpara:onpara@localhost:5432/onpara"
    cors_origins: str = "http://localhost:5173"  # orígens separats per comes
    jwt_secret: str = "canvia-aquest-secret"

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


settings = Settings()
