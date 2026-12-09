"""DermaVoice 3D/4D — backend (FastAPI).

Endpoints:
- GET /           aviso legal.
- GET /health     liveness do serviço.
- GET /health/db  testa a conexão com o Supabase (service_role, select leve);
                  retorna 200 só se o banco responder, sem expor detalhes
                  do erro ou da conexão.
- /clinics, /patients, /sessions, /protocols: endpoints autenticados
  (Depends(get_current_user)), com verificação de pertinência no
  backend e auditoria em cada mutação — ver routers/.
- WS /ws/voice: ponte autenticada navegador <-> Gemini Multimodal
  Live API (Parte 3), com Function Calling e áudio efêmero.
- /clinics/{id}/documents, /budgets e /logo (Parte 4): TCLE e
  orçamento em PDF (reportlab) em bucket privado, download
  autenticado e auditado, logo da clínica em bucket próprio.
- /clinics/{id}/models: importação de modelos 3D reais
  (stl/ply/glb/obj, corpo bruto até 30 MiB) em bucket privado,
  com validação por conteúdo e download autenticado e auditado.
- /clinics/{id}/subscription + /admin/clinics: comercialização
  (assinatura por clínica, trial/grace/suspensa somente leitura,
  limite mensal de voz; admin da plataforma por
  PLATFORM_ADMIN_EMAILS, 404 p/ não-admin).
"""

from __future__ import annotations

import ipaddress
import math
import os
import re
import threading
import time
from typing import Any
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

load_dotenv()

from config import get_settings  # noqa: E402
from routers import (  # noqa: E402
    clinics,
    documents,
    models,
    patients,
    protocols,
    sessions,
    subscriptions,
    voice,
)
from supabase_client import get_supabase_service  # noqa: E402

LEGAL_NOTICE = (
    "Apoio visual/documental. "
    "Não substitui a avaliação do profissional habilitado."
)

settings = get_settings()

# B6: em produção a documentação interativa é desabilitada
# (docs/redoc/openapi não existem — /docs vira 404).
_is_prod = settings.env == "prod"

app = FastAPI(
    title="dermavoice-backend",
    version="1.1.0",
    docs_url=None if _is_prod else "/docs",
    redoc_url=None if _is_prod else "/redoc",
    openapi_url=None if _is_prod else "/openapi.json",
)


_HOST_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def _valid_hostname(host: str | None) -> str | None:
    """Hostname válido p/ TrustedHost, ou None (fail-closed).

    Varredura nº 5: o parse anterior aceitava qualquer coisa que
    urlparse extraísse — inclusive `*`/`*.exemplo.com` (o
    TrustedHost trata como wildcard e liberaria QUALQUER Host,
    anulando a barreira) e userinfo (`https://a@b` virava host
    `b`). Só hostname literal (rótulos DNS) ou IP entram.
    """
    if not host:
        return None
    candidate = host.strip().lower().rstrip(".")
    if not candidate or len(candidate) > 253 or "*" in candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        pass
    labels = candidate.split(".")
    if all(_HOST_LABEL.match(label) for label in labels):
        return candidate
    return None


def _host_from_url_value(value: str) -> str | None:
    """Host de um valor de env com/sem esquema, sem userinfo/path."""
    item = value.strip()
    if not item:
        return None
    parsed = urlparse(item if "://" in item else f"https://{item}")
    if parsed.scheme not in ("http", "https"):
        return None
    if parsed.username or parsed.password:
        return None
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return None
    try:
        _port = parsed.port
    except ValueError:
        return None
    return _valid_hostname(parsed.hostname)


def _allowed_hosts() -> list[str]:
    """B6: hosts permitidos — o host de FRONTEND_URL + localhost /
    127.0.0.1 / testserver em dev/test. Em prod, só o host do
    FRONTEND_URL. O TestClient usa o host `testserver`.

    Auditoria (06/12/2026): antes, em prod, SÓ o host do frontend
    era liberado — um deploy com a API em host próprio (ex.:
    api.exemplo.com atrás do proxy) teria TODAS as requisições
    rejeitadas com 400 pelo TrustedHost, sem nenhuma variável para
    liberar o host da API. ALLOWED_HOSTS (config.py) cobre esse
    caso: hosts extras, com ou sem esquema, separados por vírgula.

    Deploy demo (06/12/2026): no Render, o health check e o tráfego
    público chegam com Host = hostname do próprio serviço
    (`<serviço>.onrender.com`), diferente do host do frontend —
    sem liberá-lo, o TrustedHost responde 400 a tudo e o deploy
    nunca fica saudável. O Render injeta esse hostname em
    RENDER_EXTERNAL_HOSTNAME (e a URL em RENDER_EXTERNAL_URL);
    incluí-lo automaticamente evita depender de o operador lembrar
    de repetir o host em ALLOWED_HOSTS. Fora do Render as variáveis
    não existem e nada muda.
    """
    hosts: set[str] = set()
    if settings.frontend_url:
        host = _valid_hostname(urlparse(settings.frontend_url).hostname)
        if host:
            hosts.add(host)
    # RENDER_EXTERNAL_HOSTNAME é hostname puro (sem esquema);
    # RENDER_EXTERNAL_URL é URL completa. Ambos passam pela
    # mesma validação estrita (sem wildcard/userinfo/path).
    for env_name in ("RENDER_EXTERNAL_HOSTNAME", "RENDER_EXTERNAL_URL"):
        host = _host_from_url_value(os.environ.get(env_name, ""))
        if host:
            hosts.add(host)
    for item in (settings.allowed_hosts or "").split(","):
        host = _host_from_url_value(item)
        if host:
            hosts.add(host)
    if not _is_prod:
        hosts.update({"localhost", "127.0.0.1", "testserver"})
    return sorted(hosts)


# Ordem de execução dos middlewares (o último adicionado roda
# PRIMEIRO — add_middleware insere no início da pilha): o alvo é
# TrustedHost -> CORS -> rate limit -> tamanho do corpo -> router.
# Por isso os add_middleware de TrustedHost/CORS ficam DEPOIS das
# definições dos middlewares http abaixo, e não aqui em cima.
# Antes desta correção a ordem era rate limit -> CORS -> TrustedHost:
# um Host inválido consumia cota de rate limit e recebia headers
# CORS antes de ser rejeitado (o TrustedHost, que deveria ser a
# primeira barreira, rodava por último).
# Varredura 3: o teto de corpo roda DEPOIS do rate limit (dentro
# dele), não antes: o rate limit é BaseHTTPMiddleware e bombeia o
# corpo numa task separada — com o teto fora dele, a exceção de
# corpo grande nascia na task de bombeamento e o FastAPI a
# convertia em 400 genérico em vez de 413. Dentro, a exceção nasce
# na task do router e vira 413. Custo: corpo grande consome cota
# de rate limit (aceitável — é tráfego abusivo de qualquer forma).

# ---------------------------------------------------------------------------
# B2: rate limiting sem dependência nova (sliding window em memória,
# por IP do cliente). Desativável por env (RATE_LIMIT_ENABLED=false)
# para testes locais — os testes da suíte passam com ele ligado.
# ---------------------------------------------------------------------------
_RATE_LIMIT_WINDOW_SECONDS = 60.0
# /health/db NÃO é isento: sem auth e sem limite, cada chamada custa
# 1 round-trip ao PostgREST — um probe barato do banco para quem
# quiser martelar. Isentos ficam só / e /health (sem custo de DB) e
# a documentação em dev. /health/db cai no limite global (600/min/IP).
_RATE_LIMIT_EXEMPT_PATHS = {"/", "/health", "/openapi.json", "/docs"}
_RATE_LIMIT_SEARCH_PATH = "/protocols/search"
_RATE_LIMIT_WRITE_PATHS = {
    "/admin",
    "/clinics",
    "/patients",
    "/sessions",
    "/protocols",
}
# Teto do dicionário de janelas: acima dele, chaves expiradas são
# varridas (ver _rate_limit_sweep). Sem teto, 1 chave por (escopo,
# IP) visto ficava para sempre — vazamento de memória lento.
_RATE_LIMIT_MAX_KEYS = 5000

# (escopo, ip) -> timestamps (monotonic) das requisições na janela.
_rate_limit_windows: dict[tuple[str, str], list[float]] = {}
_rate_limit_lock = threading.Lock()


def _rate_limit_enabled() -> bool:
    return os.environ.get("RATE_LIMIT_ENABLED", "true").strip().lower() not in (
        "false",
        "0",
        "no",
        "off",
    )


def _rate_limit_value(scope: str, default: int) -> int:
    """Limite do escopo, com override por env (para testes)."""
    env_name = {
        "search": "RATE_LIMIT_SEARCH_PER_MIN",
        "write": "RATE_LIMIT_WRITE_PER_MIN",
        "global": "RATE_LIMIT_GLOBAL_PER_MIN",
    }[scope]
    try:
        # Teto mínimo 1: env 0/negativa fazia _rate_limit_hit
        # indexar window[0] de janela vazia (IndexError -> 503 em
        # toda requisição) em vez de limitar.
        return max(1, int(os.environ.get(env_name, str(default))))
    except ValueError:
        return default


def _rate_limit_sweep(now: float) -> None:
    """Remove chaves cujas janelas expiraram por completo.

    Chamado com o lock retido e só quando o dicionário passa do teto
    (_RATE_LIMIT_MAX_KEYS): a varredura é O(n), mas n só cresce
    com IPs distintos e cada varredura remove os expirados — o custo
    é amortizado e a memória fica limitada aos IPs ativos na janela.
    """
    stale = [
        key
        for key, window in _rate_limit_windows.items()
        if all(now - t >= _RATE_LIMIT_WINDOW_SECONDS for t in window)
    ]
    for key in stale:
        del _rate_limit_windows[key]


def _rate_limit_hit(scope: str, ip: str, limit: int, now: float) -> int | None:
    """Registra 1 requisição; retorna Retry-After (segundos) se o
    limite estourou, ou None se ainda há cota."""
    limit = max(1, limit)
    key = (scope, ip)
    with _rate_limit_lock:
        if len(_rate_limit_windows) > _RATE_LIMIT_MAX_KEYS:
            _rate_limit_sweep(now)
            if (
                len(_rate_limit_windows) > _RATE_LIMIT_MAX_KEYS
                and key not in _rate_limit_windows
            ):
                # Teto duro: com >5000 IPs ativos na janela, uma
                # chave nova não entra (senão IPs rotativos faziam
                # o dicionário crescer sem limite dentro da janela).
                return int(_RATE_LIMIT_WINDOW_SECONDS)
        window = [
            t
            for t in _rate_limit_windows.get(key, [])
            if now - t < _RATE_LIMIT_WINDOW_SECONDS
        ]
        if len(window) >= limit:
            retry_after = max(
                1,
                math.ceil(
                    _RATE_LIMIT_WINDOW_SECONDS - (now - window[0])
                ),
            )
            _rate_limit_windows[key] = window
            return retry_after
        window.append(now)
        _rate_limit_windows[key] = window
        return None


def clear_rate_limit_state() -> None:
    """Limpa as janelas do rate limiter (usado em testes)."""
    with _rate_limit_lock:
        _rate_limit_windows.clear()


def _is_write_path(method: str, path: str) -> bool:
    """Escopo de escrita do rate limit: POST/PATCH/PUT/DELETE nas
    coleções e em qualquer recurso abaixo delas (/patients/{id}),
    mais GET/HEAD de download de documento/orçamento, de logo
    (Parte 4 — leitura cara com Storage + auditoria) e de modelo
    3D (até 30 MiB de Storage + auditoria).

    Antes só o POST das coleções era limitado: PATCH/DELETE (cada um
    com 3–4 round-trips ao PostgREST + auditoria) cabiam só no
    limite global de 600/min — um cliente podia martelar PATCH
    /sessions com payloads de 200 KB sem bater no teto de escrita.
    """
    if method in ("GET", "HEAD"):
        # Parte 4: download de PDF/logo é leitura cara (Storage +
        # auditoria no download) — sem escopo próprio cabia só no
        # global de 600/min/IP. Entra no escopo de escrita. Idem o
        # download de modelo 3D (até 30 MiB por leitura).
        parts = path.split("/")
        # /clinics/{id}/documents/{doc}/download (idem budgets/models)
        if (
            len(parts) == 6
            and parts[1] == "clinics"
            and parts[3] in ("documents", "budgets", "models")
            and parts[5] == "download"
        ):
            return True
        # /clinics/{id}/logo
        return (
            len(parts) == 4 and parts[1] == "clinics" and parts[3] == "logo"
        )
    if method not in ("POST", "PATCH", "PUT", "DELETE"):
        return False
    return any(
        path == prefix or path.startswith(prefix + "/")
        for prefix in _RATE_LIMIT_WRITE_PATHS
    )


# Registrado explicitamente depois do teto de corpo (ver ordem no
# topo): @app.middleware aqui registraria ANTES dele na pilha.
async def rate_limit_middleware(request: Request, call_next):  # type: ignore[no-untyped-def]
    path = request.url.path
    if not _rate_limit_enabled() or path in _RATE_LIMIT_EXEMPT_PATHS:
        return await call_next(request)
    ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    retry_after = _rate_limit_hit(
        "global", ip, _rate_limit_value("global", 600), now
    )
    scope: str | None = None
    if retry_after is None:
        if request.method == "GET" and path == _RATE_LIMIT_SEARCH_PATH:
            scope = "search"
        elif _is_write_path(request.method, path):
            scope = "write"
        if scope is not None:
            retry_after = _rate_limit_hit(
                scope,
                ip,
                _rate_limit_value(scope, 60 if scope == "search" else 120),
                now,
            )
    if retry_after is not None:
        return JSONResponse(
            status_code=429,
            content={"detail": "Muitas requisições. Tente novamente mais tarde."},
            headers={"Retry-After": str(retry_after)},
        )
    return await call_next(request)


# ---------------------------------------------------------------------------
# Teto de corpo bruto (413 antes de parsear o JSON).
# Os schemas já limitam cada campo (ex.: content ≤ 200 KB,
# markers_3d ≤ 100 KB), mas o corpo BRUTO não tinha teto: um JSON de
# 100 MB era lido e parseado por inteiro antes de virar 422 — custo
# de CPU/memória por request, sem limite. O teto é 10 MiB, acima do
# maior corpo legítimo (snapshot do TCLE em base64 ≈ 5,6 MB; logo
# ≈ 2,8 MB; protocolo de 200 KB): folga e nenhum cliente legítimo
# é afetado.
#
# Varredura 3: o teto vale também para corpo em chunked (sem
# Content-Length). Antes, chunked contornava o teto por completo —
# um corpo de 11 MiB em chunked era lido/parseado inteiro (e o 422
# ainda ecoava o campo gigante). Agora o middleware conta os bytes
# EM STREAMING (sem bufferizar o corpo): ao passar do teto, aborta
# a leitura e responde 413. O upload de modelo (corpo bruto até
# 30 MiB, lido em streaming pelo endpoint) tem teto próprio de
# 32 MiB aqui e o teto fino de 30 MiB no endpoint.
# ---------------------------------------------------------------------------
_MAX_BODY_BYTES = 10_485_760  # 10 MiB
# Única exceção ao teto global: POST /clinics/{uuid}/models (corpo
# bruto do arquivo 3D, teto do endpoint = 30 MiB em routers/models.py)
# pode declarar até 32 MiB. Qualquer outra rota/método — inclusive
# POST em /clinics/{uuid}/models/{id} ou clinic_id não-UUID — continua
# no teto de 10 MiB.
_MAX_MODEL_BODY_BYTES = 33_554_432  # 32 MiB
_MODEL_UPLOAD_PATH = re.compile(
    r"^/clinics/"
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/models$"
)


class _BodyTooLarge(HTTPException):
    """Corpo passou do teto durante a leitura em streaming.

    Herda HTTPException de propósito: o FastAPI converte qualquer
    outra exceção durante a leitura do corpo em 400 genérico
    ("error parsing the body"), mas re-levanta HTTPException — o
    ExceptionMiddleware então responde o 413 correto.
    """

    def __init__(self) -> None:
        super().__init__(
            status_code=413, detail="Corpo da requisição muito grande."
        )


async def _send_body_too_large(send) -> None:  # type: ignore[no-untyped-def]
    body = b'{"detail":"Corpo da requisi\xc3\xa7\xc3\xa3o muito grande."}'
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class _BodySizeLimitMiddleware:
    """Teto de corpo ASGI puro: Content-Length E chunked (streaming).

    Middleware HTTP comum (BaseHTTPMiddleware) não serve aqui: ele
    não controla a leitura do corpo pelo downstream. Este envolve o
    `receive` contando bytes; quem lê o corpo (FastAPI no parse do
    JSON, endpoint de modelos no streaming) recebe _BodyTooLarge ao
    passar do teto, e a resposta vira 413 se ainda não começou.
    """

    def __init__(self, app) -> None:  # type: ignore[no-untyped-def]
        self.app = app

    async def __call__(self, scope, receive, send) -> None:  # type: ignore[no-untyped-def]
        if scope.get("type") != "http" or scope.get("method") not in (
            "POST",
            "PATCH",
            "PUT",
            "DELETE",
        ):
            await self.app(scope, receive, send)
            return
        limit = _MAX_BODY_BYTES
        if scope.get("method") == "POST" and _MODEL_UPLOAD_PATH.match(
            scope.get("path", "")
        ):
            limit = _MAX_MODEL_BODY_BYTES
        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    declared = int(value)
                except (TypeError, ValueError):
                    declared = None
                if declared is not None and declared > limit:
                    await _send_body_too_large(send)
                    return
                break

        total = 0
        response_started = False

        async def counting_receive():  # type: ignore[no-untyped-def]
            nonlocal total
            message = await receive()
            if message.get("type") == "http.request":
                total += len(message.get("body") or b"")
                if total > limit:
                    raise _BodyTooLarge()
            return message

        async def tracking_send(message) -> None:  # type: ignore[no-untyped-def]
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except _BodyTooLarge:
            if response_started:
                raise
            await _send_body_too_large(send)


app.add_middleware(_BodySizeLimitMiddleware)
app.add_middleware(BaseHTTPMiddleware, dispatch=rate_limit_middleware)


# Ordem de adição = inversa da execução (ver comentário no topo):
# TrustedHost (último adicionado) roda primeiro, depois CORS,
# depois o rate limit e por último o teto de corpo.
app.add_middleware(
    CORSMiddleware,
    # FRONTEND_URL é obrigatório em prod (config.py); em dev, o
    # default é http://localhost:3000.
    allow_origins=[settings.frontend_url or "http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # Varredura 3: sem expose_headers o navegador NÃO deixa o JS ler
    # X-Total-Count (paginação de pacientes/modelos caía no fallback)
    # nem Content-Disposition (download de PDF perdia o filename com
    # o id e usava o genérico) nem Retry-After (backoff do 429).
    expose_headers=["X-Total-Count", "Content-Disposition", "Retry-After"],
)

app.add_middleware(TrustedHostMiddleware, allowed_hosts=_allowed_hosts())


# ---------------------------------------------------------------------------
# B5: handler global — exceção não tratada vira 503 genérico, sem
# vazar detalhe interno. HTTPException mantém seu handler próprio
# (mais específico no MRO). RequestValidationError tem handler
# próprio abaixo (F1b): o padrão ecoa o `input` no corpo do 422, e
# o Starlette serializa respostas com allow_nan=False — um 422 cujo
# input contenha NaN/Infinity (ex.: markers_3d com NaN) quebrava a
# serialização da PRÓPRIA resposta de erro e o cliente recebia 500
# em vez de 422.
# ---------------------------------------------------------------------------
def _sanitize_non_finite(value: Any) -> Any:
    """Troca NaN/Infinity por None, recursivo (para o corpo do 422)."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _sanitize_non_finite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_non_finite(item) for item in value]
    return value


async def _request_validation_exception_handler(  # type: ignore[no-untyped-def]
    request: Request, exc: RequestValidationError
):
    # Varredura 3: o erro padrão do Pydantic ecoa o `input` recebido.
    # Isso devolvia CPF em texto claro no corpo do 422 (campo cpf
    # longo demais) e amplificava a resposta com o snapshot_base64
    # inteiro (6 MB de request -> 6 MB de resposta de erro). O
    # cliente só precisa de type/loc/msg; input/ctx nunca saem.
    errors = [
        {
            key: value
            for key, value in error.items()
            if key not in ("input", "ctx")
        }
        for error in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content={"detail": _sanitize_non_finite(jsonable_encoder(errors))},
    )


async def _unhandled_exception_handler(request: Request, exc: Exception):  # type: ignore[no-untyped-def]
    return JSONResponse(
        status_code=503,
        content={"detail": "Serviço temporariamente indisponível."},
    )


app.add_exception_handler(
    RequestValidationError, _request_validation_exception_handler
)
app.add_exception_handler(Exception, _unhandled_exception_handler)

app.include_router(clinics.router)
app.include_router(documents.router)
app.include_router(models.router)
app.include_router(patients.router)
app.include_router(sessions.router)
app.include_router(protocols.router)
app.include_router(subscriptions.router)
app.include_router(voice.router)


@app.get("/")
def root() -> dict[str, str]:
    return {"service": "dermavoice-backend", "notice": LEGAL_NOTICE}


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "dermavoice-backend"}


@app.get("/health/db")
def health_db() -> JSONResponse:
    """Testa a conexão com o Supabase (select leve, service_role).

    Retorna 200 só se o banco responder. Em falha, 503 genérico —
    sem expor detalhes do erro, da conexão ou das credenciais.
    """
    try:
        client = get_supabase_service()
        client.table("clinics").select("id").limit(1).execute()
    except Exception:
        return JSONResponse(
            status_code=503,
            content={"status": "error", "detail": "database unavailable"},
        )
    return JSONResponse(
        status_code=200,
        content={"status": "ok", "service": "dermavoice-backend", "db": "ok"},
    )
