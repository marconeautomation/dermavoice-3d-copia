"""DermaVoice 3D/4D — Parte 2: endpoints de protocolos clínicos e busca RAG.

- POST /protocols: clinic_id OBRIGATÓRIO e não-nulo. Protocolos
  globais NUNCA são criados via API (só service_role/SQL Editor, por
  decisão v1.6 do RLS) — clinic_id null/missing vira HTTP 400.
  O protocolo nasce SEM chunks: a resposta traz
  `reingest_required: true` — rode `ingest_protocol.py --protocol-id`
  para gerar os chunks com embeddings (A2).
- GET /protocols: leitura da clínica + base global numa única query
  PostgREST (`.or_("clinic_id.is.null,clinic_id.eq.<id>")`, M5).
- PATCH/DELETE: só protocolo da própria clínica — clinic_id NULL
  (global) vira 403. Se o PATCH mudar o `content`, os chunks antigos
  são apagados (estariam desatualizados) e a resposta traz
  `reingest_required: true` (A2).
- GET /protocols/search: embedding da query com Gemini
  (gemini-embedding-001, 768 dims) + RPC match_clinical_protocols.
  Sem GEMINI_API_KEY, 503 com mensagem clara. O threshold padrão é
  0.70 e NUNCA é baixado automaticamente.
"""

from __future__ import annotations

import hashlib
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from config import get_settings
from deps import get_current_user
from routers.common import (
    audit_or_503,
    audit_or_cleanup,
    fetch_row,
    require_membership,
    require_membership_or_404,
    service,
    to_jsonable,
)
from routers.schemas import ProtocolCreate, ProtocolUpdate, SearchHit
from scripts.gemini_embed import EXPECTED_DIMS, GeminiEmbedError, gemini_embed

router = APIRouter(prefix="/protocols", tags=["protocols"])

_WRITE_ROLES = ("owner", "admin", "professional")
_DELETE_ROLES = ("owner", "admin")
DEFAULT_THRESHOLD = 0.70

# Cache de embeddings de consulta: a mesma pergunta não deve pagar
# 1 chamada ao Gemini por request. Chave = SHA-256 do texto
# normalizado; TTL 1 h; máx. 200 entradas.
_EMBED_CACHE_TTL_SECONDS = 3600.0
_EMBED_CACHE_MAX_ENTRIES = 200
_embed_cache: dict[str, tuple[list[float], float]] = {}
_embed_cache_lock = threading.Lock()


def clear_embed_cache() -> None:
    """Limpa o cache de embeddings (usado em testes)."""
    with _embed_cache_lock:
        _embed_cache.clear()


def _cached_embed(query: str, api_key: str) -> list[float]:
    key = hashlib.sha256(query.strip().lower().encode("utf-8")).hexdigest()
    now = time.monotonic()
    with _embed_cache_lock:
        entry = _embed_cache.get(key)
        if entry is not None and now < entry[1]:
            return entry[0]
    # Gargalo (auditoria 05/12/2026): gemini_embed() tem timeout de
    # 60 s por tentativa e até 3 tentativas com backoff — no pior caso
    # ~183 s bloqueando 1 thread do pool do uvicorn (40 threads por
    # padrão) dentro de um endpoint síncrono. O teto de 60 s do
    # executor em search_protocols() limita o que o CLIENTE espera
    # (60 s + RPC); a thread do executor pode ficar ocupada até
    # ~183 s no pior caso, mas são só 4 workers e o cache de 1 h
    # absorve as perguntas repetidas. Não se reduz max_retries aqui:
    # os testes mockam gemini_embed(text, key) com 2 argumentos.
    embedding = gemini_embed(query, api_key)
    with _embed_cache_lock:
        if len(_embed_cache) >= _EMBED_CACHE_MAX_ENTRIES:
            oldest = min(_embed_cache, key=lambda k: _embed_cache[k][1])
            del _embed_cache[oldest]
        # TTL a partir da CONCLUSÃO: a chamada pode levar dezenas
        # de segundos e não deve comer o TTL do cache.
        _embed_cache[key] = (
            embedding,
            time.monotonic() + _EMBED_CACHE_TTL_SECONDS,
        )
    return embedding


# Executor dedicado ao embedding do RAG: no máximo 4 chamadas ao
# Gemini em voo; cada uma com teto de 60 s (ver search_protocols).
# Sem ele, um Gemini lento/stallado segurava a thread do endpoint
# por até ~183 s (3 tentativas × 60 s + backoff) e 40 buscas
# simultâneas esgotavam o threadpool do uvicorn, travando TODOS os
# endpoints. Com o teto, o pior caso por busca é 60 s + RPC (30 s)
# e o cliente recebe 502 em vez de ficar pendurado; a thread
# abandonada pode ainda terminar e aquecer o cache (inofensivo).
_EMBED_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="rag-embed")
_EMBED_TIMEOUT_SECONDS = 60.0

# Teto de buscas RAG em voo + enfileiradas: o ThreadPoolExecutor
# tem fila ILIMITADA — uma rajada de buscas distintas enfileirava
# futuros sem fim, e cada handler só desistia após 60 s (502) sem
# cancelar o futuro: o trabalho enfileirado continuava e chamava o
# Gemini para clientes que já tinham recebido o 502 (custo de API +
# quota queimados à toa). O semáforo (4 workers + 4 enfileirados)
# falha rápido com 503 quando o pipeline está saturado, e o
# cancel() no timeout descarta o futuro que ainda não começou.
_EMBED_MAX_IN_FLIGHT = 8
_EMBED_SEMAPHORE = threading.BoundedSemaphore(_EMBED_MAX_IN_FLIGHT)


@router.post("", status_code=status.HTTP_201_CREATED)
def create_protocol(
    body: ProtocolCreate, user_id: str = Depends(get_current_user)
) -> dict[str, Any]:
    if body.clinic_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="clinic_id é obrigatório: protocolos globais não podem "
            "ser criados via API (só via service_role/SQL Editor).",
        )
    client = service()
    require_membership(client, body.clinic_id, user_id, _WRITE_ROLES, write=True)
    payload: dict[str, Any] = {
        "clinic_id": str(body.clinic_id),
        "title": body.title,
        "area": body.area,
        "source_ref": body.source_ref,
        "content": body.content,
    }
    try:
        response = client.table("clinical_protocols").insert(payload).execute()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao criar protocolo.",
        ) from exc
    rows = getattr(response, "data", None) or []
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao criar protocolo.",
        )
    protocol = rows[0]
    audit_or_cleanup(
        client, "clinical_protocols", protocol["id"],
        body.clinic_id, user_id, "protocol.create", "clinical_protocols", protocol["id"],
    )
    # A2: o protocolo nasce sem chunks — a ingestão
    # (ingest_protocol.py --protocol-id) ainda precisa rodar.
    return to_jsonable({**protocol, "reingest_required": True})


@router.get("")
def list_protocols(
    response: Response,
    clinic_id: UUID = Query(...),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=10000),
    user_id: str = Depends(get_current_user),
) -> list[dict[str, Any]]:
    client = service()
    require_membership(client, clinic_id, user_id)
    # M5: uma única query — próprios + globais num só .or_() e um
    # só .range(). Antes eram duas consultas (próprios e globais)
    # com range aplicado em cada uma (o limite total podia dobrar).
    # B3: a listagem NÃO devolve `content` integral (só metadados) —
    # o detalhe por id (ainda não existe nesta Parte 2) pode mantê-lo.
    # X-Total-Count: count="exact" devolve o total na MESMA query
    # (PostgREST calcula o COUNT(*) junto com a página) para o
    # cliente saber quantas páginas existem sem mudar o corpo.
    try:
        result = (
            client.table("clinical_protocols")
            .select(
                "id,clinic_id,title,area,source_ref,created_at,updated_at",
                count="exact",
            )
            .or_(f"clinic_id.is.null,clinic_id.eq.{clinic_id}")
            .order("created_at", desc=True)
            # id como desempate (paginação estável, idem pacientes).
            .order("id", desc=True)
            .range(offset, offset + limit - 1)
            .execute()
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao listar protocolos.",
        ) from exc
    rows = getattr(result, "data", None) or []
    total = getattr(result, "count", None)
    if total is not None:
        response.headers["X-Total-Count"] = str(total)
    return to_jsonable(
        [
            {key: value for key, value in row.items() if key != "content"}
            for row in rows
        ]
    )


class RagSearchError(Exception):
    """Falha da busca RAG com o status HTTP equivalente.

    O endpoint HTTP traduz para HTTPException(status_code, detail)
    sem mudar o comportamento; a tool de voz (Parte 3) traduz para
    um erro estruturado genérico, sem expor `detail` ao modelo.
    """

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def search_clinical_protocols(
    client,
    *,
    clinic_id: UUID | str,
    query: str,
    threshold: float = DEFAULT_THRESHOLD,
    limit: int = 5,
    area: str | None = None,
) -> list[dict[str, Any]]:
    """Busca RAG reutilizável (HTTP GET /protocols/search e voz).

    Mesmo caminho de sempre: cache de embedding (TTL 1 h), semáforo
    F5 (8 em voo/enfileiradas, 503 imediato na saturação), executor
    dedicado com teto de 60 s e RPC match_clinical_protocols. O
    threshold tem PISO de 0.70 aqui dentro também (defesa em
    profundidade: nenhum chamador — cliente HTTP ou modelo de IA —
    consegue afrouxar o critério). A pertinência à clínica é
    responsabilidade do chamador (o endpoint HTTP e o handshake de
    voz já a verificaram); a RPC roda com service_role.

    Raises:
        RagSearchError: 503 sem GEMINI_API_KEY / saturação / falha
            da RPC; 502 em falha ou dimensão errada do embedding.
    """
    # Piso/teto do threshold (ver docstring): nunca abaixo de 0.70.
    threshold = min(max(float(threshold), DEFAULT_THRESHOLD), 1.0)
    # Defesas internas (nenhum chamador afrouxa): limit limitado e
    # consulta vazia/gigante barrada antes de pagar embedding.
    limit = min(max(int(limit), 1), 20)
    if not query.strip() or len(query) > 500:
        raise RagSearchError(
            status.HTTP_400_BAD_REQUEST, "Consulta de busca inválida."
        )
    if area not in (None, "odonto", "hof"):
        raise RagSearchError(
            status.HTTP_400_BAD_REQUEST, "Área de protocolo inválida."
        )
    api_key = get_settings().gemini_api_key
    if not api_key:
        raise RagSearchError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Busca RAG indisponível: GEMINI_API_KEY não configurada "
            "no backend.",
        )
    if not _EMBED_SEMAPHORE.acquire(blocking=False):
        raise RagSearchError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Busca temporariamente sobrecarregada. Tente novamente.",
        )
    try:
        future = _EMBED_EXECUTOR.submit(_cached_embed, query, api_key)
    except Exception:
        _EMBED_SEMAPHORE.release()
        raise RagSearchError(
            status.HTTP_502_BAD_GATEWAY,
            "Falha ao gerar o embedding da consulta no Gemini.",
        ) from None
    # Libera o slot quando o futuro termina (ou é cancelado).
    future.add_done_callback(lambda _: _EMBED_SEMAPHORE.release())
    try:
        embedding = future.result(timeout=_EMBED_TIMEOUT_SECONDS)
    except FuturesTimeoutError:
        # Descarta o trabalho enfileirado que ainda não começou —
        # sem isto, o Gemini era chamado para um cliente que já
        # recebeu 502.
        future.cancel()
        raise RagSearchError(
            status.HTTP_502_BAD_GATEWAY,
            "Falha ao gerar o embedding da consulta no Gemini.",
        ) from None
    except GeminiEmbedError:
        raise RagSearchError(
            status.HTTP_502_BAD_GATEWAY,
            "Falha ao gerar o embedding da consulta no Gemini.",
        ) from None
    except Exception:
        # Qualquer outra falha do caminho de embedding também é 502
        # genérico (antes vazava como exceção crua p/ o handler
        # global / p/ a tool de voz traduzir).
        raise RagSearchError(
            status.HTTP_502_BAD_GATEWAY,
            "Falha ao gerar o embedding da consulta no Gemini.",
        ) from None
    if not isinstance(embedding, list) or len(embedding) != EXPECTED_DIMS:
        raise RagSearchError(
            status.HTTP_502_BAD_GATEWAY,
            "Embedding da consulta com dimensão inesperada.",
        )
    # pgvector aceita o vetor como string "[v1, v2, ...]" via PostgREST.
    vector_literal = "[" + ",".join(repr(v) for v in embedding) + "]"
    params: dict[str, Any] = {
        "p_clinic_id": str(clinic_id),
        "p_query_embedding": vector_literal,
        "p_match_threshold": threshold,
        "p_match_count": limit,
    }
    # p_area só entra quando informado: o caminho HTTP continua
    # enviando exatamente os mesmos parâmetros de antes (a RPC usa
    # o default NULL = todas as áreas); a tool de voz pode filtrar.
    if area is not None:
        params["p_area"] = area
    try:
        response = client.rpc("match_clinical_protocols", params).execute()
    except Exception:
        raise RagSearchError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Falha na busca de protocolos.",
        ) from None
    # B5: a construção de SearchHit (chaves ausentes / tipos inválidos
    # no retorno da RPC) vira 503 genérico, nunca 500.
    def _similarity(value: Any) -> float:
        result = float(value)
        if not math.isfinite(result):
            raise ValueError("similaridade não finita")
        # Cosseno em [-1, 1]; erro de ponto flutuante da RPC pode
        # devolver 1.0000001 — limita em vez de derrubar a busca.
        return min(max(result, -1.0), 1.0)

    try:
        hits = [
            SearchHit(
                protocol_id=hit["protocol_id"],
                chunk_id=hit["chunk_id"],
                title=hit["title"],
                source_ref=hit.get("source_ref"),
                content=hit["content"],
                similarity=_similarity(hit["similarity"]),
            ).model_dump(mode="json")
            for hit in (getattr(response, "data", None) or [])
        ]
    except Exception:
        raise RagSearchError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Falha na busca de protocolos.",
        ) from None
    return hits


@router.get("/search")
def search_protocols(
    q: str = Query(..., min_length=1, max_length=500),
    clinic_id: UUID = Query(...),
    # O threshold NUNCA pode ser abaixado (auditoria de comunicação,
    # 05/12/2026): antes o cliente podia passar threshold=0.0 e receber
    # chunks de similaridade ~0. O piso é 0.70 — sem resultado, a busca
    # retorna vazio, não afrouxa o critério.
    threshold: float = Query(default=DEFAULT_THRESHOLD, ge=0.70, le=1.0),
    limit: int = Query(default=5, ge=1, le=20),
    user_id: str = Depends(get_current_user),
) -> list[dict[str, Any]]:
    # B3: `q` só com espaços vira 422 (min_length=1 aceita "   ").
    if not q.strip():
        raise HTTPException(
            status_code=422,
            detail="A consulta de busca não pode estar vazia.",
        )
    client = service()
    require_membership(client, clinic_id, user_id)
    try:
        return search_clinical_protocols(
            client,
            clinic_id=clinic_id,
            query=q,
            threshold=threshold,
            limit=limit,
        )
    except RagSearchError as exc:
        raise HTTPException(
            status_code=exc.status_code, detail=exc.detail
        ) from None


def _get_own_protocol_or_403(client, protocol_id: UUID) -> dict[str, Any]:
    """Protocolo da própria clínica, ou 403 (global) / 404 (inexistente).

    Select só id/clinic_id: PATCH/DELETE não precisam do `content`
    (até 200 KB) — antes cada um baixava o protocolo inteiro.
    """
    protocol = fetch_row(
        client, "clinical_protocols", "id,clinic_id", id=str(protocol_id)
    )
    if protocol is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Protocolo não encontrado.",
        )
    if protocol.get("clinic_id") is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Protocolos globais não podem ser alterados via API.",
        )
    return protocol


@router.patch("/{protocol_id}")
def update_protocol(
    protocol_id: UUID,
    body: ProtocolUpdate,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    client = service()
    protocol = _get_own_protocol_or_403(client, protocol_id)
    require_membership_or_404(client, protocol["clinic_id"], user_id, _WRITE_ROLES, write=True)
    updates = {
        key: to_jsonable(value)
        for key, value in body.model_dump(exclude_unset=True).items()
    }
    # Null explícito só limpa `source_ref` (única coluna nullable);
    # title/area/content são NOT NULL — null neles vira 400, não 500.
    for field in ("title", "area", "content"):
        if field in updates and updates[field] is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{field} não pode ser vazio.",
            )
    if not updates:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nenhum campo para atualizar.",
        )
    # Qualquer `content` explícito no PATCH invalida os chunks —
    # mesmo que seja igual ao conteúdo atual. Comparar com o
    # conteúdo antigo quebrava o retry após falha transitória ao
    # apagar os chunks: o 1º PATCH atualizava o protocolo e falhava
    # no delete (503, chunks VELHOS mantidos); o retry via o conteúdo
    # já igual, pulava o delete e devolvia reingest_required=False —
    # o RAG passava a servir o texto velho sem nenhum sinal de
    # reingestão. Apagar de novo no retry é idempotente (não há
    # chunks válidos a preservar: se o delete anterior funcionou, não
    # há nada para apagar) e mantém o PATCH em 5 chamadas.
    content_changed = "content" in updates
    try:
        response = (
            client.table("clinical_protocols")
            .update(updates)
            .eq("id", str(protocol_id))
            .execute()
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao atualizar protocolo.",
        ) from exc
    rows = getattr(response, "data", None) or []
    if not rows:
        # Apagado entre a leitura e o update (corrida).
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Protocolo não encontrado.",
        )
    if content_changed:
        # A2: o conteúdo mudou e os chunks antigos ficaram
        # desatualizados (a busca RAG usaria texto velho). Apaga os
        # chunks e sinaliza que a ingestão precisa rodar de novo.
        try:
            client.table("protocol_chunks").delete().eq(
                "protocol_id", str(protocol_id)
            ).execute()
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Protocolo atualizado, mas falha ao invalidar os chunks antigos.",
            ) from exc
        # Gargalo (auditoria 05/12/2026): com content_changed, a
        # resposta já é reingest_required=True — a consulta de
        # existência de chunks abaixo era 1 round-trip redundante
        # (o PATCH com troca de conteúdo fazia 6 chamadas ao
        # PostgREST). Ela só é necessária quando o conteúdo NÃO
        # mudou (caso B1: retry após falha de auditoria).
        reingest_required = True
    else:
        # B1: `reingest_required` deriva do estado REAL, não só do
        # `content_changed` deste request: se o protocolo não tem nenhum
        # chunk (ex.: criado via POST e nunca ingerido, ou PATCH anterior
        # cuja auditoria falhou e foi retentado), a reingestão continua
        # necessária — um retry após falha de auditoria não pode afirmar
        # falsamente que não precisa reingerir.
        try:
            chunks_response = (
                client.table("protocol_chunks")
                .select("id")
                .eq("protocol_id", str(protocol_id))
                .limit(1)
                .execute()
            )
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Falha ao verificar os chunks do protocolo.",
            ) from exc
        has_chunks = bool(getattr(chunks_response, "data", None))
        reingest_required = not has_chunks
    audit_or_503(
        protocol["clinic_id"],
        user_id,
        "protocol.update",
        "clinical_protocols",
        protocol_id,
    )
    return to_jsonable({**rows[0], "reingest_required": reingest_required})


@router.delete("/{protocol_id}")
def delete_protocol(
    protocol_id: UUID, user_id: str = Depends(get_current_user)
) -> dict[str, bool]:
    client = service()
    protocol = _get_own_protocol_or_403(client, protocol_id)
    require_membership_or_404(client, protocol["clinic_id"], user_id, _DELETE_ROLES, write=True)
    try:
        response = (
            client.table("clinical_protocols")
            .delete()
            .eq("id", str(protocol_id))
            .execute()
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao apagar protocolo.",
        ) from exc
    if not (getattr(response, "data", None) or []):
        # Já apagado em corrida: 404 (convenção de retry do DELETE)
        # e NENHUMA auditoria de um delete que não aconteceu aqui.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Protocolo não encontrado.",
        )
    audit_or_503(
        protocol["clinic_id"],
        user_id,
        "protocol.delete",
        "clinical_protocols",
        protocol_id,
    )
    return {"deleted": True}
