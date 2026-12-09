#!/usr/bin/env python3
"""DermaVoice 3D/4D — Parte 2: módulo compartilhado Gemini + Supabase REST.

Extraído de backend/scripts/embed_seed.py (Parte 1) para reutilização:
- backend/scripts/ingest_protocol.py (ingestão de protocolos)
- backend/routers/protocols.py (busca RAG: embedding da query)

Diferença em relação ao embed_seed.py original: as funções aqui
LEVANTAM exceções (GeminiEmbedError / SupabaseRequestError) em vez
de chamar sys.exit(1) — um script CLI converte a exceção em saída
com erro, um endpoint FastAPI converte em HTTP 502/503.

Usa python-dotenv (já dependência do backend) para ler backend/.env
(B12) — sem parser manual de KEY=VALUE. Nenhuma chave é impressa no
log — só ids e contagens.
"""

from __future__ import annotations

import base64
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from dotenv import dotenv_values

MODEL = "gemini-embedding-001"
EXPECTED_DIMS = 768
GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    f"{MODEL}:embedContent"
)
GEMINI_BATCH_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    f"{MODEL}:batchEmbedContents"
)
# GARGALO (auditoria de scripts, 05/12/2026): embed_seed.py e
# ingest_protocol.py chamavam gemini_embed() 1 vez POR CHUNK — 100
# chunks = 100 HTTPS round-trips sequenciais (~0,5–1,5 s cada, só
# latência de rede + inferência). A API do Gemini aceita até 100
# textos numa única chamada batchEmbedContents (referência oficial:
# POST /v1beta/models/{model}:batchEmbedContents, corpo com `model`
# (obrigatório) + `requests[]`, a resposta traz `embeddings[]` na
# mesma ordem). GEMINI_BATCH_SIZE=50
# é metade do teto — payload menor, retry mais barato se um lote
# falhar, e folga para o limite de tokens por request. Ganho medido
# na contagem de chamadas: 100 chunks passam de 100 chamadas para 2;
# 1000 chunks, de 1000 para 20.
GEMINI_BATCH_SIZE = 50
# Timeout maior que o do embedContent unitário (60 s): um lote carrega
# até 50 textos e devolve ~50×768 floats (~350 KB de JSON); 120 s dá
# folga sem mascarar falha real (o retry continua 3x com backoff).
GEMINI_BATCH_TIMEOUT = 120


class GeminiEmbedError(Exception):
    """Falha ao gerar embedding no Gemini (rede, 4xx/5xx, dims erradas)."""


class SupabaseRequestError(Exception):
    """Falha numa chamada REST ao Supabase (PostgREST)."""

    def __init__(
        self,
        status: int,
        detail: str,
        method: str = "",
        path: str = "",
    ) -> None:
        super().__init__(f"HTTP {status} — {detail}")
        self.status = status
        self.detail = detail
        self.method = method
        self.path = path


# Teto do detalhe de erro HTTP guardado/impresso: a resposta de erro
# do PostgREST/Gemini pode ecoar valores da linha (ex.: constraint
# violation traz a chave) e não tem tamanho garantido — sem teto, um
# erro despejava o corpo inteiro no log do script.
_MAX_ERROR_DETAIL_CHARS = 500


def cap_error_detail(detail: str) -> str:
    """Trunca o detalhe de um erro HTTP para log (ver acima)."""
    if len(detail) <= _MAX_ERROR_DETAIL_CHARS:
        return detail
    return detail[:_MAX_ERROR_DETAIL_CHARS] + "… [truncado]"


# Teto de leitura do corpo de sucesso (varredura nº 4): as respostas
# esperadas são páginas de até 1000 chunks (~1,5 MB), 1 protocolo
# (≤200k chars) ou 50 embeddings (~1 MB). Sem teto, um proxy/página
# de erro gigante era lido inteiro para a RAM antes de qualquer
# validação. 16 MiB é folga ampla sem mascarar resposta quebrada.
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
# Corpo de erro: só o começo interessa (o log trunca em 500 chars).
_MAX_ERROR_BODY_BYTES = 65536


def _read_limited(resp, limit: int) -> bytes | None:
    """Lê até `limit` bytes; None se o corpo passar do teto."""
    body = resp.read(limit + 1)
    return body if len(body) <= limit else None


def _retry_delay(exc: urllib.error.HTTPError, attempt: int) -> float:
    """Espera do retry: Retry-After (429/503) com teto, senão backoff.

    Varredura nº 4: o keepalive já honrava o Retry-After; aqui o
    retry de 429 voltava em 1 s e só piorava o rate limit do
    Gemini/PostgREST. Formato HTTP-date não é parseado (cai no
    backoff exponencial, como antes).
    """
    header = exc.headers.get("Retry-After") if exc.headers else None
    try:
        return min(max(float(header), 0.0), 30.0) if header else 2 ** attempt
    except (TypeError, ValueError):
        return 2 ** attempt


def _validate_api_key(api_key: str) -> None:
    """Chave do Gemini sem espaço/controle, antes de virar header.

    Um valor colado com quebra de linha faria o http.client levantar
    InvalidHeader ecoando o valor da chave na exceção/traceback.
    """
    if not api_key or any(ord(char) <= 0x20 for char in api_key):
        raise GeminiEmbedError(
            "GEMINI_API_KEY ausente ou com espaço/controle — "
            "confira a cópia no backend/.env (sem logar o valor)."
        )


def validate_supabase_url(url: str) -> str | None:
    """Valida a SUPABASE_URL antes de mandar a service_role para ela.

    Retorna None se ok, ou a mensagem de erro. Auditoria Frente 4
    (06/12/2026): os scripts aceitavam qualquer string — um
    `http://` (sem TLS) mandava a service_role em texto claro, e uma
    URL com path/query (ex.: colada do navegador com /rest/v1 no fim)
    gerava 404 confuso. http só é aceito para localhost (Supabase
    local de desenvolvimento). Varredura nº 4: espaço/controle/barra
    invertida e porta inválida também são recusados aqui, com erro
    claro, em vez de virarem exceção do urllib/http.client no meio
    da chamada (traceback sem contexto).
    """
    if any(ord(char) <= 0x20 or char == "\\" for char in url):
        return (
            "SUPABASE_URL inválida: não pode conter espaços, "
            "controles ou barra invertida."
        )
    parsed = urllib.parse.urlparse(url)
    try:
        parsed.port  # noqa: B018 — acessa p/ validar (ValueError se inválida)
    except ValueError:
        return "SUPABASE_URL inválida: porta fora do intervalo válido."
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        return (
            "SUPABASE_URL inválida: esperado https://<ref>.supabase.co "
            "(sem path/query)."
        )
    if parsed.scheme == "http" and parsed.hostname not in (
        "localhost",
        "127.0.0.1",
        "::1",
    ):
        return (
            "SUPABASE_URL com http:// fora de localhost mandaria a "
            "chave em texto claro — use https://."
        )
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return "SUPABASE_URL não pode ter credencial, query ou fragmento."
    if parsed.path not in ("", "/"):
        return (
            "SUPABASE_URL deve ser só a origem "
            "(https://<ref>.supabase.co), sem path como /rest/v1."
        )
    return None


def check_key_role(key: str, expected_role: str) -> str | None:
    """Confere se a chave Supabase é do papel esperado, sem logá-la.

    Retorna None se ok (ou se o formato é desconhecido — formato
    futuro não pode quebrar o script), ou a mensagem de erro.
    Auditoria Frente 4 (06/12/2026): colar a anon key no lugar da
    service_role fazia o embed_seed enxergar 0 chunks (RLS) e sair
    com exit 0 ("nada a fazer") — sucesso falso. Formatos
    reconhecidos: chaves novas sb_secret_/sb_publishable_ e JWT
    legado com claim `role`. A assinatura NÃO é verificada — isto é
    só uma checagem de "colou a chave certa?", a autenticação de
    verdade é do Supabase. Varredura nº 4: JWT com role diferente de
    anon/service_role (ex.: token de usuário `authenticated` colado
    no lugar da chave) também é recusado — antes caía no "formato
    desconhecido" e passava; e chave com espaço/controle é recusada
    antes de virar header HTTP (o http.client ecoaria o valor na
    exceção de header inválido).
    """
    if any(ord(char) <= 0x20 for char in key):
        return (
            "a chave configurada contém espaço ou controle — "
            "confira a cópia no backend/.env (sem logar o valor)."
        )
    if key.startswith("sb_secret_"):
        role = "service_role"
    elif key.startswith("sb_publishable_"):
        role = "anon"
    else:
        parts = key.split(".")
        if len(parts) != 3:
            return None
        try:
            payload = parts[1] + "=" * (-len(parts[1]) % 4)
            claims = json.loads(base64.urlsafe_b64decode(payload))
        except (ValueError, UnicodeDecodeError):
            return None
        role = claims.get("role") if isinstance(claims, dict) else None
        if not isinstance(role, str) or not role:
            return None
    if role != expected_role:
        return (
            f"a chave configurada é do papel '{role}', mas este script "
            f"exige '{expected_role}' — confira se não colou a chave "
            "errada no backend/.env."
        )
    return None


def load_dotenv() -> None:
    """Carrega backend/.env; o arquivo, se existe, é autoritativo.

    B12: usa dotenv_values (python-dotenv, já dependência do backend)
    em vez do parser manual — mesmo comportamento para o caso normal
    (aspas, comentários e `export` tratados pela biblioteca).

    Varredura nº 4: antes, variável de ambiente já definida vencia o
    arquivo — uma SUPABASE_URL/service_role velha exportada no shell
    (outro projeto!) era usada em silêncio, misturada com as demais
    chaves do arquivo. Agora é o mesmo comportamento do
    keepalive.py: arquivo presente manda; sem arquivo, vale o
    ambiente (cron/CI injetando sem arquivo).
    """
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.exists():
        return
    for key, value in dotenv_values(env_path).items():
        if key and value is not None:
            os.environ[key] = value


def validate_embedding(values: object) -> list[float]:
    """Valida um embedding: 768 números finitos (B12).

    Rejeita valores não-numéricos, NaN e infinitos — um embedding
    corrompido não pode ir para o pgvector nem para a busca RAG.
    """
    if not isinstance(values, list) or len(values) != EXPECTED_DIMS:
        raise GeminiEmbedError(
            "Gemini retornou embedding com "
            f"{len(values) if isinstance(values, list) else 0} dimensões "
            f"(esperado {EXPECTED_DIMS})."
        )
    for value in values:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise GeminiEmbedError(
                "Gemini retornou embedding com valor não-numérico ou "
                "não-finito (NaN/inf) — embedding rejeitado."
            )
    return [float(v) for v in values]


def supabase_request(
    method: str,
    path: str,
    supabase_url: str,
    service_key: str,
    payload: dict | list | None = None,
    prefer: str | None = None,
) -> list | dict:
    """Uma chamada REST ao PostgREST com a service_role key.

    Args:
        prefer: valor extra para o header Prefer (ex.:
            "resolution=ignore-duplicates" para inserts idempotentes).
            O "return=representation" já vai sempre.

    Raises:
        SupabaseRequestError: em qualquer falha HTTP ou de rede.

    Retry (M6, revisão cirúrgica 05/12/2026): 429/5xx e erro de rede
    são retentados 3 vezes com backoff 1s/2s/4s, igual a
    gemini_embed() neste arquivo — um 503 transitório do PostgREST
    não deve abortar a ingestão. Atenção: o retry só é seguro
    porque os usos atuais são idempotentes (GET, PATCH com o mesmo
    payload, POST com resolution=ignore-duplicates); não usar esta
    função para POST não-idempotente sem avaliar duplicata.
    """
    if not service_key or any(ord(char) <= 0x20 for char in service_key):
        # Header inválido ecoaria a chave na exceção do http.client.
        raise SupabaseRequestError(
            0,
            "chave do Supabase ausente ou com espaço/controle — "
            "confira a cópia no backend/.env (sem logar o valor).",
            method, path,
        )
    url = supabase_url.rstrip("/") + path
    prefer_value = "return=representation"
    if prefer:
        prefer_value += f", {prefer}"
    headers = {
        "apikey": service_key,
        "Authorization": f"Bearer {service_key}",
        "Content-Type": "application/json",
        "Prefer": prefer_value,
    }
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    last_error: SupabaseRequestError | None = None
    for attempt in range(3):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = _read_limited(resp, _MAX_RESPONSE_BYTES)
            if raw is None:
                raise SupabaseRequestError(
                    0,
                    "resposta do Supabase acima do teto de leitura "
                    f"({_MAX_RESPONSE_BYTES} bytes) — recusada.",
                    method, path,
                )
            body = raw.decode("utf-8")
            return json.loads(body) if body else {}
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            # Resposta truncada/não-JSON (proxy, página de erro HTML):
            # sem isto vazava JSONDecodeError cru para o chamador.
            last_error = SupabaseRequestError(
                0, f"resposta não-JSON do Supabase: {exc}", method, path
            )
            if attempt < 2:
                time.sleep(2 ** attempt)
                continue
            raise last_error from None
        except urllib.error.HTTPError as exc:
            detail = cap_error_detail(
                exc.read(_MAX_ERROR_BODY_BYTES).decode("utf-8", errors="replace")
            )
            last_error = SupabaseRequestError(exc.code, detail, method, path)
            if exc.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(_retry_delay(exc, attempt))
                continue
            raise last_error from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            last_error = SupabaseRequestError(0, str(reason), method, path)
            if attempt < 2:
                time.sleep(2 ** attempt)
                continue
            raise last_error from None
    raise SupabaseRequestError(0, "falha desconhecida no Supabase", method, path)


def gemini_embed(text: str, api_key: str, max_retries: int = 3) -> list[float]:
    """Gera 1 embedding com retry em 429/5xx (backoff 1s, 2s, 4s).

    GARGALO corrigido em 05/12/2026 (embed_seed.py): sem retry, um 429
    de rate limit (ou um 503 transitório) no meio da ingestão abortava
    o script e deixava metade dos chunks sem embedding. Com retry,
    falhas transitórias se resolvem sozinhas; só erro persistente
    (ex.: 400, 401) levanta exceção.

    Raises:
        GeminiEmbedError: falha persistente do Gemini ou embedding com
            dimensão diferente de EXPECTED_DIMS (768).
    """
    if max_retries < 1:
        raise ValueError("max_retries deve ser >= 1")
    _validate_api_key(api_key)
    payload = {
        "model": f"models/{MODEL}",
        "content": {"parts": [{"text": text}]},
        # gemini-embedding-001 retorna 3072 dims por padrão; a coluna é
        # vector(768), então pedir 768 explicitamente.
        "outputDimensionality": EXPECTED_DIMS,
    }
    data = json.dumps(payload).encode("utf-8")
    last_error: str | None = None
    result: dict | None = None
    for attempt in range(max_retries):
        req = urllib.request.Request(
            GEMINI_URL,
            data=data,
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = _read_limited(resp, _MAX_RESPONSE_BYTES)
            if raw is None:
                raise GeminiEmbedError(
                    "resposta do Gemini acima do teto de leitura "
                    f"({_MAX_RESPONSE_BYTES} bytes) — recusada."
                )
            result = json.loads(raw.decode("utf-8"))
            break
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            last_error = f"resposta não-JSON do Gemini: {exc}"
            if attempt < max_retries - 1:
                time.sleep(2 ** attempt)
                continue
            raise GeminiEmbedError(last_error) from None
        except urllib.error.HTTPError as exc:
            detail = cap_error_detail(
                exc.read(_MAX_ERROR_BODY_BYTES).decode("utf-8", errors="replace")
            )
            last_error = f"HTTP {exc.code} — {detail}"
            if exc.code in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
                time.sleep(_retry_delay(exc, attempt))
                continue
            raise GeminiEmbedError(last_error) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = f"erro de rede — {getattr(exc, 'reason', exc)}"
            if attempt < max_retries - 1:
                time.sleep(2 ** attempt)
                continue
            raise GeminiEmbedError(last_error) from None
    if result is None:
        raise GeminiEmbedError(last_error or "falha desconhecida no Gemini")
    embedding = result.get("embedding") if isinstance(result, dict) else None
    values = embedding.get("values") if isinstance(embedding, dict) else None
    # B12: dimensão + valores finitos (validate_embedding rejeita
    # não-números, NaN e inf).
    return validate_embedding(values)


def gemini_embed_batch(
    texts: list[str], api_key: str, max_retries: int = 3
) -> list[list[float]]:
    """Gera N embeddings numa única chamada batchEmbedContents.

    Um lote de até GEMINI_BATCH_SIZE textos por request (a API aceita
    até 100; 50 é o teto interno, conservador). A resposta traz
    `embeddings[]` na mesma ordem dos `requests[]` — a ordem é
    verificada aqui (len tem que bater com len(texts)), e cada vetor
    passa pela mesma validação de 768 dims finitos de gemini_embed().

    Retry idêntico ao unitário (429/5xx/rede, backoff 1s/2s, 3
    tentativas): o lote é atômico — se falhar, nada dele é devolvido
    e o chamador reexecuta o lote inteiro. Isso é seguro porque
    embedding não tem efeito colateral (só custo de API) e os
    chamadores são idempotentes (só gravam o que ainda está NULL /
    só inserem o que ainda não existe). Pior caso por lote: 3×120 s
    de timeout + 3 s de backoff ≈ 363 s — mas um lote cobre 50
    chunks; o equivalente unitário seriam 50×183 s ≈ 2,5 h no mesmo
    cenário de lentidão sistemática.

    Raises:
        GeminiEmbedError: falha persistente, resposta sem embeddings
            ou com contagem diferente do pedido, ou vetor inválido.
        ValueError: lista vazia ou maior que GEMINI_BATCH_SIZE
            (o chamador deve fatiar; falhar aqui é bug do chamador,
            não erro transitório).
    """
    if max_retries < 1:
        raise ValueError("max_retries deve ser >= 1")
    _validate_api_key(api_key)
    if not texts:
        raise ValueError("gemini_embed_batch: lista de textos vazia.")
    if len(texts) > GEMINI_BATCH_SIZE:
        raise ValueError(
            "gemini_embed_batch: lote com "
            f"{len(texts)} textos excede GEMINI_BATCH_SIZE="
            f"{GEMINI_BATCH_SIZE} — fatie antes de chamar."
        )
    payload = {
        # Doc oficial (BatchEmbedContentsRequest): `model` é campo
        # OBRIGATÓRIO no nível superior do corpo — além de estar no
        # path (:batchEmbedContents) — e o `model` de cada request
        # tem que ser igual a ele. O embed unitário (gemini_embed)
        # já envia `model` no corpo; o batch estava sem ele.
        "model": f"models/{MODEL}",
        "requests": [
            {
                "model": f"models/{MODEL}",
                "content": {"parts": [{"text": text}]},
                "outputDimensionality": EXPECTED_DIMS,
            }
            for text in texts
        ]
    }
    data = json.dumps(payload).encode("utf-8")
    last_error: str | None = None
    result: dict | None = None
    for attempt in range(max_retries):
        req = urllib.request.Request(
            GEMINI_BATCH_URL,
            data=data,
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=GEMINI_BATCH_TIMEOUT) as resp:
                raw = _read_limited(resp, _MAX_RESPONSE_BYTES)
            if raw is None:
                raise GeminiEmbedError(
                    "resposta do Gemini acima do teto de leitura "
                    f"({_MAX_RESPONSE_BYTES} bytes) — recusada."
                )
            result = json.loads(raw.decode("utf-8"))
            break
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            last_error = f"resposta não-JSON do Gemini: {exc}"
            if attempt < max_retries - 1:
                time.sleep(2 ** attempt)
                continue
            raise GeminiEmbedError(last_error) from None
        except urllib.error.HTTPError as exc:
            detail = cap_error_detail(
                exc.read(_MAX_ERROR_BODY_BYTES).decode("utf-8", errors="replace")
            )
            last_error = f"HTTP {exc.code} — {detail}"
            if exc.code in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
                time.sleep(_retry_delay(exc, attempt))
                continue
            raise GeminiEmbedError(last_error) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = f"erro de rede — {getattr(exc, 'reason', exc)}"
            if attempt < max_retries - 1:
                time.sleep(2 ** attempt)
                continue
            raise GeminiEmbedError(last_error) from None
    if result is None:
        raise GeminiEmbedError(last_error or "falha desconhecida no Gemini")
    embeddings = result.get("embeddings") if isinstance(result, dict) else None
    if not isinstance(embeddings, list) or len(embeddings) != len(texts):
        raise GeminiEmbedError(
            "Gemini batchEmbedContents retornou "
            f"{len(embeddings) if isinstance(embeddings, list) else 0} "
            f"embeddings para {len(texts)} textos pedidos — lote "
            "rejeitado (nada dele foi gravado; reexecute)."
        )
    return [
        # Item fora do formato (ex.: null no lugar do objeto) não
        # tem `.get("values")` — vira None e a validação rejeita o
        # lote com GeminiEmbedError, em vez de vazar AttributeError.
        validate_embedding(item.get("values") if isinstance(item, dict) else None)
        for item in embeddings
    ]
