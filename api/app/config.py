"""Configuració de l'API, llegida de variables d'entorn (vegeu docker-compose.yml)."""

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    redis_url: str = "redis://localhost:6379/0"
    database_url: str = "postgresql://onpara:onpara@localhost:5432/onpara"
    cors_origins: str = "http://localhost:5173"  # orígens separats per comes
    jwt_secret: str = "canvia-aquest-secret-de-desenvolupament-onpara"
    jwt_expire_days: int = 7  # quants dies dura la sessió abans d'haver de tornar a entrar
    # En desenvolupament, una petició sense sessió es tracta com si la fes l'usuari "demo",
    # perquè els altres blocs puguin provar els seus endpoints sense fer login.
    # A la demo s'ha de posar a false (AUTH_DEMO_FALLBACK=false al .env).
    auth_demo_fallback: bool = True
    # Botó "Prova-la amb el compte de demo" a la pantalla d'entrada (POST /auth/demo)
    auth_demo_login: bool = True
    # Client ID d'OAuth de Google per entrar amb Google. Buit: el botó no surt.
    google_client_id: str = ""

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


settings = Settings()
