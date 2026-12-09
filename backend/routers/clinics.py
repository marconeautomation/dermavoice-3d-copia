"""DermaVoice 3D/4D — Parte 2: endpoints de clínicas.

- POST /clinics: cria a clínica via RPC create_clinic_with_owner
  (006_create_clinic.sql, SECURITY DEFINER, transação única) — a
  clínica e o membro owner nascem juntos ou não nascem. A forma
  anterior (2 inserts PostgREST separados) deixava clínica órfã sem
  owner se o 2º insert falhasse. O created_by explícito é necessário
  porque o trigger trg_clinics_created_by usa auth.uid(), que é NULL
  para service_role.
- GET /clinics: lista as clínicas em que o usuário é membro.
- DELETE /clinics/{id}: só owner. Auditoria ANTES do delete (depois
  da cascata, audit_logs.clinic_id vira NULL e inserir com o
  clinic_id apagado violaria a FK); delete no banco (cascata N7:
  apagar o tenant apaga os dados dele, a auditoria sobrevive);
  limpeza dos objetos do Storage via Storage API (service_role),
  nos buckets clinical-docs, clinic-assets (logo da Parte 4) e
  patient-models (modelos 3D importados) —
  NUNCA via tabela storage.objects (o Supabase bloqueia com
  protect_delete, lição do delta 009). Falha de Storage não desfaz
  nem trava o delete: vai no corpo da resposta.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from deps import get_current_user
from routers.common import (
    audit_or_cleanup,
    cleanup_storage_prefix,
    clear_member_cache,
    fetch_row,
    is_duplicate_error,
    postgrest_code,
    service,
    to_jsonable,
)
from routers.schemas import ClinicCreate
from utils.audit import log_action

router = APIRouter(prefix="/clinics", tags=["clinics"])

logger = logging.getLogger("dermavoice.clinics")

# Buckets com objetos da clínica: PDFs (clinical-docs), logo
# (clinic-assets, Parte 4) e modelos 3D (patient-models). Apagar a
# clínica limpa os TRÊS — sem isto logo/modelos ficavam órfãos no
# Storage para sempre (eliminação LGPD incompleta). A limpeza
# recursiva em si vive em routers/common.py.
_STORAGE_BUCKETS = ("clinical-docs", "clinic-assets", "patient-models")


@router.post("", status_code=status.HTTP_201_CREATED)
def create_clinic(
    body: ClinicCreate, user_id: str = Depends(get_current_user)
) -> dict[str, Any]:
    client = service()
    try:
        response = client.rpc(
            "create_clinic_with_owner",
            {
                "p_user_id": user_id,
                "p_name": body.name,
                "p_cnpj": body.cnpj,
                "p_cro_responsavel": body.cro_responsavel,
                "p_specialty_mode": body.specialty_mode,
            },
        ).execute()
    except Exception as exc:
        # M8 (revisão cirúrgica 05/12/2026): a RPC
        # create_clinic_with_owner barra a 6ª clínica do usuário.
        # B10: prefere o código estruturado "P0001" (raise da RPC);
        # a substring fica só como fallback.
        if postgrest_code(exc) == "P0001" or (
            "limite de clínicas atingido" in str(exc).lower()
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Você atingiu o limite de 5 clínicas por usuário.",
            ) from None
        if is_duplicate_error(exc):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Já existe uma clínica com este CNPJ.",
            ) from None
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao criar clínica.",
        ) from None
    data = getattr(response, "data", None)
    clinic = data[0] if isinstance(data, list) else data
    if not clinic:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao criar clínica.",
        )
    audit_or_cleanup(
        client, "clinics", clinic["id"],
        clinic["id"], user_id, "clinic.create", "clinics", clinic["id"],
    )
    return to_jsonable(clinic)


@router.get("")
def list_clinics(
    response: Response,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=10000),
    user_id: str = Depends(get_current_user),
) -> list[dict[str, Any]]:
    client = service()
    # X-Total-Count: count="exact" na query de memberships devolve o
    # total na MESMA query para o cliente saber quantas páginas há.
    try:
        result = (
            client.table("clinic_members")
            .select("clinic_id,role", count="exact")
            .eq("user_id", user_id)
            .order("created_at", desc=True)
            .range(offset, offset + limit - 1)
            .execute()
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao listar clínicas.",
        ) from exc
    memberships = getattr(result, "data", None) or []
    total = getattr(result, "count", None)
    if total is not None:
        response.headers["X-Total-Count"] = str(total)
    if not memberships:
        return []
    # B5: o parsing das memberships (chaves ausentes / tipos
    # inválidos) vira 503 genérico, nunca 500.
    try:
        roles = {m["clinic_id"]: m["role"] for m in memberships}
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao listar clínicas.",
        ) from None
    try:
        clinics_result = (
            client.table("clinics")
            .select("*")
            .in_("id", list(roles))
            # Ordem determinística (antes vinha na ordem do
            # PostgREST, sem relação com a das memberships).
            .order("created_at", desc=True)
            .execute()
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao listar clínicas.",
        ) from exc
    clinics = getattr(clinics_result, "data", None) or []
    try:
        return [
            to_jsonable({**clinic, "role": roles.get(clinic["id"])})
            for clinic in clinics
        ]
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao listar clínicas.",
        ) from None


@router.delete("/{clinic_id}")
def delete_clinic(
    clinic_id: UUID, user_id: str = Depends(get_current_user)
) -> dict[str, Any]:
    client = service()
    # Comercialização: apagar a clínica NÃO é gateado pela
    # assinatura (nem criar clínica) — é a eliminação do tenant
    # (LGPD, decisão N7); clínica suspensa continua podendo ser
    # apagada pelo owner. O gate de somente leitura vale p/
    # paciente/sessão/protocolo/modelo/documento/logo/voz.
    # Delete destrutivo não usa o cache de papel de 120 s: um owner
    # rebaixado/removido há pouco não pode apagar a clínica com o
    # papel antigo ainda cacheado.
    try:
        membership = (
            client.table("clinic_members")
            .select("role")
            .eq("clinic_id", str(clinic_id))
            .eq("user_id", user_id)
            .execute()
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao verificar a pertinência na clínica.",
        ) from exc
    membership_rows = getattr(membership, "data", None) or []
    role = membership_rows[0].get("role") if membership_rows else None
    if role is None:
        # Não-membro e clínica inexistente: mesmo 404 genérico,
        # sem oráculo de existência (A3).
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recurso não encontrado.",
        )
    if role != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Só o owner pode apagar a clínica.",
        )
    clinic = fetch_row(client, "clinics", id=str(clinic_id))
    if clinic is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recurso não encontrado.",
        )
    # Auditoria ANTES do delete: após a cascata, audit_logs.clinic_id
    # vira NULL (ON DELETE SET NULL, delta 009) e uma inserção
    # posterior com este clinic_id violaria a FK. Se a auditoria
    # falhar, a clínica NÃO é apagada (503). Se o delete falhar
    # depois, a linha de auditoria fica como registro da tentativa.
    try:
        log_action(
            str(clinic_id), user_id, "clinic.delete", "clinics",
            str(clinic_id),
        )
    except Exception as exc:
        logger.error(
            "clinic_delete_audit_failed clinic_id=%s user_id=%s error=%s",
            str(clinic_id),
            user_id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao registrar a auditoria; clínica não apagada.",
        ) from None
    try:
        response = (
            client.table("clinics")
            .delete()
            .eq("id", str(clinic_id))
            .execute()
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao apagar clínica.",
        ) from exc
    if not (getattr(response, "data", None) or []):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao apagar clínica.",
        )
    # Papéis cacheados da clínica apagada não podem sobreviver ao
    # delete (TTL de 120 s): limpa o cache de membros inteiro —
    # operação rara, custo de repovoar é aceitável.
    clear_member_cache()
    removed = 0
    complete = True
    for bucket_id in _STORAGE_BUCKETS:
        bucket_removed, bucket_complete = cleanup_storage_prefix(
            client, bucket_id, str(clinic_id)
        )
        removed += bucket_removed
        complete = complete and bucket_complete
    return {
        "deleted": True,
        "storage_cleanup": "complete" if complete else "failed",
        "storage_objects_removed": removed,
    }
