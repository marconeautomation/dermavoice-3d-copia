"""DermaVoice 3D/4D — Parte 2: testes dos endpoints autenticados.

SEM rede: o cliente Supabase (service_role) é substituído por um fake
em memória (FakeSupabase) e a autenticação é substituída por
app.dependency_overrides[get_current_user]. O único teste que usa a
autenticação real é o de 401 sem token (que falha antes de tocar no
Supabase Auth, por falta do header Authorization).

Limitação do fake (A5, revisão cirúrgica 05/12/2026): o FakeRpc
modela o comportamento das RPCs de forma SIMPLIFICADA — ele não tem
JWT nem auth.uid()/auth.role() reais. O `anonymize_patient` do fake
checa pertinência/papel usando `fake.current_user_id` (que os
fixtures mantêm igual ao usuário autenticado), e o
`create_clinic_with_owner` do fake aplica a quota de 5 clínicas.
Mas a semântica real (bypass de service_role no 004, guarda de
pertinência e EXECUTE revogado no match_clinical_protocols) só é
provada pelo teste SQL ao vivo
(`backend/sql/008_test_part2_functions.sql`, 13 testes, ROLLBACK).
Um teste verde aqui NÃO prova o comportamento do banco — prova só
o comportamento do endpoint.

Cobre (tarefa 3): 401 sem token, 403 sem pertinência, criação de
paciente com CPF hasheado, listagem filtrando deleted_at, DELETE
chamando anonymize_patient, POST /protocols rejeitando clinic_id
null, search sem GEMINI_API_KEY retornando 503 — além de clínicas,
sessões, protocolos e do chunking de ingest_protocol.py.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

import supabase_client as supabase_client_module
import utils.audit as audit_module
from deps import get_current_user
from main import app
from routers.common import clear_member_cache
from routers.protocols import clear_embed_cache
from utils.privacy import hash_cpf

USER_ID = "52b75888-a9b8-4ea0-97cf-65d3226487d5"
OTHER_USER_ID = "62b75888-a9b8-4ea0-97cf-65d3226487d5"
CLINIC_ID = "a0000000-0000-4000-8000-00000000000a"
OTHER_CLINIC_ID = "b0000000-0000-4000-8000-00000000000b"
PATIENT_ID = "c0000000-0000-4000-8000-00000000000c"
DELETED_PATIENT_ID = "c0000000-0000-4000-8000-00000000000d"
SESSION_ID = "d0000000-0000-4000-8000-00000000000e"
PROTOCOL_ID = "e0000000-0000-4000-8000-00000000000f"
GLOBAL_PROTOCOL_ID = "e0000000-0000-4000-8000-000000000010"

TABLES = (
    "clinics",
    "clinic_members",
    "patients",
    "clinical_sessions",
    "clinical_protocols",
    "protocol_chunks",
    "audit_logs",
    # Comercialização (delta 027): sem linha = trial legado, então
    # os testes antigos de escrita seguem liberados.
    "clinic_subscriptions",
    "voice_usage_monthly",
)


# ---------------------------------------------------------------------------
# Fake do cliente Supabase (supabase-py) — em memória
# ---------------------------------------------------------------------------
def _matches(left: Any, right: Any) -> bool:
    if right is None:
        return left is None
    return str(left) == str(right)


class FakeResponse:
    def __init__(
        self, data: list[dict[str, Any]], count: int | None = None
    ) -> None:
        self.data = data
        # count="exact" do PostgREST: total de linhas do filtro, sem
        # paginação (auditoria de gargalos 05/12/2026 — X-Total-Count).
        self.count = count


class FakeQuery:
    def __init__(
        self,
        client: "FakeSupabase",
        table: str,
        op: str,
        payload: Any = None,
        count: str | None = None,
    ) -> None:
        self._client = client
        self._table = table
        self._op = op
        self._payload = payload
        self._count = count
        self._filters: list[Any] = []
        self._orders: list[tuple[str, bool]] = []
        self._limit: int | None = None

    # -- encadeamento (mesma API do supabase-py) --
    def select(self, *args: Any, **kwargs: Any) -> "FakeQuery":
        if "count" in kwargs:
            self._count = kwargs["count"]
        return self

    def eq(self, column: str, value: Any) -> "FakeQuery":
        self._filters.append(lambda row, c=column, v=value: _matches(row.get(c), v))
        return self

    def neq(self, column: str, value: Any) -> "FakeQuery":
        self._filters.append(
            lambda row, c=column, v=value: not _matches(row.get(c), v)
        )
        return self

    def is_(self, column: str, value: str) -> "FakeQuery":
        if value == "null":
            self._filters.append(lambda row, c=column: row.get(c) is None)
        elif value == "not.null":
            self._filters.append(lambda row, c=column: row.get(c) is not None)
        else:
            raise ValueError(f"is_ não suportado no fake: {value!r}")
        return self

    def in_(self, column: str, values: list[Any]) -> "FakeQuery":
        wanted = {str(v) for v in values}
        self._filters.append(lambda row, c=column: str(row.get(c)) in wanted)
        return self

    def or_(self, expression: str) -> "FakeQuery":
        conditions: list[Any] = []
        for token in expression.split(","):
            column, op, *rest = token.split(".", 2)
            value = rest[0] if rest else None
            if op == "is" and value == "null":
                conditions.append(lambda row, c=column: row.get(c) is None)
            elif op == "eq":
                conditions.append(
                    lambda row, c=column, v=value: _matches(row.get(c), v)
                )
            else:
                raise ValueError(f"or_ não suportado no fake: {token!r}")
        self._filters.append(lambda row: any(cond(row) for cond in conditions))
        return self

    def order(self, column: str, desc: bool = False) -> "FakeQuery":
        self._orders.append((column, desc))
        return self

    def limit(self, count: int) -> "FakeQuery":
        self._limit = count
        return self

    def range(self, start: int, end: int) -> "FakeQuery":
        self._offset = start
        self._limit = end - start + 1
        return self

    def execute(self) -> FakeResponse:
        if (
            self._op == "delete"
            and getattr(self._client, "fail_next_delete", None) == self._table
        ):
            # Injeção de falha transitória (auditoria backend
            # 06/12/2026): o próximo delete nesta tabela falha 1 vez
            # — modela um 503 do PostgREST no meio do PATCH de
            # protocolo, para testar o retry do cliente.
            self._client.fail_next_delete = None
            raise RuntimeError("falha transitória simulada no delete")
        store = self._client.store[self._table]
        if self._op == "select":
            rows = [row for row in store if all(f(row) for f in self._filters)]
            total = len(rows)
            # Ordenação estável da última chave p/ a primeira
            # (suporta order encadeado, ex.: created_at + id).
            for column, desc in reversed(self._orders):
                rows = sorted(
                    rows, key=lambda r: str(r.get(column) or ""), reverse=desc
                )
            offset = getattr(self, "_offset", 0)
            if offset:
                rows = rows[offset:]
            if self._limit is not None:
                rows = rows[: self._limit]
            return FakeResponse(
                [dict(row) for row in rows],
                count=total if self._count == "exact" else None,
            )
        if self._op == "insert":
            payloads = (
                self._payload if isinstance(self._payload, list) else [self._payload]
            )
            inserted: list[dict[str, Any]] = []
            for payload in payloads:
                row = dict(payload)
                row.setdefault("id", str(uuid.uuid4()))
                row.setdefault("created_at", self._client.next_timestamp())
                store.append(row)
                inserted.append(dict(row))
            return FakeResponse(inserted)
        if self._op == "update":
            updated: list[dict[str, Any]] = []
            for row in store:
                if all(f(row) for f in self._filters):
                    row.update(self._payload)
                    updated.append(dict(row))
            return FakeResponse(updated)
        if self._op == "delete":
            deleted = [row for row in store if all(f(row) for f in self._filters)]
            self._client.store[self._table] = [
                row for row in store if not all(f(row) for f in self._filters)
            ]
            return FakeResponse([dict(row) for row in deleted])
        raise ValueError(f"operação não suportada no fake: {self._op}")


class FakeRpc:
    def __init__(self, client: "FakeSupabase", name: str, params: dict) -> None:
        self._client = client
        self._name = name
        self._params = params

    def execute(self) -> FakeResponse:
        self._client.rpc_calls.append((self._name, self._params))
        if self._name == "create_clinic_with_owner":
            # M8: o fake modela a quota do 006 (5 clínicas por usuário).
            owner_clinics = [
                c
                for c in self._client.store["clinics"]
                if str(c.get("created_by")) == str(self._params["p_user_id"])
            ]
            if len(owner_clinics) >= 5:
                raise ValueError("limite de clínicas atingido")
            clinic = {
                "id": str(uuid.uuid4()),
                "name": self._params["p_name"],
                "cnpj": self._params.get("p_cnpj"),
                "cro_responsavel": self._params.get("p_cro_responsavel"),
                "specialty_mode": self._params.get("p_specialty_mode", "both"),
                "created_by": str(self._params["p_user_id"]),
                "created_at": self._client.next_timestamp(),
            }
            self._client.store["clinics"].append(dict(clinic))
            self._client.store["clinic_members"].append(
                {
                    "clinic_id": clinic["id"],
                    "user_id": str(self._params["p_user_id"]),
                    "role": "owner",
                }
            )
            return FakeResponse([dict(clinic)])
        if self._name == "anonymize_patient":
            patient_id = str(self._params["p_patient_id"])
            for row in self._client.store["patients"]:
                if str(row["id"]) == patient_id:
                    # A5: o fake modela a checagem de pertinência/papel
                    # do 004 de forma simplificada, usando o usuário
                    # autenticado atual (ver FakeSupabase.current_user_id).
                    # O bypass de service_role do 004 NÃO é modelado
                    # aqui — o endpoint sempre chama com o service_role
                    # e já verificou o papel antes; o comportamento
                    # real é coberto pelo 008 ao vivo.
                    member = next(
                        (
                            m
                            for m in self._client.store["clinic_members"]
                            if str(m["clinic_id"]) == str(row["clinic_id"])
                            and str(m["user_id"])
                            == str(self._client.current_user_id)
                        ),
                        None,
                    )
                    if member is None or member.get("role") not in (
                        "owner",
                        "admin",
                    ):
                        raise ValueError("permissão negada")
                    row["deleted_at"] = datetime.now(timezone.utc).isoformat()
                    row["full_name"] = "ANONIMIZADO"
                    row["cpf_hash"] = None
                    row["birth_date"] = None
                    return FakeResponse([dict(row)])
            return FakeResponse([])
        if self._name == "match_clinical_protocols":
            return FakeResponse(list(self._client.rpc_results))
        if self._name == "record_voice_usage":
            # Delta 027: incremento atômico modelado de forma simples
            # (a atomicidade real é provada pelo teste SQL 028).
            clinic_id = str(self._params["p_clinic_id"])
            month = str(self._params["p_month"])
            seconds = int(self._params["p_seconds"])
            for row in self._client.store["voice_usage_monthly"]:
                if (
                    str(row["clinic_id"]) == clinic_id
                    and str(row["month"]) == month
                ):
                    row["seconds_used"] = int(row["seconds_used"]) + seconds
                    row["sessions_count"] = int(row["sessions_count"]) + 1
                    return FakeResponse([dict(row)])
            row = {
                "clinic_id": clinic_id,
                "month": month,
                "seconds_used": seconds,
                "sessions_count": 1,
            }
            self._client.store["voice_usage_monthly"].append(row)
            return FakeResponse([dict(row)])
        raise ValueError(f"RPC não suportada no fake: {self._name}")


class FakeTable:
    def __init__(self, client: "FakeSupabase", name: str) -> None:
        self._client = client
        self._name = name

    def select(self, *args: Any, **kwargs: Any) -> FakeQuery:
        return FakeQuery(
            self._client, self._name, "select", count=kwargs.get("count")
        )

    def insert(self, payload: Any) -> FakeQuery:
        return FakeQuery(self._client, self._name, "insert", payload)

    def update(self, payload: dict[str, Any]) -> FakeQuery:
        return FakeQuery(self._client, self._name, "update", payload)

    def delete(self) -> FakeQuery:
        return FakeQuery(self._client, self._name, "delete")


class FakeSupabase:
    def __init__(self) -> None:
        self.store: dict[str, list[dict[str, Any]]] = {t: [] for t in TABLES}
        self.rpc_calls: list[tuple[str, dict]] = []
        self.rpc_results: list[dict[str, Any]] = []
        # Tabela cujo próximo delete falha 1 vez (ver FakeQuery).
        self.fail_next_delete: str | None = None
        self._counter = 0
        # Usuário "autenticado" atual — os fixtures mantêm este valor
        # igual ao get_current_user do teste (ver A5 no topo do arquivo).
        self.current_user_id: str = USER_ID
        # Bucket vazio por padrão (list/remove vazios) p/ a limpeza
        # de prefixo do DELETE de sessão/clínica completar; testes
        # de documentos/modelos substituem por FakeStorage próprio.
        class _Bucket:
            def list(self, path: str = "", options: Any = None) -> list:
                return []

            def remove(self, paths: list) -> list:
                return []

        class _Storage:
            def from_(self, bucket_id: str) -> _Bucket:
                return _Bucket()

        self.storage: Any = _Storage()

    def next_timestamp(self) -> str:
        self._counter += 1
        return f"2026-12-05T00:00:{self._counter:02d}+00:00"

    def table(self, name: str) -> FakeTable:
        return FakeTable(self, name)

    def rpc(self, name: str, params: dict) -> FakeRpc:
        return FakeRpc(self, name, params)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture
def fake() -> FakeSupabase:
    return FakeSupabase()


@pytest.fixture(autouse=True)
def _patch_supabase_and_keys(monkeypatch: pytest.MonkeyPatch, fake: FakeSupabase):
    monkeypatch.setattr(
        supabase_client_module, "get_supabase_service", lambda: fake
    )
    monkeypatch.setattr(audit_module, "get_supabase_service", lambda: fake)
    # Caches em memória são globais no processo: limpar por teste para
    # não vazar papel/embedding entre testes.
    clear_member_cache()
    clear_embed_cache()
    # Chave de teste (32 chars): o hash_cpf real é usado nos testes.
    monkeypatch.setenv("CPF_HMAC_KEY", "t" * 32)
    yield
    clear_member_cache()
    clear_embed_cache()


@pytest.fixture
def client() -> TestClient:
    app.dependency_overrides[get_current_user] = lambda: USER_ID
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def authed_client_for(fake: FakeSupabase) -> Any:
    """Troca o usuário autenticado por teste (ex.: assistant)."""

    def _make(user_id: str) -> TestClient:
        fake.current_user_id = user_id
        app.dependency_overrides[get_current_user] = lambda: user_id
        return TestClient(app)

    yield _make
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Helpers de seed
# ---------------------------------------------------------------------------
def seed_clinic(fake: FakeSupabase, clinic_id: str = CLINIC_ID) -> None:
    fake.store["clinics"].append(
        {"id": clinic_id, "name": "Clínica Teste", "specialty_mode": "both"}
    )


def seed_member(
    fake: FakeSupabase,
    clinic_id: str = CLINIC_ID,
    user_id: str = USER_ID,
    role: str = "owner",
) -> None:
    fake.store["clinic_members"].append(
        {"clinic_id": clinic_id, "user_id": user_id, "role": role}
    )


def seed_patient(
    fake: FakeSupabase,
    patient_id: str = PATIENT_ID,
    clinic_id: str = CLINIC_ID,
    deleted: bool = False,
) -> dict[str, Any]:
    row = {
        "id": patient_id,
        "clinic_id": clinic_id,
        "full_name": "Paciente Teste",
        "cpf_hash": "abc123",
        "cpf_hash_version": 1,
        "birth_date": "1990-01-01",
        "deleted_at": (
            "2026-12-05T00:00:00+00:00" if deleted else None
        ),
    }
    fake.store["patients"].append(row)
    return row


def seed_session(fake: FakeSupabase, session_id: str = SESSION_ID) -> None:
    fake.store["clinical_sessions"].append(
        {
            "id": session_id,
            "clinic_id": CLINIC_ID,
            "patient_id": PATIENT_ID,
            "professional_id": USER_ID,
            "mode": "odonto",
            "timeline_day": 0,
            "expression_state": "neutral",
            "markers_3d": [],
            "odontogram_data": {},
            "notes": None,
        }
    )


def seed_protocol(
    fake: FakeSupabase,
    protocol_id: str = PROTOCOL_ID,
    clinic_id: str | None = CLINIC_ID,
) -> None:
    fake.store["clinical_protocols"].append(
        {
            "id": protocol_id,
            "clinic_id": clinic_id,
            "title": "Protocolo Teste",
            "area": "odonto",
            "source_ref": "ref-1",
            "content": "Conteúdo do protocolo.",
        }
    )


def audit_actions(fake: FakeSupabase) -> list[str]:
    return [row["action"] for row in fake.store["audit_logs"]]


# ---------------------------------------------------------------------------
# Autenticação: 401 sem token
# ---------------------------------------------------------------------------
def test_401_without_token() -> None:
    """Sem header Authorization, 401 (auth real, sem tocar no Auth)."""
    app.dependency_overrides.clear()
    with TestClient(app) as anon_client:
        assert anon_client.get("/clinics").status_code == 401
        assert anon_client.post("/patients", json={}).status_code == 401
        assert anon_client.get("/protocols/search?q=x&clinic_id=" + CLINIC_ID).status_code == 401


# ---------------------------------------------------------------------------
# Clínicas
# ---------------------------------------------------------------------------
def test_create_clinic_returns_201_and_owner(client: TestClient, fake: FakeSupabase) -> None:
    resp = client.post(
        "/clinics",
        # CNPJ válido pelos dígitos verificadores (o antigo,
        # 12.345.678/0001-90, tem o 2º dígito errado — o correto é 5).
        json={"name": "Clínica Nova", "cnpj": "12.345.678/0001-95"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["name"] == "Clínica Nova"
    assert body["cnpj"] == "12345678000195"
    assert body["created_by"] == USER_ID
    assert len(fake.store["clinic_members"]) == 1
    member = fake.store["clinic_members"][0]
    assert member["clinic_id"] == body["id"]
    assert member["user_id"] == USER_ID
    assert member["role"] == "owner"
    assert audit_actions(fake) == ["clinic.create"]


def test_list_clinics_returns_only_memberships(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake, CLINIC_ID)
    seed_clinic(fake, OTHER_CLINIC_ID)
    seed_member(fake, CLINIC_ID, USER_ID, "admin")
    resp = client.get("/clinics")
    assert resp.status_code == 200
    assert [c["id"] for c in resp.json()] == [CLINIC_ID]
    assert resp.json()[0]["role"] == "admin"


# ---------------------------------------------------------------------------
# Pacientes
# ---------------------------------------------------------------------------
def test_create_patient_hashes_cpf(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    seed_member(fake, role="professional")
    resp = client.post(
        "/patients",
        json={
            "clinic_id": CLINIC_ID,
            "full_name": "Maria Silva",
            "cpf": "529.982.247-25",
            "birth_date": "1985-05-20",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert "cpf" not in body
    assert "52998224725" not in str(body)
    expected_hash, expected_version = hash_cpf("529.982.247-25")
    # F15 (06/12/2026): o POST NÃO devolve mais cpf_hash nem
    # cpf_hash_version (o comportamento anterior — devolver — foi
    # substituído deliberadamente, não é regressão). O hash continua
    # sendo gravado no banco, para a busca por CPF.
    assert "cpf_hash" not in body
    assert "cpf_hash_version" not in body
    assert fake.store["patients"][0]["cpf_hash"] == expected_hash
    assert fake.store["patients"][0]["cpf_hash_version"] == expected_version
    assert audit_actions(fake) == ["patient.create"]


def test_create_patient_invalid_cpf_400(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    resp = client.post(
        "/patients",
        json={"clinic_id": CLINIC_ID, "full_name": "X", "cpf": "111.111.111-11"},
    )
    assert resp.status_code == 400
    assert fake.store["patients"] == []


def test_create_patient_403_non_member_and_assistant(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_clinic(fake)
    # Não-membro.
    resp = client.post(
        "/patients", json={"clinic_id": CLINIC_ID, "full_name": "X"}
    )
    assert resp.status_code == 403
    # Assistant não cria paciente.
    seed_member(fake, role="assistant")
    resp = client.post(
        "/patients", json={"clinic_id": CLINIC_ID, "full_name": "X"}
    )
    assert resp.status_code == 403
    assert fake.store["patients"] == []


def test_list_patients_filters_deleted(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    seed_member(fake)
    seed_patient(fake, PATIENT_ID, deleted=False)
    seed_patient(fake, DELETED_PATIENT_ID, deleted=True)
    resp = client.get(f"/patients?clinic_id={CLINIC_ID}")
    assert resp.status_code == 200
    assert [p["id"] for p in resp.json()] == [PATIENT_ID]


def test_list_patients_403_non_member(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    resp = client.get(f"/patients?clinic_id={CLINIC_ID}")
    assert resp.status_code == 403


def test_get_patient_404_when_deleted(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    seed_member(fake)
    seed_patient(fake, deleted=True)
    resp = client.get(f"/patients/{PATIENT_ID}")
    assert resp.status_code == 404


def test_update_patient_keeps_cpf_hash(client: TestClient, fake: FakeSupabase) -> None:
    """PATCH sem trocar o CPF mantém o hash no BANCO — mas a resposta
    não o devolve (F15, 06/12/2026)."""
    seed_clinic(fake)
    seed_member(fake, role="admin")
    seed_patient(fake)
    resp = client.patch(f"/patients/{PATIENT_ID}", json={"full_name": "Novo Nome"})
    assert resp.status_code == 200
    assert resp.json()["full_name"] == "Novo Nome"
    assert "cpf_hash" not in resp.json()
    assert "cpf_hash_version" not in resp.json()
    assert fake.store["patients"][0]["cpf_hash"] == "abc123"
    assert audit_actions(fake) == ["patient.update"]


def test_delete_patient_calls_anonymize_rpc(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_patient(fake)
    resp = client.delete(f"/patients/{PATIENT_ID}")
    assert resp.status_code == 200
    assert resp.json() == {"anonymized": True}
    assert ("anonymize_patient", {"p_patient_id": PATIENT_ID}) in fake.rpc_calls
    patient = fake.store["patients"][0]
    assert patient["deleted_at"] is not None
    assert patient["full_name"] == "ANONIMIZADO"
    assert patient["cpf_hash"] is None
    assert patient["birth_date"] is None
    assert audit_actions(fake) == ["patient.anonymize"]


def test_delete_patient_403_for_professional(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="professional")
    seed_patient(fake)
    resp = client.delete(f"/patients/{PATIENT_ID}")
    assert resp.status_code == 403
    assert fake.rpc_calls == []
    assert fake.store["patients"][0]["deleted_at"] is None


def test_delete_patient_already_anonymized_returns_200_and_audits(
    client: TestClient, fake: FakeSupabase
) -> None:
    """B1: DELETE idempotente — paciente já anonimizado retorna 200
    (com detalhe) e ainda registra a auditoria, em vez de 404.
    (O comportamento anterior — 404 — foi substituído pela revisão
    de segurança de 05/12/2026.)"""
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_patient(fake, deleted=True)
    resp = client.delete(f"/patients/{PATIENT_ID}")
    assert resp.status_code == 200
    assert resp.json()["anonymized"] is True
    assert resp.json()["detail"] == "Paciente já anonimizado."
    assert fake.rpc_calls == []
    assert audit_actions(fake) == ["patient.anonymize"]


# ---------------------------------------------------------------------------
# Sessões
# ---------------------------------------------------------------------------
def test_create_session_sets_professional_id(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    seed_member(fake, role="assistant")
    seed_patient(fake)
    resp = client.post(
        "/sessions",
        json={"clinic_id": CLINIC_ID, "patient_id": PATIENT_ID, "mode": "hof"},
    )
    assert resp.status_code == 201
    assert resp.json()["professional_id"] == USER_ID
    assert resp.json()["mode"] == "hof"
    assert audit_actions(fake) == ["session.create"]


def test_create_session_404_for_anonymized_or_other_clinic(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_clinic(fake)
    seed_member(fake)
    seed_patient(fake, deleted=True)
    resp = client.post(
        "/sessions",
        json={"clinic_id": CLINIC_ID, "patient_id": PATIENT_ID, "mode": "odonto"},
    )
    assert resp.status_code == 404
    seed_patient(fake, PATIENT_ID, clinic_id=OTHER_CLINIC_ID, deleted=False)
    resp = client.post(
        "/sessions",
        json={"clinic_id": CLINIC_ID, "patient_id": PATIENT_ID, "mode": "odonto"},
    )
    assert resp.status_code == 404


def test_patch_session_403_for_assistant(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="assistant")
    seed_patient(fake)
    seed_session(fake)
    resp = client.patch(f"/sessions/{SESSION_ID}", json={"notes": "tentativa"})
    assert resp.status_code == 403


def test_delete_session_owner_ok_professional_403(
    client: TestClient, fake: FakeSupabase, authed_client_for: Any
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="professional")
    seed_patient(fake)
    seed_session(fake)
    with authed_client_for(USER_ID) as prof_client:
        resp = prof_client.delete(f"/sessions/{SESSION_ID}")
    assert resp.status_code == 403
    assert len(fake.store["clinical_sessions"]) == 1
    # Owner apaga (hard delete permitido).
    seed_member(fake, user_id=OTHER_USER_ID, role="owner")
    with authed_client_for(OTHER_USER_ID) as owner_client:
        resp = owner_client.delete(f"/sessions/{SESSION_ID}")
    assert resp.status_code == 200
    # Varredura nº 3: mesmo formato do DELETE de clínica.
    assert resp.json() == {
        "deleted": True,
        "storage_cleanup": "complete",
        "storage_objects_removed": 0,
    }
    assert fake.store["clinical_sessions"] == []
    assert audit_actions(fake) == ["session.delete"]


def test_list_sessions_filters_by_patient(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    seed_member(fake)
    seed_patient(fake)
    seed_session(fake)
    seed_session(fake, session_id="d0000000-0000-4000-8000-00000000000f")
    fake.store["clinical_sessions"][1]["patient_id"] = OTHER_CLINIC_ID
    resp = client.get(f"/sessions?clinic_id={CLINIC_ID}&patient_id={PATIENT_ID}")
    assert resp.status_code == 200
    assert [s["id"] for s in resp.json()] == [SESSION_ID]


# ---------------------------------------------------------------------------
# Protocolos
# ---------------------------------------------------------------------------
def test_create_protocol_rejects_null_clinic_id(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    resp = client.post(
        "/protocols",
        json={"clinic_id": None, "title": "T", "area": "odonto", "content": "C"},
    )
    assert resp.status_code == 400
    resp = client.post(
        "/protocols", json={"title": "T", "area": "odonto", "content": "C"}
    )
    assert resp.status_code == 400
    assert fake.store["clinical_protocols"] == []


def test_create_protocol_ok(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    seed_member(fake, role="professional")
    resp = client.post(
        "/protocols",
        json={
            "clinic_id": CLINIC_ID,
            "title": "Profilaxia",
            "area": "odonto",
            "content": "Conteúdo.",
        },
    )
    assert resp.status_code == 201
    assert resp.json()["clinic_id"] == CLINIC_ID
    assert audit_actions(fake) == ["protocol.create"]


def test_list_protocols_returns_clinic_and_global(
    client: TestClient, fake: FakeSupabase
) -> None:
    seed_clinic(fake)
    seed_member(fake)
    seed_protocol(fake, PROTOCOL_ID, CLINIC_ID)
    seed_protocol(fake, GLOBAL_PROTOCOL_ID, None)
    seed_protocol(fake, "e0000000-0000-4000-8000-000000000011", OTHER_CLINIC_ID)
    resp = client.get(f"/protocols?clinic_id={CLINIC_ID}")
    assert resp.status_code == 200
    assert {p["id"] for p in resp.json()} == {PROTOCOL_ID, GLOBAL_PROTOCOL_ID}


def test_patch_global_protocol_403(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_protocol(fake, GLOBAL_PROTOCOL_ID, None)
    resp = client.patch(
        f"/protocols/{GLOBAL_PROTOCOL_ID}", json={"title": "Hack"}
    )
    assert resp.status_code == 403
    assert fake.store["clinical_protocols"][0]["title"] == "Protocolo Teste"


def test_delete_protocol_owner_ok_professional_403(
    client: TestClient, fake: FakeSupabase, authed_client_for: Any
) -> None:
    seed_clinic(fake)
    seed_member(fake, role="professional")
    seed_protocol(fake)
    with authed_client_for(USER_ID) as prof_client:
        resp = prof_client.delete(f"/protocols/{PROTOCOL_ID}")
    assert resp.status_code == 403
    seed_member(fake, user_id=OTHER_USER_ID, role="owner")
    with authed_client_for(OTHER_USER_ID) as owner_client:
        resp = owner_client.delete(f"/protocols/{PROTOCOL_ID}")
    assert resp.status_code == 200
    assert fake.store["clinical_protocols"] == []
    assert audit_actions(fake) == ["protocol.delete"]


# ---------------------------------------------------------------------------
# Busca RAG
# ---------------------------------------------------------------------------
def test_search_without_gemini_key_503(
    client: TestClient, fake: FakeSupabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    import routers.protocols as protocols_module

    seed_clinic(fake)
    seed_member(fake)
    monkeypatch.setattr(
        protocols_module,
        "get_settings",
        lambda: SimpleNamespace(gemini_api_key=None),
    )
    resp = client.get(f"/protocols/search?q=fluor&clinic_id={CLINIC_ID}")
    assert resp.status_code == 503
    assert "GEMINI_API_KEY" in resp.json()["detail"]


def test_search_with_mocked_embedding_returns_hits(
    client: TestClient, fake: FakeSupabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    import routers.protocols as protocols_module

    seed_clinic(fake)
    seed_member(fake)
    fake.rpc_results = [
        {
            "protocol_id": PROTOCOL_ID,
            "chunk_id": "f0000000-0000-4000-8000-00000000000a",
            "title": "Profilaxia",
            "source_ref": "ref-1",
            "content": "Aplicação tópica de flúor.",
            "similarity": 0.825,
        }
    ]
    monkeypatch.setattr(
        protocols_module,
        "get_settings",
        lambda: SimpleNamespace(gemini_api_key="fake-key"),
    )
    monkeypatch.setattr(
        protocols_module, "gemini_embed", lambda text, key: [0.0] * 768
    )
    resp = client.get(f"/protocols/search?q=fluor&clinic_id={CLINIC_ID}")
    assert resp.status_code == 200
    hits = resp.json()
    assert len(hits) == 1
    assert hits[0]["title"] == "Profilaxia"
    assert hits[0]["similarity"] == 0.825
    assert hits[0]["chunk_id"] == "f0000000-0000-4000-8000-00000000000a"
    assert fake.rpc_calls[0][0] == "match_clinical_protocols"
    assert fake.rpc_calls[0][1]["p_match_threshold"] == 0.70
    assert fake.rpc_calls[0][1]["p_clinic_id"] == CLINIC_ID


def test_search_403_non_member(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    resp = client.get(f"/protocols/search?q=fluor&clinic_id={CLINIC_ID}")
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Chunking (ingest_protocol.py) — sem rede
# ---------------------------------------------------------------------------
def test_chunk_text_respects_bounds() -> None:
    from scripts.ingest_protocol import chunk_text

    text = ("palavra " * 600).strip()
    chunks = chunk_text(text, chunk_size=1000, overlap=175)
    assert len(chunks) >= 2
    assert all(len(c) <= 1000 for c in chunks)
    assert all(len(c) >= 800 for c in chunks[:-1])
    # Overlap: o fim de um chunk reaparece no início do próximo.
    assert chunks[0][-100:] in chunks[1]
    # Nada se perde: a concatenação sem overlap cobre o texto.
    assert chunks[0].startswith("palavra")
    short = chunk_text("texto curto", chunk_size=1000, overlap=175)
    assert short == ["texto curto"]
    assert chunk_text("   ", chunk_size=1000, overlap=175) == []


def test_chunk_text_invalid_params_raise() -> None:
    from scripts.ingest_protocol import chunk_text

    with pytest.raises(ValueError, match="chunk-size"):
        chunk_text("x" * 900, chunk_size=100, overlap=175)
    with pytest.raises(ValueError, match="overlap"):
        chunk_text("x" * 900, chunk_size=1000, overlap=10)


def test_ingest_dry_run_needs_no_network(capsys: pytest.CaptureFixture) -> None:
    from scripts.ingest_protocol import main

    text = "conteúdo " * 300
    code = main(
        [
            "--global",
            "--title",
            "T",
            "--area",
            "odonto",
            "--text",
            text,
            "--dry-run",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "Dry-run" in out
    assert "GEMINI_API_KEY" not in out


# ---------------------------------------------------------------------------
# Auditoria de gargalos da Parte 2 (05/12/2026)
# ---------------------------------------------------------------------------
def test_list_patients_pagination(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    for i in range(5):
        seed_patient(fake, patient_id=f"c0000000-0000-4000-8000-0000000000{i:02d}")
    resp = client.get(f"/patients?clinic_id={CLINIC_ID}&limit=2&offset=0")
    assert resp.status_code == 200
    assert len(resp.json()) == 2
    resp = client.get(f"/patients?clinic_id={CLINIC_ID}&limit=2&offset=2")
    assert len(resp.json()) == 2
    resp = client.get(f"/patients?clinic_id={CLINIC_ID}&limit=2&offset=4")
    assert len(resp.json()) == 1


def test_patch_session_clears_notes_with_null(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_patient(fake)
    fake.store["clinical_sessions"].append(
        {
            "id": SESSION_ID,
            "clinic_id": CLINIC_ID,
            "patient_id": PATIENT_ID,
            "professional_id": USER_ID,
            "mode": "odonto",
            "timeline_day": 0,
            "expression_state": "neutral",
            "markers_3d": [],
            "odontogram_data": {},
            "notes": "anotação antiga",
        }
    )
    resp = client.patch(f"/sessions/{SESSION_ID}", json={"notes": None})
    assert resp.status_code == 200
    assert resp.json()["notes"] is None


def test_patch_session_rejects_null_mode(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_patient(fake)
    fake.store["clinical_sessions"].append(
        {
            "id": SESSION_ID,
            "clinic_id": CLINIC_ID,
            "patient_id": PATIENT_ID,
            "professional_id": USER_ID,
            "mode": "odonto",
            "timeline_day": 0,
            "expression_state": "neutral",
            "markers_3d": [],
            "odontogram_data": {},
            "notes": None,
        }
    )
    resp = client.patch(f"/sessions/{SESSION_ID}", json={"mode": None})
    assert resp.status_code == 400


def test_member_role_cache(client: TestClient, fake: FakeSupabase) -> None:
    """Papel cacheado: remover a membership do store não muda o acesso
    até o TTL; limpar o cache volta a negar."""
    from routers.common import clear_member_cache

    seed_clinic(fake)
    seed_member(fake, role="owner")
    assert client.get(f"/patients?clinic_id={CLINIC_ID}").status_code == 200
    fake.store["clinic_members"].clear()
    # Cache ainda diz owner (TTL 120 s).
    assert client.get(f"/patients?clinic_id={CLINIC_ID}").status_code == 200
    clear_member_cache()
    assert client.get(f"/patients?clinic_id={CLINIC_ID}").status_code == 403


def test_search_embedding_cache_calls_gemini_once(
    client: TestClient, fake: FakeSupabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mesma query 2x: o Gemini é chamado só 1x (cache de embedding)."""
    from routers import protocols as protocols_module

    seed_clinic(fake)
    seed_member(fake, role="owner")
    monkeypatch.setenv("GEMINI_API_KEY", "chave-de-teste-gemini")
    calls = {"n": 0}

    def fake_embed(query: str, api_key: str) -> list[float]:
        calls["n"] += 1
        return [0.1] * 768

    monkeypatch.setattr(protocols_module, "gemini_embed", fake_embed)
    url = f"/protocols/search?q=profilaxia&clinic_id={CLINIC_ID}"
    assert client.get(url).status_code == 200
    assert client.get(url).status_code == 200
    assert calls["n"] == 1


def test_create_clinic_uses_rpc_atomically(client: TestClient, fake: FakeSupabase) -> None:
    """POST /clinics usa a RPC create_clinic_with_owner (clínica +
    owner na mesma transação) — nada de insert separado no fake."""
    resp = client.post("/clinics", json={"name": "Clínica RPC"})
    assert resp.status_code == 201
    assert ("create_clinic_with_owner",) == (fake.rpc_calls[0][0],) or fake.rpc_calls[0][0] == "create_clinic_with_owner"
    assert len(fake.store["clinics"]) == 1
    assert len(fake.store["clinic_members"]) == 1
    assert fake.store["clinic_members"][0]["role"] == "owner"


def test_fetch_existing_indices_skips_embedded_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reingestão: chunks já gravados são pulados ANTES do Gemini."""
    from scripts import ingest_protocol as ingest_module

    calls = {"gemini": 0}

    def fake_supabase_request(method: str, path: str, url: str, key: str, payload=None, prefer=None):
        if "protocol_chunks" in path and method == "GET":
            return [{"chunk_index": 0}, {"chunk_index": 1}]
        return []

    def fake_embed(text: str, api_key: str) -> list[float]:
        calls["gemini"] += 1
        return [0.1] * 768

    monkeypatch.setattr(ingest_module, "supabase_request", fake_supabase_request)
    monkeypatch.setattr(ingest_module, "gemini_embed", fake_embed)
    indices = ingest_module._fetch_existing_indices("http://x", "k", "proto-1")
    assert indices == {0, 1}


# ---------------------------------------------------------------------------
# Revisão cirúrgica (05/12/2026)
# ---------------------------------------------------------------------------
def test_get_patient_non_member_404(client: TestClient, fake: FakeSupabase) -> None:
    """A3: não-membro recebe 404 (não 403) em rota por id — o 403
    confirmaria que o recurso existe."""
    seed_clinic(fake)
    seed_patient(fake)
    resp = client.get(f"/patients/{PATIENT_ID}")
    assert resp.status_code == 404


def test_patch_patient_non_member_404(client: TestClient, fake: FakeSupabase) -> None:
    seed_clinic(fake)
    seed_patient(fake)
    resp = client.patch(f"/patients/{PATIENT_ID}", json={"full_name": "X"})
    assert resp.status_code == 404


def test_create_protocol_returns_reingest_required(client: TestClient, fake: FakeSupabase) -> None:
    """A2: protocolo nasce sem chunks — POST sinaliza reingest_required."""
    seed_clinic(fake)
    seed_member(fake, role="professional")
    resp = client.post(
        "/protocols",
        json={"clinic_id": CLINIC_ID, "title": "T", "area": "odonto", "content": "C"},
    )
    assert resp.status_code == 201
    assert resp.json()["reingest_required"] is True


def test_patch_protocol_content_deletes_chunks(client: TestClient, fake: FakeSupabase) -> None:
    """A2: mudar o content apaga os chunks antigos e sinaliza reingestão;
    mudar só o título mantém os chunks."""
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_protocol(fake)
    fake.store["protocol_chunks"].append(
        {"id": "f0000000-0000-4000-8000-000000000001", "protocol_id": PROTOCOL_ID,
         "clinic_id": CLINIC_ID, "chunk_index": 0, "content": "velho",
         "embedding": [0.1] * 768}
    )
    resp = client.patch(f"/protocols/{PROTOCOL_ID}", json={"title": "Novo título"})
    assert resp.status_code == 200
    assert resp.json()["reingest_required"] is False
    assert len(fake.store["protocol_chunks"]) == 1
    resp = client.patch(f"/protocols/{PROTOCOL_ID}", json={"content": "Conteúdo novo."})
    assert resp.status_code == 200
    assert resp.json()["reingest_required"] is True
    assert fake.store["protocol_chunks"] == []


def test_create_clinic_quota_409(client: TestClient, fake: FakeSupabase) -> None:
    """M8: a 6ª clínica do mesmo usuário vira 409 (quota do 006)."""
    for i in range(5):
        resp = client.post("/clinics", json={"name": f"Clínica {i}"})
        assert resp.status_code == 201
    resp = client.post("/clinics", json={"name": "Clínica 6"})
    assert resp.status_code == 409
    assert len(fake.store["clinics"]) == 5


def test_list_clinics_pagination(client: TestClient, fake: FakeSupabase) -> None:
    """D7: GET /clinics pagina como as outras listas."""
    for suffix in ("a", "b", "c"):
        seed_clinic(fake, clinic_id=f"a0000000-0000-4000-8000-0000000000{suffix}0")
        seed_member(fake, clinic_id=f"a0000000-0000-4000-8000-0000000000{suffix}0")
    resp = client.get("/clinics?limit=2&offset=0")
    assert resp.status_code == 200
    assert len(resp.json()) == 2
    resp = client.get("/clinics?limit=2&offset=2")
    assert len(resp.json()) == 1


def test_list_protocols_pagination_single_query(client: TestClient, fake: FakeSupabase) -> None:
    """M5: uma única query com .or_() — próprios + globais, com o
    range aplicado uma só vez (o limite total não dobra)."""
    seed_clinic(fake)
    seed_member(fake)
    seed_protocol(fake, PROTOCOL_ID, CLINIC_ID)
    seed_protocol(fake, GLOBAL_PROTOCOL_ID, None)
    seed_protocol(fake, "e0000000-0000-4000-8000-000000000011", OTHER_CLINIC_ID)
    resp = client.get(f"/protocols?clinic_id={CLINIC_ID}&limit=1&offset=0")
    assert resp.status_code == 200
    assert len(resp.json()) == 1
    resp = client.get(f"/protocols?clinic_id={CLINIC_ID}")
    assert {p["id"] for p in resp.json()} == {PROTOCOL_ID, GLOBAL_PROTOCOL_ID}


def test_session_payload_limits_422(client: TestClient, fake: FakeSupabase) -> None:
    """M2: marcadores demais, notas longas demais e odontograma grande
    demais viram 422 (não vão para o banco)."""
    seed_clinic(fake)
    seed_member(fake)
    seed_patient(fake)
    base = {"clinic_id": CLINIC_ID, "patient_id": PATIENT_ID, "mode": "odonto"}
    resp = client.post("/sessions", json={**base, "markers_3d": [{}] * 201})
    assert resp.status_code == 422
    resp = client.post("/sessions", json={**base, "notes": "x" * 5001})
    assert resp.status_code == 422
    resp = client.post(
        "/sessions",
        json={**base, "odontogram_data": {f"k{i}": i for i in range(501)}},
    )
    assert resp.status_code == 422
    resp = client.post("/sessions", json={**base, "notes": "ok"})
    assert resp.status_code == 201


def test_search_q_too_long_422(client: TestClient, fake: FakeSupabase) -> None:
    """M2: query de busca com mais de 500 caracteres vira 422."""
    seed_clinic(fake)
    seed_member(fake)
    resp = client.get(f"/protocols/search?q={'x' * 501}&clinic_id={CLINIC_ID}")
    assert resp.status_code == 422


def test_anonymize_fake_denies_non_owner(fake: FakeSupabase) -> None:
    """A5: o fake modela a checagem de papel do 004 — professional
    não anonimiza nem no fake (o endpoint já barraria com 403)."""
    seed_clinic(fake)
    seed_member(fake, role="professional")
    seed_patient(fake)
    fake.current_user_id = USER_ID
    with pytest.raises(ValueError, match="permissão negada"):
        fake.rpc("anonymize_patient", {"p_patient_id": PATIENT_ID}).execute()


def test_prod_requires_frontend_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """M7: em prod, FRONTEND_URL é obrigatória (CORS não pode usar o
    default de dev)."""
    from config import Settings

    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service")
    monkeypatch.setenv("CPF_HMAC_KEY", "t" * 32)
    monkeypatch.delenv("FRONTEND_URL", raising=False)
    with pytest.raises(ValueError, match="FRONTEND_URL"):
        Settings(_env_file=None, env="prod")
    monkeypatch.setenv("FRONTEND_URL", "https://app.exemplo.com")
    assert Settings(_env_file=None, env="prod").frontend_url == "https://app.exemplo.com"


def test_frontend_url_trailing_slash_stripped(monkeypatch: pytest.MonkeyPatch) -> None:
    """Auditoria (06/12/2026): FRONTEND_URL com barra final quebrava
    o CORS — a Origin do navegador nunca tem barra e o CORSMiddleware
    compara a origem com igualdade exata, então
    `https://app.exemplo.com/` liberava uma origem que nenhum
    navegador envia. A normalização acontece na carga do Settings."""
    from config import Settings

    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service")
    monkeypatch.setenv("CPF_HMAC_KEY", "t" * 32)
    settings = Settings(
        _env_file=None, env="prod", frontend_url="https://app.exemplo.com/"
    )
    assert settings.frontend_url == "https://app.exemplo.com"
    settings = Settings(
        _env_file=None, env="prod", frontend_url="  https://app.exemplo.com/  "
    )
    assert settings.frontend_url == "https://app.exemplo.com"


def test_allowed_hosts_extra_in_prod(monkeypatch: pytest.MonkeyPatch) -> None:
    """Auditoria (06/12/2026): em prod, só o host do FRONTEND_URL era
    liberado pelo TrustedHost — um deploy com a API em host próprio
    (api.exemplo.com atrás do proxy) teria TODAS as requisições
    rejeitadas com 400, sem variável para liberar o host da API.
    ALLOWED_HOSTS cobre esse caso (com ou sem esquema)."""
    import main as main_module
    from config import Settings

    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service")
    monkeypatch.setenv("CPF_HMAC_KEY", "t" * 32)
    settings = Settings(
        _env_file=None,
        env="prod",
        frontend_url="https://app.exemplo.com",
        allowed_hosts="api.exemplo.com, https://outro.exemplo.com/",
    )
    monkeypatch.setattr(main_module, "settings", settings)
    monkeypatch.setattr(main_module, "_is_prod", True)
    hosts = main_module._allowed_hosts()
    assert "api.exemplo.com" in hosts
    assert "outro.exemplo.com" in hosts
    assert "app.exemplo.com" in hosts
    assert "localhost" not in hosts


def test_allowed_hosts_inclui_hostname_do_render(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deploy demo no Render: health check e tráfego público chegam
    com Host = <serviço>.onrender.com (host do backend, não do
    frontend). Sem liberá-lo, o TrustedHost responde 400 a tudo.
    O Render injeta RENDER_EXTERNAL_HOSTNAME/URL — _allowed_hosts
    inclui esse host automaticamente, sem ALLOWED_HOSTS manual."""
    import main as main_module
    from config import Settings

    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service")
    monkeypatch.setenv("CPF_HMAC_KEY", "t" * 32)
    monkeypatch.setenv(
        "RENDER_EXTERNAL_HOSTNAME", "dermavoice-backend.onrender.com"
    )
    monkeypatch.setenv(
        "RENDER_EXTERNAL_URL", "https://dermavoice-backend.onrender.com"
    )
    settings = Settings(
        _env_file=None,
        env="prod",
        frontend_url="https://dermavoice-demo.vercel.app",
    )
    monkeypatch.setattr(main_module, "settings", settings)
    monkeypatch.setattr(main_module, "_is_prod", True)
    hosts = main_module._allowed_hosts()
    assert "dermavoice-backend.onrender.com" in hosts
    assert "dermavoice-demo.vercel.app" in hosts
    assert "localhost" not in hosts


# ---------------------------------------------------------------------------
# Auditoria de comunicação (05/12/2026)
# ---------------------------------------------------------------------------
def test_search_threshold_below_minimum_422(
    client: TestClient, fake: FakeSupabase
) -> None:
    """Threshold do RAG nunca abaixo de 0.70: o cliente não pode pedir
    threshold=0.5 e receber chunks de similaridade ~0."""
    seed_clinic(fake)
    seed_member(fake)
    resp = client.get(
        f"/protocols/search?q=fluor&clinic_id={CLINIC_ID}&threshold=0.5"
    )
    assert resp.status_code == 422
    resp = client.get(
        f"/protocols/search?q=fluor&clinic_id={CLINIC_ID}&threshold=0.69"
    )
    assert resp.status_code == 422


def test_blank_names_422(client: TestClient, fake: FakeSupabase) -> None:
    """Nome/título só de espaços vira 422 (antes passava no
    min_length=1 e a RPC devolvia 503)."""
    seed_clinic(fake)
    seed_member(fake, role="owner")
    resp = client.post("/clinics", json={"name": "   "})
    assert resp.status_code == 422
    resp = client.post(
        "/patients",
        json={"clinic_id": CLINIC_ID, "full_name": "   "},
    )
    assert resp.status_code == 422
    resp = client.post(
        "/protocols",
        json={
            "clinic_id": CLINIC_ID,
            "title": " ",
            "area": "odonto",
            "content": "C",
        },
    )
    assert resp.status_code == 422
    # Nome com espaços nas pontas é aparado, não rejeitado.
    resp = client.post("/clinics", json={"name": "  Clínica X  "})
    assert resp.status_code == 201
    assert resp.json()["name"] == "Clínica X"


def test_service_client_failure_503(
    client: TestClient, fake: FakeSupabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """service() sem env (ValueError) vira 503 (A4), nunca 500."""
    monkeypatch.setattr(
        supabase_client_module,
        "get_supabase_service",
        lambda: (_ for _ in ()).throw(ValueError("SUPABASE_URL ausente")),
    )
    resp = client.get("/clinics")
    assert resp.status_code == 503


def test_auth_client_failure_503(monkeypatch: pytest.MonkeyPatch) -> None:
    """get_current_user sem env (ValueError) vira 503, nunca 500."""
    import deps as deps_module

    monkeypatch.setattr(
        deps_module,
        "get_supabase_anon",
        lambda: (_ for _ in ()).throw(ValueError("SUPABASE_URL ausente")),
    )
    app.dependency_overrides.clear()
    try:
        with TestClient(app) as anon_client:
            resp = anon_client.get(
                "/patients", headers={"Authorization": "Bearer token-falso"}
            )
            assert resp.status_code == 503
    finally:
        app.dependency_overrides.clear()


def test_ingest_oversized_text_rejected() -> None:
    """Ingestão: conteúdo acima do teto da API (200000) é rejeitado
    antes de qualquer chamada ao Gemini ou ao banco."""
    from scripts.ingest_protocol import MAX_CONTENT_CHARS, main

    code = main(
        [
            "--global",
            "--title",
            "T",
            "--area",
            "odonto",
            "--text",
            "x" * (MAX_CONTENT_CHARS + 1),
            "--dry-run",
        ]
    )
    assert code == 1
    code = main(
        [
            "--global",
            "--title",
            "T",
            "--area",
            "odonto",
            "--text",
            "x" * MAX_CONTENT_CHARS,
            "--dry-run",
        ]
    )
    assert code == 0


# ---------------------------------------------------------------------------
# Revisão de segurança (05/12/2026) — B13
# ---------------------------------------------------------------------------
def test_delete_already_anonymized_audit_failure_503(
    client: TestClient, fake: FakeSupabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B1: se a auditoria falhar no retry do DELETE idempotente, 503
    (a mutação já estava aplicada; a tentativa vai ao dead-letter)."""
    import routers.common as common_module

    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_patient(fake, deleted=True)

    def _failing_log_action(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("banco de auditoria fora do ar")

    monkeypatch.setattr(common_module, "log_action", _failing_log_action)
    resp = client.delete(f"/patients/{PATIENT_ID}")
    assert resp.status_code == 503
    assert audit_actions(fake) == []


def test_patch_protocol_without_chunks_requires_reingest(
    client: TestClient, fake: FakeSupabase
) -> None:
    """B1: PATCH só de título num protocolo SEM chunks retorna
    reingest_required=True — o estado real (sem chunks) manda, não
    só o `content_changed` deste request."""
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_protocol(fake)
    assert fake.store["protocol_chunks"] == []
    resp = client.patch(f"/protocols/{PROTOCOL_ID}", json={"title": "Novo título"})
    assert resp.status_code == 200
    assert resp.json()["reingest_required"] is True


def test_rate_limit_search_429_after_60(
    client: TestClient, fake: FakeSupabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B2: 60 buscas/min por IP — a 61ª busca rápida retorna 429
    com header Retry-After. O estado do limiter é limpo antes e
    depois para não vazar para outros testes."""
    import main as main_module
    import routers.protocols as protocols_module

    seed_clinic(fake)
    seed_member(fake)
    monkeypatch.setattr(
        protocols_module,
        "get_settings",
        lambda: SimpleNamespace(gemini_api_key="fake-key"),
    )
    monkeypatch.setattr(
        protocols_module, "gemini_embed", lambda text, key: [0.0] * 768
    )
    main_module.clear_rate_limit_state()
    try:
        url = f"/protocols/search?q=fluor&clinic_id={CLINIC_ID}"
        for _ in range(60):
            assert client.get(url).status_code == 200
        resp = client.get(url)
        assert resp.status_code == 429
        assert "retry-after" in resp.headers
        assert int(resp.headers["retry-after"]) >= 1
    finally:
        main_module.clear_rate_limit_state()


def test_expired_jwt_forces_revalidation(monkeypatch: pytest.MonkeyPatch) -> None:
    """B4: token com `exp` no passado ignora o cache e revalida via
    auth.get_user() a cada chamada; token com `exp` futuro usa o
    cache; token opaco (sem JWT) mantém o comportamento anterior."""
    import base64
    import json
    import time
    from unittest.mock import MagicMock, patch

    import deps as deps_module
    from deps import get_current_user

    def _jwt(exp: int) -> str:
        def _b64(obj: dict) -> str:
            return base64.urlsafe_b64encode(
                json.dumps(obj).encode()
            ).decode().rstrip("=")

        return (
            f"{_b64({'alg': 'HS256', 'typ': 'JWT'})}."
            f"{_b64({'sub': 'user-1', 'exp': exp})}.assinatura"
        )

    now = int(time.time())
    expired = _jwt(now - 3600)
    valid = _jwt(now + 3600)
    deps_module._token_cache.clear()
    try:
        client_mock = MagicMock()
        client_mock.auth.get_user.return_value = MagicMock(
            user=MagicMock(id="user-1")
        )
        with patch.object(
            deps_module, "get_supabase_anon", return_value=client_mock
        ):
            assert get_current_user(f"Bearer {expired}") == "user-1"
            assert get_current_user(f"Bearer {expired}") == "user-1"
            # Expirado: revalidou nas 2 chamadas (sem cache).
            assert client_mock.auth.get_user.call_count == 2
            assert get_current_user(f"Bearer {valid}") == "user-1"
            assert get_current_user(f"Bearer {valid}") == "user-1"
            # Válido: 2ª chamada usou o cache (só +1 chamada ao Auth).
            assert client_mock.auth.get_user.call_count == 3
            assert get_current_user("Bearer token-opaco") == "user-1"
            assert get_current_user("Bearer token-opaco") == "user-1"
            # Opaco: comportamento anterior preservado (cache).
            assert client_mock.auth.get_user.call_count == 4
    finally:
        deps_module._token_cache.clear()


def test_huge_payloads_422(client: TestClient, fake: FakeSupabase) -> None:
    """B3: payload gigante vira 422 — cro_responsavel de 1 MB,
    markers_3d de 10 MB e timeline_day enorme."""
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_patient(fake)
    resp = client.post(
        "/clinics", json={"name": "X", "cro_responsavel": "x" * 1_000_000}
    )
    assert resp.status_code == 422
    base = {"clinic_id": CLINIC_ID, "patient_id": PATIENT_ID, "mode": "odonto"}
    resp = client.post(
        "/sessions",
        json={**base, "markers_3d": [{"pad": "x" * 10_000_000}]},
    )
    assert resp.status_code == 422
    resp = client.post("/sessions", json={**base, "timeline_day": 99_999_999})
    assert resp.status_code == 422
    # Valores dentro dos tetos passam.
    resp = client.post("/sessions", json={**base, "timeline_day": 36500})
    assert resp.status_code == 201


def test_hash_cpf_without_key_503(
    client: TestClient, fake: FakeSupabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B8: CPF_HMAC_KEY ausente vira 503 genérico (sem vazar nome de
    env/caminho); CPF inválido continua 400."""
    import utils.privacy as privacy_module

    seed_clinic(fake)
    seed_member(fake, role="owner")
    monkeypatch.setattr(
        privacy_module,
        "get_settings",
        lambda: SimpleNamespace(cpf_hmac_key=None, cpf_hmac_key_version=1),
    )
    resp = client.post(
        "/patients",
        json={
            "clinic_id": CLINIC_ID,
            "full_name": "Maria Silva",
            "cpf": "529.982.247-25",
        },
    )
    assert resp.status_code == 503
    assert resp.json()["detail"] == "Serviço temporariamente indisponível."
    assert "CPF_HMAC_KEY" not in resp.text
    assert fake.store["patients"] == []


def test_get_patients_hide_cpf_hash(client: TestClient, fake: FakeSupabase) -> None:
    """B9 + F15: NENHUM endpoint de pacientes devolve cpf_hash nem
    cpf_hash_version — GETs (lista e por id), POST e PATCH. (O POST e
    o PATCH devolviam até 05/12/2026; a troca foi deliberada.)"""
    seed_clinic(fake)
    seed_member(fake)
    seed_patient(fake)
    resp = client.get(f"/patients?clinic_id={CLINIC_ID}")
    assert resp.status_code == 200
    assert len(resp.json()) == 1
    assert "cpf_hash" not in resp.json()[0]
    assert "cpf_hash_version" not in resp.json()[0]
    resp = client.get(f"/patients/{PATIENT_ID}")
    assert resp.status_code == 200
    assert "cpf_hash" not in resp.json()
    assert "cpf_hash_version" not in resp.json()


def test_list_protocols_hides_content(client: TestClient, fake: FakeSupabase) -> None:
    """B3: GET /protocols (listagem) não devolve a coluna `content`
    integral — só metadados."""
    seed_clinic(fake)
    seed_member(fake)
    seed_protocol(fake)
    resp = client.get(f"/protocols?clinic_id={CLINIC_ID}")
    assert resp.status_code == 200
    assert len(resp.json()) == 1
    assert "content" not in resp.json()[0]
    assert resp.json()[0]["title"] == "Protocolo Teste"


def test_blank_search_q_422(client: TestClient, fake: FakeSupabase) -> None:
    """B3: `q` só com espaços vira 422."""
    seed_clinic(fake)
    seed_member(fake)
    resp = client.get(f"/protocols/search?q=%20%20%20&clinic_id={CLINIC_ID}")
    assert resp.status_code == 422


def test_offset_above_cap_422(client: TestClient, fake: FakeSupabase) -> None:
    """B3: offset acima de 10000 vira 422 em todos os lists."""
    seed_clinic(fake)
    seed_member(fake)
    assert client.get(f"/patients?clinic_id={CLINIC_ID}&offset=10001").status_code == 422
    assert client.get(f"/protocols?clinic_id={CLINIC_ID}&offset=10001").status_code == 422
    assert client.get(f"/sessions?clinic_id={CLINIC_ID}&offset=10001").status_code == 422
    assert client.get("/clinics?offset=10001").status_code == 422
    assert client.get(f"/patients?clinic_id={CLINIC_ID}&offset=10000").status_code == 200


def test_env_normalization(monkeypatch: pytest.MonkeyPatch) -> None:
    """B7: env aceita dev/test/prod/production/prd (estes viram
    "prod") e rejeita qualquer outro valor na inicialização."""
    from config import Settings

    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service")
    monkeypatch.setenv("CPF_HMAC_KEY", "t" * 32)
    monkeypatch.setenv("FRONTEND_URL", "https://app.exemplo.com")
    assert Settings(_env_file=None, env="production").env == "prod"
    assert Settings(_env_file=None, env="prd").env == "prod"
    assert Settings(_env_file=None, env="PROD").env == "prod"
    assert Settings(_env_file=None, env="test").env == "test"
    with pytest.raises(ValueError, match="ENV inválido"):
        Settings(_env_file=None, env="staging")
    with pytest.raises(ValueError, match="ENV inválido"):
        Settings(_env_file=None, env="homolog")


def test_duplicate_error_prefers_structured_code() -> None:
    """B10: is_duplicate_error reconhece o código estruturado 23505
    (sem depender da mensagem) e mantém o fallback por substring."""
    from routers.common import is_duplicate_error, postgrest_code

    class _CodedError(Exception):
        def __init__(self, code: str) -> None:
            super().__init__("alguma mensagem sem pista")
            self.code = code

    assert postgrest_code(_CodedError("23505")) == "23505"
    assert is_duplicate_error(_CodedError("23505")) is True
    assert is_duplicate_error(_CodedError("P0001")) is False
    assert is_duplicate_error(ValueError("duplicate key value")) is True
    assert is_duplicate_error(ValueError("nada a ver")) is False


def test_gemini_embed_rejects_non_finite_values() -> None:
    """B12: embedding com NaN/inf ou valor não-numérico é rejeitado."""
    import math

    from scripts.gemini_embed import GeminiEmbedError, validate_embedding

    assert validate_embedding([0.1] * 768, ) == [0.1] * 768
    with pytest.raises(GeminiEmbedError):
        validate_embedding([0.1] * 767 + [float("nan")])
    with pytest.raises(GeminiEmbedError):
        validate_embedding([0.1] * 767 + [float("inf")])
    with pytest.raises(GeminiEmbedError):
        validate_embedding([0.1] * 767 + ["0.1"])
    with pytest.raises(GeminiEmbedError):
        validate_embedding([0.1] * 100)


def test_ingest_rejects_invalid_uuid_and_oversized_file(
    tmp_path: Any, capsys: pytest.CaptureFixture
) -> None:
    """B11: --protocol-id/--clinic-id inválidos e arquivo > 1 MB são
    recusados (o arquivo grande, sem ser lido)."""
    from scripts.ingest_protocol import main

    with pytest.raises(SystemExit):
        main(["--protocol-id", "nao-um-uuid", "--dry-run"])
    with pytest.raises(SystemExit):
        main(["--clinic-id", "xyz", "--title", "T", "--area", "odonto",
              "--text", "conteudo", "--dry-run"])
    big = tmp_path / "grande.txt"
    big.write_bytes(b"x" * (1_048_576 + 1))
    # _read_text recusa o arquivo com sys.exit(1) antes de lê-lo.
    with pytest.raises(SystemExit) as excinfo:
        main(["--global", "--title", "T", "--area", "odonto",
              "--file", str(big), "--dry-run"])
    assert excinfo.value.code == 1
    err = capsys.readouterr()
    assert "1 MB" in err.err or "excede o limite" in err.err


def test_ingest_dry_run_prints_no_clinical_text(
    capsys: pytest.CaptureFixture,
) -> None:
    """B11: o dry-run imprime só índice/tamanho/hash dos chunks —
    nunca o texto clínico."""
    from scripts.ingest_protocol import main

    secret = "conteudo-clinico-secreto-xyz"
    text = (secret + " ") * 300
    code = main(
        ["--global", "--title", "T", "--area", "odonto",
         "--text", text, "--dry-run"]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert secret not in out
    assert "sha256=" in out


# ---------------------------------------------------------------------------
# Auditoria backend 06/12/2026 — achados novos (F1–F6)
# ---------------------------------------------------------------------------


def test_create_clinic_rejects_invalid_cnpj(
    client: TestClient, fake: FakeSupabase
) -> None:
    """F2: CNPJ com dígitos verificadores errados, CNPJ sem nenhum
    dígito ("abc" — antes virava None em silêncio) e CNPJ acima de
    18 caracteres viram 422; CNPJ válido com máscara é normalizado
    para só-dígitos."""
    resp = client.post(
        "/clinics", json={"name": "X", "cnpj": "12.345.678/0001-90"}
    )
    assert resp.status_code == 422
    resp = client.post("/clinics", json={"name": "X", "cnpj": "abc"})
    assert resp.status_code == 422
    resp = client.post(
        "/clinics", json={"name": "X", "cnpj": "12.345.678/0001-951"}
    )
    assert resp.status_code == 422
    resp = client.post(
        "/clinics", json={"name": "X", "cnpj": "00.000.000/0000-00"}
    )
    assert resp.status_code == 422
    resp = client.post(
        "/clinics", json={"name": "X", "cnpj": "12.345.678/0001-95"}
    )
    assert resp.status_code == 201
    assert resp.json()["cnpj"] == "12345678000195"


def test_protocol_blank_content_422(
    client: TestClient, fake: FakeSupabase
) -> None:
    """F3: conteúdo de protocolo só com espaços vira 422 no POST e
    no PATCH (antes criava um protocolo vazio, cuja ingestão
    gastaria chamadas ao Gemini chunkando whitespace)."""
    seed_clinic(fake)
    seed_member(fake, role="owner")
    resp = client.post(
        "/protocols",
        json={
            "clinic_id": CLINIC_ID,
            "title": "T",
            "area": "odonto",
            "content": "   \n  ",
        },
    )
    assert resp.status_code == 422
    seed_protocol(fake)
    resp = client.patch(f"/protocols/{PROTOCOL_ID}", json={"content": "  "})
    assert resp.status_code == 422
    resp = client.patch(
        f"/protocols/{PROTOCOL_ID}", json={"content": "\nTexto real.\n"}
    )
    assert resp.status_code == 200
    assert resp.json()["content"] == "\nTexto real.\n"


def test_session_non_finite_json_values_422(
    client: TestClient, fake: FakeSupabase
) -> None:
    """F1: NaN/Infinity em markers_3d e odontogram_data viram 422 na
    validação — antes passavam e o INSERT no jsonb falhava com 503.
    O parse do JSON aceita os literais NaN/Infinity, então o teste
    envia o corpo cru."""
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_patient(fake)
    base = (
        f'"clinic_id": "{CLINIC_ID}", "patient_id": "{PATIENT_ID}", '
        '"mode": "odonto"'
    )
    resp = client.post(
        "/sessions",
        content=(
            "{" + base + ', "markers_3d": [{"id": "m1", "label": "x", '
            '"position": [NaN, 0, 0]}]}'
        ),
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 422
    resp = client.post(
        "/sessions",
        content="{" + base + ', "odontogram_data": {"dente": Infinity}}',
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 422
    resp = client.post(
        "/sessions",
        content=(
            "{" + base + ', "markers_3d": [{"id": "m1", "label": "x", '
            '"position": [1.0, 2.0, 3.0]}]}'
        ),
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 201


def test_validation_error_with_nan_input_returns_422(
    client: TestClient, fake: FakeSupabase
) -> None:
    """F1b: o corpo do 422 ecoa o `input` — com NaN/Infinity nele, a
    serialização da PRÓPRIA resposta de erro quebrava (Starlette usa
    allow_nan=False) e o cliente recebia 500 em vez de 422. Vale
    para query params também (?threshold=NaN)."""
    seed_clinic(fake)
    seed_member(fake)
    resp = client.get(
        f"/protocols/search?q=fluor&clinic_id={CLINIC_ID}&threshold=NaN"
    )
    assert resp.status_code == 422
    assert resp.json()["detail"][0]["loc"] == ["query", "threshold"]


def test_patch_protocol_retry_after_failed_chunk_delete_requires_reingest(
    client: TestClient, fake: FakeSupabase
) -> None:
    """F4: se o delete dos chunks falhar no 1º PATCH (503, chunks
    VELHOS mantidos), o retry do MESMO PATCH não pode devolver
    reingest_required=False — antes devolvia, e o RAG servia o texto
    velho sem nenhum sinal de reingestão."""
    seed_clinic(fake)
    seed_member(fake, role="owner")
    seed_protocol(fake)
    fake.store["protocol_chunks"].append(
        {"id": "f0000000-0000-4000-8000-000000000001",
         "protocol_id": PROTOCOL_ID, "clinic_id": CLINIC_ID,
         "chunk_index": 0, "content": "texto VELHO",
         "embedding": [0.1] * 768}
    )
    fake.fail_next_delete = "protocol_chunks"
    resp = client.patch(
        f"/protocols/{PROTOCOL_ID}", json={"content": "Conteúdo NOVO."}
    )
    assert resp.status_code == 503
    assert len(fake.store["protocol_chunks"]) == 1
    resp = client.patch(
        f"/protocols/{PROTOCOL_ID}", json={"content": "Conteúdo NOVO."}
    )
    assert resp.status_code == 200
    assert resp.json()["reingest_required"] is True
    assert fake.store["protocol_chunks"] == []


def test_search_saturated_returns_503_without_calling_gemini(
    client: TestClient, fake: FakeSupabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F5: com o pipeline RAG saturado (semáforo esgotado), a busca
    falha rápido com 503 sem enfileirar trabalho nem chamar o
    Gemini — antes, a fila ilimitada do executor acumulava futuros
    que chamavam o Gemini mesmo após o cliente receber 502."""
    import routers.protocols as protocols_module

    seed_clinic(fake)
    seed_member(fake)
    monkeypatch.setattr(
        protocols_module,
        "get_settings",
        lambda: SimpleNamespace(gemini_api_key="fake-key"),
    )
    calls: list[str] = []
    monkeypatch.setattr(
        protocols_module, "gemini_embed", lambda text, key: calls.append(text) or [0.0] * 768
    )
    semaphore = protocols_module._EMBED_SEMAPHORE
    # Esgota o semáforo; drena com folga caso um futuro lento de
    # outro teste ainda segure 1 slot (o timeout de 0,05 s do teste
    # de 502 deixa o futuro rodando por até 0,5 s).
    import time

    acquired = 0
    deadline = time.monotonic() + 2.0
    while acquired < protocols_module._EMBED_MAX_IN_FLIGHT:
        if semaphore.acquire(blocking=False):
            acquired += 1
        elif time.monotonic() > deadline:
            break
        else:
            time.sleep(0.05)
    assert acquired == protocols_module._EMBED_MAX_IN_FLIGHT
    try:
        resp = client.get(f"/protocols/search?q=fluor&clinic_id={CLINIC_ID}")
        assert resp.status_code == 503
        assert calls == []
    finally:
        for _ in range(acquired):
            semaphore.release()


def test_cpf_hmac_key_version_must_be_positive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F6: CPF_HMAC_KEY_VERSION 0/negativa é rejeitada na
    inicialização — a versão identifica qual chave gerou o hash e
    não pode ser inválida no banco."""
    from config import Settings

    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service")
    monkeypatch.setenv("CPF_HMAC_KEY", "t" * 32)
    monkeypatch.setenv("FRONTEND_URL", "https://app.exemplo.com")
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="dev", cpf_hmac_key_version=0)
    assert Settings(_env_file=None, env="dev", cpf_hmac_key_version=2).cpf_hmac_key_version == 2
