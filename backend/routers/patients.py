"""DermaVoice 3D/4D — Parte 2: endpoints de pacientes (LGPD).

- O CPF chega em texto claro no POST, é hasheado IMEDIATAMENTE com
  hash_cpf() (HMAC-SHA256) e NUNCA é persistido nem logado. NENHUM
  endpoint devolve cpf_hash/cpf_hash_version (F15, 06/12/2026): o
  POST e o PATCH passam por _without_cpf_hash(), igual aos GETs
  (B9). O hash fica só no banco, para a busca por CPF.
- Soft-delete: toda listagem/busca filtra deleted_at IS NULL. Nunca
  há DELETE físico de paciente — DELETE /patients/{id} chama a RPC
  anonymize_patient() (004_anonymize_patient.sql, SECURITY DEFINER).
- Busca por nome (GET /patients?q=): case-insensitive E
  accent-insensitive em TODAS as páginas. O delta 023 mantém a
  coluna full_name_normalized (lower + sem acentos latinos, via
  trigger); o backend normaliza o q com EXATAMENTE o mesmo mapa
  do SQL e filtra com imatch (regex) literal escapado e citado
  p/ o PostgREST — ilike não serve: o PostgREST reescreve ``*``
  como curinga mesmo escapado, e caracteres reservados
  (``,`` ``()`` ``:`` ``.``) sem aspas quebram o parser do
  filtro (503 em vez de resultado). Antes do delta 023 (coluna
  ainda ausente), e SÓ nesse erro, o endpoint tenta o mesmo
  filtro em full_name com o q original — a busca continua
  funcionando, só sem a garantia de acento; outro erro qualquer
  é 503 direto, sem segunda tentativa mascarando a falha.
  full_name_normalized é detalhe interno: nunca sai na resposta.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from deps import get_current_user
from routers.common import (
    audit_or_503,
    audit_or_cleanup,
    fetch_row,
    is_duplicate_error,
    postgrest_code,
    require_membership,
    require_membership_or_404,
    require_membership_or_404_fresh,
    service,
    to_jsonable,
)
from routers.schemas import PatientCreate, PatientUpdate
from utils.privacy import hash_cpf

router = APIRouter(prefix="/patients", tags=["patients"])

_WRITE_ROLES = ("owner", "admin", "professional")
_DELETE_ROLES = ("owner", "admin")

# Mapa EXATO do translate() de normalize_patient_name() no delta
# 023 (158 letras pré-compostas -> letra-base). Varredura nº 4: a
# normalização anterior usava unicodedata NFD, que diverge do SQL
# p/ caracteres fora do mapa — q="Ḥasan" virava "hasan" no Python
# mas a coluna guarda "ḥasan" (Ḥ não está no translate), q="Ǽ"
# virava "æ" mas a coluna guarda "ǽ", q com marca combinante fora
# de U+0300–U+036F era removida só no Python. Resultado: buscar o
# nome EXATO não achava o paciente. Agora os dois lados aplicam a
# mesma função: lower + este mapa + remoção de U+0300–U+036F.
# Caractere fora do mapa casa só consigo mesmo (limitação igual
# nos dois lados) — se um lado mudar sem o outro, a busca quebra.
_NORMALIZE_FROM = (
    "àáâãäåāăąǎȁȃạảấầẩẫậắằẳẵặæçćĉċčďđðèéêëēĕėęěȅȇẹẻẽếềể"
    "ễệĝğġģĥħìíîïĩīĭįıǐȉȋịỉĵķĸĺļľŀłñńņňŋòóôõöøōŏőơǒȍȏọỏ"
    "ốồổỗộớờởỡợœŕŗřȑȓśŝşšșßţťŧțþùúûüũūŭůűųưǔȕȗụủứừửữựýÿ"
    "ŷỳỵỷỹźżž"
)
_NORMALIZE_TO = (
    "aaaaaaaaaaaaaaaaaaaaaaaaacccccdddeeeeeeeeeeeeeeeee"
    "eegggghhiiiiiiiiiiiiiijkklllllnnnnnooooooooooooooo"
    "ooooooooooorrrrrsssssstttttuuuuuuuuuuuuuuuuuuuuuyy"
    "yyyyyzzz"
)
_NORMALIZE_MAP = str.maketrans(_NORMALIZE_FROM, _NORMALIZE_TO)


def _normalize_search_term(term: str) -> str:
    """q -> forma comparável a full_name_normalized (delta 023).

    Réplica fiel de normalize_patient_name(): lower() + mapa de
    acentos latinos + remoção das marcas combinantes
    U+0300–U+036F (nome decomposto, "a" + til combinante).
    "JOÃO", "João" e "joao" viram todos "joao".
    """
    lowered = term.lower().translate(_NORMALIZE_MAP)
    return "".join(
        char for char in lowered if not 0x0300 <= ord(char) <= 0x036F
    )


# Metacaracteres de regex do Postgres (ARE): escapados com barra
# viram literais. Todo o resto do q (%, _, *, vírgula, aspas...)
# já é literal numa regex — nenhum curinga do usuário sobrevive.
_REGEX_META = frozenset("\\.^$|()[]{}*+?")


def _search_filter_value(term: str) -> str:
    """Valor do filtro imatch "contém o termo literal".

    Duas camadas de escape, nesta ordem:
    1. regex: metacaracteres do q ganham barra (busca literal);
    2. PostgREST: o valor inteiro vai entre aspas duplas, com
       barra e aspas escapadas — sem isto, q com ``,`` ``()``
       ``:`` ``.`` (reservados do parser de filtros) virava erro
       de parse (503) e q="*" no ilike virava curinga (o
       PostgREST reescreve ``*`` -> ``%`` mesmo com escape).
    """
    regex = "".join(
        f"\\{char}" if char in _REGEX_META else char for char in term
    )
    quoted = regex.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{quoted}"'


def _is_missing_normalized_column(exc: Exception) -> bool:
    """Erro é "full_name_normalized ainda não existe" (pré-023)?

    Só esse erro autoriza o fallback p/ full_name. Timeout, banco
    fora ou erro de parse são 503 direto: a segunda tentativa
    dobrava a carga na falha e podia mascarar o erro real com
    resultado accent-sensitive silencioso.
    """
    message = str(exc).lower()
    if "full_name_normalized" not in message:
        return False
    return postgrest_code(exc) in ("42703", "PGRST204") or any(
        marker in message
        for marker in ("does not exist", "could not find", "schema cache")
    )


@router.post("", status_code=status.HTTP_201_CREATED)
def create_patient(
    body: PatientCreate, user_id: str = Depends(get_current_user)
) -> dict[str, Any]:
    client = service()
    require_membership(client, body.clinic_id, user_id, _WRITE_ROLES, write=True)
    payload: dict[str, Any] = {
        "clinic_id": str(body.clinic_id),
        "full_name": body.full_name,
    }
    if body.cpf:
        try:
            digest, version = hash_cpf(body.cpf)
        except ValueError as exc:
            # B8: erro de CONFIGURAÇÃO (CPF_HMAC_KEY ausente/curta)
            # vira 503 genérico — nunca 400 com str(exc), que vaza
            # nome de env e caminho de arquivo. Erro de CPF inválido
            # continua 400 (mensagem segura, sem dados sensíveis).
            if "CPF_HMAC_KEY" in str(exc):
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Serviço temporariamente indisponível.",
                ) from None
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from None
        payload["cpf_hash"] = digest
        payload["cpf_hash_version"] = version
    if body.birth_date is not None:
        payload["birth_date"] = body.birth_date.isoformat()
    if body.lgpd_consent_at is not None:
        payload["lgpd_consent_at"] = body.lgpd_consent_at.isoformat()
    try:
        response = client.table("patients").insert(payload).execute()
    except Exception as exc:
        if is_duplicate_error(exc):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Já existe um paciente ativo com este CPF nesta clínica.",
            ) from None
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao criar paciente.",
        ) from None
    rows = getattr(response, "data", None) or []
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao criar paciente.",
        )
    patient = rows[0]
    audit_or_cleanup(
        client, "patients", patient["id"],
        body.clinic_id, user_id, "patient.create", "patients", patient["id"],
    )
    # F15: POST também não devolve cpf_hash/cpf_hash_version.
    return _without_cpf_hash(to_jsonable(patient))


def _list_patients_query(
    client,
    clinic_id: UUID,
    limit: int,
    offset: int,
    search_column: str | None,
    search_pattern: str | None,
):
    """Uma página de pacientes ativos da clínica (count exact junto).

    X-Total-Count: count="exact" devolve o total do FILTRO (busca
    incluída) na MESMA query — o PostgREST calcula o COUNT(*) junto
    com a página, sem ida extra ao banco. Isolamento por clinic_id
    e deleted_at IS NULL valem com ou sem busca.
    """
    query = (
        client.table("patients")
        .select(
            "id,clinic_id,full_name,birth_date,lgpd_consent_at,"
            "deleted_at,created_at,updated_at",
            count="exact",
        )
        .eq("clinic_id", str(clinic_id))
        .is_("deleted_at", "null")
    )
    if search_column is not None and search_pattern is not None:
        # imatch (~*), não ilike: ver _search_filter_value().
        query = query.filter(search_column, "imatch", search_pattern)
    return (
        query.order("created_at", desc=True)
        # id como desempate: created_at igual tornava a
        # paginação instável (duplicar/pular itens entre páginas).
        .order("id", desc=True)
        .range(offset, offset + limit - 1)
        .execute()
    )


@router.get("")
def list_patients(
    response: Response,
    clinic_id: UUID = Query(...),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=10000),
    q: str | None = Query(default=None, max_length=100),
    user_id: str = Depends(get_current_user),
) -> list[dict[str, Any]]:
    client = service()
    require_membership(client, clinic_id, user_id)
    # q ausente/vazio/só espaços = sem filtro (listagem de sempre).
    term = q.strip() if q else ""
    normalized = _normalize_search_term(term) if term else ""
    if term and (not normalized or "\x00" in term):
        # q só de marcas combinantes (normaliza p/ vazio) ou com
        # NUL (nome nenhum pode conter — o Postgres nem aceita):
        # resultado vazio, NUNCA a listagem inteira sem filtro
        # (era o comportamento anterior) nem 503 do banco.
        response.headers["X-Total-Count"] = "0"
        return []
    try:
        if normalized:
            # Busca accent-insensitive sobre a coluna do delta 023,
            # em todas as páginas (o filtro é no banco, antes da
            # paginação — não só na página carregada).
            result = _list_patients_query(
                client,
                clinic_id,
                limit,
                offset,
                "full_name_normalized",
                _search_filter_value(normalized),
            )
        else:
            result = _list_patients_query(
                client, clinic_id, limit, offset, None, None
            )
    except Exception as exc:
        if not normalized or not _is_missing_normalized_column(exc):
            # Sem busca, ou erro que não é a coluna ausente: erro
            # é erro (503), nunca mascarado por segunda tentativa.
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Falha ao listar pacientes.",
            ) from exc
        # Fallback pré-delta 023: full_name_normalized ainda não
        # existe — tenta o mesmo filtro em full_name com o termo
        # ORIGINAL (case-insensitive, acento exato). A busca
        # continua funcionando; só a garantia de acento espera o
        # delta.
        try:
            result = _list_patients_query(
                client,
                clinic_id,
                limit,
                offset,
                "full_name",
                _search_filter_value(term),
            )
        except Exception as fallback_exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Falha ao listar pacientes.",
            ) from fallback_exc
    total = getattr(result, "count", None)
    if total is not None:
        response.headers["X-Total-Count"] = str(total)
    # B9: cpf_hash/cpf_hash_version nunca saem num GET — o select
    # explícito já os exclui; a remoção defensiva cobre clientes
    # PostgREST que ignorem a lista de colunas.
    return [
        _without_cpf_hash(row)
        for row in to_jsonable(getattr(result, "data", None) or [])
    ]


def _without_cpf_hash(row: dict[str, Any]) -> dict[str, Any]:
    """Remove cpf_hash/cpf_hash_version da resposta (B9).

    full_name_normalized (delta 023) também é removida: é índice de
    busca interno, não faz parte do contrato da API — e o
    insert/update devolve a linha inteira, então sem isto ela
    vazaria no POST/PATCH.
    """
    return {
        key: value
        for key, value in row.items()
        if key
        not in ("cpf_hash", "cpf_hash_version", "full_name_normalized")
    }


# Select explícito SEM cpf_hash/cpf_hash_version: o hash nem precisa
# sair do banco p/ ler/editar o paciente (antes o fetch era `*` e o
# hash só era removido na resposta).
_PATIENT_COLUMNS = (
    "id,clinic_id,full_name,birth_date,lgpd_consent_at,"
    "deleted_at,created_at,updated_at"
)


def _get_active_patient_or_404(client, patient_id: UUID) -> dict[str, Any]:
    """Paciente ativo, ou 404 (inexistente ou anonimizado)."""
    patient = fetch_row(
        client, "patients", _PATIENT_COLUMNS, id=str(patient_id)
    )
    if patient is None or patient.get("deleted_at") is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Paciente não encontrado.",
        )
    return patient


@router.get("/{patient_id}")
def get_patient(
    patient_id: UUID, user_id: str = Depends(get_current_user)
) -> dict[str, Any]:
    client = service()
    patient = _get_active_patient_or_404(client, patient_id)
    require_membership_or_404(client, patient["clinic_id"], user_id)
    # B9: GET por id também não devolve cpf_hash/cpf_hash_version.
    return _without_cpf_hash(to_jsonable(patient))


@router.patch("/{patient_id}")
def update_patient(
    patient_id: UUID,
    body: PatientUpdate,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    client = service()
    patient = _get_active_patient_or_404(client, patient_id)
    require_membership_or_404(client, patient["clinic_id"], user_id, _WRITE_ROLES, write=True)
    updates = {
        key: to_jsonable(value)
        for key, value in body.model_dump(exclude_unset=True).items()
    }
    # Sem filtro de None: null explícito LIMPA o campo (ex.: tirar a
    # data de nascimento). exclude_unset já garante que só vão os
    # campos enviados pelo cliente. Só birth_date e lgpd_consent_at
    # aceitam null (colunas nullable); full_name NOT NULL não aceita.
    if updates.get("full_name") is None and "full_name" in updates:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="full_name não pode ser vazio.",
        )
    if not updates:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nenhum campo para atualizar.",
        )
    try:
        response = (
            client.table("patients")
            .update(updates)
            .eq("id", str(patient_id))
            # Corrida com a anonimização: sem o filtro, um PATCH que
            # leu o paciente ativo podia gravar full_name/nascimento
            # DEPOIS do anonymize_patient() — ressuscitando dados
            # pessoais de paciente já anonimizado.
            .is_("deleted_at", "null")
            .execute()
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao atualizar paciente.",
        ) from exc
    rows = getattr(response, "data", None) or []
    if not rows:
        # Anonimizado/apagado entre a leitura e o update.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Paciente não encontrado.",
        )
    audit_or_503(
        patient["clinic_id"], user_id, "patient.update", "patients", patient_id
    )
    # F15: PATCH também não devolve cpf_hash/cpf_hash_version.
    return _without_cpf_hash(to_jsonable(rows[0]))


@router.delete("/{patient_id}")
def anonymize_patient(
    patient_id: UUID, user_id: str = Depends(get_current_user)
) -> dict[str, Any]:
    client = service()
    # B1: DELETE idempotente. O paciente anonimizado NÃO vira 404
    # aqui: se o chamador for owner/admin, a retentativa ainda tenta
    # registrar a auditoria e retorna 200 com detalhe. Se a auditoria
    # falhar nesse retry, audit_or_503 levanta 503 (a mutação já estava
    # aplicada; a tentativa fica no dead-letter de audit_or_503).
    patient = fetch_row(
        client, "patients", "id,clinic_id,deleted_at", id=str(patient_id)
    )
    if patient is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Paciente não encontrado.",
        )
    # Papel FRESCO (sem cache de 120 s): anonimizar é irreversível —
    # owner/admin revogado não pode anonimizar com o papel cacheado
    # (mesmo padrão de documentos/voz/DELETE de sessão).
    require_membership_or_404_fresh(
        client, patient["clinic_id"], user_id, _DELETE_ROLES, write=True
    )
    if patient.get("deleted_at") is not None:
        audit_or_503(
            patient["clinic_id"],
            user_id,
            "patient.anonymize",
            "patients",
            patient_id,
        )
        return {"anonymized": True, "detail": "Paciente já anonimizado."}
    # RPC SECURITY DEFINER (004): soft-delete + anonimização. Nunca
    # DELETE físico de paciente.
    try:
        client.rpc("anonymize_patient", {"p_patient_id": str(patient_id)}).execute()
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao anonimizar paciente.",
        ) from None
    audit_or_503(
        patient["clinic_id"],
        user_id,
        "patient.anonymize",
        "patients",
        patient_id,
    )
    return {"anonymized": True}
