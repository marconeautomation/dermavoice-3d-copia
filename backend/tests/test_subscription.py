"""DermaVoice 3D/4D — comercialização: assinatura por clínica.

SEM rede: FakeSupabase em memória da Parte 2 (com as tabelas do
delta 027) + dependency_overrides de autenticação. A semântica
real de RLS/trigger/RPC é provada pelo teste SQL 028 (ROLLBACK);
aqui prova-se o comportamento do backend: derivação de estado,
gate de escrita 402, limite de voz, admin da plataforma e o
fallback pré-delta.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import deps as deps_module
import routers.voice as voice
import subscription
import supabase_client as supabase_client_module
import utils.audit as audit_module
from deps import get_current_user, get_current_user_identity
from main import app, clear_rate_limit_state
from routers.common import clear_member_cache

from .test_part2_api import (
    CLINIC_ID,
    OTHER_CLINIC_ID,
    USER_ID,
    FakeSupabase,
    audit_actions,
    seed_clinic,
    seed_member,
)

ADMIN_ID = "72b75888-a9b8-4ea0-97cf-65d3226487d5"
ADMIN_EMAIL = "admin@example.com"
MISSING_CLINIC_ID = "f0000000-0000-4000-8000-000000000099"


# ---------------------------------------------------------------------------
# Fixtures e seeds
# ---------------------------------------------------------------------------
@pytest.fixture
def fake() -> FakeSupabase:
    return FakeSupabase()


@pytest.fixture(autouse=True)
def _patch_backend(
    monkeypatch: pytest.MonkeyPatch, fake: FakeSupabase
):
    monkeypatch.setattr(
        supabase_client_module, "get_supabase_service", lambda: fake
    )
    monkeypatch.setattr(audit_module, "get_supabase_service", lambda: fake)
    # Ambiente determinístico, independente do backend/.env local.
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


@pytest.fixture
def client() -> TestClient:
    app.dependency_overrides[get_current_user] = lambda: USER_ID
    return TestClient(app)


@pytest.fixture
def admin_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("PLATFORM_ADMIN_EMAILS", ADMIN_EMAIL)
    app.dependency_overrides[get_current_user_identity] = lambda: (
        ADMIN_ID,
        ADMIN_EMAIL,
    )
    return TestClient(app)


def seed_subscription(
    fake: FakeSupabase,
    clinic_id: str = CLINIC_ID,
    **overrides: Any,
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    row: dict[str, Any] = {
        "clinic_id": clinic_id,
        "plan": "trial",
        "trial_ends_at": (now + timedelta(days=30)).isoformat(),
        "current_period_ends_at": None,
        "manually_suspended": False,
        "voice_monthly_minutes_limit": None,
    }
    row.update(overrides)
    fake.store["clinic_subscriptions"].append(row)
    return row


def seed_usage(
    fake: FakeSupabase,
    seconds: int,
    clinic_id: str = CLINIC_ID,
    month: str | None = None,
) -> dict[str, Any]:
    row = {
        "clinic_id": clinic_id,
        "month": month or subscription.current_month_start().isoformat(),
        "seconds_used": seconds,
        "sessions_count": 1,
    }
    fake.store["voice_usage_monthly"].append(row)
    return row


def seed_member_clinic(
    fake: FakeSupabase, role: str = "owner"
) -> None:
    seed_clinic(fake)
    seed_member(fake, role=role)


def suspended_row(fake: FakeSupabase) -> dict[str, Any]:
    return seed_subscription(fake, manually_suspended=True)


# ---------------------------------------------------------------------------
# Derivação de estado pelas datas
# ---------------------------------------------------------------------------
def test_derive_trial_grace_suspended_active() -> None:
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    settings = SimpleNamespace(
        voice_monthly_minutes=300, support_contact=""
    )

    def status(**row: Any) -> dict[str, Any]:
        base = {
            "clinic_id": CLINIC_ID,
            "plan": "trial",
            "trial_ends_at": (now + timedelta(days=10)).isoformat(),
            "current_period_ends_at": None,
            "manually_suspended": False,
            "voice_monthly_minutes_limit": None,
        }
        base.update(row)
        return subscription.build_status(
            CLINIC_ID, base, 0, settings=settings, now=now
        )

    trial = status()
    assert trial["state"] == "trial"
    assert trial["read_only"] is False
    assert trial["days_remaining"] == 10

    # Venceu há 3 dias: grace, uso completo.
    grace = status(
        trial_ends_at=(now - timedelta(days=3)).isoformat()
    )
    assert grace["state"] == "grace"
    assert grace["read_only"] is False
    assert grace["days_remaining"] == 0
    assert grace["grace_ends_at"] == (
        now + timedelta(days=4)
    ).isoformat()

    # Venceu há 8 dias (graça de 7 acabou): suspensa, somente leitura.
    suspended = status(
        trial_ends_at=(now - timedelta(days=8)).isoformat()
    )
    assert suspended["state"] == "suspended"
    assert suspended["read_only"] is True

    # Plano pago dentro do período: active.
    active = status(
        plan="active",
        trial_ends_at=(now - timedelta(days=40)).isoformat(),
        current_period_ends_at=(now + timedelta(days=20)).isoformat(),
    )
    assert active["state"] == "active"
    assert active["plan"] == "active"
    assert active["days_remaining"] == 20

    # Suspensão manual vence qualquer data futura.
    manual = status(manually_suspended=True)
    assert manual["state"] == "suspended"
    assert manual["read_only"] is True
    assert manual["manually_suspended"] is True

    # Sem linha (pré-delta): trial legado sem vencimento, liberado.
    legacy = subscription.build_status(
        CLINIC_ID, None, 0, settings=settings, now=now
    )
    assert legacy["state"] == "trial"
    assert legacy["deadline_at"] is None
    assert legacy["grace_ends_at"] is None
    assert legacy["days_remaining"] is None
    assert legacy["read_only"] is False


def test_days_remaining_and_month_use_fortaleza() -> None:
    # 2026-12-06T02:30Z ainda é 05/12 23:30 em Fortaleza (UTC-3):
    # vencimento em 06/12 (Fortaleza) está a 1 dia civil, não 0.
    now = datetime(2026, 12, 6, 2, 30, tzinfo=timezone.utc)
    deadline = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    settings = SimpleNamespace(
        voice_monthly_minutes=300, support_contact=""
    )
    payload = subscription.build_status(
        CLINIC_ID,
        {
            "clinic_id": CLINIC_ID,
            "plan": "trial",
            "trial_ends_at": deadline.isoformat(),
            "current_period_ends_at": None,
            "manually_suspended": False,
            "voice_monthly_minutes_limit": None,
        },
        0,
        settings=settings,
        now=now,
    )
    assert payload["days_remaining"] == 1

    # 2027-01-01T02:00Z ainda é dezembro em Fortaleza.
    month = subscription.current_month_start(
        datetime(2027, 1, 1, 2, 0, tzinfo=timezone.utc)
    )
    assert month.isoformat() == "2026-12-01"


# ---------------------------------------------------------------------------
# GET /clinics/{id}/subscription
# ---------------------------------------------------------------------------
def test_get_subscription_member_shape(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SUPPORT_CONTACT", "suporte@example.com")
    seed_member_clinic(fake, role="assistant")
    seed_subscription(fake)
    seed_usage(fake, 90)
    resp = client.get(f"/clinics/{CLINIC_ID}/subscription")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {
        "clinic_id",
        "state",
        "plan",
        "deadline_at",
        "grace_ends_at",
        "days_remaining",
        "read_only",
        "manually_suspended",
        "voice_monthly_minutes_limit",
        "voice_minutes_used",
        "voice_minutes_remaining",
        "support_contact",
    }
    assert body["clinic_id"] == CLINIC_ID
    assert body["state"] == "trial"
    assert body["voice_monthly_minutes_limit"] == 300
    assert body["voice_minutes_used"] == 1.5
    assert body["voice_minutes_remaining"] == 298.5
    assert body["support_contact"] == "suporte@example.com"


def test_get_subscription_non_member_and_missing_404(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_clinic(fake)
    seed_subscription(fake)
    # Clínica existe, usuário não é membro: 404 (A3).
    assert client.get(f"/clinics/{CLINIC_ID}/subscription").status_code == 404
    # Clínica inexistente: mesmo 404.
    resp = client.get(f"/clinics/{MISSING_CLINIC_ID}/subscription")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Recurso não encontrado."


# ---------------------------------------------------------------------------
# Gate de escrita: suspensa somente leitura, grace escreve
# ---------------------------------------------------------------------------
def test_suspended_clinic_write_402_reads_ok(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_member_clinic(fake)
    suspended_row(fake)
    resp = client.post(
        "/patients",
        json={"clinic_id": CLINIC_ID, "full_name": "Maria Silva"},
    )
    assert resp.status_code == 402
    detail = resp.json()["detail"]
    assert detail["code"] == "subscription_suspended"
    assert "somente leitura" in detail["message"]
    assert fake.store["patients"] == []

    # Leituras seguem disponíveis.
    assert client.get(f"/patients?clinic_id={CLINIC_ID}").status_code == 200
    status_resp = client.get(f"/clinics/{CLINIC_ID}/subscription")
    assert status_resp.status_code == 200
    assert status_resp.json()["read_only"] is True


def test_grace_clinic_still_writes(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_member_clinic(fake)
    seed_subscription(
        fake,
        trial_ends_at=(
            datetime.now(timezone.utc) - timedelta(days=2)
        ).isoformat(),
    )
    resp = client.post(
        "/patients",
        json={"clinic_id": CLINIC_ID, "full_name": "Maria Silva"},
    )
    assert resp.status_code == 201


def test_delete_clinic_not_gated_by_subscription(
    client: TestClient, fake: FakeSupabase
) -> None:
    # Apagar o tenant é eliminação LGPD (N7): nem suspensa bloqueia.
    seed_member_clinic(fake)
    suspended_row(fake)
    resp = client.delete(f"/clinics/{CLINIC_ID}")
    assert resp.status_code == 200
    assert resp.json()["deleted"] is True


# ---------------------------------------------------------------------------
# Limite de voz
# ---------------------------------------------------------------------------
def test_require_voice_allowed_limit_and_remaining(
    fake: FakeSupabase,
) -> None:
    seed_member_clinic(fake)
    seed_subscription(fake, voice_monthly_minutes_limit=60)
    seed_usage(fake, 60 * 60 - 120)
    assert subscription.require_voice_allowed(fake, CLINIC_ID) == 120.0

    fake.store["voice_usage_monthly"][0]["seconds_used"] = 60 * 60
    with pytest.raises(Exception) as excinfo:
        subscription.require_voice_allowed(fake, CLINIC_ID)
    assert excinfo.value.status_code == 402
    assert excinfo.value.detail["code"] == "voice_limit_reached"


def test_record_voice_usage_sums_in_fortaleza_month(
    fake: FakeSupabase,
) -> None:
    seed_member_clinic(fake)
    # Sessão que termina 2027-01-01T02:00Z conta em dezembro
    # (ainda 31/12 em Fortaleza).
    subscription.record_voice_usage(
        fake,
        CLINIC_ID,
        90,
        now=datetime(2027, 1, 1, 2, 0, tzinfo=timezone.utc),
    )
    subscription.record_voice_usage(
        fake,
        CLINIC_ID,
        30,
        now=datetime(2027, 1, 1, 2, 0, tzinfo=timezone.utc),
    )
    rows = fake.store["voice_usage_monthly"]
    assert len(rows) == 1
    assert rows[0]["month"] == "2026-12-01"
    assert rows[0]["seconds_used"] == 120
    assert rows[0]["sessions_count"] == 2
    # Best-effort: cliente quebrado não levanta.
    broken = MagicMock()
    broken.rpc.side_effect = RuntimeError("banco fora")
    subscription.record_voice_usage(broken, CLINIC_ID, 60)


# ---------------------------------------------------------------------------
# Voz (WebSocket): recusa 4402 e teto da sessão
# ---------------------------------------------------------------------------
class _FakeGeminiSession:
    async def send_realtime_input(self, audio: Any = None) -> None:
        return None

    async def send_tool_response(self, function_responses: Any) -> None:
        return None

    async def receive(self):
        await asyncio.Event().wait()
        yield  # pragma: no cover


class _FakeGeminiClient:
    def __init__(self) -> None:
        self.session = _FakeGeminiSession()
        self.aio = SimpleNamespace(
            live=SimpleNamespace(connect=self._connect),
            aclose=self._aclose,
        )

    async def _aclose(self) -> None:
        return None

    def _connect(self, model: str, config: Any):
        session = self.session

        @contextlib.asynccontextmanager
        async def _cm():
            yield session

        return _cm()


def _patch_voice(
    monkeypatch: pytest.MonkeyPatch,
) -> list[Any]:
    settings = SimpleNamespace(
        env="dev",
        frontend_url=None,
        gemini_api_key="chave-fake-de-teste",
        gemini_live_model="gemini-3.1-flash-live-preview",
        voice_max_sessions_global=16,
        voice_max_sessions_per_clinic=4,
        voice_max_sessions_per_user=4,
        voice_auth_timeout_seconds=5.0,
        voice_idle_timeout_seconds=120.0,
        voice_max_session_seconds=1800.0,
        voice_max_audio_frame_bytes=65536,
    )
    monkeypatch.setattr(voice, "get_settings", lambda: settings)
    monkeypatch.setattr(
        voice, "get_current_user", lambda authorization: USER_ID
    )
    created: list[Any] = []

    def _factory(api_key: str) -> _FakeGeminiClient:
        created.append(api_key)
        return _FakeGeminiClient()

    monkeypatch.setattr(voice, "create_gemini_client", _factory)
    return created


def _voice_auth_payload() -> dict[str, Any]:
    return {
        "type": "auth",
        "access_token": "token-valido",
        "clinic_id": CLINIC_ID,
        "session_id": None,
    }


def test_voice_refused_when_suspended_4402(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = _patch_voice(monkeypatch)
    seed_member_clinic(fake)
    suspended_row(fake)
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json(_voice_auth_payload())
        message = ws.receive_json()
        assert message["type"] == "error"
        assert message["code"] == "subscription_suspended"
        with pytest.raises(WebSocketDisconnect) as excinfo:
            ws.receive_json()
        assert excinfo.value.code == 4402
    # Recusa antes do Gemini: nenhuma sessão paga foi aberta.
    assert created == []


def test_voice_refused_when_monthly_limit_reached_4402(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = _patch_voice(monkeypatch)
    seed_member_clinic(fake)
    seed_subscription(fake)
    seed_usage(fake, 300 * 60)
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json(_voice_auth_payload())
        message = ws.receive_json()
        assert message["code"] == "voice_limit_reached"
        with pytest.raises(WebSocketDisconnect) as excinfo:
            ws.receive_json()
        assert excinfo.value.code == 4402
    assert created == []


def test_voice_session_cap_is_remaining_minutes(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_voice(monkeypatch)
    seed_member_clinic(fake)
    seed_subscription(fake)
    # Restam 120s no mês: o teto da sessão cai de 1800 p/ 120.
    seed_usage(fake, 300 * 60 - 120)
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json(_voice_auth_payload())
        ready = ws.receive_json()
        assert ready["type"] == "ready"
        assert ready["max_session_seconds"] == 120.0
        ws.send_json({"type": "stop"})


# ---------------------------------------------------------------------------
# Admin da plataforma
# ---------------------------------------------------------------------------
def test_non_admin_gets_404_everywhere(
    fake: FakeSupabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLATFORM_ADMIN_EMAILS", ADMIN_EMAIL)
    seed_member_clinic(fake)
    seed_subscription(fake)
    app.dependency_overrides[get_current_user_identity] = lambda: (
        USER_ID,
        "outra-pessoa@example.com",
    )
    client = TestClient(app)
    assert client.get("/admin/clinics").status_code == 404
    assert (
        client.post(
            f"/admin/clinics/{CLINIC_ID}/activate", json={"days": 30}
        ).status_code
        == 404
    )
    assert (
        client.post(f"/admin/clinics/{CLINIC_ID}/suspend").status_code
        == 404
    )
    assert (
        client.patch(
            f"/admin/clinics/{CLINIC_ID}/voice-limit",
            json={"voice_monthly_minutes_limit": 60},
        ).status_code
        == 404
    )


def test_empty_admin_list_nobody_is_admin(
    fake: FakeSupabase,
) -> None:
    # PLATFORM_ADMIN_EMAILS vazio (fixture): nem o e-mail "admin".
    seed_member_clinic(fake)
    app.dependency_overrides[get_current_user_identity] = lambda: (
        ADMIN_ID,
        ADMIN_EMAIL,
    )
    client = TestClient(app)
    assert client.get("/admin/clinics").status_code == 404
    assert subscription.is_platform_admin(ADMIN_EMAIL) is False
    assert subscription.is_platform_admin(None) is False
    assert subscription.is_platform_admin("") is False


def test_is_platform_admin_normalizes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "PLATFORM_ADMIN_EMAILS", " Admin@Example.com , outro@example.com "
    )
    assert subscription.is_platform_admin("ADMIN@example.com") is True
    assert subscription.is_platform_admin("outro@example.com") is True
    assert subscription.is_platform_admin("terceiro@example.com") is False


def test_admin_list_clinics(
    admin_client: TestClient, fake: FakeSupabase
) -> None:
    seed_clinic(fake, CLINIC_ID)
    fake.store["clinics"][0]["created_at"] = "2026-12-01T00:00:00+00:00"
    seed_subscription(fake)
    seed_usage(fake, 600)
    seed_clinic(fake, OTHER_CLINIC_ID)
    fake.store["clinics"][1]["created_at"] = "2026-12-02T00:00:00+00:00"
    seed_subscription(
        fake, clinic_id=OTHER_CLINIC_ID, manually_suspended=True
    )
    resp = admin_client.get("/admin/clinics?limit=50&offset=0")
    assert resp.status_code == 200
    assert resp.headers["x-total-count"] == "2"
    clinics = resp.json()["clinics"]
    assert len(clinics) == 2
    by_id = {item["clinic_id"]: item for item in clinics}
    first = by_id[CLINIC_ID]
    assert first["name"] == "Clínica Teste"
    assert first["created_at"] == "2026-12-01T00:00:00+00:00"
    assert first["state"] == "trial"
    assert first["voice_minutes_used"] == 10.0
    assert "support_contact" not in first
    assert by_id[OTHER_CLINIC_ID]["state"] == "suspended"
    assert by_id[OTHER_CLINIC_ID]["read_only"] is True


def test_admin_activate_from_trial_and_audit(
    admin_client: TestClient, fake: FakeSupabase
) -> None:
    seed_member_clinic(fake)
    seed_subscription(fake, manually_suspended=True)
    resp = admin_client.post(
        f"/admin/clinics/{CLINIC_ID}/activate", json={"days": 30}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["plan"] == "active"
    assert body["state"] == "active"
    assert body["manually_suspended"] is False
    deadline = datetime.fromisoformat(body["deadline_at"])
    now = datetime.now(timezone.utc)
    assert now + timedelta(days=29) < deadline < now + timedelta(days=31)
    assert audit_actions(fake) == ["subscription.activate"]


def test_admin_renewal_extends_from_future_deadline(
    admin_client: TestClient, fake: FakeSupabase
) -> None:
    seed_member_clinic(fake)
    now = datetime.now(timezone.utc)
    seed_subscription(
        fake,
        plan="active",
        trial_ends_at=(now - timedelta(days=20)).isoformat(),
        current_period_ends_at=(now + timedelta(days=10)).isoformat(),
    )
    resp = admin_client.post(
        f"/admin/clinics/{CLINIC_ID}/activate", json={"days": 30}
    )
    assert resp.status_code == 200
    deadline = datetime.fromisoformat(resp.json()["deadline_at"])
    # Base = vencimento futuro (+10d) + 30d ≈ +40d, não +30d.
    assert now + timedelta(days=39) < deadline < now + timedelta(days=41)


def test_admin_activate_after_expiry_counts_from_now(
    admin_client: TestClient, fake: FakeSupabase
) -> None:
    seed_member_clinic(fake)
    now = datetime.now(timezone.utc)
    seed_subscription(
        fake,
        plan="active",
        trial_ends_at=(now - timedelta(days=60)).isoformat(),
        current_period_ends_at=(now - timedelta(days=2)).isoformat(),
    )
    resp = admin_client.post(
        f"/admin/clinics/{CLINIC_ID}/activate", json={"days": 30}
    )
    assert resp.status_code == 200
    deadline = datetime.fromisoformat(resp.json()["deadline_at"])
    assert now + timedelta(days=29) < deadline < now + timedelta(days=31)


def test_admin_suspend_then_activate(
    admin_client: TestClient,
    fake: FakeSupabase,
    client: TestClient,
) -> None:
    seed_member_clinic(fake)
    seed_subscription(fake)
    resp = admin_client.post(f"/admin/clinics/{CLINIC_ID}/suspend", json={})
    assert resp.status_code == 200
    assert resp.json()["state"] == "suspended"
    assert resp.json()["manually_suspended"] is True
    assert audit_actions(fake) == ["subscription.suspend"]

    # Escrita da clínica bloqueada até reativar.
    blocked = client.post(
        "/patients",
        json={"clinic_id": CLINIC_ID, "full_name": "Maria Silva"},
    )
    assert blocked.status_code == 402

    resp = admin_client.post(
        f"/admin/clinics/{CLINIC_ID}/activate", json={"days": 30}
    )
    assert resp.status_code == 200
    assert resp.json()["state"] == "active"
    created = client.post(
        "/patients",
        json={"clinic_id": CLINIC_ID, "full_name": "Maria Silva"},
    )
    assert created.status_code == 201


def test_admin_voice_limit_set_and_reset(
    admin_client: TestClient, fake: FakeSupabase
) -> None:
    seed_member_clinic(fake)
    seed_subscription(fake)
    resp = admin_client.patch(
        f"/admin/clinics/{CLINIC_ID}/voice-limit",
        json={"voice_monthly_minutes_limit": 60},
    )
    assert resp.status_code == 200
    assert resp.json()["voice_monthly_minutes_limit"] == 60

    resp = admin_client.patch(
        f"/admin/clinics/{CLINIC_ID}/voice-limit",
        json={"voice_monthly_minutes_limit": None},
    )
    assert resp.status_code == 200
    # null volta ao padrão da env (300 na fixture).
    assert resp.json()["voice_monthly_minutes_limit"] == 300
    assert audit_actions(fake) == [
        "subscription.voice_limit",
        "subscription.voice_limit",
    ]


def test_admin_validation_and_missing_clinic(
    admin_client: TestClient, fake: FakeSupabase
) -> None:
    seed_member_clinic(fake)
    seed_subscription(fake)
    for payload in ({"days": 0}, {"days": 3661}, {"days": True}, {}):
        resp = admin_client.post(
            f"/admin/clinics/{CLINIC_ID}/activate", json=payload
        )
        assert resp.status_code == 422, payload
    for payload in (
        {"voice_monthly_minutes_limit": 0},
        {"voice_monthly_minutes_limit": True},
        {},
    ):
        resp = admin_client.patch(
            f"/admin/clinics/{CLINIC_ID}/voice-limit", json=payload
        )
        assert resp.status_code == 422, payload
    resp = admin_client.post(
        f"/admin/clinics/{MISSING_CLINIC_ID}/activate", json={"days": 30}
    )
    assert resp.status_code == 404
    # Suspend aceita sem body (contrato: sem body ou {}).
    resp = admin_client.post(f"/admin/clinics/{CLINIC_ID}/suspend")
    assert resp.status_code == 200
    assert resp.json()["manually_suspended"] is True


def test_admin_activate_creates_missing_row(
    admin_client: TestClient, fake: FakeSupabase
) -> None:
    # Clínica sem linha (ex.: criada antes do trigger existir e
    # backfill ainda não rodado): ativar cria a assinatura.
    seed_member_clinic(fake)
    resp = admin_client.post(
        f"/admin/clinics/{CLINIC_ID}/activate", json={"days": 30}
    )
    assert resp.status_code == 200
    assert resp.json()["plan"] == "active"
    assert len(fake.store["clinic_subscriptions"]) == 1


# ---------------------------------------------------------------------------
# Fallback pré-delta e erro real (A4)
# ---------------------------------------------------------------------------
class _ApiError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class _FailingTable:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def select(self, *args: Any, **kwargs: Any) -> "_FailingTable":
        return self

    def eq(self, *args: Any, **kwargs: Any) -> "_FailingTable":
        return self

    def in_(self, *args: Any, **kwargs: Any) -> "_FailingTable":
        return self

    def limit(self, *args: Any, **kwargs: Any) -> "_FailingTable":
        return self

    def execute(self) -> Any:
        raise self._error


class _SubscriptionFailingClient:
    """Delega ao fake, exceto nas tabelas da comercialização."""

    def __init__(self, fake: FakeSupabase, error: Exception) -> None:
        self._fake = fake
        self._error = error
        self.storage = fake.storage

    def table(self, name: str) -> Any:
        if name in ("clinic_subscriptions", "voice_usage_monthly"):
            return _FailingTable(self._error)
        return self._fake.table(name)

    def rpc(self, name: str, params: dict) -> Any:
        return self._fake.rpc(name, params)


def test_pre_delta_missing_table_is_legacy_trial(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_member_clinic(fake)
    missing = _ApiError(
        "PGRST205",
        "Could not find the table 'public.clinic_subscriptions' "
        "in the schema cache",
    )
    failing = _SubscriptionFailingClient(fake, missing)
    monkeypatch.setattr(
        supabase_client_module, "get_supabase_service", lambda: failing
    )
    # Deploy antes do delta 027 não quebra: status legado e escrita
    # liberada.
    resp = client.get(f"/clinics/{CLINIC_ID}/subscription")
    assert resp.status_code == 200
    assert resp.json()["state"] == "trial"
    assert resp.json()["deadline_at"] is None
    created = client.post(
        "/patients",
        json={"clinic_id": CLINIC_ID, "full_name": "Maria Silva"},
    )
    assert created.status_code == 201


def test_real_db_error_is_503_not_fail_open(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_member_clinic(fake)
    # Erro real citando a tabela NÃO é "tabela ausente".
    error = RuntimeError(
        "permission denied for table clinic_subscriptions"
    )
    failing = _SubscriptionFailingClient(fake, error)
    monkeypatch.setattr(
        supabase_client_module, "get_supabase_service", lambda: failing
    )
    assert client.get(f"/clinics/{CLINIC_ID}/subscription").status_code == 503
    blocked = client.post(
        "/patients",
        json={"clinic_id": CLINIC_ID, "full_name": "Maria Silva"},
    )
    assert blocked.status_code == 503
    assert fake.store["patients"] == []


# ---------------------------------------------------------------------------
# Identidade com e-mail validado (deps)
# ---------------------------------------------------------------------------
def test_identity_email_comes_from_validated_auth() -> None:
    deps_module._token_cache.clear()
    auth_client = MagicMock()
    auth_client.auth.get_user.return_value = MagicMock(
        user=MagicMock(id=ADMIN_ID, email="Admin@Example.com")
    )
    with patch.object(
        deps_module, "get_supabase_anon", return_value=auth_client
    ):
        identity = deps_module.get_current_user_identity(
            "Bearer token-admin"
        )
        assert identity == (ADMIN_ID, ADMIN_EMAIL)
        # Cache guarda id+e-mail: 2ª chamada não bate no Auth.
        assert deps_module.get_current_user("Bearer token-admin") == ADMIN_ID
    assert auth_client.auth.get_user.call_count == 1
    deps_module._token_cache.clear()
