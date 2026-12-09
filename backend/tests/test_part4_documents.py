"""DermaVoice 3D/4D — Parte 4: testes de TCLE, orçamento e logo.

SEM rede: Supabase é o FakeSupabase em memória da Parte 2, acrescido
localmente (neste arquivo, sem tocar nos fakes existentes) das
tabelas consent_documents/treatment_budgets e de um FakeStorage
multi-bucket (upload/download/remove em memória). A tool de voz
generate_budget é exercitada via _execute_tool, no padrão de
test_part3_voice (sem Gemini real).
"""

from __future__ import annotations

import asyncio
import base64
import io
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import main as main_module
import routers.documents as documents_module
import routers.voice as voice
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

OTHER_PATIENT_ID = "c0000000-0000-4000-8000-000000000099"
OTHER_SESSION_ID = "d0000000-0000-4000-8000-000000000099"
MISSING_ID = "e0000000-0000-4000-8000-000000000099"


# ---------------------------------------------------------------------------
# Fake da Storage API (multi-bucket, em memória)
# ---------------------------------------------------------------------------
class FakeStorageBucket:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.uploads: list[tuple[str, dict[str, Any]]] = []
        self.removed: list[list[str]] = []
        self.fail_upload = False
        self.fail_download = False

    def upload(
        self, path: str, data: bytes, options: dict[str, Any] | None = None
    ) -> dict[str, str]:
        if self.fail_upload:
            raise RuntimeError("falha simulada de upload do Storage")
        options = options or {}
        self.uploads.append((path, dict(options)))
        if path in self.objects and options.get("upsert") != "true":
            raise RuntimeError("objeto já existe (sem upsert)")
        self.objects[path] = bytes(data)
        return {"path": path}

    def download(self, path: str) -> bytes:
        if self.fail_download or path not in self.objects:
            raise RuntimeError("objeto não encontrado no Storage fake")
        return self.objects[path]

    def list(
        self, prefix: str, options: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """Filhos imediatos do prefixo (pasta: id/metadata nulos)."""
        options = options or {}
        limit = options.get("limit", 100)
        offset = options.get("offset", 0)
        children: dict[str, dict[str, Any]] = {}
        for path in sorted(self.objects):
            if not path.startswith(prefix + "/"):
                continue
            first, _, rest = path[len(prefix) + 1 :].partition("/")
            if rest:
                children.setdefault(
                    first, {"name": first, "id": None, "metadata": None}
                )
            else:
                children[first] = {
                    "name": first,
                    "id": path,
                    "metadata": {"size": len(self.objects[path])},
                }
        entries = [children[name] for name in sorted(children)]
        return entries[offset : offset + limit]

    def remove(self, paths: list[str]) -> list[dict[str, str]]:
        self.removed.append(list(paths))
        removed = []
        for path in paths:
            if path in self.objects:
                del self.objects[path]
                removed.append({"name": path})
        return removed


class FakeStorage:
    def __init__(self) -> None:
        self.buckets: dict[str, FakeStorageBucket] = {}

    def from_(self, bucket_id: str) -> FakeStorageBucket:
        return self.buckets.setdefault(bucket_id, FakeStorageBucket())


@pytest.fixture
def fake() -> FakeSupabase:
    fake = FakeSupabase()
    # Tabelas da Parte 4 no store do fake (local, sem quebrar o
    # FakeSupabase compartilhado das Partes 2/3).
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
# Helpers
# ---------------------------------------------------------------------------
def seed_all(fake: FakeSupabase, role: str = "owner") -> None:
    seed_clinic(fake)
    fake.store["clinics"][0].update(
        {"cro_responsavel": "12345", "logo_storage_path": None}
    )
    seed_member(fake, role=role)
    seed_patient(fake)
    seed_session(fake)


def png_base64(width: int = 12, height: int = 8) -> str:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (20, 120, 130)).save(buffer, "PNG")
    return base64.b64encode(buffer.getvalue()).decode()


def jpeg_base64(width: int = 12, height: int = 8) -> str:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (20, 120, 130)).save(buffer, "JPEG")
    return base64.b64encode(buffer.getvalue()).decode()


def tcle_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "patient_id": PATIENT_ID,
        "session_id": SESSION_ID,
        "procedure_title": "Profilaxia",
        "procedure_description": "Limpeza e aplicação tópica de flúor.",
        "benefits": "Prevenção de cáries.",
        "risks": "Sensibilidade transitória.",
        "alternatives": "Não realizar o procedimento.",
        "professional_name": "Dra. Exemplo",
        "location": "Fortaleza",
    }
    payload.update(overrides)
    return payload


def budget_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "patient_id": PATIENT_ID,
        "session_id": SESSION_ID,
        "items": [
            {
                "description": "Profilaxia",
                "quantity": 1,
                "unit_price": "100.00",
            }
        ],
    }
    payload.update(overrides)
    return payload


def docs_bucket(fake: FakeSupabase) -> FakeStorageBucket:
    return fake.storage.from_("clinical-docs")  # type: ignore[attr-defined]


def assets_bucket(fake: FakeSupabase) -> FakeStorageBucket:
    return fake.storage.from_("clinic-assets")  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# TCLE: criação
# ---------------------------------------------------------------------------
def test_tcle_happy_with_session_and_snapshot(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake, role="professional")
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle",
        json=tcle_payload(
            snapshot_base64=png_base64(),
            snapshot_caption="Vista frontal do modelo 3D",
        ),
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["clinic_id"] == CLINIC_ID
    assert body["patient_id"] == PATIENT_ID
    assert body["session_id"] == SESSION_ID
    assert body["document_type"] == "tcle"
    assert body["storage_path"] == (
        f"{CLINIC_ID}/{SESSION_ID}/{body['id']}.pdf"
    )
    assert body["download_url"] == (
        f"/clinics/{CLINIC_ID}/documents/{body['id']}/download"
    )
    assert body["created_at"]
    pdf = docs_bucket(fake).objects[body["storage_path"]]
    assert pdf.startswith(b"%PDF")
    assert len(pdf) > 1000
    rows = fake.store["consent_documents"]
    assert len(rows) == 1
    assert rows[0]["patient_id"] == PATIENT_ID
    assert rows[0]["storage_path"] == body["storage_path"]
    assert audit_actions(fake) == ["document.tcle.create"]


def test_tcle_without_session_uses_sem_sessao_path(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle",
        json=tcle_payload(session_id=None),
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["session_id"] is None
    assert body["storage_path"] == (
        f"{CLINIC_ID}/sem-sessao/{body['id']}.pdf"
    )
    assert docs_bucket(fake).objects[body["storage_path"]].startswith(b"%PDF")


def test_tcle_assistant_403(client: TestClient, fake: FakeSupabase) -> None:
    seed_all(fake, role="assistant")
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle", json=tcle_payload()
    )
    assert resp.status_code == 403
    assert fake.store["consent_documents"] == []
    assert audit_actions(fake) == []


def test_tcle_non_member_and_missing_clinic_404(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_clinic(fake)
    seed_patient(fake)
    seed_session(fake)
    # Clínica existe, usuário não é membro: 404 genérico (A3).
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle", json=tcle_payload()
    )
    assert resp.status_code == 404
    # Clínica inexistente: mesma resposta, sem oráculo.
    resp_missing = client.post(
        f"/clinics/{OTHER_CLINIC_ID}/documents/tcle", json=tcle_payload()
    )
    assert resp_missing.status_code == 404
    assert resp.json() == resp_missing.json()


def test_tcle_anonymized_patient_409(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_patient(fake, deleted=True)
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle",
        json=tcle_payload(session_id=None),
    )
    assert resp.status_code == 409
    assert fake.store["consent_documents"] == []


def test_tcle_patient_other_clinic_404(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    seed_patient(fake, patient_id=OTHER_PATIENT_ID, clinic_id=OTHER_CLINIC_ID)
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle",
        json=tcle_payload(patient_id=OTHER_PATIENT_ID, session_id=None),
    )
    assert resp.status_code == 404


def test_tcle_session_other_patient_422(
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
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle",
        json=tcle_payload(session_id=OTHER_SESSION_ID),
    )
    assert resp.status_code == 422


def test_tcle_session_other_clinic_404(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    fake.store["clinical_sessions"].append(
        {
            "id": OTHER_SESSION_ID,
            "clinic_id": OTHER_CLINIC_ID,
            "patient_id": PATIENT_ID,
            "professional_id": USER_ID,
            "mode": "odonto",
        }
    )
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle",
        json=tcle_payload(session_id=OTHER_SESSION_ID),
    )
    assert resp.status_code == 404


def test_tcle_blank_required_text_422(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle",
        json=tcle_payload(risks="   "),
    )
    assert resp.status_code == 422


def test_tcle_snapshot_invalid_magic_422(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    not_image = base64.b64encode(b"isto nao e uma imagem").decode()
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle",
        json=tcle_payload(snapshot_base64=not_image),
    )
    assert resp.status_code == 422
    assert fake.store["consent_documents"] == []


def test_tcle_snapshot_invalid_base64_422(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle",
        json=tcle_payload(snapshot_base64="!!!nao-e-base64!!!"),
    )
    assert resp.status_code == 422


def test_tcle_snapshot_data_url_rejected_422(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle",
        json=tcle_payload(
            snapshot_base64=f"data:image/png;base64,{png_base64()}"
        ),
    )
    assert resp.status_code == 422


def test_tcle_snapshot_jpeg_accepted(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle",
        json=tcle_payload(snapshot_base64=jpeg_base64()),
    )
    assert resp.status_code == 201


def test_tcle_with_logo_and_missing_logo_fallback(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    # Logo presente: embutida no PDF.
    logo_resp = client.post(
        f"/clinics/{CLINIC_ID}/logo", json={"image_base64": png_base64()}
    )
    assert logo_resp.status_code == 200
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle", json=tcle_payload()
    )
    assert resp.status_code == 201
    # Logo apontada mas objeto ausente: PDF sem logo, sem derrubar.
    assets_bucket(fake).objects.clear()
    resp2 = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle", json=tcle_payload()
    )
    assert resp2.status_code == 201


# ---------------------------------------------------------------------------
# TCLE: listagem e download
# ---------------------------------------------------------------------------
def test_list_documents_pagination_and_header(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake, role="assistant")
    for i in range(3):
        fake.store["consent_documents"].append(
            {
                "id": f"e0000000-0000-4000-8000-00000000000{i}",
                "clinic_id": CLINIC_ID,
                "patient_id": PATIENT_ID,
                "session_id": SESSION_ID,
                "storage_path": f"{CLINIC_ID}/{SESSION_ID}/doc{i}.pdf",
                "signed_at": None,
                "created_at": f"2026-12-06T00:00:0{i}+00:00",
            }
        )
    resp = client.get(f"/clinics/{CLINIC_ID}/documents?limit=2&offset=0")
    assert resp.status_code == 200
    assert resp.headers["X-Total-Count"] == "3"
    assert len(resp.json()) == 2
    assert resp.json()[0]["patient_id"] == PATIENT_ID
    assert "signed_at" in resp.json()[0]


def test_download_document_happy_and_audit(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    created = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle", json=tcle_payload()
    ).json()
    resp = client.get(created["download_url"])
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.headers["content-disposition"] == (
        f'attachment; filename="tcle-{created["id"]}.pdf"'
    )
    assert resp.content.startswith(b"%PDF")
    assert audit_actions(fake) == [
        "document.tcle.create",
        "document.download",
    ]


def test_download_document_non_member_404(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_clinic(fake)
    fake.store["consent_documents"].append(
        {
            "id": MISSING_ID,
            "clinic_id": CLINIC_ID,
            "patient_id": PATIENT_ID,
            "session_id": None,
            "storage_path": f"{CLINIC_ID}/sem-sessao/{MISSING_ID}.pdf",
            "signed_at": None,
            "created_at": "2026-12-06T00:00:00+00:00",
        }
    )
    docs_bucket(fake).objects[
        f"{CLINIC_ID}/sem-sessao/{MISSING_ID}.pdf"
    ] = b"%PDF-fake"
    resp = client.get(
        f"/clinics/{CLINIC_ID}/documents/{MISSING_ID}/download"
    )
    assert resp.status_code == 404
    assert audit_actions(fake) == []


def test_download_audit_failure_503_no_delivery(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_all(fake)
    created = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle", json=tcle_payload()
    ).json()

    def _failing_log_action(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("auditoria indisponível (simulado)")

    monkeypatch.setattr(documents_module, "log_action", _failing_log_action)
    resp = client.get(created["download_url"])
    assert resp.status_code == 503
    assert not resp.content.startswith(b"%PDF")


# ---------------------------------------------------------------------------
# Orçamento: cálculo no backend
# ---------------------------------------------------------------------------
def test_budget_percent_discount_and_rounding(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake, role="professional")
    resp = client.post(
        f"/clinics/{CLINIC_ID}/budgets",
        json=budget_payload(
            items=[
                {
                    "description": "Restauração",
                    "quantity": 3,
                    "unit_price": "10.005",
                },
                {
                    "description": "Flúor",
                    "quantity": 2,
                    "unit_price": 0.10,
                },
            ],
            discount_type="percent",
            discount_value="10",
            validity_days=30,
        ),
    )
    assert resp.status_code == 201
    body = resp.json()
    # Unitário arredondado a centavos antes de multiplicar:
    # 10.005 -> 10.01; linha 3 × 10.01 = 30.03; subtotal 30.23.
    assert body["items"][0] == {
        "description": "Restauração",
        "quantity": 3,
        "unit_price": "10.01",
        "line_total": "30.03",
    }
    assert body["items"][1]["unit_price"] == "0.10"
    assert body["items"][1]["line_total"] == "0.20"
    assert body["subtotal"] == "30.23"
    assert body["discount_type"] == "percent"
    assert body["discount_value"] == "10.00"
    # 10% de 30.23 = 3.023 -> 3.02 (ROUND_HALF_UP).
    assert body["discount_amount"] == "3.02"
    assert body["total"] == "27.21"
    assert body["currency"] == "BRL"
    assert body["validity_days"] == 30
    expected_until = (
        datetime.now(ZoneInfo("America/Fortaleza")).date()
        + timedelta(days=30)
    )
    assert body["valid_until"] == expected_until.isoformat()
    assert body["storage_path"] == (
        f"{CLINIC_ID}/{SESSION_ID}/{body['id']}.pdf"
    )
    assert body["download_url"] == (
        f"/clinics/{CLINIC_ID}/budgets/{body['id']}/download"
    )
    assert docs_bucket(fake).objects[body["storage_path"]].startswith(b"%PDF")
    rows = fake.store["treatment_budgets"]
    assert len(rows) == 1
    assert rows[0]["total"] == "27.21"
    assert rows[0]["created_by"] == USER_ID
    assert audit_actions(fake) == ["budget.create"]


def test_budget_amount_discount_and_defaults(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    resp = client.post(
        f"/clinics/{CLINIC_ID}/budgets",
        json=budget_payload(
            session_id=None,
            items=[
                {
                    "description": "Implante",
                    "quantity": 1,
                    "unit_price": 1234.56,
                }
            ],
            discount_type="amount",
            discount_value="234.56",
            notes="Pagamento parcelado a combinar.",
        ),
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["subtotal"] == "1234.56"
    assert body["discount_amount"] == "234.56"
    assert body["total"] == "1000.00"
    assert body["validity_days"] == 30
    assert body["storage_path"].startswith(f"{CLINIC_ID}/sem-sessao/")


def test_budget_no_discount(client: TestClient, fake: FakeSupabase) -> None:
    seed_all(fake)
    resp = client.post(
        f"/clinics/{CLINIC_ID}/budgets", json=budget_payload()
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["discount_type"] is None
    assert body["discount_value"] is None
    assert body["discount_amount"] == "0.00"
    assert body["total"] == "100.00"


@pytest.mark.parametrize(
    "overrides",
    [
        {"discount_type": "percent", "discount_value": "101"},
        {"discount_type": "percent", "discount_value": "-1"},
        {"discount_type": "amount", "discount_value": "100.01"},
        {"discount_value": "10"},
        {"discount_type": "percent"},
        {"discount_type": "amount", "discount_value": None},
    ],
)
def test_budget_invalid_discount_422(
    client: TestClient, fake: FakeSupabase, overrides: dict[str, Any]
) -> None:
    seed_all(fake)
    resp = client.post(
        f"/clinics/{CLINIC_ID}/budgets", json=budget_payload(**overrides)
    )
    assert resp.status_code == 422
    assert fake.store["treatment_budgets"] == []


@pytest.mark.parametrize(
    "items",
    [
        [],
        [{"description": "X", "quantity": 0, "unit_price": "10.00"}],
        [{"description": "X", "quantity": 10001, "unit_price": "10.00"}],
        [{"description": "X", "quantity": True, "unit_price": "10.00"}],
        [{"description": "X", "quantity": 1, "unit_price": "-1"}],
        [{"description": "X", "quantity": 1, "unit_price": True}],
        [{"description": "X", "quantity": 1, "unit_price": "abc"}],
        [{"description": "X", "quantity": 1, "unit_price": "NaN"}],
        [{"description": "X", "quantity": 1, "unit_price": "1000000.01"}],
        [{"description": "   ", "quantity": 1, "unit_price": "10.00"}],
        [
            {"description": "X", "quantity": 1, "unit_price": "10.00"}
            for _ in range(51)
        ],
    ],
)
def test_budget_invalid_item_422(
    client: TestClient, fake: FakeSupabase, items: list[dict[str, Any]]
) -> None:
    seed_all(fake)
    resp = client.post(
        f"/clinics/{CLINIC_ID}/budgets", json=budget_payload(items=items)
    )
    assert resp.status_code == 422
    assert fake.store["treatment_budgets"] == []


def test_budget_assistant_403_and_anonymized_409(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake, role="assistant")
    resp = client.post(
        f"/clinics/{CLINIC_ID}/budgets", json=budget_payload()
    )
    assert resp.status_code == 403

    clear_member_cache()
    fake.store["clinic_members"][0]["role"] = "owner"
    fake.store["patients"][0]["deleted_at"] = "2026-12-06T00:00:00+00:00"
    resp2 = client.post(
        f"/clinics/{CLINIC_ID}/budgets", json=budget_payload()
    )
    assert resp2.status_code == 409


def test_list_and_download_budget(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    created = client.post(
        f"/clinics/{CLINIC_ID}/budgets", json=budget_payload()
    ).json()
    listing = client.get(f"/clinics/{CLINIC_ID}/budgets")
    assert listing.status_code == 200
    assert listing.headers["X-Total-Count"] == "1"
    assert listing.json()[0]["id"] == created["id"]
    assert listing.json()[0]["total"] == "100.00"
    assert listing.json()[0]["download_url"] == created["download_url"]

    resp = client.get(created["download_url"])
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.headers["content-disposition"] == (
        f'attachment; filename="orcamento-{created["id"]}.pdf"'
    )
    assert resp.content.startswith(b"%PDF")
    assert audit_actions(fake) == ["budget.create", "budget.download"]


# ---------------------------------------------------------------------------
# Compensação: Storage/insert/audit falhando
# ---------------------------------------------------------------------------
def test_storage_upload_failure_503_no_row(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    docs_bucket(fake).fail_upload = True
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle", json=tcle_payload()
    )
    assert resp.status_code == 503
    assert fake.store["consent_documents"] == []
    assert audit_actions(fake) == []


def test_insert_failure_removes_uploaded_object(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    # Sem a tabela no store, o insert do fake levanta KeyError ->
    # 503 e o objeto já enviado deve ser removido (compensação).
    del fake.store["consent_documents"]
    resp = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle", json=tcle_payload()
    )
    assert resp.status_code == 503
    assert docs_bucket(fake).objects == {}
    assert len(docs_bucket(fake).removed) == 1


def test_audit_failure_removes_row_and_object(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_all(fake)

    def _failing_log_action(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("auditoria indisponível (simulado)")

    monkeypatch.setattr(documents_module, "log_action", _failing_log_action)
    resp = client.post(
        f"/clinics/{CLINIC_ID}/budgets", json=budget_payload()
    )
    assert resp.status_code == 503
    assert fake.store["treatment_budgets"] == []
    assert docs_bucket(fake).objects == {}


# ---------------------------------------------------------------------------
# Logo da clínica
# ---------------------------------------------------------------------------
def test_logo_upload_get_delete_owner(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake, role="owner")
    # Sem logo: GET 404; DELETE idempotente 200.
    assert client.get(f"/clinics/{CLINIC_ID}/logo").status_code == 404
    assert client.delete(f"/clinics/{CLINIC_ID}/logo").status_code == 200

    resp = client.post(
        f"/clinics/{CLINIC_ID}/logo", json={"image_base64": png_base64()}
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "clinic_id": CLINIC_ID,
        "logo_storage_path": f"{CLINIC_ID}/logo.png",
    }
    assert fake.store["clinics"][0]["logo_storage_path"] == (
        f"{CLINIC_ID}/logo.png"
    )

    got = client.get(f"/clinics/{CLINIC_ID}/logo")
    assert got.status_code == 200
    assert got.headers["content-type"] == "image/png"
    assert got.content == base64.b64decode(png_base64())

    deleted = client.delete(f"/clinics/{CLINIC_ID}/logo")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True}
    assert fake.store["clinics"][0]["logo_storage_path"] is None
    assert assets_bucket(fake).objects == {}
    assert client.get(f"/clinics/{CLINIC_ID}/logo").status_code == 404
    # DELETE sem logo de novo: continua 200 (idempotente).
    assert client.delete(f"/clinics/{CLINIC_ID}/logo").status_code == 200
    assert audit_actions(fake) == [
        "clinic.logo.update",
        "clinic.logo.delete",
    ]


def test_logo_admin_allowed_format_change_removes_old(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake, role="admin")
    first = client.post(
        f"/clinics/{CLINIC_ID}/logo", json={"image_base64": png_base64()}
    )
    assert first.status_code == 200
    second = client.post(
        f"/clinics/{CLINIC_ID}/logo", json={"image_base64": jpeg_base64()}
    )
    assert second.status_code == 200
    assert second.json()["logo_storage_path"] == f"{CLINIC_ID}/logo.jpg"
    assert set(assets_bucket(fake).objects) == {f"{CLINIC_ID}/logo.jpg"}
    got = client.get(f"/clinics/{CLINIC_ID}/logo")
    assert got.headers["content-type"] == "image/jpeg"


@pytest.mark.parametrize("role", ["professional", "assistant"])
def test_logo_write_forbidden_roles(
    client: TestClient, fake: FakeSupabase, role: str
) -> None:
    seed_all(fake, role=role)
    resp = client.post(
        f"/clinics/{CLINIC_ID}/logo", json={"image_base64": png_base64()}
    )
    assert resp.status_code == 403
    assert client.delete(f"/clinics/{CLINIC_ID}/logo").status_code == 403
    assert assets_bucket(fake).objects == {}


def test_logo_invalid_image_422(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake, role="owner")
    not_image = base64.b64encode(b"GIF89a nao e png nem jpeg").decode()
    resp = client.post(
        f"/clinics/{CLINIC_ID}/logo", json={"image_base64": not_image}
    )
    assert resp.status_code == 422
    resp2 = client.post(
        f"/clinics/{CLINIC_ID}/logo", json={"image_base64": "%%%"}
    )
    assert resp2.status_code == 422
    assert audit_actions(fake) == []


def test_logo_non_member_404(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    assert client.get(f"/clinics/{CLINIC_ID}/logo").status_code == 404
    resp = client.post(
        f"/clinics/{CLINIC_ID}/logo", json={"image_base64": png_base64()}
    )
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Tool de voz generate_budget (padrão de test_part3_voice)
# ---------------------------------------------------------------------------
def _voice_context(
    fake: FakeSupabase,
    role: str = "professional",
    session_id: str | None = SESSION_ID,
) -> voice._VoiceContext:
    return voice._VoiceContext(
        user_id=USER_ID,
        clinic_id=CLINIC_ID,
        session_id=session_id,
        role=role,
        client=fake,
        settings=None,
    )


def _run_tool(
    fake: FakeSupabase,
    args: dict[str, Any],
    role: str = "professional",
    session_id: str | None = SESSION_ID,
) -> dict[str, Any]:
    ctx = _voice_context(fake, role=role, session_id=session_id)
    return asyncio.run(
        voice._execute_tool(None, ctx, "generate_budget", args)  # type: ignore[arg-type]
    )


def test_voice_generate_budget_happy(fake: FakeSupabase) -> None:
    seed_all(fake, role="professional")
    result = _run_tool(
        fake,
        {
            "items": [
                {
                    "description": "Profilaxia",
                    "quantity": 2,
                    "unit_price": 150.0,
                }
            ],
            "discount_type": "percent",
            "discount_value": 10,
            "validity_days": 15,
        },
    )
    assert result["ok"] is True
    assert result["total"] == "270.00"
    assert result["currency"] == "BRL"
    assert result["valid_until"]
    rows = fake.store["treatment_budgets"]
    assert len(rows) == 1
    assert rows[0]["id"] == result["budget_id"]
    assert rows[0]["patient_id"] == PATIENT_ID
    assert rows[0]["session_id"] == SESSION_ID
    assert audit_actions(fake) == ["budget.create"]


def test_voice_generate_budget_without_session_refused(
    fake: FakeSupabase,
) -> None:
    seed_all(fake, role="professional")
    result = _run_tool(
        fake,
        {
            "items": [
                {"description": "X", "quantity": 1, "unit_price": "10.00"}
            ]
        },
        session_id=None,
    )
    assert result["ok"] is False
    assert fake.store["treatment_budgets"] == []
    assert audit_actions(fake) == []


def test_voice_generate_budget_assistant_refused(
    fake: FakeSupabase,
) -> None:
    seed_all(fake, role="assistant")
    result = _run_tool(
        fake,
        {
            "items": [
                {"description": "X", "quantity": 1, "unit_price": "10.00"}
            ]
        },
        role="assistant",
    )
    assert result["ok"] is False
    assert fake.store["treatment_budgets"] == []
    assert audit_actions(fake) == []


def test_voice_generate_budget_invalid_discount_refused(
    fake: FakeSupabase,
) -> None:
    seed_all(fake, role="professional")
    result = _run_tool(
        fake,
        {
            "items": [
                {"description": "X", "quantity": 1, "unit_price": "10.00"}
            ],
            "discount_type": "percent",
            "discount_value": 101,
        },
    )
    assert result["ok"] is False
    assert fake.store["treatment_budgets"] == []


# ---------------------------------------------------------------------------
# Varredura Partes 3/4: freshness, limites, compensações
# ---------------------------------------------------------------------------
def test_revoked_member_loses_document_access_immediately(
    client: TestClient, fake: FakeSupabase
) -> None:
    """Papel cacheado não baixa/lista documento após revogação."""
    seed_all(fake)
    created = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle", json=tcle_payload()
    )
    assert created.status_code == 201
    download_url = created.json()["download_url"]
    assert client.get(download_url).status_code == 200
    fake.store["clinic_members"].clear()  # revoga (cache diz owner)
    assert client.get(download_url).status_code == 404
    assert client.get(f"/clinics/{CLINIC_ID}/documents").status_code == 404


def test_head_download_and_logo_405_without_audit(
    client: TestClient, fake: FakeSupabase
) -> None:
    """HEAD não executa download (Storage+auditoria sem entrega)."""
    seed_all(fake)
    created = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle", json=tcle_payload()
    )
    download_url = created.json()["download_url"]
    assert client.head(download_url).status_code == 405
    assert audit_actions(fake) == ["document.tcle.create"]
    assert (
        client.post(
            f"/clinics/{CLINIC_ID}/logo",
            json={"image_base64": png_base64()},
        ).status_code
        == 200
    )
    assert client.head(f"/clinics/{CLINIC_ID}/logo").status_code == 405


def test_download_counts_in_write_rate_limit(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Download de PDF entra no escopo de escrita (120/min)."""
    seed_all(fake)
    monkeypatch.setenv("RATE_LIMIT_WRITE_PER_MIN", "2")
    created = client.post(
        f"/clinics/{CLINIC_ID}/documents/tcle", json=tcle_payload()
    )
    assert created.status_code == 201  # escrita 1
    download_url = created.json()["download_url"]
    assert client.get(download_url).status_code == 200  # escrita 2
    assert client.get(download_url).status_code == 429


def test_document_generation_semaphore_saturation_503(
    client: TestClient, fake: FakeSupabase
) -> None:
    """Sem slot de geração: 503 imediato, sem linha nem objeto."""
    seed_all(fake)
    acquired = [
        documents_module._DOCUMENT_SEMAPHORE.acquire(blocking=False)
        for _ in range(4)
    ]
    assert all(acquired)
    try:
        resp = client.post(
            f"/clinics/{CLINIC_ID}/budgets", json=budget_payload()
        )
        assert resp.status_code == 503
    finally:
        for _ in acquired:
            documents_module._DOCUMENT_SEMAPHORE.release()
    assert fake.store["treatment_budgets"] == []
    assert docs_bucket(fake).objects == {}


def test_budget_money_string_too_long_422(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    resp = client.post(
        f"/clinics/{CLINIC_ID}/budgets",
        json=budget_payload(
            items=[
                {
                    "description": "X",
                    "quantity": 1,
                    "unit_price": "0." + "0" * 100 + "1",
                }
            ]
        ),
    )
    assert resp.status_code == 422


def test_image_pixel_cap_rejects_huge_dimensions() -> None:
    """PNG 6000x5000 (30 MP) é recusado pelo cabeçalho, sem decode."""
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", 6000, 5000, 8, 2, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IEND", b"")
    )
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(Exception) as exc_info:
            documents_module._validate_image_bytes(png, 4 * 1024 * 1024)
    assert getattr(exc_info.value, "status_code", None) == 422


def test_delete_session_cleans_document_storage(
    client: TestClient, fake: FakeSupabase
) -> None:
    """DELETE de sessão limpa os PDFs sob {clinic}/{session}/."""
    seed_all(fake)
    bucket = docs_bucket(fake)
    bucket.objects[f"{CLINIC_ID}/{SESSION_ID}/doc.pdf"] = b"%PDF-x"
    bucket.objects[f"{CLINIC_ID}/sem-sessao/outro.pdf"] = b"%PDF-y"
    resp = client.delete(f"/sessions/{SESSION_ID}")
    assert resp.status_code == 200
    assert f"{CLINIC_ID}/{SESSION_ID}/doc.pdf" not in bucket.objects
    assert f"{CLINIC_ID}/sem-sessao/outro.pdf" in bucket.objects
    assert audit_actions(fake) == ["session.delete"]


def test_logo_lock_registry_does_not_grow(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_all(fake)
    assert (
        client.post(
            f"/clinics/{CLINIC_ID}/logo",
            json={"image_base64": png_base64()},
        ).status_code
        == 200
    )
    assert (
        client.delete(f"/clinics/{CLINIC_ID}/logo").status_code == 200
    )
    assert documents_module._logo_locks == {}
    assert documents_module._logo_lock_refs == {}


def test_voice_generate_budget_idempotent_per_call_id(
    fake: FakeSupabase,
) -> None:
    """Mesma call reentregue não gera segundo orçamento."""
    seed_all(fake, role="professional")
    ctx = _voice_context(fake)
    args = {
        "items": [
            {"description": "X", "quantity": 1, "unit_price": "10.00"}
        ]
    }
    first = asyncio.run(
        voice._execute_tool(
            None, ctx, "generate_budget", args, call_id="call-1"  # type: ignore[arg-type]
        )
    )
    second = asyncio.run(
        voice._execute_tool(
            None, ctx, "generate_budget", args, call_id="call-1"  # type: ignore[arg-type]
        )
    )
    assert first["ok"] is True
    assert second == first
    assert len(fake.store["treatment_budgets"]) == 1
    assert audit_actions(fake) == ["budget.create"]


def test_voice_generate_budget_session_cap(fake: FakeSupabase) -> None:
    seed_all(fake, role="professional")
    ctx = _voice_context(fake)
    ctx.budgets_total = voice._MAX_BUDGETS_PER_SESSION
    result = asyncio.run(
        voice._execute_tool(
            None,  # type: ignore[arg-type]
            ctx,
            "generate_budget",
            {
                "items": [
                    {
                        "description": "X",
                        "quantity": 1,
                        "unit_price": "10.00",
                    }
                ]
            },
        )
    )
    assert result["ok"] is False
    assert fake.store["treatment_budgets"] == []
