"""Auditoria de scripts (05/12/2026) — batch de embeddings e
reaproveitamento de chunks por hash.

Cobre o que mudou em scripts/gemini_embed.py, embed_seed.py,
ingest_protocol.py e run_embed.py, sem rede real: urlopen e
supabase_request são substituídos por fakes. Nenhum teste existente
foi alterado.
"""

import json

import pytest

VEC = [0.1] * 768
PROTO_ID = "11111111-1111-4111-8111-111111111111"


# ---------------------------------------------------------------------------
# gemini_embed_batch (gemini_embed.py)
# ---------------------------------------------------------------------------
class _FakeResp:
    def __init__(self, payload: dict) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def read(self, size=-1) -> bytes:
        # size: leitura com teto do gemini_embed.py (varredura nº 4).
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _batch_response(texts, dims=768):
    return {"embeddings": [{"values": [0.1] * dims} for _ in texts]}


def test_gemini_embed_batch_validates_and_preserves_order(monkeypatch):
    """batchEmbedContents: 1 chamada para N textos, vetores na mesma
    ordem, cada um validado (768 dims finitos)."""
    from scripts import gemini_embed as ge

    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResp(_batch_response(["a", "b", "c"]))

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    out = ge.gemini_embed_batch(["a", "b", "c"], "key")
    assert out == [VEC, VEC, VEC]
    assert seen["url"].endswith(":batchEmbedContents")
    # Doc oficial (BatchEmbedContentsRequest): `model` é obrigatório
    # no nível superior do corpo e tem que ser igual ao de cada
    # request — o payload estava sem ele (revisão 06/12/2026).
    assert seen["body"]["model"] == "models/gemini-embedding-001"
    assert len(seen["body"]["requests"]) == 3
    assert all(
        r["model"] == "models/gemini-embedding-001"
        and r["model"] == seen["body"]["model"]
        and r["outputDimensionality"] == 768
        for r in seen["body"]["requests"]
    )


def test_gemini_embed_batch_rejects_empty_and_oversize():
    """Lote vazio ou acima de GEMINI_BATCH_SIZE é erro do chamador
    (ValueError), não erro de rede — o chamador deve fatiar."""
    from scripts import gemini_embed as ge

    with pytest.raises(ValueError):
        ge.gemini_embed_batch([], "key")
    with pytest.raises(ValueError):
        ge.gemini_embed_batch(["x"] * (ge.GEMINI_BATCH_SIZE + 1), "key")


def test_gemini_embed_batch_rejects_count_mismatch(monkeypatch):
    """Resposta com contagem diferente do pedido é rejeitada — nada
    do lote pode ser associado ao texto errado."""
    from scripts import gemini_embed as ge

    def fake_urlopen(req, timeout=None):
        return _FakeResp(_batch_response(["a"]))  # 1 vetor para 2 textos

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with pytest.raises(ge.GeminiEmbedError):
        ge.gemini_embed_batch(["a", "b"], "key")


def test_gemini_embed_batch_rejects_non_finite_vector(monkeypatch):
    """Vetor com NaN dentro do lote rejeita o lote inteiro (mesma
    validação do embed unitário)."""
    from scripts import gemini_embed as ge

    def fake_urlopen(req, timeout=None):
        payload = {"embeddings": [{"values": [0.1] * 767 + [float("nan")]}]}
        return _FakeResp(payload)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with pytest.raises(ge.GeminiEmbedError):
        ge.gemini_embed_batch(["a"], "key")


def test_gemini_embed_batch_rejects_missing_values_and_bad_item(monkeypatch):
    """Item sem `values` ou fora do formato (null) rejeita o lote
    com GeminiEmbedError — nunca vaza AttributeError/TypeError."""
    from scripts import gemini_embed as ge

    for bad_payload in (
        {"embeddings": [{}]},  # sem "values"
        {"embeddings": [{"values": None}]},  # values null
        {"embeddings": [None]},  # item null (sem .get)
        {"embeddings": ["não-um-objeto"]},
    ):
        def fake_urlopen(req, timeout=None, payload=bad_payload):
            return _FakeResp(payload)

        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
        with pytest.raises(ge.GeminiEmbedError):
            ge.gemini_embed_batch(["a"], "key")


# ---------------------------------------------------------------------------
# embed_seed.py — lote + upsert + paginação sobre conjunto que encolhe
# ---------------------------------------------------------------------------
def test_embed_seed_batches_and_upserts(monkeypatch, capsys):
    """3 chunks pendentes = 1 chamada batch + 1 POST de upsert
    (merge-duplicates), nunca 3 embeds + 3 PATCHes."""
    from scripts import embed_seed as seed

    calls = {"batch": [], "post": [], "get": 0}

    def fake_request(method, path, url, key, payload=None, prefer=None):
        if method == "GET":
            calls["get"] += 1
            # O conjunto encolhe: 1ª página traz os chunks, a 2ª vem
            # vazia (eles já têm embedding) — offset=0 não pode
            # repetir a página.
            if calls["get"] == 1:
                return [
                    {"id": "c1", "content": "t1"},
                    {"id": "c2", "content": "t2"},
                    {"id": "c3", "content": "t3"},
                ]
            return []
        assert method == "POST"
        assert prefer == "resolution=merge-duplicates"
        calls["post"].append(payload)
        return payload

    def fake_batch(texts, api_key):
        calls["batch"].append(list(texts))
        return [VEC for _ in texts]

    def fail_single(text, api_key):
        raise AssertionError("gemini_embed unitário não deve ser chamado")

    monkeypatch.setenv("SUPABASE_URL", "https://exemplo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "k")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setattr(seed, "load_dotenv", lambda: None)
    monkeypatch.setattr(seed, "supabase_request", fake_request)
    monkeypatch.setattr(seed, "gemini_embed_batch", fake_batch)
    monkeypatch.setattr(seed, "gemini_embed", fail_single)

    assert seed.main([]) == 0
    assert calls["batch"] == [["t1", "t2", "t3"]]
    assert len(calls["post"]) == 1
    assert [row["id"] for row in calls["post"][0]] == ["c1", "c2", "c3"]
    assert "Concluído: 3 embedding(s)" in capsys.readouterr().out


def test_embed_seed_dry_run_lists_without_embedding(monkeypatch, capsys):
    """--dry-run lista os pendentes sem chamar o Gemini nem gravar."""
    from scripts import embed_seed as seed

    def fake_request(method, path, url, key, payload=None, prefer=None):
        assert method == "GET"
        # No dry-run o offset avança (o conjunto não encolhe): só a
        # 1ª página tem linhas; sem isso o loop seria infinito.
        return [{"id": "c1", "content": "t1"}] if "offset=0" in path else []

    def fail_batch(texts, api_key):
        raise AssertionError("dry-run não deve embutir")

    monkeypatch.setenv("SUPABASE_URL", "https://exemplo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "k")
    monkeypatch.setattr(seed, "load_dotenv", lambda: None)
    monkeypatch.setattr(seed, "supabase_request", fake_request)
    monkeypatch.setattr(seed, "gemini_embed_batch", fail_batch)

    assert seed.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "pendente: c1" in out
    assert "Dry-run" in out


# ---------------------------------------------------------------------------
# ingest_protocol.py — INSERT em lote + reaproveitamento por hash
# ---------------------------------------------------------------------------
def test_ingest_inserts_in_one_batch(monkeypatch, capsys):
    """Criação de protocolo: N chunks = 1 chamada batch + 1 POST com
    a lista de linhas (não N embeds + N POSTs)."""
    from scripts import ingest_protocol as ingest

    calls = {"batch": [], "post_chunks": [], "created_id": None}

    def fake_request(method, path, url, key, payload=None, prefer=None):
        if method == "POST" and "clinical_protocols" in path:
            # Criação idempotente (varredura nº 4): id gerado pelo
            # cliente + ignore-duplicates; o fake ecoa o id enviado.
            assert prefer == "resolution=ignore-duplicates"
            assert payload["id"]
            calls["created_id"] = payload["id"]
            return [{"id": payload["id"]}]
        if method == "GET" and "protocol_chunks" in path:
            return []  # nenhum chunk existente
        if method == "POST" and "protocol_chunks" in path:
            assert prefer == "resolution=ignore-duplicates"
            assert isinstance(payload, list)
            calls["post_chunks"].append(payload)
            return payload
        raise AssertionError(f"chamada inesperada: {method} {path}")

    def fake_batch(texts, api_key):
        calls["batch"].append(list(texts))
        return [VEC for _ in texts]

    monkeypatch.setenv("SUPABASE_URL", "https://exemplo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "k")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setattr(ingest, "load_dotenv", lambda: None)
    monkeypatch.setattr(ingest, "supabase_request", fake_request)
    monkeypatch.setattr(ingest, "gemini_embed_batch", fake_batch)

    text = "conteúdo " * 300
    expected_chunks = ingest.chunk_text(text, 1000, 175)
    assert ingest.main(
        ["--global", "--title", "T", "--area", "odonto",
         "--text", text]
    ) == 0
    assert len(calls["batch"]) == 1
    assert calls["batch"][0] == expected_chunks
    assert len(calls["post_chunks"]) == 1
    rows = calls["post_chunks"][0]
    assert len(rows) == len(expected_chunks)
    assert [r["chunk_index"] for r in rows] == list(range(len(expected_chunks)))
    assert all(r["protocol_id"] == calls["created_id"] for r in rows)
    assert f"{len(expected_chunks)} chunk(s) inserido(s)" in capsys.readouterr().out


def test_ingest_reuses_identical_chunks_by_hash(monkeypatch, capsys):
    """Reingestão com conteúdo alterado: chunk idêntico (hash igual)
    NÃO é re-embutido nem apagado; só o divergente é apagado
    (DELETE seletivo) e re-embutido."""
    from scripts import ingest_protocol as ingest

    calls = {"delete": [], "batch": [], "post_chunks": []}

    def fake_request(method, path, url, key, payload=None, prefer=None):
        if method == "GET" and "clinical_protocols" in path:
            return [{
                "id": PROTO_ID, "clinic_id": None, "title": "T",
                "area": "odonto", "content": "CONTEÚDO ANTIGO",
            }]
        if method == "GET" and "protocol_chunks" in path:
            if "select=chunk_index,content" in path:
                return [
                    {"chunk_index": 0, "content": "AAAA"},
                    {"chunk_index": 1, "content": "XXXX"},
                ]
            if "embedding=is.null" in path:
                return []
            return [{"chunk_index": 0}]  # após o DELETE, só o 0 resta
        if method == "PATCH" and "clinical_protocols" in path:
            return [{}]
        if method == "DELETE" and "protocol_chunks" in path:
            calls["delete"].append(path)
            return [{"chunk_index": 1}]
        if method == "POST" and "protocol_chunks" in path:
            calls["post_chunks"].append(payload)
            return payload
        raise AssertionError(f"chamada inesperada: {method} {path}")

    def fake_batch(texts, api_key):
        calls["batch"].append(list(texts))
        return [VEC for _ in texts]

    monkeypatch.setenv("SUPABASE_URL", "https://exemplo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "k")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setattr(ingest, "load_dotenv", lambda: None)
    monkeypatch.setattr(ingest, "supabase_request", fake_request)
    monkeypatch.setattr(ingest, "gemini_embed_batch", fake_batch)
    # Chunking determinístico: chunk 0 idêntico ao gravado, chunk 1 novo.
    monkeypatch.setattr(ingest, "chunk_text", lambda text, cs, ov: ["AAAA", "BBBB"])

    assert ingest.main(
        ["--protocol-id", PROTO_ID, "--text", "CONTEÚDO NOVO"]
    ) == 0
    # DELETE seletivo: só o índice 1 (o 0 foi reaproveitado).
    assert len(calls["delete"]) == 1
    assert "chunk_index=in.(1)" in calls["delete"][0]
    assert "protocol_id=eq." + PROTO_ID in calls["delete"][0]
    # Só o chunk divergente foi embutido e inserido.
    assert calls["batch"] == [["BBBB"]]
    assert len(calls["post_chunks"]) == 1
    assert [r["chunk_index"] for r in calls["post_chunks"][0]] == [1]
    out = capsys.readouterr().out
    assert "1 chunk(s) idêntico(s) reaproveitado(s)" in out
    assert "1 chunk(s) inserido(s), 1 já existente(s)" in out


def test_fetch_existing_chunk_hashes_paginates(monkeypatch):
    """Hashes paginados em 1000 (M11) e restritos a linhas válidas."""
    from scripts import ingest_protocol as ingest

    def fake_request(method, path, url, key, payload=None, prefer=None):
        assert "limit=1000" in path
        if "offset=0" in path:
            return [{"chunk_index": i, "content": f"c{i}"} for i in range(1000)]
        return [{"chunk_index": 1000, "content": "c1000"}]

    monkeypatch.setattr(ingest, "supabase_request", fake_request)
    hashes = ingest._fetch_existing_chunk_hashes("http://x", "k", PROTO_ID)
    assert len(hashes) == 1001
    import hashlib

    assert hashes[0] == hashlib.sha256(b"c0").hexdigest()
    assert hashes[1000] == hashlib.sha256(b"c1000").hexdigest()


def test_embed_seed_upsert_forwards_prefer(monkeypatch):
    """Auditoria (06/12/2026): o wrapper `seed.supabase_request`
    NÃO aceitava `prefer` — `_upsert_embeddings()` chamava com
    `prefer="resolution=merge-duplicates"` e toda execução real
    morria com TypeError antes de tocar no banco. O teste
    `test_embed_seed_batches_and_upserts` mascarava o bug porque
    substituía o wrapper por um fake. Aqui o wrapper é o REAL e só
    a chamada HTTP (`_supabase_request`) é falsa."""
    from scripts import embed_seed as seed

    seen = {}

    def fake_underlying(method, path, url, key, payload=None, prefer=None):
        seen["prefer"] = prefer
        seen["payload"] = payload
        return payload

    monkeypatch.setattr(seed, "_supabase_request", fake_underlying)
    rows = [{"id": "c1", "embedding": "[0.1]"}]
    seed._upsert_embeddings(rows, "http://x", "k")
    assert seen["prefer"] == "resolution=merge-duplicates"
    assert seen["payload"] == rows


def test_ingest_recovers_after_interrupted_content_update(monkeypatch, capsys):
    """Auditoria (06/12/2026): uma execução anterior atualizou o
    `content` do protocolo e morreu antes de apagar/re-embutir os
    chunks divergentes. Na reexecução o conteúdo já é igual ao novo,
    então o script antigo não buscava os hashes e pulava TODOS os
    chunks como "já existentes" (exit 0, chunk velho no RAG). Agora
    os hashes são buscados sempre e o divergente é apagado e
    re-embutido."""
    from scripts import ingest_protocol as ingest

    calls = {"patch": [], "delete": [], "batch": [], "post_chunks": []}

    def fake_request(method, path, url, key, payload=None, prefer=None):
        if method == "GET" and "clinical_protocols" in path:
            # Estado pós-interrupção: conteúdo JÁ é o novo, chunks
            # ainda com o texto antigo.
            return [{
                "id": PROTO_ID, "clinic_id": None, "title": "T",
                "area": "odonto", "content": "CONTEÚDO NOVO",
            }]
        if method == "GET" and "protocol_chunks" in path:
            if "select=chunk_index,content" in path:
                return [
                    {"chunk_index": 0, "content": "AAAA"},
                    {"chunk_index": 1, "content": "BBBB"},
                ]
            if "embedding=is.null" in path:
                return []
            return [{"chunk_index": 0}]  # após o DELETE, só o 0 resta
        if method == "PATCH" and "clinical_protocols" in path:
            calls["patch"].append(payload)
            return [{}]
        if method == "DELETE" and "protocol_chunks" in path:
            calls["delete"].append(path)
            return [{"chunk_index": 1}]
        if method == "POST" and "protocol_chunks" in path:
            calls["post_chunks"].append(payload)
            return payload
        raise AssertionError(f"chamada inesperada: {method} {path}")

    def fake_batch(texts, api_key):
        calls["batch"].append(list(texts))
        return [VEC for _ in texts]

    monkeypatch.setenv("SUPABASE_URL", "https://exemplo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "k")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setattr(ingest, "load_dotenv", lambda: None)
    monkeypatch.setattr(ingest, "supabase_request", fake_request)
    monkeypatch.setattr(ingest, "gemini_embed_batch", fake_batch)
    # Chunk 0 idêntico ao gravado, chunk 1 divergente ("BBBB" → "CCCC").
    monkeypatch.setattr(ingest, "chunk_text", lambda text, cs, ov: ["AAAA", "CCCC"])

    assert ingest.main(
        ["--protocol-id", PROTO_ID, "--text", "CONTEÚDO NOVO"]
    ) == 0
    # Conteúdo já era o novo: nenhum PATCH de conteúdo.
    assert calls["patch"] == []
    # DELETE seletivo: só o índice 1 (o 0 foi reaproveitado).
    assert len(calls["delete"]) == 1
    assert "chunk_index=in.(1)" in calls["delete"][0]
    # Só o chunk divergente foi embutido e inserido.
    assert calls["batch"] == [["CCCC"]]
    assert [r["chunk_index"] for r in calls["post_chunks"][0]] == [1]
    assert "1 chunk(s) inserido(s), 1 já existente(s)" in capsys.readouterr().out


def test_ingest_reads_ansi_file_and_strips_bom(monkeypatch, tmp_path, capsys):
    """Auditoria (06/12/2026): `--file` em ANSI/Windows-1252 (padrão
    antigo do Bloco de Notas p/ texto com acentos) morria com
    UnicodeDecodeError sem mensagem útil, e o BOM do UTF-8 do Bloco
    de Notas ficava grudado no 1º chunk (\\ufeff). Agora: utf-8-sig
    (tira o BOM) com fallback p/ Windows-1252 + aviso."""
    from scripts import ingest_protocol as ingest
    import argparse

    ansi_path = tmp_path / "protocolo_ansi.txt"
    ansi_path.write_bytes(
        "Profilaxia e aplicação tópica de flúor.".encode("cp1252")
    )
    text = ingest._read_text(argparse.Namespace(file=str(ansi_path), text=None))
    assert text == "Profilaxia e aplicação tópica de flúor."

    bom_path = tmp_path / "protocolo_bom.txt"
    bom_path.write_bytes(
        b"\xef\xbb\xbf" + "Profilaxia e flúor.".encode("utf-8")
    )
    text = ingest._read_text(argparse.Namespace(file=str(bom_path), text=None))
    assert text == "Profilaxia e flúor."
    assert not text.startswith("\ufeff")

    # Caminho completo da CLI com --file ANSI em --dry-run (sem rede).
    monkeypatch.setattr(ingest, "load_dotenv", lambda: None)
    assert ingest.main(
        ["--global", "--title", "T", "--area", "odonto",
         "--file", str(ansi_path), "--dry-run"]
    ) == 0
    assert "Windows-1252" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# run_embed.py — 1 subprocess por chunk, em paralelo
# ---------------------------------------------------------------------------
def test_run_embed_chunk_worker_success_and_failure(monkeypatch):
    """_embed_chunk: saída válida do helper → (id, vetor); helper com
    erro ou saída inválida → RuntimeError (nunca SystemExit vindo
    de dentro da thread)."""
    from scripts import run_embed as run

    class Proc:
        def __init__(self, returncode, stdout=b"", stderr=b""):
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    def fake_run_ok(*args, **kwargs):
        return Proc(0, stdout=json.dumps(VEC).encode())

    monkeypatch.setattr(run.subprocess, "run", fake_run_ok)
    assert run._embed_chunk({"id": "c1", "content": "t"}) == ("c1", VEC)

    def fake_run_fail(*args, **kwargs):
        return Proc(1, stderr=b"helper quebrou")

    monkeypatch.setattr(run.subprocess, "run", fake_run_fail)
    with pytest.raises(RuntimeError, match="helper quebrou"):
        run._embed_chunk({"id": "c1", "content": "t"})

    def fake_run_bad_json(*args, **kwargs):
        return Proc(0, stdout=b"nao-json")

    monkeypatch.setattr(run.subprocess, "run", fake_run_bad_json)
    with pytest.raises(RuntimeError, match="saída inválida"):
        run._embed_chunk({"id": "c1", "content": "t"})

    def fake_run_bad_dims(*args, **kwargs):
        return Proc(0, stdout=json.dumps([0.1] * 10).encode())

    monkeypatch.setattr(run.subprocess, "run", fake_run_bad_dims)
    with pytest.raises(RuntimeError, match="dimens"):
        run._embed_chunk({"id": "c1", "content": "t"})


# ---------------------------------------------------------------------------
# Varredura nº 3, Frente 4 (06/12/2026) — scripts/logística
# ---------------------------------------------------------------------------
def _jwt(role):
    import base64

    def enc(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    return f"{enc({'alg': 'HS256'})}.{enc({'role': role})}.assinatura"


def test_validate_supabase_url_and_key_role():
    """URL http fora de localhost / com path é recusada; anon key no
    lugar da service_role (e vice-versa) é detectada sem logar a chave."""
    from scripts import gemini_embed as ge

    assert ge.validate_supabase_url("https://exemplo.supabase.co") is None
    assert ge.validate_supabase_url("http://localhost:54321") is None
    assert ge.validate_supabase_url("http://exemplo.supabase.co") is not None
    assert ge.validate_supabase_url("https://exemplo.supabase.co/rest/v1") is not None
    assert ge.validate_supabase_url("PASTE_HERE") is not None
    assert ge.check_key_role(_jwt("service_role"), "service_role") is None
    assert ge.check_key_role(_jwt("anon"), "service_role") is not None
    assert ge.check_key_role("sb_secret_x", "anon") is not None
    assert ge.check_key_role("sb_publishable_x", "anon") is None
    assert ge.check_key_role("formato-futuro", "service_role") is None
    assert len(ge.cap_error_detail("x" * 5000)) < 600


def test_ingest_empty_file_does_not_patch_protocol(monkeypatch, tmp_path):
    """--file vazio com --protocol-id NÃO pode apagar o content do
    protocolo (PATCH) antes do erro — regressão da Frente 4."""
    from scripts import ingest_protocol as ingest

    empty = tmp_path / "vazio.txt"
    empty.write_text("   \n", encoding="utf-8")
    calls = []
    monkeypatch.setattr(ingest, "load_dotenv", lambda: None)
    monkeypatch.setattr(
        ingest, "supabase_request",
        lambda *a, **k: calls.append(a) or [],
    )
    assert ingest.main(
        ["--protocol-id", PROTO_ID, "--file", str(empty)]
    ) == 1
    assert calls == []  # nenhuma chamada de rede, nenhum PATCH


def test_ingest_null_embedding_chunk_is_reinserted(monkeypatch, capsys):
    """Chunk idêntico por hash mas com embedding NULL não é
    reaproveitado: é apagado e re-inserido com embedding."""
    from scripts import ingest_protocol as ingest

    calls = {"delete": [], "batch": [], "post_chunks": []}

    def fake_request(method, path, url, key, payload=None, prefer=None):
        if method == "GET" and "clinical_protocols" in path:
            return [{"id": PROTO_ID, "clinic_id": None, "title": "T",
                     "area": "odonto", "content": "CONTEÚDO"}]
        if method == "GET" and "protocol_chunks" in path:
            if "select=chunk_index,content" in path:
                return [{"chunk_index": 0, "content": "AAAA"}]
            if "embedding=is.null" in path:
                return [{"chunk_index": 0}]
            return []
        if method == "DELETE" and "protocol_chunks" in path:
            calls["delete"].append(path)
            return [{"chunk_index": 0}]
        if method == "POST" and "protocol_chunks" in path:
            calls["post_chunks"].append(payload)
            return payload
        raise AssertionError(f"chamada inesperada: {method} {path}")

    monkeypatch.setenv("SUPABASE_URL", "https://exemplo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "k")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setattr(ingest, "load_dotenv", lambda: None)
    monkeypatch.setattr(ingest, "supabase_request", fake_request)
    monkeypatch.setattr(
        ingest, "gemini_embed_batch",
        lambda texts, k: calls["batch"].append(list(texts)) or [VEC for _ in texts],
    )
    monkeypatch.setattr(ingest, "chunk_text", lambda text, cs, ov: ["AAAA"])

    assert ingest.main(["--protocol-id", PROTO_ID]) == 0
    assert len(calls["delete"]) == 1
    assert calls["batch"] == [["AAAA"]]
    assert [r["chunk_index"] for r in calls["post_chunks"][0]] == [0]


def test_run_embed_unknown_arg_does_not_run(monkeypatch):
    """run_embed sem argparse executava de verdade com --help/typo."""
    from scripts import run_embed as run

    monkeypatch.setattr(
        run, "load_env",
        lambda: (_ for _ in ()).throw(AssertionError("não deveria ler .env")),
    )
    with pytest.raises(SystemExit) as exc:
        run.main(["--dryrun"])
    assert exc.value.code == 2


def test_sweep4_key_role_url_and_api_key_validation():
    """Varredura nº 4: token `authenticated` não passa por chave;
    URL com espaço/porta inválida e chave com controle são recusadas
    antes da rede (sem ecoar o valor)."""
    from scripts import gemini_embed as ge

    assert ge.check_key_role(_jwt("authenticated"), "service_role") is not None
    assert ge.check_key_role(_jwt("authenticated"), "anon") is not None
    assert ge.check_key_role("chave com espaco", "service_role") is not None
    assert ge.validate_supabase_url("https://exemplo.supabase.co:99999") is not None
    assert ge.validate_supabase_url("https://exemplo .supabase.co") is not None
    assert ge.validate_supabase_url("https:\\\\exemplo.supabase.co") is not None
    with pytest.raises(ge.GeminiEmbedError):
        ge.gemini_embed("texto", "chave\ncom-quebra")
    with pytest.raises(ge.SupabaseRequestError):
        ge.supabase_request("GET", "/rest/v1/x", "https://e.supabase.co", "a b")


def test_sweep4_ingest_dry_run_previews_reconciliation(monkeypatch, capsys):
    """Dry-run com --protocol-id mostra reaproveitados/removidos sem
    DELETE nem embedding (varredura nº 4)."""
    from scripts import ingest_protocol as ingest

    def fake_request(method, path, url, key, payload=None, prefer=None):
        assert method == "GET"  # dry-run nunca escreve
        if "clinical_protocols" in path:
            return [{"id": PROTO_ID, "clinic_id": None, "title": "T",
                     "area": "odonto", "content": "conteúdo " * 300}]
        if "embedding=is.null" in path:
            return []
        if "protocol_chunks" in path:
            chunks = ingest.chunk_text("conteúdo " * 300, 1000, 175)
            return [{"chunk_index": i, "content": c}
                    for i, c in enumerate(chunks)]
        raise AssertionError(f"chamada inesperada: {method} {path}")

    monkeypatch.setenv("SUPABASE_URL", "https://exemplo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "k")
    monkeypatch.setattr(ingest, "load_dotenv", lambda: None)
    monkeypatch.setattr(ingest, "supabase_request", fake_request)
    assert ingest.main(["--protocol-id", PROTO_ID, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "reaproveitado(s)" in out
    assert "0 removido(s)/re-embutido(s)" in out
