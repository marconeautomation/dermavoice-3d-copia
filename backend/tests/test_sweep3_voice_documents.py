"""DermaVoice 3D/4D — varredura nº 3, frente 3 (voz + documentos).

Testes das correções comportamentais desta varredura, sem rede:
- 422 não ecoa `input` (CPF/snapshot não voltam no corpo do erro);
- teto de corpo vale p/ chunked (413), não só Content-Length;
- CORS expõe X-Total-Count/Content-Disposition/Retry-After;
- imagem do PDF é reduzida/re-encodada (snapshot denso) e respeita
  EXIF; imagem animada é recusada; texto do PDF sem controles;
- slot de geração de documentos com teto por usuário;
- voz: guarda de tamanho de args com orçamento de nós, watchdog com
  teto na revalidação de papel, chunk/call patológicos do Gemini;
- anonimizar paciente exige papel fresco (revogação vale na hora);
- schemas: posição de marcador ±10/finita, datas plausíveis;
- FRONTEND_URL normalizada p/ origem; token gigante recusado;
- cache de papel não é sobrescrito por consulta antiga;
- busca RAG: similaridade limitada e erro genérico de embedding.
"""

from __future__ import annotations

import asyncio
import io
import os
import time
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

import main as main_module
import routers.common as common
import routers.documents as documents
import routers.protocols as protocols
import routers.voice as voice
import supabase_client as supabase_client_module
import utils.audit as audit_module
from config import Settings
from deps import get_current_user
from main import app
from routers.common import clear_member_cache
from routers.protocols import RagSearchError, clear_embed_cache
from routers.schemas import PatientCreate, SessionCreate

from .test_part2_api import (
    CLINIC_ID,
    PATIENT_ID,
    PROTOCOL_ID,
    USER_ID,
    FakeSupabase,
    audit_actions,
    seed_clinic,
    seed_member,
    seed_patient,
    seed_protocol,
)


@pytest.fixture
def fake() -> FakeSupabase:
    return FakeSupabase()


@pytest.fixture(autouse=True)
def _patch_supabase(monkeypatch: pytest.MonkeyPatch, fake: FakeSupabase):
    monkeypatch.setattr(
        supabase_client_module, "get_supabase_service", lambda: fake
    )
    monkeypatch.setattr(audit_module, "get_supabase_service", lambda: fake)
    clear_member_cache()
    clear_embed_cache()
    main_module.clear_rate_limit_state()
    yield
    clear_member_cache()
    clear_embed_cache()
    main_module.clear_rate_limit_state()


@pytest.fixture
def client() -> TestClient:
    app.dependency_overrides[get_current_user] = lambda: USER_ID
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# 422 sem eco de input + teto de corpo chunked + CORS
# ---------------------------------------------------------------------------
def test_422_does_not_echo_cpf_input(client: TestClient) -> None:
    resp = client.post(
        "/patients",
        json={
            "clinic_id": CLINIC_ID,
            "full_name": "Paciente",
            "cpf": "52998224725EXTRAEXTRA",
        },
    )
    assert resp.status_code == 422
    assert "52998224725" not in resp.text
    assert "input" not in resp.json()["detail"][0]


def test_422_does_not_echo_snapshot_input(client: TestClient) -> None:
    big = "A" * 6_000_000
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle",
        json={
            "patient_id": PATIENT_ID,
            "procedure_title": "t",
            "procedure_description": "d",
            "benefits": "b",
            "risks": "r",
            "alternatives": "a",
            "snapshot_base64": big,
        },
    )
    assert resp.status_code == 422
    assert len(resp.content) < 2000


def test_chunked_body_over_limit_is_413(client: TestClient) -> None:
    def gen():
        yield (
            b'{"clinic_id":"' + CLINIC_ID.encode() + b'","full_name":"'
        )
        yield b"A" * (11 * 1024 * 1024)
        yield b'"}'

    resp = client.post(
        "/patients",
        content=gen(),
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 413


def test_chunked_small_body_still_works(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_clinic(fake)
    seed_member(fake)

    def gen():
        yield b'{"clinic_id":"' + CLINIC_ID.encode() + b'",'
        yield b'"full_name":"Paciente Chunked"}'

    resp = client.post(
        "/patients",
        content=gen(),
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 201
    assert resp.json()["full_name"] == "Paciente Chunked"


def test_cors_exposes_pagination_and_download_headers(
    client: TestClient,
) -> None:
    resp = client.get(
        "/health", headers={"Origin": "http://localhost:3000"}
    )
    exposed = resp.headers.get("access-control-expose-headers", "")
    assert "X-Total-Count" in exposed
    assert "Content-Disposition" in exposed
    assert "Retry-After" in exposed


# ---------------------------------------------------------------------------
# Documentos: imagem do PDF, slot por usuário, texto sem controles
# ---------------------------------------------------------------------------
def _dense_png(width: int = 2400, height: int = 1400) -> bytes:
    # Ruído cinza aleatório: PNG denso como snapshot de modelo com
    # muito detalhe (geração rápida, sem loop em Python).
    img = Image.frombytes(
        "L", (width, height), os.urandom(width * height)
    ).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_pdf_image_is_downscaled_and_reencoded() -> None:
    png = _dense_png()
    image = documents._scaled_pdf_image(png, 150, 105)
    assert image is not None
    # ~300 dpi de 150 mm = 1772 px no maior lado.
    assert image.imageWidth <= 1772
    assert image.imageHeight <= 1772


def test_pdf_image_respects_exif_orientation() -> None:
    img = Image.new("RGB", (200, 100), (255, 0, 0))
    exif = Image.Exif()
    exif[274] = 6  # girar 90°
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    image = documents._scaled_pdf_image(buf.getvalue(), 42, 22)
    assert image is not None
    assert image.imageHeight > image.imageWidth


def test_animated_image_is_rejected() -> None:
    frame1 = Image.new("RGB", (10, 10), (255, 0, 0))
    frame2 = Image.new("RGB", (10, 10), (0, 255, 0))
    buf = io.BytesIO()
    frame1.save(
        buf, format="PNG", save_all=True, append_images=[frame2],
        duration=100, loop=0,
    )
    with pytest.raises(HTTPException) as excinfo:
        documents._validate_image_bytes(buf.getvalue(), 1024 * 1024)
    assert excinfo.value.status_code == 422


def test_pdf_text_strips_control_chars() -> None:
    paragraph = documents._p("abc\x00\x01\x0bdef", documents._styles()["body"])
    assert "\x00" not in paragraph.text
    assert "\x0b" not in paragraph.text
    assert "abc" in paragraph.text and "def" in paragraph.text


def test_document_slot_per_user_cap() -> None:
    with documents._document_slot("user-a"):
        with documents._document_slot("user-a"):
            # Terceiro slot do mesmo usuário: saturação.
            with pytest.raises(HTTPException) as excinfo:
                with documents._document_slot("user-a"):
                    pass
            assert excinfo.value.status_code == 503
            # Outro usuário ainda tem slot (teto global é 4).
            with documents._document_slot("user-b"):
                pass
    # Liberados: contagem não vaza.
    assert documents._document_user_counts == {}


# ---------------------------------------------------------------------------
# Voz: args, watchdog, upstream patológico
# ---------------------------------------------------------------------------
def test_voice_args_size_budget() -> None:
    legit = {"items": [{"description": "x", "quantity": 1}] * 50}
    assert voice._args_size_ok(legit)
    nested: Any = "x"
    for _ in range(6):
        nested = [nested] * 100
    assert not voice._args_size_ok(nested)
    assert not voice._args_size_ok({"k" * 200: 1})
    deep: Any = 1
    for _ in range(50):
        deep = [deep]
    assert not voice._args_size_ok(deep)


def _voice_ctx(**overrides: Any) -> voice._VoiceContext:
    settings = SimpleNamespace(
        voice_idle_timeout_seconds=120.0,
        voice_max_session_seconds=1800.0,
        voice_max_audio_frame_bytes=65536,
    )
    ctx = voice._VoiceContext(
        user_id=USER_ID,
        clinic_id=CLINIC_ID,
        session_id=None,
        role="owner",
        client=None,
        settings=settings,
    )
    for key, value in overrides.items():
        setattr(ctx, key, value)
    return ctx


def test_watchdog_role_recheck_has_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(voice, "_ROLE_RECHECK_SECONDS", 0.01)
    monkeypatch.setattr(voice, "_ROLE_RECHECK_TIMEOUT_SECONDS", 0.05)

    def slow_role(ctx: Any) -> str:
        time.sleep(0.6)
        return "owner"

    monkeypatch.setattr(voice, "_fresh_member_role", slow_role)
    ctx = _voice_ctx()
    ctx.settings.voice_idle_timeout_seconds = 0.5
    ctx.settings.voice_max_session_seconds = 5.0
    started = time.monotonic()
    with pytest.raises(voice._VoiceClose) as excinfo:
        asyncio.run(asyncio.wait_for(voice._watchdog(ctx), timeout=5))
    assert excinfo.value.close_code == 4503
    # Sem o teto, o watchdog esperaria a consulta inteira (0,6 s)
    # antes de qualquer outra checagem; com o teto de 0,05 s ele
    # encerra fail-closed (o restante é o shutdown do executor do
    # asyncio.run aguardando a thread órfã do teste).
    assert time.monotonic() - started < 1.2


class _FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[Any] = []

    async def send_json(self, payload: Any) -> None:
        self.sent.append(payload)

    async def send_bytes(self, data: bytes) -> None:
        self.sent.append(data)


def _gemini_session(messages: list[Any]) -> Any:
    class _Session:
        async def receive(self):
            for message in messages:
                yield message

        async def send_tool_response(self, function_responses: Any) -> None:
            pass

    return _Session()


def test_gemini_oversized_audio_chunk_closes() -> None:
    part = SimpleNamespace(
        inline_data=SimpleNamespace(data=b"\x00" * (1024 * 1024 + 2))
    )
    message = SimpleNamespace(
        server_content=SimpleNamespace(
            model_turn=SimpleNamespace(parts=[part]),
            interrupted=False,
            turn_complete=False,
        ),
        tool_call=None,
        go_away=None,
    )
    with pytest.raises(voice._VoiceClose) as excinfo:
        asyncio.run(
            voice._gemini_to_browser(
                _FakeWebSocket(), _voice_ctx(), _gemini_session([message])
            )
        )
    assert excinfo.value.close_code == 4502


def test_gemini_too_many_function_calls_closes() -> None:
    calls = [
        SimpleNamespace(name="rotate_model", args={}, id=f"c{i}")
        for i in range(voice._MAX_FUNCTION_CALLS_TOTAL_PER_MESSAGE + 1)
    ]
    message = SimpleNamespace(
        server_content=None,
        tool_call=SimpleNamespace(function_calls=calls),
        go_away=None,
    )
    with pytest.raises(voice._VoiceClose) as excinfo:
        asyncio.run(
            voice._gemini_to_browser(
                _FakeWebSocket(), _voice_ctx(), _gemini_session([message])
            )
        )
    assert excinfo.value.close_code == 4502


# ---------------------------------------------------------------------------
# Pacientes/protocolos/schemas/config/deps/cache/RAG
# ---------------------------------------------------------------------------
def test_anonymize_requires_fresh_role(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_patient(fake)
    # Prime o cache de papel como owner.
    assert client.get(f"/patients/{PATIENT_ID}").status_code == 200
    # Revogação no banco: cache ainda diz owner, papel fresco não.
    fake.store["clinic_members"][0]["role"] = "assistant"
    resp = client.delete(f"/patients/{PATIENT_ID}")
    assert resp.status_code == 403
    assert fake.store["patients"][0]["deleted_at"] is None


def test_protocol_delete_twice_second_is_404_single_audit(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_protocol(fake)
    assert client.delete(f"/protocols/{PROTOCOL_ID}").status_code == 200
    assert client.delete(f"/protocols/{PROTOCOL_ID}").status_code == 404
    assert audit_actions(fake).count("protocol.delete") == 1


def test_marker_position_bounds_and_finite() -> None:
    base = {"clinic_id": CLINIC_ID, "patient_id": PATIENT_ID, "mode": "odonto"}
    with pytest.raises(ValidationError):
        SessionCreate(
            **base,
            markers_3d=[{"id": "m", "label": "x", "position": [11, 0, 0]}],
        )
    with pytest.raises(ValidationError):
        SessionCreate(
            **base,
            markers_3d=[
                {"id": "m", "label": "x", "position": [float("nan"), 0, 0]}
            ],
        )
    ok = SessionCreate(
        **base,
        markers_3d=[{"id": "m", "label": "x", "position": [1, -2, 0.5]}],
    )
    assert ok.markers_3d[0].position == (1.0, -2.0, 0.5)


def test_patient_dates_must_be_plausible() -> None:
    with pytest.raises(ValidationError):
        PatientCreate(
            clinic_id=CLINIC_ID,
            full_name="Paciente",
            birth_date=date.today() + timedelta(days=1),
        )
    with pytest.raises(ValidationError):
        PatientCreate(
            clinic_id=CLINIC_ID,
            full_name="Paciente",
            lgpd_consent_at=datetime.now(timezone.utc) + timedelta(days=30),
        )


def test_frontend_url_normalized_to_origin() -> None:
    settings = Settings(
        _env_file=None, frontend_url="https://app.exemplo.com/app?x=1"
    )
    assert settings.frontend_url == "https://app.exemplo.com"
    with pytest.raises(ValidationError):
        Settings(_env_file=None, frontend_url="app.exemplo.com")


def test_oversized_token_rejected() -> None:
    with pytest.raises(HTTPException) as excinfo:
        get_current_user("Bearer " + "a" * 8193)
    assert excinfo.value.status_code == 401


def test_member_cache_stale_query_does_not_overwrite() -> None:
    clear_member_cache()
    common._member_cache_put(USER_ID, CLINIC_ID, "assistant")
    # Consulta antiga (começou antes da gravação acima) com papel velho.
    common._member_cache_put(
        USER_ID, CLINIC_ID, "owner", queried_at=time.monotonic() - 60
    )
    assert common._member_cache_get(USER_ID, CLINIC_ID) == "assistant"


def test_rag_similarity_clamped_and_embed_error_generic(
    monkeypatch: pytest.MonkeyPatch, fake: FakeSupabase
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "chave-fake-de-teste")
    monkeypatch.setattr(
        protocols, "gemini_embed", lambda q, k: [0.1] * 768
    )
    fake.rpc_results = [
        {
            "protocol_id": PROTOCOL_ID,
            "chunk_id": "d0000000-0000-4000-8000-000000000001",
            "title": "Protocolo",
            "source_ref": None,
            "content": "trecho",
            "similarity": 1.0000001,
        }
    ]
    hits = protocols.search_clinical_protocols(
        fake, clinic_id=CLINIC_ID, query="profilaxia"
    )
    assert hits[0]["similarity"] == 1.0

    clear_embed_cache()

    def boom(q: str, k: str) -> list[float]:
        raise RuntimeError("detalhe interno qualquer")

    monkeypatch.setattr(protocols, "gemini_embed", boom)
    with pytest.raises(RagSearchError) as excinfo:
        protocols.search_clinical_protocols(
            fake, clinic_id=CLINIC_ID, query="outra consulta"
        )
    assert excinfo.value.status_code == 502
