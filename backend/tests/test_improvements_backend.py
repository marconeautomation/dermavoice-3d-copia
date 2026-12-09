"""DermaVoice 3D/4D — testes das melhorias de backend (06/12/2026).

Cobre, sem rede (fake em memória próprio, moldes de
test_part2_api/test_models):

1. Busca de pacientes (GET /patients?q=): case/accent-insensitive
   sobre full_name_normalized (delta 023) em todas as páginas,
   isolamento por clínica, anonimizado fora, paginação +
   X-Total-Count do filtro, q literal com %/_/\\/*/vírgula/
   parênteses/aspas (imatch escapado e citado p/ o PostgREST —
   varredura nº 4), normalização idêntica à do SQL p/ caracteres
   fora do mapa do 023, q só de marcas combinantes/NUL = vazio,
   q vazio = sem filtro e fallback pré-delta (só no erro de
   coluna ausente) sem mascarar outro erro.
2. Modelo de paciente anonimizado: download 409 (direto e via
   sessão, qualquer kind) depois da pertinência (não-membro segue
   404 genérico), listagem mantém metadados com
   patient_anonymized, delete owner/admin continua funcionando,
   modelo sem paciente baixa normal e falha na verificação de
   paciente/sessão é 503 (fail closed).

O fake estende o FakeSupabase da Parte 2 com imatch (desquote do
valor PostgREST + regex case-insensitive), simulação da coluna
full_name_normalized ausente (pré-delta 023) e injeção de falha de
SELECT por tabela. Como nos demais fakes, isto prova o endpoint —
a semântica real do banco/PostgREST é provada ao vivo.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

import main as main_module
import supabase_client as supabase_client_module
import utils.audit as audit_module
from deps import get_current_user
from main import app
from routers.common import clear_member_cache

from .test_models import binary_stl, upload
from .test_part2_api import (
    CLINIC_ID,
    OTHER_CLINIC_ID,
    USER_ID,
    FakeQuery,
    FakeSupabase,
    FakeTable,
    audit_actions,
    seed_clinic,
    seed_member,
)
from .test_part4_documents import FakeStorage


# ---------------------------------------------------------------------------
# Fake com ilike + injeção de falha
# ---------------------------------------------------------------------------
def _imatch(value: Any, quoted_pattern: str) -> bool:
    """Semântica do filtro imatch via PostgREST: desquote + regex ~*.

    O backend manda o valor entre aspas duplas com barra/aspas
    escapadas (camada PostgREST); dentro vai a regex literal
    escapada (camada Postgres). O fake desfaz a primeira camada
    e aplica a segunda com re (p/ regex só de literais escapados,
    ARE e re coincidem).
    """
    if not isinstance(value, str):
        return False
    pattern = quoted_pattern
    if len(pattern) >= 2 and pattern[0] == '"' and pattern[-1] == '"':
        pattern = (
            pattern[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        )
    return re.search(pattern, value, re.IGNORECASE) is not None


class ImprovementsQuery(FakeQuery):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._ilike_columns: list[str] = []

    def filter(
        self, column: str, operator: str, pattern: str
    ) -> "ImprovementsQuery":
        assert operator == "imatch", operator
        self._ilike_columns.append(column)
        self._client.ilike_calls.append((self._table, column, pattern))
        self._filters.append(
            lambda row, c=column, p=pattern: _imatch(row.get(c), p)
        )
        return self

    def execute(self):  # type: ignore[override]
        if self._op == "select":
            self._client.select_attempts.append(self._table)
            if self._table in self._client.fail_select_tables:
                raise RuntimeError(
                    f"falha simulada no SELECT de {self._table}"
                )
            if (
                self._table == "patients"
                and self._client.missing_normalized_column
                and "full_name_normalized" in self._ilike_columns
            ):
                # Pré-delta 023: o PostgREST recusa a coluna que
                # ainda não existe.
                raise RuntimeError(
                    "column patients.full_name_normalized does not exist"
                )
        return super().execute()


class ImprovementsTable(FakeTable):
    def select(self, *args: Any, **kwargs: Any) -> ImprovementsQuery:
        return ImprovementsQuery(
            self._client, self._name, "select", count=kwargs.get("count")
        )

    def insert(self, payload: Any) -> ImprovementsQuery:
        return ImprovementsQuery(self._client, self._name, "insert", payload)

    def update(self, payload: dict[str, Any]) -> ImprovementsQuery:
        return ImprovementsQuery(self._client, self._name, "update", payload)

    def delete(self) -> ImprovementsQuery:
        return ImprovementsQuery(self._client, self._name, "delete")


class ImprovementsFake(FakeSupabase):
    def __init__(self) -> None:
        super().__init__()
        self.store["patient_models"] = []
        self.storage = FakeStorage()  # type: ignore[attr-defined]
        self.missing_normalized_column = False
        self.fail_select_tables: set[str] = set()
        self.ilike_calls: list[tuple[str, str, str]] = []
        self.select_attempts: list[str] = []

    def table(self, name: str) -> ImprovementsTable:  # type: ignore[override]
        return ImprovementsTable(self, name)


@pytest.fixture
def fake() -> ImprovementsFake:
    return ImprovementsFake()


@pytest.fixture(autouse=True)
def _patch_supabase(monkeypatch: pytest.MonkeyPatch, fake: ImprovementsFake):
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
# Seeds
# ---------------------------------------------------------------------------
def pid(index: int) -> str:
    return f"c0000000-0000-4000-8000-{index:012d}"


def sid(index: int) -> str:
    return f"d0000000-0000-4000-8000-{index:012d}"


def mid(index: int) -> str:
    return f"e0000000-0000-4000-8000-{index:012d}"


def seed_owner(fake: ImprovementsFake, role: str = "owner") -> None:
    seed_clinic(fake)
    seed_member(fake, role=role)


def add_patient(
    fake: ImprovementsFake,
    index: int,
    full_name: str,
    normalized: str,
    *,
    clinic_id: str = CLINIC_ID,
    deleted: bool = False,
    created_at: str = "2026-12-01T00:00:00+00:00",
) -> str:
    patient_id = pid(index)
    fake.store["patients"].append(
        {
            "id": patient_id,
            "clinic_id": clinic_id,
            "full_name": full_name,
            "full_name_normalized": normalized,
            "cpf_hash": "hash-secreto",
            "cpf_hash_version": 1,
            "birth_date": "1990-01-01",
            "lgpd_consent_at": "2026-12-01T00:00:00+00:00",
            "deleted_at": (
                "2026-12-05T00:00:00+00:00" if deleted else None
            ),
            "created_at": created_at,
            "updated_at": created_at,
        }
    )
    return patient_id


def add_session(
    fake: ImprovementsFake,
    index: int,
    patient_id: str,
    *,
    clinic_id: str = CLINIC_ID,
) -> str:
    session_id = sid(index)
    fake.store["clinical_sessions"].append(
        {
            "id": session_id,
            "clinic_id": clinic_id,
            "patient_id": patient_id,
            "professional_id": USER_ID,
            "mode": "odonto",
        }
    )
    return session_id


def add_model(
    fake: ImprovementsFake,
    index: int,
    *,
    patient_id: str | None = None,
    session_id: str | None = None,
    kind: str = "dental_arch",
    data: bytes | None = None,
) -> str:
    model_id = mid(index)
    content = data if data is not None else binary_stl()
    storage_path = (
        f"{CLINIC_ID}/{session_id or 'sem-sessao'}/{model_id}.stl"
    )
    fake.store["patient_models"].append(
        {
            "id": model_id,
            "clinic_id": CLINIC_ID,
            "patient_id": patient_id,
            "session_id": session_id,
            "kind": kind,
            "format": "stl",
            "display_name": f"modelo-{index}.stl",
            "size_bytes": len(content),
            "content_sha256": hashlib.sha256(content).hexdigest(),
            "storage_path": storage_path,
            "created_by": USER_ID,
            "created_at": f"2026-12-01T00:{index:02d}:00+00:00",
        }
    )
    bucket = fake.storage.from_("patient-models")  # type: ignore[attr-defined]
    bucket.objects[storage_path] = content
    return model_id


def download_url(model_id: str) -> str:
    return f"/clinics/{CLINIC_ID}/models/{model_id}/download"


# ---------------------------------------------------------------------------
# 1) Busca de pacientes
# ---------------------------------------------------------------------------
def test_search_accent_case_insensitive_beyond_first_page(
    client: TestClient, fake: ImprovementsFake
) -> None:
    """q acha em TODAS as páginas (filtro no banco, não na página)."""
    seed_owner(fake)
    target = add_patient(
        fake,
        1,
        "João Conceição",
        "joao conceicao",
        created_at="2026-01-01T00:00:00+00:00",  # o mais antigo
    )
    for index in range(2, 32):  # 30 mais novos: alvo fora da 1ª página
        add_patient(
            fake,
            index,
            f"Paciente {index:02d}",
            f"paciente {index:02d}",
            created_at=f"2026-12-01T00:{index:02d}:00+00:00",
        )

    unfiltered = client.get(
        "/patients", params={"clinic_id": CLINIC_ID, "limit": 25}
    )
    assert unfiltered.status_code == 200
    assert target not in [row["id"] for row in unfiltered.json()]

    for term in ("joao", "JOÃO", "João", "conceicao", "CONCEIÇÃO"):
        resp = client.get(
            "/patients",
            params={"clinic_id": CLINIC_ID, "limit": 25, "q": term},
        )
        assert resp.status_code == 200, term
        assert [row["id"] for row in resp.json()] == [target], term
        assert resp.headers["X-Total-Count"] == "1", term


def test_search_pagination_total_of_filter(
    client: TestClient, fake: ImprovementsFake
) -> None:
    seed_owner(fake)
    marias = {
        add_patient(fake, index, f"Maria {index}", f"maria {index}")
        for index in (1, 2, 3)
    }
    add_patient(fake, 4, "José Um", "jose um")

    page1 = client.get(
        "/patients",
        params={"clinic_id": CLINIC_ID, "q": "maria", "limit": 2},
    )
    assert page1.status_code == 200
    assert page1.headers["X-Total-Count"] == "3"
    assert len(page1.json()) == 2

    page2 = client.get(
        "/patients",
        params={
            "clinic_id": CLINIC_ID,
            "q": "maria",
            "limit": 2,
            "offset": 2,
        },
    )
    assert page2.headers["X-Total-Count"] == "3"
    assert len(page2.json()) == 1
    seen = {row["id"] for row in page1.json() + page2.json()}
    assert seen == marias


def test_search_isolation_anonymized_out_and_no_internal_fields(
    client: TestClient, fake: ImprovementsFake
) -> None:
    seed_owner(fake)
    seed_clinic(fake, OTHER_CLINIC_ID)
    mine = add_patient(fake, 1, "João Silva", "joao silva")
    add_patient(
        fake,
        2,
        "João Silva",
        "joao silva",
        clinic_id=OTHER_CLINIC_ID,
    )
    add_patient(fake, 3, "ANONIMIZADO", "anonimizado", deleted=True)

    resp = client.get(
        "/patients", params={"clinic_id": CLINIC_ID, "q": "joao"}
    )
    assert resp.status_code == 200
    assert [row["id"] for row in resp.json()] == [mine]
    assert resp.headers["X-Total-Count"] == "1"
    row = resp.json()[0]
    assert "cpf_hash" not in row
    assert "cpf_hash_version" not in row
    assert "full_name_normalized" not in row

    anonymized = client.get(
        "/patients", params={"clinic_id": CLINIC_ID, "q": "anonimizado"}
    )
    assert anonymized.json() == []
    assert anonymized.headers["X-Total-Count"] == "0"


def test_search_empty_q_is_no_filter(
    client: TestClient, fake: ImprovementsFake
) -> None:
    seed_owner(fake)
    add_patient(fake, 1, "João Silva", "joao silva")
    add_patient(fake, 2, "Maria Souza", "maria souza")
    add_patient(fake, 3, "ANONIMIZADO", "anonimizado", deleted=True)

    for params in ({}, {"q": ""}, {"q": "   "}):
        resp = client.get(
            "/patients", params={"clinic_id": CLINIC_ID, **params}
        )
        assert resp.status_code == 200
        assert len(resp.json()) == 2
        assert resp.headers["X-Total-Count"] == "2"
    assert fake.ilike_calls == []


def test_search_escapes_like_wildcards(
    client: TestClient, fake: ImprovementsFake
) -> None:
    """% _ \\ * , () " : . no q são literais, nunca curingas/sintaxe.

    Varredura nº 4: com ilike, q="*" virava curinga do PostgREST
    (casava todo mundo) e q com vírgula/parênteses quebrava o
    parser do filtro (503). Agora é imatch literal citado.
    """
    seed_owner(fake)
    percent = add_patient(fake, 1, "Ana % Silva", "ana % silva")
    add_patient(fake, 2, "Ana X Silva", "ana x silva")
    underscore = add_patient(fake, 3, "Ana _ Silva", "ana _ silva")
    backslash = add_patient(fake, 4, "Ana \\ Silva", "ana \\ silva")
    star = add_patient(fake, 5, "Ana * Silva", "ana * silva")
    comma = add_patient(fake, 6, "Silva, João", "silva, joao")
    paren = add_patient(fake, 7, "Ana (Beta) Silva", "ana (beta) silva")
    quote = add_patient(fake, 8, 'Ana "Beta" Silva', 'ana "beta" silva')

    cases = {
        "%": percent,
        "_": underscore,
        "\\": backslash,
        "*": star,
        "silva, joao": comma,
        "(beta)": paren,
        '"beta"': quote,
        "ana:": None,
        "ana.": None,
    }
    for term, expected in cases.items():
        resp = client.get(
            "/patients", params={"clinic_id": CLINIC_ID, "q": term}
        )
        assert resp.status_code == 200, term
        expected_ids = [expected] if expected else []
        assert [row["id"] for row in resp.json()] == expected_ids, term
        assert resp.headers["X-Total-Count"] == str(
            len(expected_ids)
        ), term


def test_search_normalization_matches_sql_outside_map(
    client: TestClient, fake: ImprovementsFake
) -> None:
    """Caractere fora do mapa do 023 casa consigo mesmo (não some).

    Antes (NFD no Python × translate no SQL): q="Ḥasan" virava
    "hasan" e NÃO achava a coluna "ḥasan" — buscar o nome exato
    falhava. Agora Python replica o SQL.
    """
    seed_owner(fake)
    hasan = add_patient(fake, 1, "Ḥasan Silva", "ḥasan silva")
    aesop = add_patient(fake, 2, "Ǽsop Silva", "ǽsop silva")

    for term, expected in (("Ḥasan", hasan), ("Ǽsop", aesop)):
        resp = client.get(
            "/patients", params={"clinic_id": CLINIC_ID, "q": term}
        )
        assert resp.status_code == 200, term
        assert [row["id"] for row in resp.json()] == [expected], term


def test_search_combining_only_and_nul_q_empty_not_all(
    client: TestClient, fake: ImprovementsFake
) -> None:
    """q só de marca combinante ou com NUL: vazio, nunca todos/503."""
    seed_owner(fake)
    add_patient(fake, 1, "João Silva", "joao silva")

    for term in ("\u0301", "jo\x00ao"):
        resp = client.get(
            "/patients", params={"clinic_id": CLINIC_ID, "q": term}
        )
        assert resp.status_code == 200, repr(term)
        assert resp.json() == [], repr(term)
        assert resp.headers["X-Total-Count"] == "0", repr(term)
    assert fake.ilike_calls == []


def test_search_fallback_pre_delta_uses_full_name(
    client: TestClient, fake: ImprovementsFake
) -> None:
    """Sem a coluna (pré-023): ilike em full_name com o q original."""
    seed_owner(fake)
    accented = add_patient(fake, 1, "João Silva", "joao silva")
    plain = add_patient(fake, 2, "Joao Souza", "joao souza")
    fake.missing_normalized_column = True

    resp = client.get(
        "/patients", params={"clinic_id": CLINIC_ID, "q": "JOÃO"}
    )
    assert resp.status_code == 200
    assert [row["id"] for row in resp.json()] == [accented]
    assert fake.ilike_calls == [
        ("patients", "full_name_normalized", '"joao"'),
        ("patients", "full_name", '"JOÃO"'),
    ]

    # Sem garantia de acento no fallback: "joao" não acha "João".
    resp = client.get(
        "/patients", params={"clinic_id": CLINIC_ID, "q": "joao"}
    )
    assert [row["id"] for row in resp.json()] == [plain]


def test_search_failure_503_and_no_q_no_masking(
    client: TestClient, fake: ImprovementsFake
) -> None:
    seed_owner(fake)
    add_patient(fake, 1, "João Silva", "joao silva")
    fake.fail_select_tables = {"patients"}

    # Com q: falha genérica (não é coluna ausente) NÃO dispara o
    # fallback — 1 tentativa só (varredura nº 4).
    resp = client.get(
        "/patients", params={"clinic_id": CLINIC_ID, "q": "joao"}
    )
    assert resp.status_code == 503
    assert fake.select_attempts.count("patients") == 1

    # Sem q: nenhuma segunda tentativa mascara o erro.
    fake.select_attempts.clear()
    fake.ilike_calls.clear()
    resp = client.get("/patients", params={"clinic_id": CLINIC_ID})
    assert resp.status_code == 503
    assert fake.select_attempts.count("patients") == 1
    assert fake.ilike_calls == []


def test_search_q_too_long_422_and_non_member_403(
    client: TestClient, fake: ImprovementsFake
) -> None:
    seed_owner(fake)
    resp = client.get(
        "/patients",
        params={"clinic_id": CLINIC_ID, "q": "a" * 101},
    )
    assert resp.status_code == 422

    fake.store["clinic_members"].clear()
    clear_member_cache()
    resp = client.get(
        "/patients", params={"clinic_id": CLINIC_ID, "q": "joao"}
    )
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# 2) Modelo de paciente anonimizado
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["dental_arch", "face", "other"])
def test_download_blocked_anonymized_direct_patient(
    client: TestClient, fake: ImprovementsFake, kind: str
) -> None:
    seed_owner(fake)
    patient_id = add_patient(
        fake, 1, "ANONIMIZADO", "anonimizado", deleted=True
    )
    model_id = add_model(fake, 1, patient_id=patient_id, kind=kind)

    resp = client.get(download_url(model_id))
    assert resp.status_code == 409
    assert resp.json()["detail"] == (
        "Modelo indisponível: o paciente foi anonimizado."
    )
    # Nada entregue, nada auditado como download, objeto intacto.
    assert audit_actions(fake) == []
    bucket = fake.storage.from_("patient-models")  # type: ignore[attr-defined]
    assert len(bucket.objects) == 1


def test_download_blocked_anonymized_via_session(
    client: TestClient, fake: ImprovementsFake
) -> None:
    seed_owner(fake)
    anonymized = add_patient(
        fake, 1, "ANONIMIZADO", "anonimizado", deleted=True
    )
    active = add_patient(fake, 2, "Maria Souza", "maria souza")
    session_id = add_session(fake, 1, anonymized)

    # Só sessão (patient_id nulo): o paciente da sessão manda.
    via_session = add_model(fake, 1, session_id=session_id)
    assert client.get(download_url(via_session)).status_code == 409

    # Direto ativo + sessão de anonimizado (dado inconsistente):
    # qualquer vínculo anonimizado bloqueia.
    mixed = add_model(
        fake, 2, patient_id=active, session_id=session_id
    )
    assert client.get(download_url(mixed)).status_code == 409
    assert audit_actions(fake) == []


def test_download_anonymized_non_member_404_no_oracle(
    client: TestClient, fake: ImprovementsFake
) -> None:
    seed_clinic(fake)  # sem membro
    patient_id = add_patient(
        fake, 1, "ANONIMIZADO", "anonimizado", deleted=True
    )
    model_id = add_model(fake, 1, patient_id=patient_id, kind="face")

    resp = client.get(download_url(model_id))
    missing = client.get(download_url(mid(99)))
    assert resp.status_code == 404
    assert resp.json() == missing.json() == {
        "detail": "Recurso não encontrado."
    }
    assert (
        client.get(f"/clinics/{CLINIC_ID}/models").status_code == 404
    )


def test_list_models_patient_anonymized_flag(
    client: TestClient, fake: ImprovementsFake
) -> None:
    seed_owner(fake)
    anonymized = add_patient(
        fake, 1, "ANONIMIZADO", "anonimizado", deleted=True
    )
    active = add_patient(fake, 2, "Maria Souza", "maria souza")
    session_id = add_session(fake, 1, anonymized)
    direct = add_model(fake, 1, patient_id=anonymized, kind="face")
    via_session = add_model(fake, 2, session_id=session_id)
    active_model = add_model(fake, 3, patient_id=active)
    orphan = add_model(fake, 4)

    resp = client.get(f"/clinics/{CLINIC_ID}/models")
    assert resp.status_code == 200
    assert resp.headers["X-Total-Count"] == "4"
    flags = {
        row["id"]: row["patient_anonymized"] for row in resp.json()
    }
    assert flags == {
        direct: True,
        via_session: True,
        active_model: False,
        orphan: False,
    }
    # Metadados continuam listados (p/ owner/admin remover).
    for row in resp.json():
        assert row["display_name"]
        assert row["download_url"].endswith("/download")


def test_list_models_anonymized_lookup_is_batched(
    client: TestClient, fake: ImprovementsFake
) -> None:
    """Sem N+1: 1 query de sessões + 1 de pacientes p/ a página."""
    seed_owner(fake)
    for index in range(1, 11):
        patient_id = add_patient(
            fake, index, f"Paciente {index}", f"paciente {index}"
        )
        session_id = add_session(fake, index, patient_id)
        add_model(
            fake, index, patient_id=patient_id, session_id=session_id
        )

    fake.select_attempts.clear()
    resp = client.get(f"/clinics/{CLINIC_ID}/models")
    assert resp.status_code == 200
    assert len(resp.json()) == 10
    assert fake.select_attempts.count("clinical_sessions") == 1
    assert fake.select_attempts.count("patients") == 1


def test_delete_anonymized_model_owner_ok_assistant_403(
    client: TestClient, fake: ImprovementsFake
) -> None:
    seed_owner(fake, role="assistant")
    patient_id = add_patient(
        fake, 1, "ANONIMIZADO", "anonimizado", deleted=True
    )
    model_id = add_model(fake, 1, patient_id=patient_id, kind="face")

    assert (
        client.delete(f"/clinics/{CLINIC_ID}/models/{model_id}").status_code
        == 403
    )
    fake.store["clinic_members"][0]["role"] = "owner"
    resp = client.delete(f"/clinics/{CLINIC_ID}/models/{model_id}")
    assert resp.status_code == 200
    assert resp.json() == {"deleted": True}
    assert fake.store["patient_models"] == []
    bucket = fake.storage.from_("patient-models")  # type: ignore[attr-defined]
    assert bucket.objects == {}
    assert audit_actions(fake) == ["model.delete"]


def test_download_without_patient_and_active_patient_ok(
    client: TestClient, fake: ImprovementsFake
) -> None:
    seed_owner(fake)
    active = add_patient(fake, 1, "Maria Souza", "maria souza")
    orphan = add_model(fake, 1)
    linked = add_model(fake, 2, patient_id=active)

    for model_id in (orphan, linked):
        resp = client.get(download_url(model_id))
        assert resp.status_code == 200
        assert resp.content == binary_stl()
    assert audit_actions(fake) == ["model.download", "model.download"]


def test_download_lookup_failure_503_fail_closed(
    client: TestClient, fake: ImprovementsFake
) -> None:
    seed_owner(fake)
    active = add_patient(fake, 1, "Maria Souza", "maria souza")
    session_id = add_session(fake, 1, active)
    model_id = add_model(
        fake, 1, patient_id=active, session_id=session_id
    )

    fake.fail_select_tables = {"patients"}
    resp = client.get(download_url(model_id))
    assert resp.status_code == 503
    assert client.get(f"/clinics/{CLINIC_ID}/models").status_code == 503

    fake.fail_select_tables = {"clinical_sessions"}
    resp = client.get(download_url(model_id))
    assert resp.status_code == 503
    assert audit_actions(fake) == []


def test_download_anonymized_during_storage_download_blocked(
    client: TestClient, fake: ImprovementsFake
) -> None:
    """Corrida anonimizar × download: anonimizar DURANTE a leitura
    do Storage bloqueia a entrega (reconferência pós-download)."""
    seed_owner(fake)
    patient_id = add_patient(fake, 1, "Maria Souza", "maria souza")
    model_id = add_model(fake, 1, patient_id=patient_id, kind="face")
    bucket = fake.storage.from_("patient-models")  # type: ignore[attr-defined]
    original_download = bucket.download

    def anonymize_then_download(path: str) -> bytes:
        fake.store["patients"][0]["deleted_at"] = (
            "2026-12-06T00:00:00+00:00"
        )
        return original_download(path)

    bucket.download = anonymize_then_download  # type: ignore[method-assign]
    resp = client.get(download_url(model_id))
    assert resp.status_code == 409
    assert audit_actions(fake) == []


def test_download_revoked_during_storage_download_blocked(
    client: TestClient, fake: ImprovementsFake
) -> None:
    """Revogar o membro durante o download também bloqueia (404)."""
    seed_owner(fake)
    patient_id = add_patient(fake, 1, "Maria Souza", "maria souza")
    model_id = add_model(fake, 1, patient_id=patient_id)
    bucket = fake.storage.from_("patient-models")  # type: ignore[attr-defined]
    original_download = bucket.download

    def revoke_then_download(path: str) -> bytes:
        fake.store["clinic_members"].clear()
        return original_download(path)

    bucket.download = revoke_then_download  # type: ignore[method-assign]
    resp = client.get(download_url(model_id))
    assert resp.status_code == 404
    assert audit_actions(fake) == []


def test_patient_name_nul_and_bidi_rejected_422(
    client: TestClient, fake: ImprovementsFake
) -> None:
    """Nome com NUL (Postgres rejeita -> era 503) ou controle bidi
    (disfarce visual) é 422 na validação."""
    seed_owner(fake)
    for name in ("Maria\x00Silva", "Maria\u202eSilva"):
        resp = client.post(
            "/patients",
            json={"clinic_id": CLINIC_ID, "full_name": name},
        )
        assert resp.status_code == 422, repr(name)
    assert fake.store["patients"] == []


def test_upload_anonymized_patient_still_409(
    client: TestClient, fake: ImprovementsFake
) -> None:
    """Regressão: upload p/ anonimizado continua barrado."""
    seed_owner(fake)
    patient_id = add_patient(
        fake, 1, "ANONIMIZADO", "anonimizado", deleted=True
    )
    resp = upload(client, binary_stl(), patient_id=patient_id)
    assert resp.status_code == 409
    assert fake.store["patient_models"] == []
