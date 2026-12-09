"""DermaVoice 3D/4D — testes da auditoria de gargalos do BACKEND (05/12/2026).

Cobre SÓ o que a auditoria corrigiu ou mediu; os testes existentes
não foram alterados. Reutiliza o FakeSupabase de test_part2_api
(mesmo padrão: sem rede, auth por dependency_overrides).

- Middleware: TrustedHost é o mais externo; /health/db entra no
  rate limit; PATCH/DELETE entram no escopo de escrita; o estado
  do limiter é varrido quando passa do teto.
- Corpo bruto acima de 10 MiB vira 413 sem parsear.
- Listas devolvem X-Total-Count (count="exact" do PostgREST).
- PATCH de protocolo com troca de conteúdo não consulta os chunks
  (reingest_required já é True) — 1 round-trip a menos.
- Busca RAG com Gemini lento vira 502 em até 60 s (não ~183 s).
- markers_3d validado contra o schema Marker3D (espelho do frontend).
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

import main as main_module
import supabase_client as supabase_client_module
import utils.audit as audit_module
from deps import get_current_user
from main import app
from routers.common import clear_member_cache
from routers.protocols import clear_embed_cache
from tests.test_part2_api import (
    CLINIC_ID,
    PATIENT_ID,
    PROTOCOL_ID,
    SESSION_ID,
    USER_ID,
    FakeSupabase,
    seed_clinic,
    seed_member,
    seed_patient,
    seed_protocol,
    seed_session,
)

# ---------------------------------------------------------------------------
# Fake com contagem de operações (tabela, operação) — prova quantas
# idas ao PostgREST cada endpoint faz.
# ---------------------------------------------------------------------------


class _OpCountingTable:
    def __init__(self, inner: Any, name: str, log: list) -> None:
        self._inner = inner
        self._name = name
        self._log = log

    def select(self, *args: Any, **kwargs: Any) -> Any:
        self._log.append((self._name, "select"))
        return self._inner.select(*args, **kwargs)

    def insert(self, payload: Any) -> Any:
        self._log.append((self._name, "insert"))
        return self._inner.insert(payload)

    def update(self, payload: dict[str, Any]) -> Any:
        self._log.append((self._name, "update"))
        return self._inner.update(payload)

    def delete(self) -> Any:
        self._log.append((self._name, "delete"))
        return self._inner.delete()


class CountingFake(FakeSupabase):
    def __init__(self) -> None:
        super().__init__()
        self.ops: list[tuple[str, str]] = []

    def table(self, name: str) -> _OpCountingTable:
        return _OpCountingTable(super().table(name), name, self.ops)


@pytest.fixture
def fake() -> CountingFake:
    return CountingFake()


@pytest.fixture(autouse=True)
def _patch_supabase_and_keys(monkeypatch: pytest.MonkeyPatch, fake: CountingFake):
    monkeypatch.setattr(
        supabase_client_module, "get_supabase_service", lambda: fake
    )
    monkeypatch.setattr(audit_module, "get_supabase_service", lambda: fake)
    clear_member_cache()
    clear_embed_cache()
    main_module.clear_rate_limit_state()
    monkeypatch.setenv("CPF_HMAC_KEY", "t" * 32)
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
# Middleware: ordem e escopos
# ---------------------------------------------------------------------------


def test_trusted_host_is_outermost_middleware() -> None:
    """TrustedHost roda antes de CORS/rate limit (o último
    add_middleware é o mais externo): Host inválido é rejeitado
    antes de consumir cota ou ganhar headers CORS."""
    from starlette.middleware.trustedhost import TrustedHostMiddleware

    assert app.user_middleware[0].cls is TrustedHostMiddleware


def test_bad_host_rejected_with_400() -> None:
    """Host fora da allow-list vira 400 (não passa para o router)."""
    with TestClient(app, base_url="http://evil.example") as evil_client:
        assert evil_client.get("/health").status_code == 400
    with TestClient(app, base_url="http://testserver") as ok_client:
        assert ok_client.get("/health").status_code == 200


def test_health_db_is_rate_limited(
    client: TestClient, fake: CountingFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    """/health/db não é mais isento do rate limit: sem auth e sem
    limite, cada chamada custava 1 round-trip ao PostgREST."""
    monkeypatch.setenv("RATE_LIMIT_GLOBAL_PER_MIN", "3")
    for _ in range(3):
        assert client.get("/health/db").status_code == 200
    resp = client.get("/health/db")
    assert resp.status_code == 429
    assert "retry-after" in resp.headers


def test_write_scope_covers_patch_and_delete(
    client: TestClient, fake: CountingFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PATCH/DELETE entram no escopo de escrita (120/min): antes só
    o POST das coleções era limitado e um PATCH com payload de
    200 KB cabia só no global de 600/min."""
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_patient(fake)
    monkeypatch.setenv("RATE_LIMIT_WRITE_PER_MIN", "2")
    url = f"/patients/{PATIENT_ID}"
    assert client.patch(url, json={"full_name": "A"}).status_code == 200
    assert client.patch(url, json={"full_name": "B"}).status_code == 200
    resp = client.patch(url, json={"full_name": "C"})
    assert resp.status_code == 429
    assert "retry-after" in resp.headers


def test_rate_limit_env_zero_or_negative_does_not_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Env de limite 0/negativa: clamp p/ 1 (antes IndexError na
    janela vazia derrubava toda requisição com 503)."""
    for value in ("0", "-5"):
        monkeypatch.setenv("RATE_LIMIT_GLOBAL_PER_MIN", value)
        assert main_module._rate_limit_value("global", 600) == 1
    main_module.clear_rate_limit_state()
    now = time.monotonic()
    assert main_module._rate_limit_hit("global", "127.0.0.1", 0, now) is None
    assert (
        main_module._rate_limit_hit("global", "127.0.0.1", 0, now)
        is not None
    )
    main_module.clear_rate_limit_state()


def test_rate_limit_state_sweeps_stale_keys() -> None:
    """O dicionário de janelas não cresce para sempre: acima de
    5000 chaves, as janelas expiradas são varridas."""
    now = time.monotonic()
    for i in range(6000):
        main_module._rate_limit_windows[("global", f"10.0.0.{i}")] = [
            now - 120.0
        ]
    assert len(main_module._rate_limit_windows) == 6000
    main_module._rate_limit_hit("global", "127.0.0.1", 600, now)
    assert len(main_module._rate_limit_windows) < 6000
    assert ("global", "127.0.0.1") in main_module._rate_limit_windows
    main_module.clear_rate_limit_state()


# ---------------------------------------------------------------------------
# Teto de corpo bruto (413)
# ---------------------------------------------------------------------------


def test_oversized_body_413_without_parsing() -> None:
    """Corpo acima de 10 MiB vira 413 antes de ler/parsear o JSON —
    e sem precisar de token (o middleware roda antes do router)."""
    with TestClient(app) as anon_client:
        resp = anon_client.post(
            "/clinics",
            content=b"x" * (10_485_761),
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 413
        # Logo abaixo do teto, o pedido passa (e cai na validação do
        # corpo — 422, antes mesmo da auth — e não no 413).
        resp = anon_client.post(
            "/clinics",
            content=b"x" * 10_485_000,
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# X-Total-Count nas listagens
# ---------------------------------------------------------------------------


def test_list_patients_total_count_header(
    client: TestClient, fake: CountingFake
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    for i in range(5):
        seed_patient(fake, patient_id=f"c0000000-0000-4000-8000-0000000000{i:02d}")
    resp = client.get(f"/patients?clinic_id={CLINIC_ID}&limit=2&offset=0")
    assert resp.status_code == 200
    assert len(resp.json()) == 2
    assert resp.headers["x-total-count"] == "5"
    resp = client.get(f"/patients?clinic_id={CLINIC_ID}&limit=2&offset=4")
    assert len(resp.json()) == 1
    assert resp.headers["x-total-count"] == "5"


def test_list_endpoints_total_count_header(
    client: TestClient, fake: CountingFake
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_patient(fake)
    seed_session(fake)
    seed_session(fake, session_id="d0000000-0000-4000-8000-00000000000f")
    seed_protocol(fake)
    seed_protocol(fake, protocol_id="e0000000-0000-4000-8000-000000000011", clinic_id=None)
    resp = client.get(f"/sessions?clinic_id={CLINIC_ID}")
    assert resp.headers["x-total-count"] == "2"
    resp = client.get(f"/protocols?clinic_id={CLINIC_ID}")
    # Protocolo próprio + global (o de outra clínica fica fora).
    assert resp.headers["x-total-count"] == "2"
    assert len(resp.json()) == 2
    resp = client.get("/clinics")
    assert resp.headers["x-total-count"] == "1"


# ---------------------------------------------------------------------------
# PATCH de protocolo: 1 round-trip a menos com troca de conteúdo
# ---------------------------------------------------------------------------


def test_patch_protocol_content_change_skips_chunk_check(
    client: TestClient, fake: CountingFake
) -> None:
    """Com content_changed, reingest_required já é True — a consulta
    de existência de chunks era 1 round-trip redundante (o PATCH
    fazia 6 chamadas ao PostgREST; caiu p/ 5). Comercialização
    (delta 027): o gate de assinatura soma 1 select em
    clinic_subscriptions por escrita — 6 no total, de propósito
    (suspensão vale na hora, sem cache)."""
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_protocol(fake)
    assert fake.store["protocol_chunks"] == []
    resp = client.patch(
        f"/protocols/{PROTOCOL_ID}", json={"content": "Novo conteúdo"}
    )
    assert resp.status_code == 200
    assert resp.json()["reingest_required"] is True
    chunk_ops = [op for table, op in fake.ops if table == "protocol_chunks"]
    assert chunk_ops == ["delete"]
    assert len(fake.ops) == 6
    assert ("clinic_subscriptions", "select") in fake.ops


def test_patch_protocol_title_only_still_checks_chunks(
    client: TestClient, fake: CountingFake
) -> None:
    """Sem troca de conteúdo, a consulta continua (caso B1: retry
    após falha de auditoria não pode afirmar que não precisa
    reingerir)."""
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_protocol(fake)
    resp = client.patch(f"/protocols/{PROTOCOL_ID}", json={"title": "Novo"})
    assert resp.status_code == 200
    assert resp.json()["reingest_required"] is True
    chunk_ops = [op for table, op in fake.ops if table == "protocol_chunks"]
    assert chunk_ops == ["select"]


# ---------------------------------------------------------------------------
# RAG: Gemini lento vira 502 com teto (não ~183 s pendurado)
# ---------------------------------------------------------------------------


def test_search_embed_timeout_returns_502(
    client: TestClient, fake: CountingFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Embedding que nunca responde dentro do teto vira 502 — o
    endpoint não fica bloqueado até os 3 retries × 60 s do Gemini."""
    import routers.protocols as protocols_module

    seed_clinic(fake)
    seed_member(fake)
    monkeypatch.setattr(
        protocols_module,
        "get_settings",
        lambda: SimpleNamespace(gemini_api_key="fake-key"),
    )
    monkeypatch.setattr(protocols_module, "_EMBED_TIMEOUT_SECONDS", 0.05)

    def slow_embed(text: str, key: str) -> list[float]:
        time.sleep(0.5)
        return [0.0] * 768

    monkeypatch.setattr(protocols_module, "gemini_embed", slow_embed)
    start = time.monotonic()
    resp = client.get(f"/protocols/search?q=fluor&clinic_id={CLINIC_ID}")
    elapsed = time.monotonic() - start
    assert resp.status_code == 502
    assert elapsed < 0.5


# ---------------------------------------------------------------------------
# Marker3D: validação contra o schema (espelho do frontend)
# ---------------------------------------------------------------------------

VALID_MARKER = {
    "id": "m1",
    "label": "Dente 11",
    "position": [1.0, 2.0, 3.0],
    "color": "#ff0000",
}


def _session_body(**extra: Any) -> dict[str, Any]:
    return {
        "clinic_id": CLINIC_ID,
        "patient_id": PATIENT_ID,
        "mode": "odonto",
        **extra,
    }


def test_valid_marker3d_accepted(client: TestClient, fake: CountingFake) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_patient(fake)
    resp = client.post(
        "/sessions", json=_session_body(markers_3d=[VALID_MARKER])
    )
    assert resp.status_code == 201
    assert resp.json()["markers_3d"][0]["position"] == [1.0, 2.0, 3.0]
    # O que foi gravado é dict JSON (não modelo Pydantic) — com os
    # campos opcionais ausentes serializados como null.
    assert fake.store["clinical_sessions"][0]["markers_3d"] == [
        {**VALID_MARKER, "note": None}
    ]


def test_marker3d_with_extra_field_ignored(
    client: TestClient, fake: CountingFake
) -> None:
    """Campo extra não quebra o cliente futuro (extra='ignore')."""
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_patient(fake)
    marker = {**VALID_MARKER, "future_field": "novo"}
    resp = client.post("/sessions", json=_session_body(markers_3d=[marker]))
    assert resp.status_code == 201


@pytest.mark.parametrize(
    "bad_marker",
    [
        {"id": "m1", "label": "X"},  # sem position
        {"id": "m1", "label": "X", "position": [1.0, 2.0]},  # 2 coords
        {"id": "m1", "label": "X", "position": [1.0, 2.0, 3.0, 4.0]},
        {"id": "m1", "label": "X", "position": ["a", 2.0, 3.0]},
        {"label": "X", "position": [1.0, 2.0, 3.0]},  # sem id
        "só uma string",
        42,
    ],
)
def test_malformed_marker3d_422(
    client: TestClient, fake: CountingFake, bad_marker: Any
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_patient(fake)
    resp = client.post(
        "/sessions", json=_session_body(markers_3d=[bad_marker])
    )
    assert resp.status_code == 422


def test_patch_session_marker3d_validated(
    client: TestClient, fake: CountingFake
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_patient(fake)
    seed_session(fake)
    resp = client.patch(
        f"/sessions/{SESSION_ID}", json={"markers_3d": [VALID_MARKER]}
    )
    assert resp.status_code == 200
    resp = client.patch(
        f"/sessions/{SESSION_ID}",
        json={"markers_3d": [{"id": "m1", "label": "X"}]},
    )
    assert resp.status_code == 422


def test_rate_limit_state_hard_cap_active_keys() -> None:
    """Acima do teto com chaves ativas, IP novo não entra no mapa."""
    now = time.monotonic()
    for i in range(main_module._RATE_LIMIT_MAX_KEYS + 1):
        main_module._rate_limit_windows[("global", f"10.1.{i // 256}.{i % 256}")] = [now]
    size_before = len(main_module._rate_limit_windows)
    retry = main_module._rate_limit_hit("global", "192.0.2.1", 600, now)
    assert retry is not None
    assert len(main_module._rate_limit_windows) == size_before
    main_module.clear_rate_limit_state()
