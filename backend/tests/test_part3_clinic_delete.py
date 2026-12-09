"""DermaVoice 3D/4D — Parte 3: testes do DELETE /clinics/{clinic_id}.

SEM rede: Supabase é o FakeSupabase em memória da Parte 2, acrescido
de um fake da Storage API (list/remove recursivo sobre um conjunto
de paths). Cobre: owner apaga e limpa o Storage, não-owner 403,
não-membro/inexistente 404, falha de Storage não trava o delete,
falha de auditoria não apaga, falha do delete no banco 503.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

import routers.clinics as clinics_module
import supabase_client as supabase_client_module
import utils.audit as audit_module
from deps import get_current_user
from main import app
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


class FakeStorageBucket:
    """Storage API fake: paths em memória, list por prefixo imediato."""

    def __init__(self, files: set[str]) -> None:
        self.files = files
        self.removed_batches: list[list[str]] = []
        self.fail_list = False
        self.fail_remove = False

    def list(
        self, prefix: str, options: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        if self.fail_list:
            raise RuntimeError("falha simulada de listagem do Storage")
        options = options or {}
        limit = options.get("limit", 100)
        offset = options.get("offset", 0)
        children: dict[str, dict[str, Any]] = {}
        for path in sorted(self.files):
            if not path.startswith(prefix + "/"):
                continue
            remainder = path[len(prefix) + 1 :]
            first, _, rest = remainder.partition("/")
            if rest:
                children.setdefault(
                    first, {"name": first, "id": None, "metadata": None}
                )
            else:
                children[first] = {
                    "name": first,
                    "id": path,
                    "metadata": {"size": 1},
                }
        entries = [children[name] for name in sorted(children)]
        return entries[offset : offset + limit]

    def remove(self, paths: list[str]) -> list[dict[str, Any]]:
        if self.fail_remove:
            raise RuntimeError("falha simulada de remoção do Storage")
        self.removed_batches.append(list(paths))
        removed = []
        for path in paths:
            if path in self.files:
                self.files.discard(path)
                removed.append({"name": path})
        return removed


class FakeStorage:
    """Multi-bucket: clinical-docs (fixture) + clinic-assets +
    patient-models."""

    def __init__(self, bucket: FakeStorageBucket) -> None:
        self.buckets: dict[str, FakeStorageBucket] = {
            "clinical-docs": bucket
        }
        self.requested_buckets: list[str] = []

    def from_(self, bucket_id: str) -> FakeStorageBucket:
        self.requested_buckets.append(bucket_id)
        return self.buckets.setdefault(bucket_id, FakeStorageBucket(set()))


@pytest.fixture
def fake() -> FakeSupabase:
    return FakeSupabase()


@pytest.fixture
def bucket() -> FakeStorageBucket:
    return FakeStorageBucket(set())


@pytest.fixture(autouse=True)
def _patch_supabase(
    monkeypatch: pytest.MonkeyPatch,
    fake: FakeSupabase,
    bucket: FakeStorageBucket,
):
    fake.storage = FakeStorage(bucket)  # type: ignore[attr-defined]
    monkeypatch.setattr(
        supabase_client_module, "get_supabase_service", lambda: fake
    )
    monkeypatch.setattr(audit_module, "get_supabase_service", lambda: fake)
    clear_member_cache()
    yield
    clear_member_cache()


@pytest.fixture
def client() -> TestClient:
    app.dependency_overrides[get_current_user] = lambda: USER_ID
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_owner_deletes_clinic_and_cleans_storage(
    client: TestClient, fake: FakeSupabase, bucket: FakeStorageBucket
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    bucket.files.update(
        {
            f"{CLINIC_ID}/protocolo.pdf",
            f"{CLINIC_ID}/sub/consentimento.pdf",
            f"{CLINIC_ID}/sub/deep/anexo.pdf",
            f"{OTHER_CLINIC_ID}/de-outra-clinica.pdf",
        }
    )
    # Logo da Parte 4 vive em outro bucket: também precisa sair
    # (antes ficava órfã no Storage após apagar a clínica).
    assets = fake.storage.from_("clinic-assets")  # type: ignore[attr-defined]
    assets.files.update(
        {f"{CLINIC_ID}/logo.png", f"{OTHER_CLINIC_ID}/logo.png"}
    )
    # Modelo 3D importado vive em patient-models: também precisa
    # sair (senão ficava órfão no Storage após apagar a clínica).
    models = fake.storage.from_("patient-models")  # type: ignore[attr-defined]
    models.files.update(
        {
            f"{CLINIC_ID}/sem-sessao/modelo.stl",
            f"{OTHER_CLINIC_ID}/sem-sessao/modelo.stl",
        }
    )
    fake.storage.requested_buckets.clear()  # type: ignore[attr-defined]
    resp = client.delete(f"/clinics/{CLINIC_ID}")
    assert resp.status_code == 200
    assert resp.json() == {
        "deleted": True,
        "storage_cleanup": "complete",
        "storage_objects_removed": 5,
    }
    assert fake.store["clinics"] == []
    assert audit_actions(fake) == ["clinic.delete"]
    # Só os objetos da clínica apagada saíram; os da outra ficaram.
    assert bucket.files == {f"{OTHER_CLINIC_ID}/de-outra-clinica.pdf"}
    assert assets.files == {f"{OTHER_CLINIC_ID}/logo.png"}
    assert models.files == {f"{OTHER_CLINIC_ID}/sem-sessao/modelo.stl"}
    assert fake.storage.requested_buckets == [  # type: ignore[attr-defined]
        "clinical-docs",
        "clinic-assets",
        "patient-models",
    ]


def test_owner_delete_storage_pagination(
    client: TestClient, fake: FakeSupabase, bucket: FakeStorageBucket
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    bucket.files.update(
        f"{CLINIC_ID}/arquivo-{i:03d}.pdf" for i in range(150)
    )
    resp = client.delete(f"/clinics/{CLINIC_ID}")
    assert resp.status_code == 200
    assert resp.json()["storage_cleanup"] == "complete"
    assert resp.json()["storage_objects_removed"] == 150
    assert bucket.files == set()


def test_non_owner_member_403(
    client: TestClient, fake: FakeSupabase, bucket: FakeStorageBucket
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="admin")
    bucket.files.add(f"{CLINIC_ID}/protocolo.pdf")
    resp = client.delete(f"/clinics/{CLINIC_ID}")
    assert resp.status_code == 403
    assert len(fake.store["clinics"]) == 1
    assert audit_actions(fake) == []
    assert bucket.files == {f"{CLINIC_ID}/protocolo.pdf"}


def test_non_member_and_missing_clinic_404(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_clinic(fake)  # existe, mas o usuário não é membro
    assert client.delete(f"/clinics/{CLINIC_ID}").status_code == 404
    # Inexistente: mesma resposta (sem oráculo).
    assert client.delete(f"/clinics/{OTHER_CLINIC_ID}").status_code == 404
    assert len(fake.store["clinics"]) == 1
    assert audit_actions(fake) == []


def test_storage_failure_does_not_block_delete(
    client: TestClient, fake: FakeSupabase, bucket: FakeStorageBucket
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    bucket.files.add(f"{CLINIC_ID}/protocolo.pdf")
    bucket.fail_remove = True
    resp = client.delete(f"/clinics/{CLINIC_ID}")
    assert resp.status_code == 200
    assert resp.json() == {
        "deleted": True,
        "storage_cleanup": "failed",
        "storage_objects_removed": 0,
    }
    assert fake.store["clinics"] == []
    assert audit_actions(fake) == ["clinic.delete"]


def test_audit_failure_does_not_delete(
    client: TestClient,
    fake: FakeSupabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")

    def _failing_log_action(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("auditoria indisponível (simulado)")

    monkeypatch.setattr(clinics_module, "log_action", _failing_log_action)
    resp = client.delete(f"/clinics/{CLINIC_ID}")
    assert resp.status_code == 503
    assert len(fake.store["clinics"]) == 1


def test_db_delete_failure_503(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    fake.fail_next_delete = "clinics"
    resp = client.delete(f"/clinics/{CLINIC_ID}")
    assert resp.status_code == 503
    assert len(fake.store["clinics"]) == 1
    # A auditoria prévia fica como registro da tentativa (documentado
    # em routers/clinics.py: após a cascata ela seria impossível).
    assert audit_actions(fake) == ["clinic.delete"]
