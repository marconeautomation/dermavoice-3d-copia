"""DermaVoice 3D/4D — configuração do backend.

Pydantic Settings (pydantic-settings) lendo as variáveis de ambiente.
Nunca logar valores de chaves.

Regras:
- GEMINI_API_KEY continua OPCIONAL para o backend subir; sem ela, RAG e
  voz ao vivo recusam de forma limpa (503/close 4503), sem derrubar o
  restante da API.
- CPF_HMAC_KEY ausente em dev NÃO falha na importação/inicialização;
  falha só ao chamar hash_cpf(), com erro claro.
- Em produção (ENV=prod), CPF_HMAC_KEY ausente (ou com menos de
  32 caracteres) falha na inicialização com erro claro.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_MIN_CPF_HMAC_KEY_BYTES = 32


class Settings(BaseSettings):
    """Configuração do backend lida do ambiente e de backend/.env."""

    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parent / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    supabase_url: str | None = None
    supabase_anon_key: str | None = None
    supabase_service_role_key: str | None = None

    @field_validator(
        "supabase_url",
        "supabase_anon_key",
        "supabase_service_role_key",
        "gemini_api_key",
        "cpf_hmac_key",
        mode="before",
    )
    @classmethod
    def _placeholder_is_missing(cls, value: object) -> object:
        # .env copiado do .example sem preencher: PASTE_HERE tratado
        # como ausente (prod falha na inicialização com erro claro;
        # dev recusa limpo) em vez de erro confuso de rede/auth.
        if isinstance(value, str) and value.strip() in ("", "PASTE_HERE"):
            return None
        return value

    # Opcional para o processo subir: RAG (Parte 2) e voz ao vivo
    # (Parte 3) recusam de forma limpa sem ela. A chave fica SÓ no
    # backend; nunca é enviada ao frontend nem registrada em log.
    gemini_api_key: str | None = None
    # Modelo Live atual da documentação oficial do Google AI Studio
    # (conferido em 06/12/2026). Configurável para troca sem deploy de
    # código quando o Google aposentar o modelo.
    gemini_live_model: str = Field(default="gemini-3.1-flash-live-preview", min_length=1, max_length=100)

    @field_validator("gemini_live_model", mode="before")
    @classmethod
    def _normalize_gemini_live_model(cls, value: object) -> str:
        normalized = str(value or "").strip()
        if not normalized:
            raise ValueError("GEMINI_LIVE_MODEL não pode estar vazio.")
        return normalized

    # Limites da voz ao vivo (Parte 3). São tetos de segurança/custo,
    # não apenas tuning: cada sessão segura 1 WebSocket com o Gemini.
    # Padrões conservadores para o MVP de 1 worker.
    voice_max_sessions_global: int = Field(default=16, ge=1, le=256)
    voice_max_sessions_per_clinic: int = Field(default=4, ge=1, le=64)
    voice_max_sessions_per_user: int = Field(default=1, ge=1, le=16)
    voice_auth_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    voice_idle_timeout_seconds: float = Field(default=120.0, ge=10, le=3600)
    voice_max_session_seconds: float = Field(default=1800.0, ge=60, le=7200)
    voice_max_audio_frame_bytes: int = Field(default=65536, ge=1024, le=1048576)

    # Chave HMAC-SHA256 do CPF (mín. 32 bytes aleatórios, nunca commitada,
    # nunca igual a outras chaves). Obrigatória só em produção.
    cpf_hmac_key: str | None = None
    # ge=1: versão 0/negativa via env seria gravada em
    # patients.cpf_hash_version e quebraria a rotação de chaves
    # (a versão identifica qual chave gerou o hash).
    cpf_hmac_key_version: int = Field(default=1, ge=1)

    env: str = "dev"

    @field_validator("env", mode="before")
    @classmethod
    def _normalize_env(cls, value: object) -> str:
        """B7: normaliza `env` — aceita {"dev", "test"} e
        {"prod", "production", "prd"} (estes viram "prod"); qualquer
        outro valor levanta ValueError na inicialização."""
        if value is None:
            return "dev"
        normalized = str(value).strip().lower()
        if normalized in ("dev", "test"):
            return normalized
        if normalized in ("prod", "production", "prd"):
            return "prod"
        raise ValueError(
            f"ENV inválido: {value!r}. Valores aceitos: "
            "dev, test, prod, production, prd."
        )
    # M7 (revisão cirúrgica 05/12/2026): em dev, None vira
    # http://localhost:3000 (ver main.py); em prod é obrigatório —
    # CORS com o default de dev em produção liberaria a origem errada.
    frontend_url: str | None = None

    @field_validator("frontend_url", mode="before")
    @classmethod
    def _normalize_frontend_url(cls, value: object) -> str | None:
        """Auditoria (06/12/2026): barra final quebra o CORS — a
        Origin do navegador nunca tem barra (`https://app.exemplo.com`),
        e o CORSMiddleware compara a origem com igualdade exata de
        string, então `FRONTEND_URL=https://app.exemplo.com/` liberava
        uma origem que nenhum navegador envia (toda chamada do
        frontend caía no CORS). Espaço em volta tem o mesmo efeito.
        Normaliza aqui, na entrada, em vez de confiar no .env.

        Varredura 3: caminho/query também quebram o CORS do mesmo
        jeito (`https://app.exemplo.com/app` nunca é uma Origin) e
        valor sem esquema (`app.exemplo.com`) idem — normaliza p/
        a ORIGEM pura e rejeita o que não for http(s)://host na
        inicialização, em vez de subir com CORS/voz quebrados em
        silêncio. Todos os usos (CORS, TrustedHost, origem da voz)
        são semântica de origem.
        """
        if value is None:
            return None
        normalized = str(value).strip().rstrip("/")
        if not normalized:
            return None
        parsed = urlparse(normalized)
        # Varredura nº 5: host wildcard (`https://*`) passava e
        # virava origem CORS/TrustedHost curinga. Hostname tem
        # que ser literal (sem `*`, espaço ou underscore).
        hostname = parsed.hostname or ""
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or not hostname
            or any(char in hostname for char in "*_ ")
        ):
            raise ValueError(
                "FRONTEND_URL inválida: esperado http(s)://host[:porta] "
                "(ex.: https://app.exemplo.com)."
            )
        return f"{parsed.scheme}://{parsed.netloc.lower()}"

    # Hosts extras liberados pelo TrustedHost (ver main.py): o host
    # público do backend quando é diferente do host do frontend
    # (deploy atrás de proxy com api.exemplo.com + app.exemplo.com).
    # Lista separada por vírgula, com ou sem esquema; vazio = nenhum.
    # Em dev, localhost/127.0.0.1/testserver já são liberados.
    allowed_hosts: str = ""

    # Comercialização (assinatura por clínica, delta 027):
    # - platform_admin_emails: e-mails (separados por vírgula) de quem
    #   pode usar os endpoints /admin (ativar/suspender/limite de voz).
    #   Vazio = NINGUÉM é admin (fail-closed); não-admin recebe 404
    #   genérico. O e-mail comparado é o validado pelo Supabase Auth
    #   (deps.get_current_user_identity), nunca um claim solto.
    # - voice_monthly_minutes: limite padrão de minutos de voz por
    #   clínica/mês (America/Fortaleza); a clínica pode ter limite
    #   próprio em clinic_subscriptions.voice_monthly_minutes_limit.
    # - support_contact: texto livre exibido à clínica (ex.: e-mail ou
    #   WhatsApp de suporte p/ regularizar a assinatura); vazio = None
    #   na API.
    platform_admin_emails: str = ""
    voice_monthly_minutes: int = Field(default=300, ge=1, le=100000)
    support_contact: str = ""

    @field_validator("platform_admin_emails", "support_contact", mode="before")
    @classmethod
    def _normalize_commercial_text(cls, value: object) -> str:
        if value is None:
            return ""
        return str(value).strip()

    @field_validator("platform_admin_emails", mode="after")
    @classmethod
    def _normalize_admin_emails(cls, value: str) -> str:
        # Normaliza p/ comparação exata: strip + lower em cada item,
        # vazios descartados. O valor guardado já é a lista canônica.
        emails = [
            item.strip().lower()
            for item in value.split(",")
            if item.strip()
        ]
        return ",".join(emails)

    @model_validator(mode="after")
    def _require_cpf_hmac_key_in_prod(self) -> "Settings":
        if self.env.strip().lower() == "prod":
            for field, label in (
                ("supabase_url", "SUPABASE_URL"),
                ("supabase_anon_key", "SUPABASE_ANON_KEY"),
                ("supabase_service_role_key", "SUPABASE_SERVICE_ROLE_KEY"),
                ("frontend_url", "FRONTEND_URL"),
            ):
                if not getattr(self, field):
                    raise ValueError(
                        f"{label} é obrigatória em produção (ENV=prod). "
                        "Sem ela o backend sobe, mas o /health/db responde "
                        "503 para sempre — falhar na inicialização é melhor "
                        "do que falhar silenciosamente em produção."
                    )
            if not self.cpf_hmac_key:
                raise ValueError(
                    "CPF_HMAC_KEY é obrigatória em produção (ENV=prod). "
                    "Defina uma chave aleatória com no mínimo 32 caracteres "
                    "em backend/.env e nunca a commite."
                )
            if len(self.cpf_hmac_key.encode("utf-8")) < _MIN_CPF_HMAC_KEY_BYTES:
                raise ValueError(
                    "CPF_HMAC_KEY em produção deve ter no mínimo 32 caracteres."
                )
        return self


def get_settings() -> Settings:
    """Instancia Settings lendo o ambiente atual (sem cache).

    Sem cache de propósito: testes podem trocar variáveis de ambiente
    (ex.: CPF_HMAC_KEY via monkeypatch) e a leitura seguinte já reflete
    o valor novo.
    """
    return Settings()
