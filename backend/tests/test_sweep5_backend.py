"""DermaVoice 3D/4D — varredura nº 5 (frente backend).

Comercialização + _allowed_hosts: bypass do gate somente-leitura
por tools de voz em sessão já aberta, watchdog sem revalidar
assinatura, sessões simultâneas estourando o limite mensal,
registro de minutos com piso, linha de assinatura malformada
fail-open, enumeração do /admin via 422, ativação duplicada em
retry após falha de auditoria, lista do admin e wildcard no
TrustedHost. SEM rede (FakeSupabase da Parte 2).
"""

from __future__ import annotations

import asyncio
import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

import main as main_module
import routers.common as common_module
import routers.voice as voice
import subscription
import supabase_client as supabase_client_module
import utils.audit as audit_module
from config import Settings
from deps import get_current_user, get_current_user_identity
from main import app, clear_rate_limit_state
from routers.common import clear_member_cache

from .test_part2_api import (
    CLINIC_ID,
    OTHER_CLINIC_ID,
    SESSION_ID,
    USER_ID,
    FakeSupabase,
    seed_clinic,
    seed_member,
    seed_patient,
    seed_session,
)
from .test_subscription import ADMIN_EMAIL, ADMIN_ID, seed_subscription, seed_usage

SETTINGS = SimpleNamespace(voice_monthly_minutes=300, support_contact="")


@pytest.fixture
def fake() -> FakeSupabase:
    return FakeSupabase()


@pytest.fixture(autouse=True)
def _patch_backend(monkeypatch: pytest.MonkeyPatch, fake: FakeSupabase):
    monkeypatch.setattr(
        supabase_client_module, "get_supabase_service", lambda: fake
    )
    monkeypatch.setattr(audit_module, "get_supabase_service", lambda: fake)
    monkeypatch.setenv("PLATFORM_ADMIN_EMAILS", "")
    monkeypatch.setenv("VOICE_MONTHLY_MINUTES", "300")
    monkeypatch.setenv("SUPPORT_CONTACT", "")
    clear_member_cache()
    clear_rate_limit_state()
    voice.clear_voice_state()
    yield
    app.dependency_overrides.clear()
    clear_member_cache()
    clear_rate_limit_state()
    voice.clear_voice_state()


def _voice_ctx(fake: FakeSupabase) -> voice._VoiceContext:
    return voice._VoiceContext(
        user_id=USER_ID,
        clinic_id=CLINIC_ID,
        session_id=SESSION_ID,
        role="owner",
        client=fake,
        settings=SimpleNamespace(
            voice_idle_timeout_seconds=120.0,
            voice_max_session_seconds=1800.0,
            voice_max_audio_frame_bytes=65536,
        ),
    )


def _seed_suspended_voice(fake: FakeSupabase) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_patient(fake)
    seed_session(fake)
    seed_subscription(fake, manually_suspended=True)


# ---------------------------------------------------------------------------
# Gate somente-leitura nas tools de voz (sessão já aberta)
# ---------------------------------------------------------------------------
def test_voice_marker_blocked_when_suspended_mid_session(
    fake: FakeSupabase,
) -> None:
    _seed_suspended_voice(fake)
    result = voice._mutate_session_marker(
        _voice_ctx(fake),
        "add_clinical_marker",
        voice.AddClinicalMarkerArgs(label="Teste", position=[0.0, 0.0, 0.0]),
    )
    assert result["ok"] is False
    assert "somente leitura" in result["error"]
    assert fake.store["clinical_sessions"][0]["markers_3d"] == []


def test_voice_budget_blocked_when_suspended_mid_session(
    fake: FakeSupabase,
) -> None:
    _seed_suspended_voice(fake)
    result = voice._generate_budget_tool(
        _voice_ctx(fake),
        voice.GenerateBudgetArgs(
            items=[
                {
                    "description": "Profilaxia",
                    "quantity": 1,
                    "unit_price": "100.00",
                }
            ]
        ),
    )
    assert result["ok"] is False
    assert "somente leitura" in result["error"]
    assert fake.store.get("treatment_budgets", []) == []


def test_watchdog_closes_4402_when_suspended_mid_session(
    fake: FakeSupabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_suspended_voice(fake)
    monkeypatch.setattr(voice, "_ROLE_RECHECK_SECONDS", 0.01)
    ctx = _voice_ctx(fake)
    with pytest.raises(voice._VoiceClose) as excinfo:
        asyncio.run(asyncio.wait_for(voice._watchdog(ctx), timeout=5))
    assert excinfo.value.close_code == 4402
    assert excinfo.value.code == "subscription_suspended"


# ---------------------------------------------------------------------------
# Minutos de voz: reserva entre sessões simultâneas + teto no registro
# ---------------------------------------------------------------------------
def test_voice_reservation_shares_remaining_between_sessions() -> None:
    # Restam 120 s: a 1ª sessão reserva 120, a 2ª não recebe o
    # mesmo saldo de novo (antes cada uma ganhava 120 e o mês
    # estourava). Liberar devolve o saldo.
    assert voice._reserve_voice_seconds(CLINIC_ID, 120.0, 1800.0) == 120.0
    assert voice._reserve_voice_seconds(CLINIC_ID, 120.0, 1800.0) is None
    voice._release_voice_seconds(CLINIC_ID, 120.0)
    assert voice._reserve_voice_seconds(CLINIC_ID, 120.0, 1800.0) == 120.0

    # Saldo maior que o teto configurado: reserva só o teto e o
    # restante continua disponível p/ a próxima sessão.
    voice.clear_voice_state()
    assert voice._reserve_voice_seconds(CLINIC_ID, 3600.0, 1800.0) == 1800.0
    assert voice._reserve_voice_seconds(CLINIC_ID, 3600.0, 1800.0) == 1800.0
    assert voice._reserve_voice_seconds(CLINIC_ID, 3600.0, 1800.0) is None


def test_record_voice_usage_rounds_up(fake: FakeSupabase) -> None:
    seed_clinic(fake)
    # 0,9 s não é grátis: registra 1 s (piso permitia loop de
    # reconexão sem encostar no limite).
    subscription.record_voice_usage(fake, CLINIC_ID, 0.9)
    subscription.record_voice_usage(fake, CLINIC_ID, 60.0)
    rows = fake.store["voice_usage_monthly"]
    assert rows[0]["seconds_used"] == 61
    assert rows[0]["sessions_count"] == 2


# ---------------------------------------------------------------------------
# Linha malformada = 503 (nunca fail-open); bordas de data
# ---------------------------------------------------------------------------
def _row(**overrides: Any) -> dict[str, Any]:
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    row: dict[str, Any] = {
        "clinic_id": CLINIC_ID,
        "plan": "trial",
        "trial_ends_at": (now + timedelta(days=10)).isoformat(),
        "current_period_ends_at": None,
        "manually_suspended": False,
        "voice_monthly_minutes_limit": None,
    }
    row.update(overrides)
    return row


def test_build_status_malformed_row_is_503() -> None:
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    for overrides in (
        {"manually_suspended": "true"},
        {"manually_suspended": 1},
        {"voice_monthly_minutes_limit": 0},
        {"voice_monthly_minutes_limit": -5},
        {"voice_monthly_minutes_limit": "60"},
        {"voice_monthly_minutes_limit": True},
    ):
        with pytest.raises(HTTPException) as excinfo:
            subscription.build_status(
                CLINIC_ID, _row(**overrides), 0, settings=SETTINGS, now=now
            )
        assert excinfo.value.status_code == 503, overrides
    for usage in (math.nan, math.inf, True, "90"):
        with pytest.raises(HTTPException) as excinfo:
            subscription.build_status(
                CLINIC_ID, _row(), usage, settings=SETTINGS, now=now  # type: ignore[arg-type]
            )
        assert excinfo.value.status_code == 503, usage
    # Vencimento no ano 9999: grace estoura o datetime -> 503.
    with pytest.raises(HTTPException) as excinfo:
        subscription.build_status(
            CLINIC_ID,
            _row(trial_ends_at="9999-12-31T00:00:00+00:00"),
            0,
            settings=SETTINGS,
            now=now,
        )
    assert excinfo.value.status_code == 503


def test_derive_state_exact_boundaries() -> None:
    deadline = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    # Exatamente no vencimento ainda é trial; exatamente no fim
    # da graça ainda é grace; 1 s depois, suspensa.
    assert subscription.derive_state("trial", deadline, False, deadline)[0] == "trial"
    grace_end = deadline + timedelta(days=7)
    assert (
        subscription.derive_state("trial", deadline, False, grace_end)[0]
        == "grace"
    )
    state, _, read_only = subscription.derive_state(
        "trial", deadline, False, grace_end + timedelta(seconds=1)
    )
    assert state == "suspended"
    assert read_only is True


def test_missing_table_marker_not_fail_open() -> None:
    real_error = RuntimeError(
        "clinic_subscriptions row not found for clinic"
    )
    assert subscription.is_missing_table(real_error, "clinic_subscriptions") is False

    class _ApiError(Exception):
        code = "PGRST205"

    assert (
        subscription.is_missing_table(
            _ApiError("Could not find the table in the schema cache"),
            "clinic_subscriptions",
        )
        is True
    )


# ---------------------------------------------------------------------------
# Admin: enumeração, auditoria antes da escrita, lista
# ---------------------------------------------------------------------------
def _admin_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("PLATFORM_ADMIN_EMAILS", ADMIN_EMAIL)
    app.dependency_overrides[get_current_user_identity] = lambda: (
        ADMIN_ID,
        ADMIN_EMAIL,
    )
    app.dependency_overrides[get_current_user] = lambda: USER_ID
    return TestClient(app)


def test_non_admin_invalid_payload_still_404(
    fake: FakeSupabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLATFORM_ADMIN_EMAILS", ADMIN_EMAIL)
    seed_clinic(fake)
    app.dependency_overrides[get_current_user_identity] = lambda: (
        USER_ID,
        "outra-pessoa@example.com",
    )
    client = TestClient(app)
    # Payload/query/UUID inválidos não podem virar 422 p/ quem
    # não é admin (a superfície /admin não se anuncia).
    assert client.get("/admin/clinics?limit=0").status_code == 404
    assert (
        client.post(
            f"/admin/clinics/{CLINIC_ID}/activate", json={"days": 0}
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/admin/clinics/nao-e-uuid/activate", json={"days": 30}
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/admin/clinics/{CLINIC_ID}/voice-limit",
            json={"voice_monthly_minutes_limit": 0},
        ).status_code
        == 404
    )


def test_admin_activate_audit_failure_does_not_apply_or_double(
    fake: FakeSupabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _admin_client(monkeypatch)
    seed_clinic(fake)
    seed_subscription(fake, manually_suspended=True)

    def broken_log_action(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("auditoria fora")

    monkeypatch.setattr(common_module, "log_action", broken_log_action)
    resp = client.post(
        f"/admin/clinics/{CLINIC_ID}/activate", json={"days": 30}
    )
    assert resp.status_code == 503
    row = fake.store["clinic_subscriptions"][0]
    # Nada foi aplicado: o retry não soma dias sobre uma ativação
    # que o admin nunca viu confirmar.
    assert row["plan"] == "trial"
    assert row["manually_suspended"] is True
    assert row["current_period_ends_at"] is None

    monkeypatch.undo()
    # Reaplica os patches da fixture que o undo desfez.
    monkeypatch.setattr(
        supabase_client_module, "get_supabase_service", lambda: fake
    )
    monkeypatch.setattr(audit_module, "get_supabase_service", lambda: fake)
    monkeypatch.setenv("PLATFORM_ADMIN_EMAILS", ADMIN_EMAIL)
    monkeypatch.setenv("VOICE_MONTHLY_MINUTES", "300")
    resp = client.post(
        f"/admin/clinics/{CLINIC_ID}/activate", json={"days": 30}
    )
    assert resp.status_code == 200
    deadline = datetime.fromisoformat(resp.json()["deadline_at"])
    now = datetime.now(timezone.utc)
    assert now + timedelta(days=29) < deadline < now + timedelta(days=31)


def test_admin_list_malformed_usage_is_503(
    fake: FakeSupabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _admin_client(monkeypatch)
    seed_clinic(fake)
    seed_subscription(fake)
    seed_usage(fake, math.nan)  # type: ignore[arg-type]
    assert client.get("/admin/clinics").status_code == 503


def test_admin_list_pagination_tiebreak(
    fake: FakeSupabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _admin_client(monkeypatch)
    for clinic_id in (CLINIC_ID, OTHER_CLINIC_ID):
        seed_clinic(fake, clinic_id)
        seed_subscription(fake, clinic_id=clinic_id)
    for clinic in fake.store["clinics"]:
        clinic["created_at"] = "2026-12-01T00:00:00+00:00"
    first = client.get("/admin/clinics?limit=1&offset=0").json()["clinics"]
    second = client.get("/admin/clinics?limit=1&offset=1").json()["clinics"]
    assert len(first) == len(second) == 1
    assert first[0]["clinic_id"] != second[0]["clinic_id"]


# ---------------------------------------------------------------------------
# _allowed_hosts / config: sem wildcard
# ---------------------------------------------------------------------------
def test_allowed_hosts_rejects_wildcard_and_userinfo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        main_module,
        "settings",
        SimpleNamespace(
            frontend_url="https://app.exemplo.com",
            allowed_hosts="*,*.exemplo.com,api.exemplo.com",
        ),
    )
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME", "*")
    monkeypatch.setenv(
        "RENDER_EXTERNAL_URL", "https://usuario@evil.exemplo.com"
    )
    hosts = main_module._allowed_hosts()
    assert "*" not in hosts
    assert "*.exemplo.com" not in hosts
    assert "evil.exemplo.com" not in hosts
    assert "app.exemplo.com" in hosts
    assert "api.exemplo.com" in hosts

    monkeypatch.setenv(
        "RENDER_EXTERNAL_HOSTNAME", "dermavoice-api.onrender.com"
    )
    monkeypatch.setenv(
        "RENDER_EXTERNAL_URL", "https://dermavoice-api.onrender.com"
    )
    assert "dermavoice-api.onrender.com" in main_module._allowed_hosts()


def test_config_rejects_invalid_voice_minutes_and_wildcard_frontend() -> None:
    for value in (0, -1, "abc"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, env="dev", voice_monthly_minutes=value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, env="dev", frontend_url="https://*")
