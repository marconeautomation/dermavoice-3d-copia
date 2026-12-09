"""DermaVoice 3D/4D — varredura nº 4, frente voz + documentos.

Correções comportamentais desta varredura, sem rede:
- snapshot do TCLE que não pode ser preparado p/ o PDF falha
  explícito (503), nunca gera o documento sem a imagem em silêncio;
- envios da voz têm teto de tempo (navegador que parou de ler e
  Gemini travado não seguram pump/slot com task órfã);
- origem recusada não consome o limite de tentativas por IP.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

import main as main_module
import routers.documents as documents_module
import routers.voice as voice
import supabase_client as supabase_client_module
import utils.audit as audit_module
from deps import get_current_user
from main import app
from routers.common import clear_member_cache

from .test_part2_api import CLINIC_ID, USER_ID, FakeSupabase
from .test_part4_documents import (
    FakeStorage,
    docs_bucket,
    png_base64,
    seed_all,
    tcle_payload,
)


@pytest.fixture
def fake() -> FakeSupabase:
    fake = FakeSupabase()
    fake.store["consent_documents"] = []
    fake.store["treatment_budgets"] = []
    fake.storage = FakeStorage()  # type: ignore[attr-defined]
    return fake


@pytest.fixture(autouse=True)
def _patch_supabase(monkeypatch: pytest.MonkeyPatch, fake: FakeSupabase):
    monkeypatch.setattr(
        supabase_client_module, "get_supabase_service", lambda: fake
    )
    monkeypatch.setattr(audit_module, "get_supabase_service", lambda: fake)
    clear_member_cache()
    main_module.clear_rate_limit_state()
    voice.clear_voice_state()
    yield
    clear_member_cache()
    main_module.clear_rate_limit_state()
    voice.clear_voice_state()


@pytest.fixture
def client() -> TestClient:
    app.dependency_overrides[get_current_user] = lambda: USER_ID
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_tcle_snapshot_unpreparable_fails_without_persisting(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_all(fake, role="professional")
    # Snapshot válido na entrada, mas o preparo p/ o PDF falha:
    # nada de TCLE sem a imagem pedida.
    monkeypatch.setattr(
        documents_module, "_scaled_pdf_image", lambda *args: None
    )
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle",
        json=tcle_payload(snapshot_base64=png_base64()),
    )
    assert resp.status_code == 503
    assert fake.store["consent_documents"] == []
    assert docs_bucket(fake).objects == {}


def _voice_ctx() -> voice._VoiceContext:
    return voice._VoiceContext(
        user_id=USER_ID,
        clinic_id=CLINIC_ID,
        session_id=None,
        role="owner",
        client=None,
        settings=SimpleNamespace(
            voice_idle_timeout_seconds=120.0,
            voice_max_session_seconds=1800.0,
            voice_max_audio_frame_bytes=65536,
        ),
    )


def test_voice_send_bytes_has_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(voice, "_SEND_TIMEOUT_SECONDS", 0.05)

    class StuckWebSocket:
        async def send_bytes(self, data: bytes) -> None:
            await asyncio.sleep(60)

    started = time.monotonic()
    with pytest.raises(voice._CleanClose):
        asyncio.run(
            voice._send_bytes(StuckWebSocket(), _voice_ctx(), b"\x00\x00")
        )
    assert time.monotonic() - started < 2


def test_voice_gemini_audio_send_has_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(voice, "_SEND_TIMEOUT_SECONDS", 0.05)

    class FakeWebSocket:
        async def receive(self) -> dict[str, Any]:
            return {"type": "websocket.receive", "bytes": b"\x01\x00" * 64}

        async def send_json(self, payload: Any) -> None:
            pass

    class StuckGemini:
        async def send_realtime_input(self, audio: Any) -> None:
            await asyncio.sleep(60)

    started = time.monotonic()
    with pytest.raises(voice._VoiceClose) as excinfo:
        asyncio.run(
            voice._browser_to_gemini(
                FakeWebSocket(), _voice_ctx(), StuckGemini()
            )
        )
    assert excinfo.value.close_code == 4502
    assert time.monotonic() - started < 2


def test_bad_origin_does_not_consume_attempt_limit(
    client: TestClient,
) -> None:
    # Flood cross-origin acima do limite de tentativas/min...
    for _ in range(voice._MAX_ATTEMPTS_PER_IP_PER_MINUTE + 2):
        with client.websocket_connect(
            "/ws/voice", headers={"origin": "https://evil.example"}
        ) as ws:
            message = ws.receive_json()
            assert message["code"] == "origin_not_allowed"
    # ...não pode negar a conexão legítima do mesmo IP: ela chega
    # à autenticação (4401 sem token), não ao rate limit (4429).
    with client.websocket_connect(
        "/ws/voice", headers={"origin": "http://localhost:3000"}
    ) as ws:
        ws.send_json(
            {
                "type": "auth",
                "access_token": "token-invalido",
                "clinic_id": CLINIC_ID,
                "session_id": None,
            }
        )
        message = ws.receive_json()
        assert message["code"] == "unauthorized"
