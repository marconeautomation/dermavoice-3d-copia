"""DermaVoice 3D/4D — Parte 2: endpoints de sessões clínicas.

- POST: qualquer membro pode criar (assistant incluído, conforme a
  matriz RLS); professional_id = usuário autenticado. O paciente deve
  existir, pertencer à clínica e não estar anonimizado.
- DELETE: hard delete permitido (só owner/admin, papel fresco),
  conforme o RLS. A cascata do banco apaga as linhas de
  consent_documents/treatment_budgets/patient_models da sessão,
  mas não os objetos no Storage: o backend limpa o prefixo
  {clinic_id}/{session_id}/ dos buckets clinical-docs (PDFs) e
  patient-models (modelos 3D) via Storage API (best-effort, nunca
  trava o delete).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from deps import get_current_user
from routers.common import (
    audit_or_503,
    audit_or_cleanup,
    cleanup_storage_prefix,
    fetch_row,
    require_membership,
    require_membership_or_404,
    require_membership_or_404_fresh,
    service,
    to_jsonable,
)
from routers.schemas import SessionCreate, SessionUpdate

router = APIRouter(prefix="/sessions", tags=["sessions"])

_WRITE_ROLES = ("owner", "admin", "professional")
_DELETE_ROLES = ("owner", "admin")


def _get_session_or_404(client, session_id: UUID) -> dict[str, Any]:
    session = fetch_row(client, "clinical_sessions", id=str(session_id))
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sessão não encontrada.",
        )
    return session


@router.post("", status_code=status.HTTP_201_CREATED)
def create_session(
    body: SessionCreate, user_id: str = Depends(get_current_user)
) -> dict[str, Any]:
    client = service()
    require_membership(client, body.clinic_id, user_id, write=True)
    patient = fetch_row(client, "patients", id=str(body.patient_id))
    if (
        patient is None
        or patient.get("deleted_at") is not None
        or str(patient.get("clinic_id")) != str(body.clinic_id)
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Paciente não encontrado nesta clínica.",
        )
    payload: dict[str, Any] = {
        "clinic_id": str(body.clinic_id),
        "patient_id": str(body.patient_id),
        "professional_id": user_id,
        "mode": body.mode,
        "timeline_day": body.timeline_day,
        "expression_state": body.expression_state,
        # markers_3d agora é list[Marker3D] (schemas.py): o
        # PostgREST precisa de dicts JSON, não de modelos Pydantic.
        "markers_3d": [
            marker.model_dump(mode="json") for marker in body.markers_3d
        ],
        "odontogram_data": body.odontogram_data,
        "notes": body.notes,
    }
    response = None
    try:
        response = client.table("clinical_sessions").insert(payload).execute()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao criar sessão.",
        ) from exc
    rows = getattr(response, "data", None) or []
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao criar sessão.",
        )
    session = rows[0]
    audit_or_cleanup(
        client, "clinical_sessions", session["id"],
        body.clinic_id, user_id, "session.create", "clinical_sessions", session["id"],
    )
    return to_jsonable(session)


@router.get("")
def list_sessions(
    response: Response,
    clinic_id: UUID = Query(...),
    patient_id: UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=10000),
    user_id: str = Depends(get_current_user),
) -> list[dict[str, Any]]:
    client = service()
    require_membership(client, clinic_id, user_id)
    # X-Total-Count: count="exact" devolve o total na MESMA query
    # (PostgREST calcula o COUNT(*) junto com a página) para o
    # cliente saber quantas páginas existem sem mudar o corpo.
    # Select EXPLÍCITO (06/12/2026): as 12 colunas atuais de
    # clinical_sessions (001) — a forma da resposta NÃO muda, mas o
    # contrato fica travado: colunas futuras não vazam por acidente.
    # Nenhuma coluna da tabela é sensível (não há CPF/hash aqui).
    query = (
        client.table("clinical_sessions")
        .select(
            "id,clinic_id,patient_id,professional_id,mode,"
            "timeline_day,expression_state,markers_3d,"
            "odontogram_data,notes,created_at,updated_at",
            count="exact",
        )
        .eq("clinic_id", str(clinic_id))
    )
    if patient_id is not None:
        query = query.eq("patient_id", str(patient_id))
    try:
        result = query.order("created_at", desc=True).range(
            offset, offset + limit - 1
        ).execute()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao listar sessões.",
        ) from exc
    total = getattr(result, "count", None)
    if total is not None:
        response.headers["X-Total-Count"] = str(total)
    return to_jsonable(getattr(result, "data", None) or [])


@router.get("/{session_id}")
def get_session(
    session_id: UUID, user_id: str = Depends(get_current_user)
) -> dict[str, Any]:
    client = service()
    session = _get_session_or_404(client, session_id)
    require_membership_or_404(client, session["clinic_id"], user_id)
    return to_jsonable(session)


@router.patch("/{session_id}")
def update_session(
    session_id: UUID,
    body: SessionUpdate,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    client = service()
    session = _get_session_or_404(client, session_id)
    require_membership_or_404(client, session["clinic_id"], user_id, _WRITE_ROLES, write=True)
    updates = {
        key: to_jsonable(value)
        for key, value in body.model_dump(exclude_unset=True).items()
    }
    # Null explícito só limpa `notes` (única coluna nullable aqui);
    # mode/timeline_day/expression_state/markers_3d/odontogram_data
    # são NOT NULL no banco — null neles vira 400, não 500.
    for field in ("mode", "timeline_day", "expression_state", "markers_3d", "odontogram_data"):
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
    try:
        response = (
            client.table("clinical_sessions")
            .update(updates)
            .eq("id", str(session_id))
            .execute()
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao atualizar sessão.",
        ) from exc
    rows = getattr(response, "data", None) or []
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao atualizar sessão.",
        )
    audit_or_503(
        session["clinic_id"], user_id, "session.update", "clinical_sessions", session_id
    )
    return to_jsonable(rows[0])


@router.delete("/{session_id}")
def delete_session(
    session_id: UUID, user_id: str = Depends(get_current_user)
) -> dict[str, Any]:
    client = service()
    # Só IDs: markers/notes da sessão não são necessários p/ apagar.
    session = fetch_row(
        client, "clinical_sessions", "id,clinic_id", id=str(session_id)
    )
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sessão não encontrada.",
        )
    # Destrutivo (apaga também os documentos da sessão em cascata):
    # papel relido sem o cache de 120 s, como no DELETE de clínica.
    require_membership_or_404_fresh(
        client, session["clinic_id"], user_id, _DELETE_ROLES, write=True
    )
    try:
        client.table("clinical_sessions").delete().eq("id", str(session_id)).execute()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao apagar sessão.",
        ) from exc
    # PDFs (TCLE/orçamentos) e modelos 3D da sessão vivem sob
    # {clinic_id}/{session_id}/ nos buckets clinical-docs e
    # patient-models: sem esta limpeza ficavam órfãos nos buckets
    # privados após a cascata apagar as linhas. Best-effort (nunca
    # levanta) e ANTES da auditoria: se a auditoria falhar (503,
    # retry vira 404 = sucesso), o Storage já está limpo.
    removed = 0
    complete = True
    for bucket_id in ("clinical-docs", "patient-models"):
        bucket_removed, bucket_complete = cleanup_storage_prefix(
            client,
            bucket_id,
            f"{session['clinic_id']}/{session_id}",
        )
        removed += bucket_removed
        complete = complete and bucket_complete
    audit_or_503(
        session["clinic_id"], user_id, "session.delete", "clinical_sessions", session_id
    )
    # Mesmo formato do DELETE de clínica: falha de limpeza de
    # Storage é reportada, não só logada (varredura nº 3).
    return {
        "deleted": True,
        "storage_cleanup": "complete" if complete else "failed",
        "storage_objects_removed": removed,
    }
