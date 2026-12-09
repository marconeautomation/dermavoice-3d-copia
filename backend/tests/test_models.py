"""DermaVoice 3D/4D — testes da importação de modelos 3D reais.

SEM rede: Supabase é o FakeSupabase em memória da Parte 2, acrescido
localmente da tabela patient_models e do FakeStorage multi-bucket
da Parte 4. Os arquivos de modelo são sintéticos e mínimos (STL
binário/ASCII, PLY, GLB e OBJ gerados aqui), exceto o teste do
teto de corpo, que usa um STL binário válido de ~11 MiB p/ provar
a exceção do middleware sem alocar 30 MiB.
"""

from __future__ import annotations

import json
import struct
from typing import Any

import pytest
from fastapi.testclient import TestClient

import main as main_module
import routers.models as models_module
import supabase_client as supabase_client_module
import utils.audit as audit_module
from deps import get_current_user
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
from .test_part4_documents import FakeStorage, FakeStorageBucket

OTHER_PATIENT_ID = "c0000000-0000-4000-8000-000000000099"
OTHER_SESSION_ID = "d0000000-0000-4000-8000-000000000099"
OTHER_MODEL_ID = "e0000000-0000-4000-8000-000000000099"
MISSING_ID = "e0000000-0000-4000-8000-000000000098"


@pytest.fixture
def fake() -> FakeSupabase:
    fake = FakeSupabase()
    fake.store["patient_models"] = []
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
    yield
    clear_member_cache()
    main_module.clear_rate_limit_state()


@pytest.fixture
def client() -> TestClient:
    app.dependency_overrides[get_current_user] = lambda: USER_ID
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Arquivos sintéticos mínimos válidos
# ---------------------------------------------------------------------------
def binary_stl(triangles: int = 1) -> bytes:
    return (
        b"\x00" * 80
        + struct.pack("<I", triangles)
        + b"\x00" * (50 * triangles)
    )


def ascii_stl() -> bytes:
    return (
        b"solid arcada\n"
        b"  facet normal 0 0 1\n"
        b"    outer loop\n"
        b"      vertex 0 0 0\n"
        b"      vertex 1 0 0\n"
        b"      vertex 0 1 0\n"
        b"    endloop\n"
        b"  endfacet\n"
        b"endsolid arcada\n"
    )


def ply_model() -> bytes:
    return (
        b"ply\n"
        b"format ascii 1.0\n"
        b"element vertex 3\n"
        b"property float x\n"
        b"property float y\n"
        b"property float z\n"
        b"element face 1\n"
        b"property list uchar int vertex_indices\n"
        b"end_header\n"
        b"0 0 0\n1 0 0\n0 1 0\n3 0 1 2\n"
    )


def glb_model() -> bytes:
    payload = json.dumps({"asset": {"version": "2.0"}}).encode()
    payload += b" " * (-len(payload) % 4)
    total = 12 + 8 + len(payload)
    return (
        b"glTF"
        + struct.pack("<II", 2, total)
        + struct.pack("<I", len(payload))
        + b"JSON"
        + payload
    )


def obj_model() -> bytes:
    return b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def seed_all(fake: FakeSupabase, role: str = "owner") -> None:
    seed_clinic(fake)
    seed_member(fake, role=role)
    seed_patient(fake)
    seed_session(fake)


def models_bucket(fake: FakeSupabase) -> FakeStorageBucket:
    return fake.storage.from_("patient-models")  # type: ignore[attr-defined]


def upload(
    client: TestClient,
    data: bytes,
    *,
    clinic_id: str = CLINIC_ID,
    kind: str = "dental_arch",
    filename: str = "arcada.stl",
    patient_id: str | None = None,
    session_id: str | None = None,
):
    params: dict[str, str] = {"kind": kind, "filename": filename}
    if patient_id is not None:
        params["patient_id"] = patient_id
    if session_id is not None:
        params["session_id"] = session_id
    return client.post(
        f"/clinics/{clinic_id}/models",
        params=params,
        content=data,
        headers={"Content-Type": "application/octet-stream"},
    )


def set_role(fake: FakeSupabase, role: str) -> None:
    fake.store["clinic_members"][0]["role"] = role


# ---------------------------------------------------------------------------
# Upload: formatos válidos e contrato da resposta
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("filename", "data", "model_format", "kind"),
    [
        ("arcada.stl", binary_stl(), "stl", "dental_arch"),
        ("arcada-ascii.stl", ascii_stl(), "stl", "dental_arch"),
        ("arcada.ply", ply_model(), "ply", "dental_arch"),
        ("face.glb", glb_model(), "glb", "face"),
        ("modelo.obj", obj_model(), "obj", "other"),
    ],
)
def test_upload_valid_formats(
    client: TestClient,
    fake: FakeSupabase,
    filename: str,
    data: bytes,
    model_format: str,
    kind: str,
) -> None:
    seed_all(fake, role="professional")
    resp = upload(
        client,
        data,
        kind=kind,
        filename=filename,
        patient_id=PATIENT_ID,
        session_id=SESSION_ID,
    )
    assert resp.status_code == 201
    body = resp.json()
    assert set(body) == {
        "id",
        "clinic_id",
        "patient_id",
        "session_id",
        "kind",
        "format",
        "display_name",
        "size_bytes",
        "created_at",
        "download_url",
    }
    assert body["clinic_id"] == CLINIC_ID
    assert body["patient_id"] == PATIENT_ID
    assert body["session_id"] == SESSION_ID
    assert body["kind"] == kind
    assert body["format"] == model_format
    assert body["display_name"] == filename
    assert body["size_bytes"] == len(data)
    assert body["created_at"]
    assert body["download_url"] == (
        f"/clinics/{CLINIC_ID}/models/{body['id']}/download"
    )
    rows = fake.store["patient_models"]
    assert len(rows) == 1
    assert rows[0]["storage_path"] == (
        f"{CLINIC_ID}/{SESSION_ID}/{body['id']}.{model_format}"
    )
    assert rows[0]["created_by"] == USER_ID
    bucket = models_bucket(fake)
    assert bucket.objects[rows[0]["storage_path"]] == data
    assert bucket.uploads[0][1]["content-type"] == {
        "stl": "model/stl",
        "ply": "model/ply",
        "glb": "model/gltf-binary",
        "obj": "model/obj",
    }[model_format]
    assert audit_actions(fake) == ["model.upload"]


def test_upload_without_patient_session_uses_sem_sessao(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    resp = upload(client, binary_stl())
    assert resp.status_code == 201
    body = resp.json()
    assert body["patient_id"] is None
    assert body["session_id"] is None
    row = fake.store["patient_models"][0]
    assert row["storage_path"] == (
        f"{CLINIC_ID}/sem-sessao/{body['id']}.stl"
    )


def test_upload_only_session_derives_patient(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    resp = upload(client, binary_stl(), session_id=SESSION_ID)
    assert resp.status_code == 201
    assert resp.json()["patient_id"] == PATIENT_ID
    assert resp.json()["session_id"] == SESSION_ID


def test_upload_filename_sanitized_to_display_name(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    resp = upload(
        client,
        binary_stl(),
        filename="../../pasta\\arcada\x01 paciente.stl",
    )
    assert resp.status_code == 201
    assert resp.json()["display_name"] == "arcada paciente.stl"
    # O path nunca leva o nome do cliente: só UUIDs + sem-sessao.
    row = fake.store["patient_models"][0]
    assert "arcada" not in row["storage_path"]
    assert "paciente" not in row["storage_path"]


# ---------------------------------------------------------------------------
# Upload: validação de conteúdo/extensão/tamanho
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("filename", "data"),
    [
        ("arcada.stl", ply_model()),  # PLY com extensão .stl
        ("modelo.obj", glb_model()),  # GLB com extensão .obj
        ("face.glb", obj_model()),  # OBJ com extensão .glb
        ("arcada.ply", binary_stl()),  # STL binário com extensão .ply
        ("arcada.stl", b"isto nao e um modelo 3d"),
        ("arcada.stl", binary_stl()[:-1]),  # STL truncado
        ("face.glb", glb_model()[:-1]),  # comprimento GLB divergente
    ],
)
def test_upload_content_extension_mismatch_422(
    client: TestClient, fake: FakeSupabase, filename: str, data: bytes
) -> None:
    seed_all(fake)
    resp = upload(client, data, filename=filename)
    assert resp.status_code == 422
    assert fake.store["patient_models"] == []
    assert models_bucket(fake).objects == {}
    assert audit_actions(fake) == []


def test_upload_empty_422(client: TestClient, fake: FakeSupabase) -> None:
    seed_all(fake)
    assert upload(client, b"").status_code == 422
    assert fake.store["patient_models"] == []


def test_upload_too_large_413(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teto do endpoint (30 MiB) sem alocar 30 MiB no teste."""
    seed_all(fake)
    monkeypatch.setattr(models_module, "_MAX_MODEL_BYTES", 100)
    resp = upload(client, binary_stl())  # 134 bytes > teto reduzido
    assert resp.status_code == 413
    assert fake.store["patient_models"] == []
    assert models_bucket(fake).objects == {}


def test_upload_invalid_kind_and_extension_422(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    assert upload(client, binary_stl(), kind="skull").status_code == 422
    assert (
        upload(client, binary_stl(), filename="arcada.fbx").status_code
        == 422
    )
    assert fake.store["patient_models"] == []


def test_upload_body_over_10mib_not_blocked_by_middleware(
    client: TestClient, fake: FakeSupabase
) -> None:
    """Exceção do teto global: POST models aceita corpo > 10 MiB.

    STL binário válido de ~11 MiB (abaixo do teto de 30 MiB do
    endpoint, acima dos 10 MiB globais). A mesma massa em outra
    rota continua barrada com 413 pelo middleware.
    """
    seed_all(fake)
    triangles = (11 * 1024 * 1024) // 50
    data = binary_stl(triangles)
    assert len(data) > 10 * 1024 * 1024
    resp = upload(client, data)
    assert resp.status_code == 201
    assert resp.json()["size_bytes"] == len(data)

    blocked = client.post(
        f"/clinics/{CLINIC_ID}/models/{OTHER_MODEL_ID}",
        content=data,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert blocked.status_code == 413


# ---------------------------------------------------------------------------
# Papéis, pertinência e isolamento
# ---------------------------------------------------------------------------
def test_upload_assistant_403_and_non_member_404(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake, role="assistant")
    assert upload(client, binary_stl()).status_code == 403
    assert fake.store["patient_models"] == []

    fake.store["clinic_members"].clear()
    clear_member_cache()
    resp = upload(client, binary_stl())
    assert resp.status_code == 404
    # Clínica inexistente: mesma resposta, sem oráculo (A3).
    resp_missing = upload(client, binary_stl(), clinic_id=OTHER_CLINIC_ID)
    assert resp_missing.status_code == 404
    assert resp.json() == resp_missing.json()


def test_list_download_assistant_allowed_delete_roles(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake, role="owner")
    created = upload(client, binary_stl(), patient_id=PATIENT_ID)
    assert created.status_code == 201
    model_id = created.json()["id"]
    download_url = created.json()["download_url"]

    # Papel relido sem cache: rebaixado p/ assistant, lista/baixa
    # (membro) mas não apaga — mesmo com o papel owner já cacheado
    # pela operação anterior.
    set_role(fake, "assistant")
    assert client.get(f"/clinics/{CLINIC_ID}/models").status_code == 200
    assert client.get(download_url).status_code == 200
    assert (
        client.delete(f"/clinics/{CLINIC_ID}/models/{model_id}").status_code
        == 403
    )

    set_role(fake, "professional")
    assert (
        client.delete(f"/clinics/{CLINIC_ID}/models/{model_id}").status_code
        == 403
    )
    assert len(fake.store["patient_models"]) == 1

    set_role(fake, "owner")
    resp = client.delete(f"/clinics/{CLINIC_ID}/models/{model_id}")
    assert resp.status_code == 200
    assert resp.json() == {"deleted": True}
    assert fake.store["patient_models"] == []
    assert models_bucket(fake).objects == {}
    assert audit_actions(fake) == [
        "model.upload",
        "model.download",
        "model.delete",
    ]


def test_isolation_between_clinics_list_and_download(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake, role="owner")
    assert upload(client, binary_stl()).status_code == 201
    # Modelo de outra clínica (linha + objeto direto no fake).
    seed_clinic(fake, OTHER_CLINIC_ID)
    other_path = f"{OTHER_CLINIC_ID}/sem-sessao/{OTHER_MODEL_ID}.stl"
    fake.store["patient_models"].append(
        {
            "id": OTHER_MODEL_ID,
            "clinic_id": OTHER_CLINIC_ID,
            "patient_id": None,
            "session_id": None,
            "kind": "dental_arch",
            "format": "stl",
            "display_name": "outra.stl",
            "size_bytes": len(binary_stl()),
            "storage_path": other_path,
            "created_by": USER_ID,
            "created_at": "2026-12-06T00:00:00+00:00",
        }
    )
    models_bucket(fake).objects[other_path] = binary_stl()

    listed = client.get(f"/clinics/{CLINIC_ID}/models")
    assert listed.status_code == 200
    assert [m["id"] for m in listed.json()] != [OTHER_MODEL_ID]
    assert all(m["clinic_id"] == CLINIC_ID for m in listed.json())
    # Modelo de outra clínica pela rota da minha: 404 genérico.
    assert (
        client.get(
            f"/clinics/{CLINIC_ID}/models/{OTHER_MODEL_ID}/download"
        ).status_code
        == 404
    )
    # E pela rota da clínica dele, sem pertinência: 404 também.
    assert client.get(f"/clinics/{OTHER_CLINIC_ID}/models").status_code == 404
    assert (
        client.get(
            f"/clinics/{OTHER_CLINIC_ID}/models/{OTHER_MODEL_ID}/download"
        ).status_code
        == 404
    )
    assert (
        client.delete(
            f"/clinics/{OTHER_CLINIC_ID}/models/{OTHER_MODEL_ID}"
        ).status_code
        == 404
    )


def test_list_pagination_and_patient_filter(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    seed_patient(fake, patient_id=OTHER_PATIENT_ID)
    assert (
        upload(client, binary_stl(), patient_id=PATIENT_ID).status_code
        == 201
    )
    assert (
        upload(client, ply_model(), filename="b.ply",
               patient_id=OTHER_PATIENT_ID).status_code
        == 201
    )
    assert upload(client, obj_model(), filename="c.obj").status_code == 201

    resp = client.get(f"/clinics/{CLINIC_ID}/models?limit=2&offset=0")
    assert resp.status_code == 200
    assert resp.headers["X-Total-Count"] == "3"
    assert len(resp.json()) == 2
    resp_page2 = client.get(f"/clinics/{CLINIC_ID}/models?limit=2&offset=2")
    assert len(resp_page2.json()) == 1

    filtered = client.get(
        f"/clinics/{CLINIC_ID}/models?patient_id={PATIENT_ID}"
    )
    assert filtered.status_code == 200
    assert filtered.headers["X-Total-Count"] == "1"
    assert filtered.json()[0]["patient_id"] == PATIENT_ID


# ---------------------------------------------------------------------------
# Paciente/sessão: coerência
# ---------------------------------------------------------------------------
def test_upload_patient_other_clinic_404_and_anonymized_409(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    seed_patient(
        fake, patient_id=OTHER_PATIENT_ID, clinic_id=OTHER_CLINIC_ID
    )
    resp = upload(client, binary_stl(), patient_id=OTHER_PATIENT_ID)
    assert resp.status_code == 404

    fake.store["patients"][0]["deleted_at"] = "2026-12-06T00:00:00+00:00"
    resp = upload(client, binary_stl(), patient_id=PATIENT_ID)
    assert resp.status_code == 409
    # Só sessão do paciente anonimizado: também 409 (derivado).
    resp = upload(client, binary_stl(), session_id=SESSION_ID)
    assert resp.status_code == 409
    assert fake.store["patient_models"] == []


def test_upload_session_other_patient_422_and_other_clinic_404(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    seed_patient(fake, patient_id=OTHER_PATIENT_ID)
    fake.store["clinical_sessions"].append(
        {
            "id": OTHER_SESSION_ID,
            "clinic_id": CLINIC_ID,
            "patient_id": OTHER_PATIENT_ID,
            "professional_id": USER_ID,
            "mode": "odonto",
        }
    )
    resp = upload(
        client,
        binary_stl(),
        patient_id=PATIENT_ID,
        session_id=OTHER_SESSION_ID,
    )
    assert resp.status_code == 422

    fake.store["clinical_sessions"][1]["clinic_id"] = OTHER_CLINIC_ID
    resp = upload(client, binary_stl(), session_id=OTHER_SESSION_ID)
    assert resp.status_code == 404
    assert fake.store["patient_models"] == []


# ---------------------------------------------------------------------------
# Download: bytes, headers, auditoria, HEAD
# ---------------------------------------------------------------------------
def test_download_bytes_headers_and_audit(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    data = ply_model()
    created = upload(
        client, data, filename="arcada paciente.ply", patient_id=PATIENT_ID
    )
    assert created.status_code == 201
    model_id = created.json()["id"]

    resp = client.get(created.json()["download_url"])
    assert resp.status_code == 200
    assert resp.content == data
    assert resp.headers["content-type"].startswith("model/ply")
    assert resp.headers["content-disposition"] == (
        f'attachment; filename="model-{model_id}.ply"'
    )
    assert "paciente" not in resp.headers["content-disposition"]
    assert resp.headers["cache-control"] == "private, no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert audit_actions(fake) == ["model.upload", "model.download"]
    audit_row = fake.store["audit_logs"][-1]
    assert audit_row["resource_type"] == "patient_models"
    assert audit_row["resource_id"] == model_id

    assert client.head(created.json()["download_url"]).status_code == 405
    assert (
        client.get(
            f"/clinics/{CLINIC_ID}/models/{MISSING_ID}/download"
        ).status_code
        == 404
    )


def test_download_counts_in_write_rate_limit(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Download de modelo entra no escopo de escrita (120/min)."""
    seed_all(fake)
    monkeypatch.setenv("RATE_LIMIT_WRITE_PER_MIN", "2")
    created = upload(client, binary_stl())
    assert created.status_code == 201  # escrita 1
    download_url = created.json()["download_url"]
    assert client.get(download_url).status_code == 200  # escrita 2
    assert client.get(download_url).status_code == 429


# ---------------------------------------------------------------------------
# Compensação, teto por clínica e semáforo
# ---------------------------------------------------------------------------
def test_upload_audit_failure_compensates_row_and_object(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_all(fake)

    def _failing_log_action(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("auditoria indisponível (simulado)")

    monkeypatch.setattr(models_module, "log_action", _failing_log_action)
    resp = upload(client, binary_stl())
    assert resp.status_code == 503
    # Sem linha nem objeto órfão: a retentativa não duplica.
    assert fake.store["patient_models"] == []
    assert models_bucket(fake).objects == {}


def test_delete_audit_failure_keeps_row_and_object(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_all(fake)
    created = upload(client, binary_stl())
    assert created.status_code == 201
    model_id = created.json()["id"]

    def _failing_log_action(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("auditoria indisponível (simulado)")

    monkeypatch.setattr(models_module, "log_action", _failing_log_action)
    resp = client.delete(f"/clinics/{CLINIC_ID}/models/{model_id}")
    assert resp.status_code == 503
    assert len(fake.store["patient_models"]) == 1
    assert len(models_bucket(fake).objects) == 1


def test_clinic_model_quota_409(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    for index in range(models_module._MAX_MODELS_PER_CLINIC):
        fake.store["patient_models"].append(
            {
                "id": f"f0000000-0000-4000-8000-{index:012d}",
                "clinic_id": CLINIC_ID,
                "patient_id": None,
                "session_id": None,
                "kind": "other",
                "format": "stl",
                "display_name": "modelo.stl",
                "size_bytes": 134,
                "storage_path": f"{CLINIC_ID}/sem-sessao/x.stl",
                "created_by": USER_ID,
                "created_at": "2026-12-06T00:00:00+00:00",
            }
        )
    resp = upload(client, binary_stl())
    assert resp.status_code == 409
    assert len(fake.store["patient_models"]) == 100
    assert models_bucket(fake).objects == {}


def test_upload_semaphore_saturation_503(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    acquired = [
        models_module._UPLOAD_SEMAPHORE.acquire(blocking=False)
        for _ in range(2)
    ]
    assert all(acquired)
    try:
        resp = upload(client, binary_stl())
        assert resp.status_code == 503
    finally:
        for _ in acquired:
            models_module._UPLOAD_SEMAPHORE.release()
    assert fake.store["patient_models"] == []
    assert models_bucket(fake).objects == {}


# ---------------------------------------------------------------------------
# Cleanup de Storage nos DELETEs de sessão/clínica
# ---------------------------------------------------------------------------
def test_delete_session_cleans_model_storage(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    created = upload(client, binary_stl(), session_id=SESSION_ID)
    assert created.status_code == 201
    bucket = models_bucket(fake)
    assert len(bucket.objects) == 1
    resp = client.delete(f"/sessions/{SESSION_ID}")
    assert resp.status_code == 200
    assert bucket.objects == {}


def test_delete_clinic_cleans_model_storage(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake, role="owner")
    created = upload(client, binary_stl(), patient_id=PATIENT_ID)
    assert created.status_code == 201
    bucket = models_bucket(fake)
    bucket.objects[f"{OTHER_CLINIC_ID}/sem-sessao/x.stl"] = binary_stl()
    resp = client.delete(f"/clinics/{CLINIC_ID}")
    assert resp.status_code == 200
    assert resp.json()["storage_cleanup"] == "complete"
    # Só o objeto da clínica apagada saiu; o da outra ficou.
    assert list(bucket.objects) == [
        f"{OTHER_CLINIC_ID}/sem-sessao/x.stl"
    ]


# ---------------------------------------------------------------------------
# Varredura nº 3: validação estrutural contra arquivo malicioso
# ---------------------------------------------------------------------------
def glb_with(document: dict, bin_payload: bytes = b"") -> bytes:
    payload = json.dumps(document).encode()
    payload += b" " * (-len(payload) % 4)
    chunks = struct.pack("<I", len(payload)) + b"JSON" + payload
    if bin_payload:
        padded = bin_payload + b"\x00" * (-len(bin_payload) % 4)
        chunks += struct.pack("<I", len(padded)) + b"BIN\x00" + padded
    total = 12 + len(chunks)
    return b"glTF" + struct.pack("<II", 2, total) + chunks


def test_glb_embedded_buffer_valid_and_external_uri_422(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    embedded = glb_with(
        {
            "asset": {"version": "2.0"},
            "buffers": [{"byteLength": 16}],
            "bufferViews": [{"buffer": 0, "byteLength": 16}],
            "accessors": [
                {
                    "bufferView": 0,
                    "componentType": 5126,
                    "count": 1,
                    "type": "VEC3",
                }
            ],
        },
        bin_payload=b"\x00" * 16,
    )
    resp = upload(client, embedded, kind="face", filename="face.glb")
    assert resp.status_code == 201

    # URI externo: o GLTFLoader buscaria rede no navegador.
    external = glb_with(
        {
            "asset": {"version": "2.0"},
            "buffers": [
                {"byteLength": 16, "uri": "https://example.invalid/x.bin"}
            ],
        }
    )
    resp = upload(client, external, kind="face", filename="face.glb")
    assert resp.status_code == 422
    external_image = glb_with(
        {
            "asset": {"version": "2.0"},
            "images": [{"uri": "https://example.invalid/x.png"}],
        }
    )
    resp = upload(client, external_image, kind="face", filename="face.glb")
    assert resp.status_code == 422
    assert len(fake.store["patient_models"]) == 1


@pytest.mark.parametrize(
    "document",
    [
        # Accessor declara muito mais do que o bufferView comporta.
        {
            "asset": {"version": "2.0"},
            "buffers": [{"byteLength": 16}],
            "bufferViews": [{"buffer": 0, "byteLength": 16}],
            "accessors": [
                {
                    "bufferView": 0,
                    "componentType": 5126,
                    "count": 2_000_000_000,
                    "type": "VEC3",
                }
            ],
        },
        # Buffer declarado maior que o chunk BIN real.
        {
            "asset": {"version": "2.0"},
            "buffers": [{"byteLength": 10_000_000}],
        },
        # Draco sem bufferView declarando expansão absurda.
        {
            "asset": {"version": "2.0"},
            "accessors": [
                {
                    "componentType": 5126,
                    "count": 100_000_000,
                    "type": "VEC3",
                }
            ],
        },
        # Sem asset 2.x.
        {"buffers": []},
    ],
)
def test_glb_pathological_declarations_422(
    client: TestClient, fake: FakeSupabase, document: dict
) -> None:
    seed_all(fake)
    data = glb_with(document, bin_payload=b"\x00" * 16)
    resp = upload(client, data, kind="face", filename="face.glb")
    assert resp.status_code == 422
    assert fake.store["patient_models"] == []
    assert models_bucket(fake).objects == {}


def test_glb_broken_chunk_structure_422(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    valid = glb_model()
    # Chunk JSON declarando mais bytes do que o arquivo tem.
    broken = bytearray(valid)
    struct.pack_into("<I", broken, 12, len(valid) * 2)
    assert (
        upload(client, bytes(broken), kind="face", filename="f.glb").status_code
        == 422
    )
    # JSON inválido dentro de chunk íntegro.
    payload = b"{invalido   "
    total = 12 + 8 + len(payload)
    invalid_json = (
        b"glTF"
        + struct.pack("<II", 2, total)
        + struct.pack("<I", len(payload))
        + b"JSON"
        + payload
    )
    assert (
        upload(client, invalid_json, kind="face", filename="f.glb").status_code
        == 422
    )


def test_ply_declared_vertices_without_body_422(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    pathological = (
        b"ply\nformat ascii 1.0\nelement vertex 2000000000\n"
        b"property float x\nproperty float y\nproperty float z\n"
        b"end_header\n0 0 0\n"
    )
    resp = upload(client, pathological, filename="arcada.ply")
    assert resp.status_code == 422
    # Header gigante (end_header longe) também não passa.
    huge_header = (
        b"ply\nformat ascii 1.0\ncomment "
        + b"x" * 70_000
        + b"\nelement vertex 1\nproperty float x\nproperty float y\n"
        b"property float z\nend_header\n0 0 0\n"
    )
    assert upload(client, huge_header, filename="a.ply").status_code == 422
    assert fake.store["patient_models"] == []


def test_ply_binary_valid(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    header = (
        b"ply\nformat binary_little_endian 1.0\nelement vertex 1\n"
        b"property float x\nproperty float y\nproperty float z\n"
        b"end_header\n"
    )
    data = header + struct.pack("<fff", 0.0, 0.0, 0.0)
    assert upload(client, data, filename="arcada.ply").status_code == 201


@pytest.mark.parametrize(
    "data",
    [
        # Face referenciando vértice inexistente.
        b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 999999999\n",
        # Coordenada não finita.
        b"v nan 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n",
        b"v 1e999 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n",
        # Linha gigante sem newline.
        b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n# " + b"x" * 70_000 + b"\n",
    ],
)
def test_obj_pathological_422(
    client: TestClient, fake: FakeSupabase, data: bytes
) -> None:
    seed_all(fake)
    assert upload(client, data, filename="modelo.obj").status_code == 422
    assert fake.store["patient_models"] == []


@pytest.mark.parametrize(
    "data",
    [
        # solid/facet/endsolid sem nenhum vértice.
        b"solid x\nfacet normal 0 0 1\nendsolid x\n",
        # Vértice NaN.
        (
            b"solid x\nfacet normal 0 0 1\nouter loop\n"
            b"vertex nan 0 0\nvertex 1 0 0\nvertex 0 1 0\n"
            b"endloop\nendfacet\nendsolid x\n"
        ),
    ],
)
def test_ascii_stl_without_valid_vertices_422(
    client: TestClient, fake: FakeSupabase, data: bytes
) -> None:
    seed_all(fake)
    assert upload(client, data, filename="arcada.stl").status_code == 422
    assert fake.store["patient_models"] == []


def test_filename_bidi_controls_stripped(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    resp = upload(
        client, binary_stl(), filename="arcada\u202egnp.stl"
    )
    assert resp.status_code == 201
    assert "\u202e" not in resp.json()["display_name"]


# ---------------------------------------------------------------------------
# Varredura nº 3: integridade do download, semáforo, hash, timeout
# ---------------------------------------------------------------------------
def test_upload_stores_sha256_and_download_detects_swap(
    client: TestClient, fake: FakeSupabase
) -> None:
    import hashlib

    seed_all(fake)
    data = binary_stl()
    created = upload(client, data)
    assert created.status_code == 201
    row = fake.store["patient_models"][0]
    assert row["content_sha256"] == hashlib.sha256(data).hexdigest()
    # Hash é interno: não sai no contrato da API.
    assert "content_sha256" not in created.json()

    bucket = models_bucket(fake)
    # Troca por outro STL válido do MESMO tamanho: só o hash pega.
    swapped = b"\x01" * 80 + data[80:]
    assert len(swapped) == len(data) and swapped != data
    bucket.objects[row["storage_path"]] = swapped
    assert client.get(created.json()["download_url"]).status_code == 503
    # Troca por tamanho diferente também não é entregue.
    bucket.objects[row["storage_path"]] = binary_stl(2)
    assert client.get(created.json()["download_url"]).status_code == 503
    # Objeto íntegro volta a baixar.
    bucket.objects[row["storage_path"]] = data
    assert client.get(created.json()["download_url"]).status_code == 200


def test_download_semaphore_saturation_503(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    created = upload(client, binary_stl())
    assert created.status_code == 201
    acquired = [
        models_module._DOWNLOAD_SEMAPHORE.acquire(blocking=False)
        for _ in range(4)
    ]
    assert all(acquired)
    try:
        resp = client.get(created.json()["download_url"])
        assert resp.status_code == 503
    finally:
        for _ in acquired:
            models_module._DOWNLOAD_SEMAPHORE.release()
    assert client.get(created.json()["download_url"]).status_code == 200


def test_insert_falls_back_without_sha_column_pre_delta021() -> None:
    """Sem o delta 021, insert retenta sem content_sha256."""

    class _Query:
        def __init__(self, payload: dict) -> None:
            self._payload = payload

        def execute(self) -> Any:
            if "content_sha256" in self._payload:
                raise RuntimeError(
                    "PGRST204: Could not find the 'content_sha256' "
                    "column in the schema cache"
                )
            return type(
                "Resp", (), {"data": [{"id": self._payload["id"]}]}
            )()

    class _Table:
        def insert(self, payload: dict) -> _Query:
            return _Query(payload)

    class _Client:
        def table(self, _name: str) -> _Table:
            return _Table()

    row = models_module._insert_model_row(
        _Client(), {"id": "x", "content_sha256": "a" * 64}
    )
    assert row == {"id": "x"}


def test_insert_quota_trigger_error_maps_to_409() -> None:
    class _Query:
        def execute(self) -> Any:
            raise RuntimeError("limite de modelos por clínica atingido")

    class _Table:
        def insert(self, _payload: dict) -> _Query:
            return _Query()

    class _Client:
        def table(self, _name: str) -> _Table:
            return _Table()

    with pytest.raises(Exception) as exc_info:
        models_module._insert_model_row(_Client(), {"id": "x"})
    assert getattr(exc_info.value, "status_code", None) == 409


def test_upload_body_read_timeout_408(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cliente que goteja não segura o slot: prazo total -> 408."""
    import asyncio

    monkeypatch.setattr(
        models_module, "_UPLOAD_BODY_TIMEOUT_SECONDS", 0.05
    )

    class _SlowRequest:
        headers: dict[str, str] = {}

        async def stream(self):  # type: ignore[no-untyped-def]
            yield b"x"
            await asyncio.sleep(10)
            yield b"y"

    with pytest.raises(Exception) as exc_info:
        asyncio.run(models_module._read_upload_body(_SlowRequest()))  # type: ignore[arg-type]
    assert getattr(exc_info.value, "status_code", None) == 408
