"""DermaVoice 3D/4D — Parte 1: dependências FastAPI (autenticação).

v1.3 — placeholder de auth, escrito já na Parte 1 para que a Parte 2
não crie endpoints sem autenticação.

NOTA: nenhum endpoint usa get_current_user() ainda nesta Parte 1
(só existem /health, /health/db e /). Todo endpoint de mutação/consulta
a partir da Parte 2 deve declará-la como dependência.

GARGALO corrigido em 05/12/2026: a validação original chamava
``auth.get_user(token)`` no Supabase Auth a CADA requisição — 1
round-trip de rede (~80–150 ms Brasil→EUA) por chamada, antes mesmo
de qualquer lógica. Para um copiloto com orçamento de <0,5 s, isso
é um gargalo estrutural. Agora o resultado é cacheado em memória
por token (SHA-256, TTL de 120 s, máx. 1000 entradas): requisições
repetidas com o mesmo token não batem no Auth de novo. Trade-off
consciente: uma revogação de token leva até 120 s para ser vista;
na Parte 2, a validação local do JWT (assinatura + exp) elimina
até a primeira chamada remota.

B4 (revisão de segurança 05/12/2026): antes de usar o cache, o
`exp` do payload JWT é decodificado (base64url, sem verificar a
assinatura — ela já foi validada na 1ª chamada); se o `exp` estiver
no passado, o cache é ignorado e o token é revalidado no Auth.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import threading
import time

from fastapi import Header, HTTPException, status

from supabase_client import get_supabase_anon

_TOKEN_CACHE_TTL_SECONDS = 120.0
_TOKEN_CACHE_MAX_ENTRIES = 1000

# token_sha256 -> (user_id, email_ou_None, expira_em_monotonic).
# O e-mail guardado é o da resposta VALIDADA do Supabase Auth
# (auth.get_user), nunca um claim lido do JWT sem verificação —
# é ele que autoriza o admin da plataforma (subscription.py).
_token_cache: dict[str, tuple[str, str | None, float]] = {}
_token_cache_lock = threading.Lock()


def _cache_get(token_sha256: str) -> tuple[str, str | None] | None:
    now = time.monotonic()
    with _token_cache_lock:
        entry = _token_cache.get(token_sha256)
        if entry is None:
            return None
        user_id, email, expires_at = entry
        if now >= expires_at:
            del _token_cache[token_sha256]
            return None
        return user_id, email


def _cache_put(
    token_sha256: str, user_id: str, email: str | None
) -> None:
    with _token_cache_lock:
        if len(_token_cache) >= _TOKEN_CACHE_MAX_ENTRIES:
            # Evicção simples: remove o mais antigo.
            oldest = min(_token_cache, key=lambda k: _token_cache[k][2])
            del _token_cache[oldest]
        _token_cache[token_sha256] = (
            user_id,
            email,
            time.monotonic() + _TOKEN_CACHE_TTL_SECONDS,
        )


def _jwt_exp(token: str) -> int | None:
    """`exp` (epoch) do payload JWT, sem verificar a assinatura.

    B4: a assinatura já foi validada pelo Auth na 1ª chamada — aqui
    só se lê o `exp` para decidir se o cache ainda vale. Retorna None
    quando o token não é um JWT decodificável (ex.: token opaco de
    teste): nesse caso o comportamento do cache não muda.
    """
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        payload_b64 = parts[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        payload = json.loads(
            base64.urlsafe_b64decode(payload_b64.encode("utf-8"))
        )
        exp = payload.get("exp")
        if isinstance(exp, bool) or not isinstance(exp, (int, float)):
            return None
        # exp=Infinity/1e999 no payload forjado: int(inf) levanta
        # OverflowError e derrubava o auth com 503 em vez de 401.
        if isinstance(exp, float) and not math.isfinite(exp):
            return None
        return int(exp)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None


def jwt_expires_at(token: str) -> int | None:
    """Expõe o `exp` já decodificado para sessões longas (voz).

    A assinatura continua sendo validada por get_current_user(); este
    valor serve apenas para encerrar uma sessão WebSocket quando o
    token que a autorizou expirar.
    """
    return _jwt_exp(token)


def get_current_user_identity(
    authorization: str | None = Header(default=None),
) -> tuple[str, str | None]:
    """Valida o JWT do Supabase e retorna (user_id, email_ou_None).

    Validação real: o token é enviado ao Supabase Auth via
    ``auth.get_user(token)`` com o cliente anon. Se o token estiver
    ausente, malformado, expirado ou inválido, levanta HTTP 401 —
    sem expor detalhes do erro ao cliente.

    O e-mail vem da resposta VALIDADA do Auth (``user.email``),
    NUNCA de um claim lido do payload JWT sem verificação de
    assinatura: é esse e-mail que decide quem é admin da plataforma
    (PLATFORM_ADMIN_EMAILS, ver subscription.py). Usuário sem e-mail
    (ex.: login por telefone) devolve None — e None nunca é admin.
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token de autenticação ausente ou malformado.",
        )
    token = authorization.removeprefix("Bearer ").strip()
    # Mesmo teto da voz: JWT legítimo tem ~1 KB; token gigante é
    # abuso/erro e não deve custar hash + chamada ao Auth.
    if not token or len(token) > 8192:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token de autenticação ausente ou malformado.",
        )
    token_sha256 = hashlib.sha256(token.encode("utf-8")).hexdigest()
    # B4: token com `exp` no passado NÃO usa o cache — ignora a
    # entrada e revalida via auth.get_user(). Um token revogado/
    # expirado não pode sobreviver 120 s no cache. TTL mantido: 120 s.
    exp = _jwt_exp(token)
    cached = None
    if exp is None or exp > time.time():
        cached = _cache_get(token_sha256)
    if cached is not None:
        return cached
    try:
        response = get_supabase_anon().auth.get_user(token)
    except ValueError:
        # Falha de configuração (SUPABASE_URL/ANON_KEY ausente): o
        # serviço de auth não está disponível — 503 (A4), nunca 500.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Serviço de autenticação indisponível.",
        ) from None
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token inválido ou expirado.",
        ) from None
    user = getattr(response, "user", None)
    if user is None or not getattr(user, "id", None):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token inválido ou expirado.",
        )
    user_id = str(user.id)
    raw_email = getattr(user, "email", None)
    email = (
        raw_email.strip().lower()
        if isinstance(raw_email, str) and raw_email.strip()
        else None
    )
    _cache_put(token_sha256, user_id, email)
    return user_id, email


def get_current_user(authorization: str | None = Header(default=None)) -> str:
    """Só o user_id de get_current_user_identity() (contrato antigo).

    Todos os endpoints existentes dependem desta função; a
    identidade com e-mail é usada só onde o e-mail importa
    (endpoints /admin da comercialização).
    """
    user_id, _email = get_current_user_identity(authorization)
    return user_id
