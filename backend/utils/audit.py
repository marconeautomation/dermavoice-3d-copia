"""DermaVoice 3D/4D — Parte 1: escritor de audit_logs.

Decisão v1.3: o escritor é o backend (service_role), chamado em cada
mutação — não um trigger de banco.

USADA A PARTIR DA PARTE 2; nesta Parte 1 a tabela nasce vazia por
desenho: não existe endpoint de mutação (só /health, /health/db e /),
então nada chama log_action() ainda.

Retenção: audit_logs cresce sem limite — reter 180 dias e arquivar/apagar
em job da Parte 2 (débito explícito, não resolvido nesta parte).
"""

from __future__ import annotations

import uuid
from typing import Any

from supabase_client import get_supabase_service


def _require_uuid(value: str | None, label: str) -> str | None:
    """Valida o formato UUID antes de bater no banco (falha rápida).

    Sem isso, um id malformado só falhava no INSERT do PostgREST,
    com erro de banco pouco claro — e, pior, um log de auditoria
    perdido por erro de formato passaria despercebido até a Parte 2.
    """
    if value is None:
        return None
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"{label} inválido: esperado UUID, recebido {value!r}.") from None


def log_action(
    clinic_id: str,
    user_id: str | None,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
) -> dict[str, Any]:
    """Registra uma ação em public.audit_logs com o cliente service_role.

    Args:
        clinic_id: UUID da clínica (tenant) da ação.
        user_id: UUID do usuário (auth.users) que executou a ação, ou None
            para ações de sistema.
        action: verbo da ação, ex.: "patient.create", "session.delete".
        resource_type: tipo do recurso, ex.: "patients", "clinical_sessions".
        resource_id: UUID do recurso afetado, se houver.

    Returns:
        O registro inserido, como retornado pelo PostgREST.

    Raises:
        Exception: se a inserção falhar (o chamador decide se a mutação
            deve ser revertida; a partir da Parte 2).
    """
    client = get_supabase_service()
    if not clinic_id:
        raise ValueError("clinic_id é obrigatório: auditoria sem tenant não existe.")
    if not action or not action.strip():
        raise ValueError("action não pode ser vazia.")
    if not resource_type or not resource_type.strip():
        raise ValueError("resource_type não pode ser vazio.")
    payload: dict[str, Any] = {
        "clinic_id": _require_uuid(clinic_id, "clinic_id"),
        "user_id": _require_uuid(user_id, "user_id"),
        "action": action.strip(),
        "resource_type": resource_type.strip(),
        "resource_id": _require_uuid(resource_id, "resource_id"),
    }
    response = client.table("audit_logs").insert(payload).execute()
    data = getattr(response, "data", None) or []
    if not data:
        raise RuntimeError("Falha ao registrar audit_logs: sem retorno do banco.")
    return data[0]
