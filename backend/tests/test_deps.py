"""DermaVoice 3D/4D — Parte 1: testes de deps.get_current_user().

Cobre o gargalo corrigido em 05/12/2026: a segunda chamada com o
mesmo token NÃO deve bater de novo no Supabase Auth (cache em memória,
TTL 120 s). O cliente anon é mockado — nenhum teste toca na rede.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

import deps as deps_module
from deps import get_current_user


@pytest.fixture(autouse=True)
def _clear_token_cache() -> None:
    deps_module._token_cache.clear()
    yield
    deps_module._token_cache.clear()


def _mock_auth_client(user_id: str) -> MagicMock:
    client = MagicMock()
    client.auth.get_user.return_value = MagicMock(
        user=MagicMock(id=user_id)
    )
    return client


def test_second_call_uses_cache() -> None:
    """Mesmo token 2x: auth.get_user chamado só 1x (cache)."""
    client = _mock_auth_client("user-123")
    with patch.object(deps_module, "get_supabase_anon", return_value=client):
        assert get_current_user("Bearer token-abc") == "user-123"
        assert get_current_user("Bearer token-abc") == "user-123"
    assert client.auth.get_user.call_count == 1


def test_different_tokens_call_auth_again() -> None:
    """Token diferente não usa o cache do outro."""
    client = _mock_auth_client("user-123")
    with patch.object(deps_module, "get_supabase_anon", return_value=client):
        get_current_user("Bearer token-abc")
        get_current_user("Bearer token-xyz")
    assert client.auth.get_user.call_count == 2


def test_missing_token_raises_401() -> None:
    """Sem header Authorization, 401 sem tocar no Auth."""
    with pytest.raises(HTTPException) as excinfo:
        get_current_user(None)
    assert excinfo.value.status_code == 401


def test_invalid_token_raises_401() -> None:
    """Token rejeitado pelo Auth vira 401."""
    client = MagicMock()
    client.auth.get_user.side_effect = Exception("invalid token")
    with patch.object(deps_module, "get_supabase_anon", return_value=client):
        with pytest.raises(HTTPException) as excinfo:
            get_current_user("Bearer token-ruim")
    assert excinfo.value.status_code == 401


def test_jwt_exp_non_finite_returns_none() -> None:
    """exp=Infinity forjado não derruba o auth (OverflowError)."""
    import base64

    payload = base64.urlsafe_b64encode(b'{"exp": Infinity}').decode()
    token = f"header.{payload.rstrip('=')}.assinatura"
    assert deps_module.jwt_expires_at(token) is None
