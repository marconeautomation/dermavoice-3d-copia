"""DermaVoice 3D/4D — Parte 2: helpers compartilhados dos routers.

Verificação de pertinência (decisão de design):
- TODAS as mutações/leituras usam o cliente service_role, que bypassa
  o RLS — por isso a pertinência é verificada NO BACKEND, antes de
  qualquer acesso: consulta-se `clinic_members` (service_role) com
  clinic_id + user_id e exige-se o papel necessário. Nunca se confia
  só no clinic_id enviado pelo cliente.
- O RLS continua ativo como segunda camada (defesa em profundidade)
  para acessos via PostgREST com JWT de usuário; o backend não
  depende dele, mas também não o enfraquece.

Auditoria: `audit_or_503()` chama log_action() após cada mutação com
sucesso. Se a auditoria falhar, o endpoint responde 503 — a mutação
já aconteceu, mas o cliente recebe erro explícito em vez de um
sucesso silencioso sem trilha de auditoria (a retentativa do cliente
é preferível a uma mutação não auditada).

GARGALOS corrigidos na auditoria da Parte 2 (05/12/2026):
- `require_membership()` fazia 1 round-trip ao Supabase por request
  (além do auth): agora o papel é cacheado em memória (TTL 120 s,
  máx. 1000 entradas) — troca de papel leva até 120 s para ser vista,
  preço aceitável para economizar ~80–150 ms por request.
- Mutação sem auditoria + retentativa do cliente duplicava o recurso:
  `audit_or_cleanup()` apaga a linha criada quando a auditoria falha,
  então a retentativa não duplica (a 503 volta a ser segura para retry).
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime
from typing import Any
from uuid import UUID

from fastapi import HTTPException, status

import subscription
import supabase_client
from utils.audit import log_action

# B1 (revisão de segurança 05/12/2026): dead-letter de auditoria.
# Quando log_action() falha, a mutação já aconteceu e o cliente recebe
# 503 — sem este log, a tentativa de auditoria se perdia em silêncio.
# O logger registra SÓ identificadores (clinic_id/user_id/action/
# resource_type/resource_id): NUNCA CPF, nome, token ou Authorization.
audit_logger = logging.getLogger("dermavoice.audit")

_MEMBER_CACHE_TTL_SECONDS = 120.0
_MEMBER_CACHE_MAX_ENTRIES = 1000

# (user_id, clinic_id) -> (role ou None, expira_em_monotonic, gravado_em)
_member_cache: dict[tuple[str, str], tuple[str | None, float, float]] = {}
_member_cache_lock = threading.Lock()


def _member_cache_get(user_id: str, clinic_id: str) -> str | None | object:
    """None em cache é válido (não-membro); _MISS = sem entrada."""
    now = time.monotonic()
    with _member_cache_lock:
        entry = _member_cache.get((user_id, str(clinic_id)))
        if entry is None:
            return _MISS
        role, expires_at, _stored_at = entry
        if now >= expires_at:
            del _member_cache[(user_id, str(clinic_id))]
            return _MISS
        return role


class _Miss:
    pass


_MISS = _Miss()


def _member_cache_put(
    user_id: str,
    clinic_id: str,
    role: str | None,
    queried_at: float | None = None,
) -> None:
    now = time.monotonic()
    with _member_cache_lock:
        existing = _member_cache.get((user_id, str(clinic_id)))
        if (
            existing is not None
            and queried_at is not None
            and existing[2] > queried_at
        ):
            # Varredura 3 (corrida): esta consulta COMEÇOU antes de
            # outra já ter gravado um papel mais novo (ex.: a
            # revogação vista pela voz/documentos). Gravar agora
            # ressuscitaria o papel antigo por até 120 s.
            return
        if (
            len(_member_cache) >= _MEMBER_CACHE_MAX_ENTRIES
            and existing is None
        ):
            oldest = min(_member_cache, key=lambda k: _member_cache[k][1])
            del _member_cache[oldest]
        _member_cache[(user_id, str(clinic_id))] = (
            role,
            now + _MEMBER_CACHE_TTL_SECONDS,
            now,
        )


def clear_member_cache() -> None:
    """Limpa o cache de papéis (usado em testes)."""
    with _member_cache_lock:
        _member_cache.clear()


def service():
    """Cliente Supabase service_role (bypassa o RLS; uso só no backend).

    Falha de configuração (env ausente) vira 503 (A4), nunca 500:
    o get_supabase_service() levanta ValueError quando a env falta,
    e os routers chamam service() fora dos try/except das operações.
    """
    try:
        return supabase_client.get_supabase_service()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Serviço de banco indisponível.",
        ) from exc


def _query_member_role(client, clinic_id: str | UUID, user_id: str) -> str | None:
    """Consulta o papel direto no banco e atualiza o cache.

    Resposta em formato inesperado (não-lista / linha não-dict)
    vira 503 genérico (A4), nunca AttributeError/500.
    """
    queried_at = time.monotonic()
    try:
        response = (
            client.table("clinic_members")
            .select("role")
            .eq("clinic_id", str(clinic_id))
            .eq("user_id", user_id)
            .limit(1)
            .execute()
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao verificar a pertinência na clínica.",
        ) from exc
    rows = getattr(response, "data", None) or []
    if not isinstance(rows, list) or (rows and not isinstance(rows[0], dict)):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao verificar a pertinência na clínica.",
        )
    role = rows[0].get("role") if rows else None
    if role is not None and not isinstance(role, str):
        role = None
    _member_cache_put(user_id, str(clinic_id), role, queried_at=queried_at)
    return role


def get_member_role(client, clinic_id: str | UUID, user_id: str) -> str | None:
    """Papel do usuário na clínica, ou None se não for membro.

    Cache em memória (TTL 120 s): o papel muda raramente e cada
    request faria 1 round-trip a mais sem ele.
    Falha do PostgREST vira 503 (A4) — nunca 500.
    """
    cached = _member_cache_get(user_id, str(clinic_id))
    if cached is not _MISS:
        return cached  # type: ignore[return-value]
    return _query_member_role(client, clinic_id, user_id)


def get_member_role_fresh(
    client, clinic_id: str | UUID, user_id: str
) -> str | None:
    """Papel atual direto no banco, SEM o cache de 120 s.

    Para operações sensíveis/destrutivas e sessões longas (voz,
    documentos/download, logo, delete de sessão): um membro
    revogado/rebaixado não pode agir com o papel cacheado. O
    resultado atualiza o cache, então leituras seguintes também
    enxergam a revogação.
    """
    return _query_member_role(client, clinic_id, user_id)


def require_membership(
    client,
    clinic_id: str | UUID,
    user_id: str,
    roles: tuple[str, ...] | None = None,
    *,
    write: bool = False,
) -> str:
    """Exige que o usuário seja membro da clínica (e tenha o papel).

    write=True (comercialização): depois de pertinência/papel,
    exige assinatura que permita escrita — clínica suspensa
    (somente leitura) recebe 402 subscription_suspended. A ordem
    importa: não-membro/papel insuficiente respondem antes e não
    aprendem o estado da assinatura.

    Raises:
        HTTPException 403: não-membro, ou membro sem o papel exigido.
        HTTPException 402: write=True e clínica somente leitura.
    """
    role = get_member_role(client, clinic_id, user_id)
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Usuário não é membro desta clínica.",
        )
    if roles is not None and role not in roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Papel insuficiente para esta operação (exigido: {', '.join(roles)}).",
        )
    if write:
        subscription.require_writable(client, clinic_id)
    return role


def require_membership_or_404(
    client,
    clinic_id: str | UUID,
    user_id: str,
    roles: tuple[str, ...] | None = None,
    *,
    write: bool = False,
) -> str:
    """Como require_membership, mas para rotas POR ID (GET/PATCH/DELETE).

    A3 (revisão cirúrgica 05/12/2026): não-membro recebe 404 ("não
    encontrado") em vez de 403 — um 403 confirmaria que o recurso
    existe, e um usuário de outra clínica poderia enumerar UUIDs.
    Membro com papel insuficiente continua 403: ele já sabe que o
    recurso existe (ele o vê nas listagens da própria clínica).
    write=True: idem require_membership (402 se somente leitura,
    só depois de pertinência/papel).
    """
    role = get_member_role(client, clinic_id, user_id)
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recurso não encontrado.",
        )
    if roles is not None and role not in roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Papel insuficiente para esta operação (exigido: {', '.join(roles)}).",
        )
    if write:
        subscription.require_writable(client, clinic_id)
    return role


def require_membership_or_404_fresh(
    client,
    clinic_id: str | UUID,
    user_id: str,
    roles: tuple[str, ...] | None = None,
    *,
    write: bool = False,
) -> str:
    """require_membership_or_404 com papel relido sem cache.

    Mesma semântica A3 (não-membro 404, papel insuficiente 403),
    para rotas sensíveis das Partes 3/4 (documentos, logo, voz).
    write=True: idem require_membership (402 se somente leitura,
    só depois de pertinência/papel).
    """
    role = get_member_role_fresh(client, clinic_id, user_id)
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recurso não encontrado.",
        )
    if roles is not None and role not in roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Papel insuficiente para esta operação (exigido: {', '.join(roles)}).",
        )
    if write:
        subscription.require_writable(client, clinic_id)
    return role


def fetch_row(
    client, table: str, columns: str = "*", **filters: Any
) -> dict[str, Any] | None:
    """Uma linha por igualdade exata, ou None se não existir.

    `columns` permite select explícito (nunca trazer cpf_hash ou
    markers_3d/notes de até ~200 KB quando só IDs são necessários).
    Falha do PostgREST / formato inesperado vira 503 (A4).
    """
    query = client.table(table).select(columns)
    for column, value in filters.items():
        query = query.eq(column, value)
    # Só a 1ª linha interessa: sem limit, um filtro não-único
    # traria todas as linhas correspondentes à toa.
    query = query.limit(1)
    try:
        response = query.execute()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao buscar o recurso.",
        ) from exc
    rows = getattr(response, "data", None) or []
    if not isinstance(rows, list) or (rows and not isinstance(rows[0], dict)):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao buscar o recurso.",
        )
    return rows[0] if rows else None


def _audit_dead_letter(
    clinic_id: str | UUID,
    user_id: str,
    action: str,
    resource_type: str,
    resource_id: str | UUID | None,
    error: Exception | None = None,
) -> None:
    """Dead-letter de auditoria (B1): registra a tentativa perdida.

    Só identificadores — nunca CPF, nome, token ou Authorization.
    """
    audit_logger.error(
        "audit_dead_letter clinic_id=%s user_id=%s action=%s "
        "resource_type=%s resource_id=%s error=%s",
        str(clinic_id),
        user_id,
        action,
        resource_type,
        str(resource_id) if resource_id is not None else None,
        type(error).__name__ if error is not None else "unknown",
    )


def postgrest_code(exc: Exception) -> str | None:
    """Código estruturado do erro PostgREST (ex.: "23505", "P0001").

    B10: prefira o `code` ao texto da mensagem. O supabase-py expõe
    o código em `exc.code` (APIError); como fallback, procura um
    dict com "code" nos args da exceção.
    """
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return code
    for arg in getattr(exc, "args", ()):
        if isinstance(arg, dict) and isinstance(arg.get("code"), str):
            return arg["code"]
    return None


def is_duplicate_error(exc: Exception) -> bool:
    """Violação de unicidade (ex.: CNPJ ou CPF duplicado) → 409.

    Sem isso, o PostgREST devolvia 500 genérico para duplicata.
    B10: prefere o código estruturado "23505"; a substring da
    mensagem fica só como fallback.
    """
    if postgrest_code(exc) == "23505":
        return True
    text = str(exc).lower()
    return "duplicate key" in text or "23505" in text or "already exists" in text


def audit_or_cleanup(
    client,
    table: str,
    row_id: str | UUID,
    clinic_id: str | UUID,
    user_id: str,
    action: str,
    resource_type: str,
    resource_id: str | UUID | None = None,
) -> None:
    """Audita a mutação; se a auditoria falhar, DESFAZ a criação.

    Sem a compensação, a 503 faria o cliente retentar e duplicar o
    recurso (clínica, paciente, sessão ou protocolo). A exclusão é
    best-effort via service_role; se ela também falhar, a 503 sobe
    do mesmo jeito e o caso fica registrado no log do servidor.
    """
    try:
        log_action(
            str(clinic_id),
            user_id,
            action,
            resource_type,
            str(resource_id) if resource_id is not None else None,
        )
    except Exception as exc:
        _audit_dead_letter(
            clinic_id, user_id, action, resource_type, resource_id, exc
        )
        try:
            client.table(table).delete().eq("id", str(row_id)).execute()
        except Exception:
            pass
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Ação aplicada, mas o registro de auditoria falhou.",
        ) from None


def audit_or_503(
    clinic_id: str | UUID,
    user_id: str,
    action: str,
    resource_type: str,
    resource_id: str | UUID | None = None,
) -> None:
    """Registra a auditoria; falha da auditoria vira 503 (ver docstring).

    B1: a tentativa perdida vai para o dead-letter
    (logger "dermavoice.audit", nível ERROR, só identificadores).
    """
    try:
        log_action(
            str(clinic_id),
            user_id,
            action,
            resource_type,
            str(resource_id) if resource_id is not None else None,
        )
    except Exception as exc:
        _audit_dead_letter(
            clinic_id, user_id, action, resource_type, resource_id, exc
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Ação aplicada, mas o registro de auditoria falhou.",
        ) from None


# ---------------------------------------------------------------------------
# Limpeza recursiva de Storage (Partes 3/4)
#
# Tetos de segurança: acima deles a limpeza para e reporta
# incompleta em vez de varrer sem limite.
# ---------------------------------------------------------------------------
_STORAGE_MAX_OBJECTS = 10000
_STORAGE_MAX_DEPTH = 20
_STORAGE_PAGE_SIZE = 100
_STORAGE_REMOVE_BATCH = 100
storage_logger = logging.getLogger("dermavoice.storage")


def cleanup_storage_prefix(
    client, bucket_id: str, prefix: str
) -> tuple[int, bool]:
    """Apaga os objetos sob `prefix/` de um bucket via Storage API.

    Usado no DELETE de clínica (prefixo = clinic_id, buckets
    clinical-docs, clinic-assets E patient-models) e no DELETE de
    sessão (prefixo = clinic_id/session_id, PDFs/modelos da sessão
    que a cascata do banco apaga das tabelas mas não do Storage). Lista recursivamente
    com paginação e remove em lotes; só paths sob o prefixo são
    removidos (nomes com `..`, absolutos ou fora do prefixo são
    recusados e marcam a limpeza como falha). Retorna
    (objetos_removidos, completo). Nunca levanta: falha de Storage
    não pode travar nem desfazer o delete já feito no banco — o
    log leva só bucket/prefixo (UUIDs)/contagens/tipo do erro,
    nunca nomes de arquivo.
    """
    removed = 0
    files: list[str] = []
    try:
        bucket = client.storage.from_(bucket_id)
        complete = True
        stack: list[tuple[str, int]] = [(prefix, 0)]
        visited: set[str] = set()
        while stack:
            current, depth = stack.pop()
            if current in visited:
                continue
            visited.add(current)
            if depth > _STORAGE_MAX_DEPTH:
                complete = False
                continue
            offset = 0
            while True:
                if offset > _STORAGE_MAX_OBJECTS:
                    # Paginação que nunca termina (API devolvendo
                    # sempre página cheia): para em vez de varrer
                    # para sempre segurando a thread do request.
                    complete = False
                    break
                entries = bucket.list(
                    current,
                    {
                        "limit": _STORAGE_PAGE_SIZE,
                        "offset": offset,
                        "sortBy": {"column": "name", "order": "asc"},
                    },
                )
                if not isinstance(entries, list):
                    raise RuntimeError("listagem do Storage inválida")
                for entry in entries:
                    name = entry.get("name") if isinstance(entry, dict) else None
                    if not isinstance(name, str) or not name:
                        complete = False
                        continue
                    path = f"{current}/{name}"
                    segments = path.split("/")
                    if (
                        name.startswith("/")
                        or ".." in segments
                        or not path.startswith(prefix + "/")
                    ):
                        complete = False
                        continue
                    # Na Storage API, pasta vem com id/metadata
                    # nulos; arquivo tem id.
                    if entry.get("id") is None and entry.get("metadata") is None:
                        stack.append((path, depth + 1))
                    else:
                        files.append(path)
                        if len(files) > _STORAGE_MAX_OBJECTS:
                            complete = False
                            stack.clear()
                            break
                if len(entries) < _STORAGE_PAGE_SIZE or (
                    not complete and not stack
                ):
                    break
                offset += _STORAGE_PAGE_SIZE
        files = files[:_STORAGE_MAX_OBJECTS]
        for start in range(0, len(files), _STORAGE_REMOVE_BATCH):
            batch = files[start : start + _STORAGE_REMOVE_BATCH]
            result = bucket.remove(batch)
            removed += len(result) if isinstance(result, list) else len(batch)
            if isinstance(result, list) and len(result) < len(batch):
                complete = False
        if not complete:
            storage_logger.error(
                "storage_cleanup_incomplete bucket=%s prefix=%s "
                "objects_found=%s objects_removed=%s",
                bucket_id,
                prefix,
                len(files),
                removed,
            )
        return removed, complete
    except Exception as exc:
        storage_logger.error(
            "storage_cleanup_failed bucket=%s prefix=%s "
            "objects_removed=%s error=%s",
            bucket_id,
            prefix,
            removed,
            type(exc).__name__,
        )
        return removed, False


def to_jsonable(value: Any) -> Any:
    """Converte UUID/date/datetime para tipos serializáveis em JSON."""
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(item) for item in value]
    return value
