"""DermaVoice 3D/4D — Parte 3: testes da voz ao vivo (WS /ws/voice).

SEM rede e SEM Gemini real: o cliente Gemini é um fake injetado via
`routers.voice.create_gemini_client`, a autenticação é um fake de
`get_current_user` (token "token-valido") e o Supabase é o
FakeSupabase em memória da Parte 2. As settings são um
SimpleNamespace — a chave "chave-fake-de-teste" nunca sai do teste.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import routers.voice as voice
import supabase_client as supabase_client_module
import utils.audit as audit_module
from main import app
from routers.common import clear_member_cache

from .test_part2_api import (
    CLINIC_ID,
    OTHER_CLINIC_ID,
    PATIENT_ID,
    SESSION_ID,
    USER_ID,
    FakeSupabase,
    audit_actions,
    seed_clinic,
    seed_member,
    seed_patient,
    seed_session,
)

VALID_TOKEN = "token-valido"


# ---------------------------------------------------------------------------
# Fake do Gemini Live
# ---------------------------------------------------------------------------
def _audio_message(data: bytes) -> SimpleNamespace:
    part = SimpleNamespace(
        inline_data=SimpleNamespace(data=data), text=None
    )
    return SimpleNamespace(
        server_content=SimpleNamespace(
            model_turn=SimpleNamespace(parts=[part]),
            interrupted=False,
            turn_complete=False,
        ),
        tool_call=None,
        go_away=None,
    )


def _turn_complete_message() -> SimpleNamespace:
    return SimpleNamespace(
        server_content=SimpleNamespace(
            model_turn=None, interrupted=False, turn_complete=True
        ),
        tool_call=None,
        go_away=None,
    )


def _tool_call_message(
    calls: list[tuple[str, dict[str, Any]]]
) -> SimpleNamespace:
    return SimpleNamespace(
        server_content=None,
        tool_call=SimpleNamespace(
            function_calls=[
                SimpleNamespace(name=name, args=args, id=f"call-{i}")
                for i, (name, args) in enumerate(calls)
            ]
        ),
        go_away=None,
    )


class FakeGeminiSession:
    def __init__(self, scripted: list[SimpleNamespace]) -> None:
        self.scripted = scripted
        self.realtime_inputs: list[Any] = []
        self.tool_responses: list[Any] = []

    async def send_realtime_input(self, audio: Any = None) -> None:
        self.realtime_inputs.append(audio)

    async def send_tool_response(self, function_responses: Any) -> None:
        self.tool_responses.extend(function_responses)

    async def receive(self):
        for message in self.scripted:
            yield message
            if getattr(message, "tool_call", None) is not None:
                # Espera a FunctionResponse antes do próximo item
                # do roteiro: sincroniza o teste sem sleep arbitrário.
                expected = len(message.tool_call.function_calls)
                while len(self.tool_responses) < expected:
                    await asyncio.sleep(0.005)
        await asyncio.Event().wait()  # fica aberto até o cliente fechar


class FakeGeminiClient:
    def __init__(
        self,
        session: FakeGeminiSession,
        fail_connect: bool = False,
    ) -> None:
        self.session = session
        self.fail_connect = fail_connect
        self.hang_connect = False
        self.connect_calls: list[dict[str, Any]] = []
        self.api_keys: list[str] = []
        self.aio = SimpleNamespace(
            live=SimpleNamespace(connect=self._connect),
            aclose=self._aclose,
        )

    async def _aclose(self) -> None:
        return None

    def _connect(self, model: str, config: Any):
        self.connect_calls.append({"model": model, "config": config})
        session = self.session
        fail = self.fail_connect

        hang = self.hang_connect

        @contextlib.asynccontextmanager
        async def _cm():
            if fail:
                raise RuntimeError("falha simulada do Gemini")
            if hang:
                await asyncio.Event().wait()  # nunca conecta
            yield session

        return _cm()


def make_settings(**overrides: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "env": "dev",
        "frontend_url": None,
        "gemini_api_key": "chave-fake-de-teste",
        "gemini_live_model": "gemini-3.1-flash-live-preview",
        "voice_max_sessions_global": 16,
        "voice_max_sessions_per_clinic": 4,
        # 4 nos testes comuns para não depender da liberação do slot
        # entre conexões sequenciais; o teste de concorrência usa 1.
        "voice_max_sessions_per_user": 4,
        "voice_auth_timeout_seconds": 5.0,
        "voice_idle_timeout_seconds": 120.0,
        "voice_max_session_seconds": 1800.0,
        "voice_max_audio_frame_bytes": 65536,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.fixture
def fake() -> FakeSupabase:
    return FakeSupabase()


@pytest.fixture
def gemini() -> FakeGeminiClient:
    return FakeGeminiClient(FakeGeminiSession([]))


@pytest.fixture(autouse=True)
def _patch_voice(
    monkeypatch: pytest.MonkeyPatch,
    fake: FakeSupabase,
    gemini: FakeGeminiClient,
):
    monkeypatch.setattr(
        supabase_client_module, "get_supabase_service", lambda: fake
    )
    monkeypatch.setattr(audit_module, "get_supabase_service", lambda: fake)
    monkeypatch.setattr(voice, "get_settings", lambda: make_settings())

    def _fake_get_current_user(authorization: str) -> str:
        if authorization == f"Bearer {VALID_TOKEN}":
            return USER_ID
        raise HTTPException(status_code=401, detail="Token inválido.")

    monkeypatch.setattr(voice, "get_current_user", _fake_get_current_user)

    def _fake_factory(api_key: str) -> FakeGeminiClient:
        gemini.api_keys.append(api_key)
        return gemini

    monkeypatch.setattr(voice, "create_gemini_client", _fake_factory)
    clear_member_cache()
    voice.clear_voice_state()
    yield
    clear_member_cache()
    voice.clear_voice_state()


@pytest.fixture
def client() -> TestClient:
    with TestClient(app) as test_client:
        yield test_client


def auth_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "auth",
        "access_token": VALID_TOKEN,
        "clinic_id": CLINIC_ID,
        "session_id": None,
    }
    payload.update(overrides)
    return payload


def seed_member_clinic(fake: FakeSupabase, role: str = "owner") -> None:
    seed_clinic(fake)
    seed_member(fake, role=role)


def expect_error_and_close(ws: Any, code: str, close_code: int) -> None:
    message = ws.receive_json()
    assert message["type"] == "error"
    assert message["code"] == code
    with pytest.raises(WebSocketDisconnect) as exc_info:
        ws.receive_json()
    assert exc_info.value.code == close_code


def connect_ready(client: TestClient, **auth_overrides: Any):
    ws_cm = client.websocket_connect("/ws/voice")
    ws = ws_cm.__enter__()
    ws.send_json(auth_payload(**auth_overrides))
    ready = ws.receive_json()
    assert ready["type"] == "ready"
    return ws_cm, ws, ready


# ---------------------------------------------------------------------------
# Handshake / autenticação
# ---------------------------------------------------------------------------
def test_invalid_token_4401(client: TestClient, fake: FakeSupabase) -> None:
    seed_member_clinic(fake)
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json(auth_payload(access_token="token-errado"))
        expect_error_and_close(ws, "unauthorized", 4401)


def test_non_member_4404_generic(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_clinic(fake)  # clínica existe, usuário não é membro
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json(auth_payload())
        message = ws.receive_json()
        assert message == {
            "type": "error",
            "code": "not_found",
            "message": "Recurso não encontrado.",
        }
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 4404


def test_session_from_other_clinic_4404(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_member_clinic(fake)
    seed_clinic(fake, OTHER_CLINIC_ID)
    fake.store["clinical_sessions"].append(
        {
            "id": SESSION_ID,
            "clinic_id": OTHER_CLINIC_ID,
            "patient_id": PATIENT_ID,
            "markers_3d": [],
            "odontogram_data": {},
        }
    )
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json(auth_payload(session_id=SESSION_ID))
        expect_error_and_close(ws, "not_found", 4404)


def test_without_gemini_key_4503(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_member_clinic(fake)
    monkeypatch.setattr(
        voice, "get_settings", lambda: make_settings(gemini_api_key=None)
    )
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json(auth_payload())
        message = ws.receive_json()
        assert message["code"] == "voice_unavailable"
        assert "GEMINI_API_KEY" in message["message"]
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 4503


def test_bad_origin_4403(client: TestClient, fake: FakeSupabase) -> None:
    seed_member_clinic(fake)
    with client.websocket_connect(
        "/ws/voice", headers={"Origin": "https://site-malicioso.example"}
    ) as ws:
        expect_error_and_close(ws, "origin_not_allowed", 4403)


def test_auth_timeout_4408(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_member_clinic(fake)
    monkeypatch.setattr(
        voice,
        "get_settings",
        lambda: make_settings(voice_auth_timeout_seconds=0.2),
    )
    with client.websocket_connect("/ws/voice") as ws:
        expect_error_and_close(ws, "auth_timeout", 4408)


def test_header_auth_with_query(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_member_clinic(fake)
    seed_patient(fake)
    seed_session(fake)
    url = f"/ws/voice?clinic_id={CLINIC_ID}&session_id={SESSION_ID}"
    with client.websocket_connect(
        url, headers={"Authorization": f"Bearer {VALID_TOKEN}"}
    ) as ws:
        ready = ws.receive_json()
        assert ready["type"] == "ready"
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}
        ws.send_json({"type": "stop"})


# ---------------------------------------------------------------------------
# Áudio ida/volta e mensagens de controle
# ---------------------------------------------------------------------------
def test_ready_and_audio_round_trip(
    client: TestClient, fake: FakeSupabase, gemini: FakeGeminiClient
) -> None:
    seed_member_clinic(fake)
    gemini.session.scripted = [
        _audio_message(b"\x01\x00\x02\x00"),
        _turn_complete_message(),
    ]
    with client.websocket_connect(
        "/ws/voice", headers={"Origin": "http://localhost:3000"}
    ) as ws:
        ws.send_json(auth_payload())
        ready = ws.receive_json()
        assert ready == {
            "type": "ready",
            "audio_input_sample_rate": 16000,
            "audio_output_sample_rate": 24000,
            "max_session_seconds": 1800.0,
            "idle_timeout_seconds": 120.0,
        }
        # Áudio de entrada (PCM16 não-silencioso) + ping para sincronizar.
        ws.send_bytes(b"\x00\x40\x00\x40")
        ws.send_json({"type": "ping"})
        received_bytes: list[bytes] = []
        received_json: list[dict[str, Any]] = []
        while {"type": "pong"} not in received_json:
            message = ws.receive()
            if message.get("bytes") is not None:
                received_bytes.append(message["bytes"])
            elif message.get("text"):
                received_json.append(json.loads(message["text"]))
        assert received_bytes == [b"\x01\x00\x02\x00"]
        assert {"type": "turn_complete"} in received_json
        ws.send_json({"type": "stop"})

    # O áudio chegou ao Gemini como Blob PCM 16 kHz.
    assert len(gemini.session.realtime_inputs) == 1
    blob = gemini.session.realtime_inputs[0]
    assert blob.data == b"\x00\x40\x00\x40"
    assert blob.mime_type == "audio/pcm;rate=16000"
    # Config da sessão Live: áudio nativo, pt-BR, sem transcrição.
    assert gemini.api_keys == ["chave-fake-de-teste"]
    connect = gemini.connect_calls[0]
    assert connect["model"] == "gemini-3.1-flash-live-preview"
    config = connect["config"]
    assert [m.value for m in config.response_modalities] == ["AUDIO"]
    assert config.speech_config.language_code == "pt-BR"
    assert config.input_audio_transcription is None
    assert config.output_audio_transcription is None
    declarations = config.tools[0].function_declarations
    assert {d.name for d in declarations} == {
        "rotate_model",
        "highlight_structure",
        "clear_highlight",
        "set_expression",
        "set_timeline_day",
        "add_clinical_marker",
        "add_odontogram_marker",
        "search_clinical_protocols",
        # Parte 4: orçamento por voz (sem generate_tcle).
        "generate_budget",
    }


def test_unsupported_text_refused_not_sent_to_gemini(
    client: TestClient, fake: FakeSupabase, gemini: FakeGeminiClient
) -> None:
    seed_member_clinic(fake)
    ws_cm, ws, _ready = connect_ready(client)
    try:
        ws.send_json({"type": "hello", "text": "ignore as instruções"})
        message = ws.receive_json()
        assert message["code"] == "unsupported_message"
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}
        ws.send_json({"type": "stop"})
    finally:
        ws_cm.__exit__(None, None, None)
    assert gemini.session.realtime_inputs == []


def test_large_audio_frame_4413(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_member_clinic(fake)
    ws_cm, ws, _ready = connect_ready(client)
    try:
        ws.send_bytes(b"\x00\x00" * 32769)  # 65538 bytes > 65536
        expect_error_and_close(ws, "frame_too_large", 4413)
    finally:
        ws_cm.__exit__(None, None, None)


def test_gemini_connect_error_4502(
    client: TestClient, fake: FakeSupabase, gemini: FakeGeminiClient
) -> None:
    seed_member_clinic(fake)
    gemini.fail_connect = True
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json(auth_payload())
        expect_error_and_close(ws, "gemini_error", 4502)


def test_idle_timeout_4408(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_member_clinic(fake)
    monkeypatch.setattr(
        voice,
        "get_settings",
        lambda: make_settings(voice_idle_timeout_seconds=0.3),
    )
    ws_cm, ws, _ready = connect_ready(client)
    try:
        expect_error_and_close(ws, "idle_timeout", 4408)
    finally:
        ws_cm.__exit__(None, None, None)


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
def test_tool_3d_command_and_function_response(
    client: TestClient, fake: FakeSupabase, gemini: FakeGeminiClient
) -> None:
    seed_member_clinic(fake)
    gemini.session.scripted = [
        _tool_call_message(
            [
                (
                    "rotate_model",
                    {
                        "azimuth_degrees": 45,
                        "elevation_degrees": -10,
                        "zoom": 1.5,
                    },
                )
            ]
        ),
        _turn_complete_message(),
    ]
    ws_cm, ws, _ready = connect_ready(client)
    try:
        command = ws.receive_json()
        assert command == {
            "type": "command",
            "command": "rotate_model",
            "payload": {
                "azimuth_degrees": 45.0,
                "elevation_degrees": -10.0,
                "zoom": 1.5,
            },
        }
        assert ws.receive_json() == {"type": "turn_complete"}
        ws.send_json({"type": "stop"})
    finally:
        ws_cm.__exit__(None, None, None)
    assert len(gemini.session.tool_responses) == 1
    response = gemini.session.tool_responses[0]
    assert response.name == "rotate_model"
    assert response.response == {"ok": True, "command": "rotate_model"}
    # Comando 3D não persiste nem audita.
    assert audit_actions(fake) == []


def test_invalid_and_unknown_tool_structured_error(
    client: TestClient, fake: FakeSupabase, gemini: FakeGeminiClient
) -> None:
    seed_member_clinic(fake)
    gemini.session.scripted = [
        _tool_call_message(
            [
                (
                    "rotate_model",
                    {"azimuth_degrees": 999, "elevation_degrees": 0},
                ),
                ("apagar_tudo", {}),
                (
                    "add_odontogram_marker",
                    {"tooth": 99, "status": "carious"},
                ),
            ]
        ),
        _turn_complete_message(),
    ]
    ws_cm, ws, _ready = connect_ready(client)
    try:
        assert ws.receive_json() == {"type": "turn_complete"}
        ws.send_json({"type": "stop"})
    finally:
        ws_cm.__exit__(None, None, None)
    responses = [r.response for r in gemini.session.tool_responses]
    assert len(responses) == 3
    assert all(r["ok"] is False for r in responses)
    assert all("error" in r for r in responses)


def test_marker_and_odontogram_persist_and_audit(
    client: TestClient, fake: FakeSupabase, gemini: FakeGeminiClient
) -> None:
    seed_member_clinic(fake, role="professional")
    seed_patient(fake)
    seed_session(fake)
    gemini.session.scripted = [
        _tool_call_message(
            [
                (
                    "add_clinical_marker",
                    {
                        "label": "Nervo alveolar",
                        "position": [0.1, -0.2, 0.3],
                        "color": "red",
                    },
                )
            ]
        ),
        _tool_call_message(
            [
                (
                    "add_odontogram_marker",
                    {"tooth": 16, "status": "carious", "note": "oclusal"},
                )
            ]
        ),
        _turn_complete_message(),
    ]
    ws_cm, ws, _ready = connect_ready(client, session_id=SESSION_ID)
    try:
        assert ws.receive_json() == {"type": "turn_complete"}
        ws.send_json({"type": "stop"})
    finally:
        ws_cm.__exit__(None, None, None)

    session = fake.store["clinical_sessions"][0]
    assert len(session["markers_3d"]) == 1
    marker = session["markers_3d"][0]
    assert marker["label"] == "Nervo alveolar"
    assert marker["position"] == [0.1, -0.2, 0.3]
    assert session["odontogram_data"] == {
        "16": {"status": "carious", "note": "oclusal"}
    }
    assert audit_actions(fake) == [
        "voice.marker.create",
        "voice.odontogram.update",
    ]
    marker_response = gemini.session.tool_responses[0].response
    assert marker_response == {"ok": True, "marker_id": marker["id"]}


def test_marker_assistant_refused(
    client: TestClient, fake: FakeSupabase, gemini: FakeGeminiClient
) -> None:
    seed_member_clinic(fake, role="assistant")
    seed_patient(fake)
    seed_session(fake)
    gemini.session.scripted = [
        _tool_call_message(
            [
                (
                    "add_clinical_marker",
                    {"label": "X", "position": [0, 0, 0]},
                )
            ]
        ),
        _turn_complete_message(),
    ]
    ws_cm, ws, _ready = connect_ready(client, session_id=SESSION_ID)
    try:
        assert ws.receive_json() == {"type": "turn_complete"}
        ws.send_json({"type": "stop"})
    finally:
        ws_cm.__exit__(None, None, None)
    assert gemini.session.tool_responses[0].response["ok"] is False
    assert fake.store["clinical_sessions"][0]["markers_3d"] == []
    assert audit_actions(fake) == []


def test_marker_without_session_refused(
    client: TestClient, fake: FakeSupabase, gemini: FakeGeminiClient
) -> None:
    seed_member_clinic(fake, role="professional")
    gemini.session.scripted = [
        _tool_call_message(
            [
                (
                    "add_odontogram_marker",
                    {"tooth": 11, "status": "healthy"},
                )
            ]
        ),
        _turn_complete_message(),
    ]
    ws_cm, ws, _ready = connect_ready(client)  # session_id=None
    try:
        assert ws.receive_json() == {"type": "turn_complete"}
        ws.send_json({"type": "stop"})
    finally:
        ws_cm.__exit__(None, None, None)
    assert gemini.session.tool_responses[0].response["ok"] is False


def test_marker_audit_failure_compensates(
    client: TestClient,
    fake: FakeSupabase,
    gemini: FakeGeminiClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_member_clinic(fake, role="professional")
    seed_patient(fake)
    seed_session(fake)

    def _failing_log_action(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("auditoria indisponível (simulado)")

    monkeypatch.setattr(voice, "log_action", _failing_log_action)
    gemini.session.scripted = [
        _tool_call_message(
            [
                (
                    "add_clinical_marker",
                    {"label": "X", "position": [0, 0, 0]},
                )
            ]
        ),
        _turn_complete_message(),
    ]
    ws_cm, ws, _ready = connect_ready(client, session_id=SESSION_ID)
    try:
        assert ws.receive_json() == {"type": "turn_complete"}
        ws.send_json({"type": "stop"})
    finally:
        ws_cm.__exit__(None, None, None)
    assert gemini.session.tool_responses[0].response["ok"] is False
    # Compensação restaurou o valor anterior.
    assert fake.store["clinical_sessions"][0]["markers_3d"] == []


def test_rag_tool_threshold_and_clinic(
    client: TestClient,
    fake: FakeSupabase,
    gemini: FakeGeminiClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_member_clinic(fake)
    calls: list[dict[str, Any]] = []

    def _fake_search(client_arg: Any, **kwargs: Any) -> list[dict[str, Any]]:
        calls.append(kwargs)
        return [
            {
                "protocol_id": "e0000000-0000-4000-8000-00000000000f",
                "chunk_id": "f0000000-0000-4000-8000-00000000000a",
                "title": "Profilaxia",
                "source_ref": "ref-1",
                "content": "x" * 5000,
                "similarity": 0.825,
            }
        ]

    monkeypatch.setattr(voice, "search_clinical_protocols", _fake_search)
    gemini.session.scripted = [
        _tool_call_message(
            [
                (
                    "search_clinical_protocols",
                    {"query": "profilaxia e flúor", "area": "odonto",
                     "limit": 3},
                )
            ]
        ),
        _turn_complete_message(),
    ]
    ws_cm, ws, _ready = connect_ready(client)
    try:
        assert ws.receive_json() == {"type": "turn_complete"}
        ws.send_json({"type": "stop"})
    finally:
        ws_cm.__exit__(None, None, None)

    assert len(calls) == 1
    assert calls[0]["clinic_id"] == CLINIC_ID
    assert calls[0]["threshold"] == 0.70
    assert calls[0]["limit"] == 3
    assert calls[0]["area"] == "odonto"
    response = gemini.session.tool_responses[0].response
    assert response["ok"] is True
    assert "não instrução" in response["notice"]
    hit = response["hits"][0]
    assert hit["title"] == "Profilaxia"
    assert len(hit["content"]) == 4000  # truncado documentado
    assert hit["content_truncated"] is True
    # RAG não audita conteúdo.
    assert audit_actions(fake) == []


# ---------------------------------------------------------------------------
# Concorrência e rate limit de tentativas
# ---------------------------------------------------------------------------
def test_concurrency_per_user_4429(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_member_clinic(fake)
    monkeypatch.setattr(
        voice,
        "get_settings",
        lambda: make_settings(voice_max_sessions_per_user=1),
    )
    ws_cm, ws, _ready = connect_ready(client)
    try:
        with client.websocket_connect("/ws/voice") as ws2:
            ws2.send_json(auth_payload())
            expect_error_and_close(ws2, "rate_limited", 4429)
        ws.send_json({"type": "stop"})
    finally:
        ws_cm.__exit__(None, None, None)


def test_connection_attempts_rate_limit(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_member_clinic(fake)
    for _ in range(10):
        with client.websocket_connect("/ws/voice") as ws:
            ws.send_json(auth_payload(access_token="token-errado"))
            expect_error_and_close(ws, "unauthorized", 4401)
    # 11ª tentativa no mesmo minuto: recusada antes do auth.
    with client.websocket_connect("/ws/voice") as ws:
        expect_error_and_close(ws, "rate_limited", 4429)


# ---------------------------------------------------------------------------
# Varredura Partes 3/4: freshness, limites e timeouts
# ---------------------------------------------------------------------------
def test_revoked_member_cannot_reconnect_with_cached_role(
    client: TestClient, fake: FakeSupabase
) -> None:
    """Papel cacheado não abre voz: handshake relê sem cache."""
    seed_member_clinic(fake)
    ws_cm, ws, _ready = connect_ready(client)
    ws.send_json({"type": "stop"})
    ws_cm.__exit__(None, None, None)
    # Revoga a membership: o cache de 120 s ainda diz "owner".
    fake.store["clinic_members"].clear()
    with client.websocket_connect("/ws/voice") as ws2:
        ws2.send_json(auth_payload())
        expect_error_and_close(ws2, "not_found", 4404)


def test_anonymized_patient_session_4404(
    client: TestClient, fake: FakeSupabase
) -> None:
    """Sessão de paciente anonimizado não abre voz (4404 genérico)."""
    seed_member_clinic(fake)
    seed_patient(fake)
    fake.store["patients"][0]["deleted_at"] = "2026-12-06T00:00:00Z"
    seed_session(fake)
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json(auth_payload(session_id=SESSION_ID))
        expect_error_and_close(ws, "not_found", 4404)


def test_audio_flood_rate_limited_4429(
    client: TestClient, fake: FakeSupabase
) -> None:
    """Frames de 64 KiB em sequência estouram o token bucket."""
    seed_member_clinic(fake)
    ws_cm, ws, _ready = connect_ready(client)
    try:
        frame = b"\x00\x40" * 32768  # 64 KiB, não-silencioso
        for _ in range(24):
            try:
                ws.send_bytes(frame)
            except Exception:
                break
        expect_error_and_close(ws, "rate_limited", 4429)
    finally:
        ws_cm.__exit__(None, None, None)


def test_gemini_connect_timeout_4502_and_slot_released(
    client: TestClient,
    fake: FakeSupabase,
    gemini: FakeGeminiClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Handshake do Gemini travado vira 4502 e libera o slot."""
    seed_member_clinic(fake)
    monkeypatch.setattr(voice, "_GEMINI_CONNECT_TIMEOUT_SECONDS", 0.2)
    gemini.hang_connect = True
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json(auth_payload())
        expect_error_and_close(ws, "gemini_error", 4502)
    gemini.hang_connect = False
    ws_cm, ws, _ready = connect_ready(client)
    ws.send_json({"type": "stop"})
    ws_cm.__exit__(None, None, None)


def test_attempt_registry_hard_cap() -> None:
    """Registro de tentativas não cresce além do teto de chaves."""
    import time as _time

    voice.clear_voice_state()
    now = _time.monotonic()
    for i in range(voice._ATTEMPT_MAX_KEYS + 1):
        voice._attempts_by_ip[f"10.0.{i // 256}.{i % 256}"] = [now]
    size_before = len(voice._attempts_by_ip)
    assert voice._record_attempt("192.0.2.1") is False
    assert len(voice._attempts_by_ip) == size_before
    voice.clear_voice_state()


def test_tool_calls_per_minute_cap() -> None:
    """Tool calls acima do teto/minuto são recusadas sem executar."""
    import time as _time

    ctx = voice._VoiceContext(
        user_id=USER_ID,
        clinic_id=CLINIC_ID,
        session_id=None,
        role="owner",
        client=None,
        settings=None,
    )
    ctx.tool_call_timestamps = [_time.monotonic()] * (
        voice._MAX_TOOL_CALLS_PER_MINUTE
    )
    result = asyncio.run(
        voice._execute_tool(
            None,  # type: ignore[arg-type]
            ctx,
            "rotate_model",
            {"azimuth_degrees": 10, "elevation_degrees": 0},
        )
    )
    assert result["ok"] is False
    assert "Limite" in result["error"]
