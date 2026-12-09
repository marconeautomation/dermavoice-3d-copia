"""DermaVoice 3D/4D — Parte 1: testes de utils/audit.py.

Cobre o gargalo corrigido em 05/12/2026: ids malformados devem
falhar rápido com ValueError, antes de qualquer chamada ao banco.
O cliente service_role é mockado — nenhum teste toca na rede.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

import utils.audit as audit_module
from utils.audit import log_action

CLINIC_ID = "a0000000-0000-4000-8000-00000000000a"
USER_ID = "52b75888-a9b8-4ea0-97cf-65d3226487d5"


def _mock_service_client() -> MagicMock:
    client = MagicMock()
    client.table.return_value.insert.return_value.execute.return_value = (
        MagicMock(data=[{"id": "log-1"}])
    )
    return client


def test_invalid_clinic_id_raises_before_db_call() -> None:
    """clinic_id malformado: ValueError e nenhuma chamada ao banco."""
    client = _mock_service_client()
    with patch.object(audit_module, "get_supabase_service", return_value=client):
        with pytest.raises(ValueError, match="clinic_id"):
            log_action("nao-e-uuid", USER_ID, "patient.create", "patients")
    client.table.assert_not_called()


def test_valid_ids_insert() -> None:
    """Ids válidos: INSERT acontece e retorna o registro."""
    client = _mock_service_client()
    with patch.object(audit_module, "get_supabase_service", return_value=client):
        result = log_action(CLINIC_ID, USER_ID, "patient.create", "patients", None)
    assert result == {"id": "log-1"}
    client.table.assert_called_once_with("audit_logs")


def test_empty_action_raises() -> None:
    """action vazia: ValueError, sem chamada ao banco."""
    client = _mock_service_client()
    with patch.object(audit_module, "get_supabase_service", return_value=client):
        with pytest.raises(ValueError, match="action"):
            log_action(CLINIC_ID, USER_ID, "  ", "patients")
    client.table.assert_not_called()
