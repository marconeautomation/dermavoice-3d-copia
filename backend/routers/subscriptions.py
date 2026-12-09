"""DermaVoice 3D/4D — comercialização: assinatura e admin da plataforma.

Contrato (frontend consome exatamente estes shapes):
- GET /clinics/{clinic_id}/subscription — qualquer membro; não-membro
  404 genérico (A3). Devolve o status derivado das datas
  (subscription.py) + uso de voz do mês + contato de suporte.
- GET /admin/clinics — só admin da plataforma (e-mail validado em
  PLATFORM_ADMIN_EMAILS); não-admin recebe 404 genérico, como se a
  rota não existisse. Lista paginada com X-Total-Count.
- POST /admin/clinics/{id}/activate {days} — ativa/renova: base =
  max(agora, vencimento atual se plano active e futuro), +days;
  plan=active e suspensão manual limpa.
- POST /admin/clinics/{id}/suspend — suspensão manual imediata
  (somente leitura até uma ativação).
- PATCH /admin/clinics/{id}/voice-limit {voice_monthly_minutes_limit}
  — limite próprio da clínica; null volta ao padrão da env.

Ações admin são auditadas (audit_logs, só IDs) ANTES da escrita
(varredura nº 5, precedente do DELETE de clínica/logo): se a
auditoria falhar, nada muda e o retry é seguro — auditar depois
fazia o retry de uma ativação somar os dias duas vezes. As ações
rodam sob lock em processo (leitura+auditoria+escrita atômicas
p/ o MVP de 1 worker; vários workers exigiriam RPC atômica).
Cobrança automática não existe: ativar é ato manual do admin.
Pré-delta 027, a leitura devolve o trial legado e as ações admin
respondem 503 (a tabela ainda não existe) — sem fail-open.
"""

from __future__ import annotations

import math
import threading
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

import subscription
from deps import get_current_user, get_current_user_identity
from routers.common import (
    audit_or_503,
    fetch_row,
    require_membership_or_404,
    service,
    to_jsonable,
)

router = APIRouter(tags=["subscriptions"])

# Serializa as ações admin (leitura da linha -> auditoria ->
# escrita): sem ele, duas ativações simultâneas liam o mesmo
# vencimento e uma sobrescrevia a outra (dias pagos perdidos).
_ADMIN_WRITE_LOCK = threading.Lock()


class ActivateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: Annotated[int, Field(ge=1, le=3660)]

    @field_validator("days", mode="before")
    @classmethod
    def _reject_bool(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("days deve ser um inteiro.")
        return value


class VoiceLimitBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Obrigatório mas anulável: null = volta ao padrão da env.
    voice_monthly_minutes_limit: (
        Annotated[int, Field(ge=1, le=100000)] | None
    )

    @field_validator("voice_monthly_minutes_limit", mode="before")
    @classmethod
    def _reject_bool(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError(
                "voice_monthly_minutes_limit deve ser um inteiro ou null."
            )
        return value


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Recurso não encontrado.",
    )


def _require_platform_admin(
    identity: tuple[str, str | None],
) -> str:
    """User_id do admin, ou 404 genérico p/ qualquer não-admin.

    404 (não 403): a superfície /admin não se anuncia p/ quem não
    é admin da plataforma — mesma filosofia do A3.
    """
    user_id, email = identity
    if not subscription.is_platform_admin(email):
        raise _not_found()
    return user_id


def _platform_admin_user_id(
    identity: tuple[str, str | None] = Depends(get_current_user_identity),
) -> str:
    """Dependência-guarda dos endpoints /admin.

    Varredura nº 5: como dependência, a guarda roda ANTES da
    validação de path/query/body do FastAPI. Antes, não-admin
    com body/query inválido recebia 422 (e UUID inválido no path
    idem) em vez do 404 genérico — a superfície /admin se
    anunciava p/ quem soubesse sondar com payload quebrado.
    """
    return _require_platform_admin(identity)


def _clinic_or_404(client: Any, clinic_id: UUID) -> dict[str, Any]:
    clinic = fetch_row(
        client, "clinics", "id,name,created_at", id=str(clinic_id)
    )
    if clinic is None:
        raise _not_found()
    return clinic


def _write_subscription(
    client: Any,
    clinic_id: UUID,
    existing_row: dict[str, Any] | None,
    changes: dict[str, Any],
) -> None:
    """UPDATE da linha existente ou INSERT completo se ainda não há.

    UPDATE só com os campos alterados (sem sobrescrever os demais
    com valores lidos antes); INSERT monta a linha inteira com os
    padrões do trial. Pré-delta 027 a escrita falha e vira 503
    claro — ativar/suspender sem a tabela não é silencioso.
    """
    try:
        if existing_row is not None:
            response = (
                client.table("clinic_subscriptions")
                .update(changes)
                .eq("clinic_id", str(clinic_id))
                .execute()
            )
            if getattr(response, "data", None):
                return
            # Linha sumiu entre a leitura e a escrita (corrida):
            # cai p/ o INSERT completo abaixo.
        now = datetime.now(timezone.utc)
        payload: dict[str, Any] = {
            "clinic_id": str(clinic_id),
            "plan": "trial",
            "trial_ends_at": (
                now + timedelta(days=subscription.TRIAL_DAYS)
            ).isoformat(),
            "current_period_ends_at": None,
            "manually_suspended": False,
            "voice_monthly_minutes_limit": None,
        }
        payload.update(changes)
        response = (
            client.table("clinic_subscriptions").insert(payload).execute()
        )
        if not (getattr(response, "data", None) or []):
            raise RuntimeError("insert sem retorno")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao atualizar a assinatura.",
        ) from None


# ---------------------------------------------------------------------------
# Status p/ a própria clínica
# ---------------------------------------------------------------------------
@router.get("/clinics/{clinic_id}/subscription")
def get_clinic_subscription(
    clinic_id: UUID,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    client = service()
    # Qualquer papel lê o próprio status; não-membro 404 (A3) —
    # inclusive p/ clínica inexistente, sem oráculo.
    require_membership_or_404(client, clinic_id, user_id)
    return subscription.get_subscription_status(client, clinic_id)


# ---------------------------------------------------------------------------
# Admin da plataforma
# ---------------------------------------------------------------------------
@router.get("/admin/clinics")
def list_admin_clinics(
    response: Response,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=10000),
    _admin_id: str = Depends(_platform_admin_user_id),
) -> dict[str, Any]:
    client = service()
    try:
        result = (
            client.table("clinics")
            .select("id,name,created_at", count="exact")
            .order("created_at", desc=True)
            # id como desempate: created_at igual tornava a
            # paginação instável (duplicar/pular clínicas).
            .order("id", desc=True)
            .range(offset, offset + limit - 1)
            .execute()
        )
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao listar clínicas.",
        ) from None
    clinics = getattr(result, "data", None) or []
    if not isinstance(clinics, list) or any(
        not isinstance(clinic, dict) or not clinic.get("id")
        for clinic in clinics
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao listar clínicas.",
        )
    total = getattr(result, "count", None)
    if total is not None:
        response.headers["X-Total-Count"] = str(total)
    if not clinics:
        return {"clinics": []}

    clinic_ids = [str(clinic["id"]) for clinic in clinics]
    now = datetime.now(timezone.utc)
    subscriptions_by_clinic = _fetch_rows_by_clinic(
        client,
        "clinic_subscriptions",
        subscription.SUBSCRIPTION_COLUMNS,
        clinic_ids,
    )
    usage_by_clinic = _fetch_rows_by_clinic(
        client,
        "voice_usage_monthly",
        "clinic_id,seconds_used",
        clinic_ids,
        month=subscription.current_month_start(now).isoformat(),
    )

    items: list[dict[str, Any]] = []
    for clinic in clinics:
        clinic_id = str(clinic["id"])
        usage_row = usage_by_clinic.get(clinic_id)
        # Sem linha de uso = 0; linha PRESENTE com seconds_used
        # malformado é 503 (varredura nº 5: antes virava 0 em
        # silêncio — e NaN/infinito derrubava a lista com
        # ValueError/OverflowError soltos).
        usage_seconds: int | float = 0
        if usage_row is not None:
            raw_usage = usage_row.get("seconds_used")
            if (
                isinstance(raw_usage, bool)
                or not isinstance(raw_usage, (int, float))
                or (isinstance(raw_usage, float) and not math.isfinite(raw_usage))
            ):
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Falha ao listar clínicas.",
                )
            usage_seconds = raw_usage
        status_payload = subscription.build_status(
            clinic_id,
            subscriptions_by_clinic.get(clinic_id),
            max(0, int(usage_seconds)),
            now=now,
        )
        # Shape do contrato /admin: sem support_contact, com
        # name/created_at da clínica.
        status_payload.pop("support_contact", None)
        items.append(
            {
                "clinic_id": clinic_id,
                "name": clinic.get("name"),
                "created_at": to_jsonable(clinic.get("created_at")),
                **{
                    key: value
                    for key, value in status_payload.items()
                    if key != "clinic_id"
                },
            }
        )
    return {"clinics": items}


def _fetch_rows_by_clinic(
    client: Any,
    table: str,
    columns: str,
    clinic_ids: list[str],
    month: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Linhas de várias clínicas numa query só (lista do admin).

    Tabela ausente (pré-delta) = nenhuma linha (trial legado p/
    todas); erro real = 503 (A4).
    """
    query = client.table(table).select(columns).in_("clinic_id", clinic_ids)
    if month is not None:
        query = query.eq("month", month)
    try:
        response = query.execute()
    except Exception as exc:
        if subscription.is_missing_table(exc, table):
            return {}
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao listar clínicas.",
        ) from None
    rows = getattr(response, "data", None) or []
    # Linha malformada/sem clinic_id não é descartada em silêncio
    # (viraria trial legado na lista do admin): 503 (A4).
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not row.get("clinic_id")
        for row in rows
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao listar clínicas.",
        )
    return {str(row["clinic_id"]): row for row in rows}


@router.post("/admin/clinics/{clinic_id}/activate")
def activate_clinic(
    clinic_id: UUID,
    body: ActivateBody,
    user_id: str = Depends(_platform_admin_user_id),
) -> dict[str, Any]:
    client = service()
    with _ADMIN_WRITE_LOCK:
        _clinic_or_404(client, clinic_id)
        existing_row = subscription.fetch_subscription_row(client, clinic_id)
        now = datetime.now(timezone.utc)
        # Renovação: base = max(agora, vencimento atual) só quando o
        # plano já é active e o vencimento está no futuro — ativar em
        # trial/grace/suspensa conta a partir de agora. O status
        # derivado valida a linha (malformada = 503, sem ativar).
        current = subscription.build_status(clinic_id, existing_row, 0, now=now)
        base = now
        if current["plan"] == "active" and current["deadline_at"]:
            deadline = datetime.fromisoformat(current["deadline_at"])
            base = max(now, deadline)
        try:
            new_deadline = base + timedelta(days=body.days)
        except OverflowError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Falha ao atualizar a assinatura.",
            ) from None
        # Auditoria ANTES da escrita (ver docstring do módulo):
        # falha de auditoria não ativa nada e o retry não soma
        # os dias duas vezes.
        audit_or_503(
            clinic_id,
            user_id,
            "subscription.activate",
            "clinic_subscriptions",
            clinic_id,
        )
        _write_subscription(
            client,
            clinic_id,
            existing_row,
            {
                "plan": "active",
                "current_period_ends_at": new_deadline.isoformat(),
                "manually_suspended": False,
            },
        )
    return subscription.get_subscription_status(client, clinic_id)


@router.post("/admin/clinics/{clinic_id}/suspend")
def suspend_clinic(
    clinic_id: UUID,
    body: dict[str, Any] | None = Body(default=None),
    user_id: str = Depends(_platform_admin_user_id),
) -> dict[str, Any]:
    client = service()
    with _ADMIN_WRITE_LOCK:
        _clinic_or_404(client, clinic_id)
        existing_row = subscription.fetch_subscription_row(client, clinic_id)
        audit_or_503(
            clinic_id,
            user_id,
            "subscription.suspend",
            "clinic_subscriptions",
            clinic_id,
        )
        _write_subscription(
            client,
            clinic_id,
            existing_row,
            {"manually_suspended": True},
        )
    return subscription.get_subscription_status(client, clinic_id)


@router.patch("/admin/clinics/{clinic_id}/voice-limit")
def set_voice_limit(
    clinic_id: UUID,
    body: VoiceLimitBody,
    user_id: str = Depends(_platform_admin_user_id),
) -> dict[str, Any]:
    client = service()
    with _ADMIN_WRITE_LOCK:
        _clinic_or_404(client, clinic_id)
        existing_row = subscription.fetch_subscription_row(client, clinic_id)
        audit_or_503(
            clinic_id,
            user_id,
            "subscription.voice_limit",
            "clinic_subscriptions",
            clinic_id,
        )
        _write_subscription(
            client,
            clinic_id,
            existing_row,
            {"voice_monthly_minutes_limit": body.voice_monthly_minutes_limit},
        )
    return subscription.get_subscription_status(client, clinic_id)
