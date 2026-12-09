"""DermaVoice 3D/4D — Parte 1: clientes Supabase (supabase-py).

Dois clientes, criados sob demanda (nunca em import time, para não
quebrar a importação do app quando uma env estiver faltando):
- get_supabase_anon(): cliente com a anon key (respeita o RLS).
- get_supabase_service(): cliente com a service_role key (bypassa o RLS;
  uso exclusivo do backend, nunca expor no frontend).

Se a variável de ambiente correspondente faltar, cada função levanta
ValueError com mensagem clara — sem expor valores de chaves.

Nota sobre proxy (2026-12-05): o supabase-py cria clientes httpx que
leem as variáveis de proxy do ambiente. O `no_proxy` deste sandbox
contém entradas IPv6 entre colchetes (`[::1]`, `[fd8b:...]`) que o
httpx não consegue interpretar como padrão de URL e a criação do
cliente falha com `httpx.InvalidURL`. Por isso, o cliente httpx é
construído com `trust_env=False` e o proxy é passado explicitamente
(a partir de HTTPS_PROXY/https_proxy, quando existir). Sem variável de
proxy no ambiente (ex.: no PC do desenvolvedor), a conexão é direta.
"""

from __future__ import annotations

import os
from functools import lru_cache

import httpx
from supabase import Client, create_client
from supabase.lib.client_options import SyncClientOptions

from config import get_settings


def _require_env(name: str, value: str | None) -> str:
    if not value:
        raise ValueError(
            f"Variável de ambiente {name} não definida. "
            "Copie backend/.env.example para backend/.env e preencha o valor."
        )
    return value


def _build_http_client() -> httpx.Client:
    """httpx.Client com proxy explícito (sem ler no_proxy do ambiente).

    Ver nota no docstring do módulo: o no_proxy do sandbox quebra a
    leitura automática de proxy do httpx.

    Verificação TLS: o httpx usa o bundle do certifi por padrão e ignora
    SSL_CERT_FILE; neste sandbox o proxy de egresso faz interceptação TLS
    com CA própria (SSL_CERT_FILE aponta para o bundle). Quando a variável
    existir e o arquivo existir, ele é usado como bundle de verificação;
    fora do sandbox (sem a variável), vale o padrão do httpx.
    """
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    ca_bundle = os.environ.get("SSL_CERT_FILE")
    verify: str | bool = (
        ca_bundle if ca_bundle and os.path.exists(ca_bundle) else True
    )
    return httpx.Client(
        proxy=proxy or None, trust_env=False, timeout=30.0, verify=verify
    )


def _build_client(url: str, key: str) -> Client:
    return create_client(
        url,
        key,
        options=SyncClientOptions(httpx_client=_build_http_client()),
    )


@lru_cache(maxsize=1)
def get_supabase_anon() -> Client:
    """Cliente Supabase com a anon key (respeita o RLS)."""
    settings = get_settings()
    url = _require_env("SUPABASE_URL", settings.supabase_url)
    key = _require_env("SUPABASE_ANON_KEY", settings.supabase_anon_key)
    return _build_client(url, key)


@lru_cache(maxsize=1)
def get_supabase_service() -> Client:
    """Cliente Supabase com a service_role key (bypassa o RLS).

    Uso exclusivo do backend (ex.: /health/db, escrita de audit_logs,
    hash/busca de CPF). Nunca usar no frontend.
    """
    settings = get_settings()
    url = _require_env("SUPABASE_URL", settings.supabase_url)
    key = _require_env(
        "SUPABASE_SERVICE_ROLE_KEY", settings.supabase_service_role_key
    )
    return _build_client(url, key)
