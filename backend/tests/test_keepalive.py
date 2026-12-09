"""Testes do keep-alive (backend/scripts/keepalive.py).

Sem rede real: urllib.request.urlopen é substituído por fakes e o
.env é criado num diretório temporário. Nenhum teste toca no .env
real nem no banco ao vivo.
"""

import json

import pytest

from scripts import keepalive


# ---------------------------------------------------------------------------
# Fakes de rede
# ---------------------------------------------------------------------------
class _FakeResp:
    def __init__(self, body: str) -> None:
        self._body = body.encode("utf-8")

    def read(self, size=-1) -> bytes:
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _write_env(tmp_path, content):
    env_path = tmp_path / ".env"
    env_path.write_text(content, encoding="utf-8")
    return env_path


# ---------------------------------------------------------------------------
# load_config
# ---------------------------------------------------------------------------
def test_load_config_ok(tmp_path):
    env_path = _write_env(
        tmp_path,
        "SUPABASE_URL=https://exemplo.supabase.co\n"
        "SUPABASE_ANON_KEY=anon-key\n",
    )
    assert keepalive.load_config(env_path) == (
        "https://exemplo.supabase.co",
        "anon-key",
    )


def test_load_config_missing_file(tmp_path, monkeypatch):
    # Sem arquivo e sem variáveis no ambiente: erro claro (Frente 4:
    # o ambiente passou a ser fonte válida, p/ o cron injetar).
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_ANON_KEY", raising=False)
    with pytest.raises(keepalive.KeepaliveError, match="ausente"):
        keepalive.load_config(tmp_path / ".env")


def test_load_config_missing_key(tmp_path):
    env_path = _write_env(
        tmp_path, "SUPABASE_URL=https://exemplo.supabase.co\n"
    )
    with pytest.raises(keepalive.KeepaliveError, match="ausente"):
        keepalive.load_config(env_path)


# ---------------------------------------------------------------------------
# build_keepalive_url
# ---------------------------------------------------------------------------
def test_build_keepalive_url_strips_trailing_slash():
    url = keepalive.build_keepalive_url("https://exemplo.supabase.co/")
    assert url == (
        "https://exemplo.supabase.co"
        "/rest/v1/clinical_protocols?select=id&limit=1"
    )


# ---------------------------------------------------------------------------
# ping (urlopen mockado)
# ---------------------------------------------------------------------------
def test_ping_ok(monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["method"] = req.get_method()
        seen["apikey"] = req.get_header("Apikey")
        seen["auth"] = req.get_header("Authorization")
        seen["timeout"] = timeout
        return _FakeResp(json.dumps([{"id": "abc"}]))

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    assert keepalive.ping("https://exemplo.supabase.co/rest/v1/x", "k") is None
    assert seen["method"] == "GET"  # nunca escreve
    assert seen["apikey"] == "k"
    assert seen["auth"] == "Bearer k"
    assert seen["timeout"] == 10


def test_ping_ok_empty_list(monkeypatch):
    """[] também é sucesso: o projeto respondeu, só não há protocolos."""
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda req, timeout=None: _FakeResp("[]")
    )
    assert keepalive.ping("https://exemplo.supabase.co/rest/v1/x", "k") is None


def test_ping_http_error(monkeypatch):
    import urllib.error

    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(
            req.full_url, 401, "Unauthorized", {}, None
        )

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with pytest.raises(keepalive.KeepaliveError, match="HTTP 401"):
        keepalive.ping("https://exemplo.supabase.co/rest/v1/x", "k")


def test_ping_network_error(monkeypatch):
    import urllib.error

    def fake_urlopen(req, timeout=None):
        raise urllib.error.URLError("sem conexão")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with pytest.raises(keepalive.KeepaliveError, match="erro de rede"):
        keepalive.ping("https://exemplo.supabase.co/rest/v1/x", "k")


def test_ping_retries_transient_then_succeeds(monkeypatch):
    """Auditoria (06/12/2026): blip transitório de rede não pode
    alertar o usuário — o ping retenta (backoff 1s/2s) e só falha
    depois de esgotar as tentativas."""
    import urllib.error

    attempts = {"n": 0}

    def fake_urlopen(req, timeout=None):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise urllib.error.URLError("sem conexão")
        return _FakeResp("[]")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr(keepalive.time, "sleep", lambda s: None)
    assert keepalive.ping("https://exemplo.supabase.co/rest/v1/x", "k") is None
    assert attempts["n"] == 3


def test_ping_does_not_retry_401(monkeypatch):
    """401 (chave errada) não é transitório: falha na 1ª tentativa,
    sem gastar as demais nem atrasar o alerta."""
    import io
    import urllib.error

    attempts = {"n": 0}

    def fake_urlopen(req, timeout=None):
        attempts["n"] += 1
        raise urllib.error.HTTPError(
            req.full_url, 401, "Unauthorized", {}, io.BytesIO(b"unauthorized")
        )

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr(keepalive.time, "sleep", lambda s: None)
    with pytest.raises(keepalive.KeepaliveError, match="HTTP 401"):
        keepalive.ping("https://exemplo.supabase.co/rest/v1/x", "k")
    assert attempts["n"] == 1


def test_ping_retries_503_then_fails(monkeypatch):
    """503 persistente: 3 tentativas e só então KeepaliveError."""
    import io
    import urllib.error

    attempts = {"n": 0}

    def fake_urlopen(req, timeout=None):
        attempts["n"] += 1
        raise urllib.error.HTTPError(
            req.full_url, 503, "Unavailable", {}, io.BytesIO(b"indisponivel")
        )

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr(keepalive.time, "sleep", lambda s: None)
    with pytest.raises(keepalive.KeepaliveError, match="HTTP 503"):
        keepalive.ping("https://exemplo.supabase.co/rest/v1/x", "k")
    assert attempts["n"] == 3


# ---------------------------------------------------------------------------
# main (sem rede real: .env temporário + urlopen mockado)
# ---------------------------------------------------------------------------
def test_main_ok(monkeypatch, tmp_path, capsys):
    env_path = _write_env(
        tmp_path,
        "SUPABASE_URL=https://exemplo.supabase.co\n"
        "SUPABASE_ANON_KEY=anon-key\n",
    )
    monkeypatch.setattr(keepalive, "ENV", env_path)
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda req, timeout=None: _FakeResp("[]")
    )
    assert keepalive.main([]) == 0
    assert capsys.readouterr().out.strip() == "keepalive ok"


def test_main_dry_run_calls_no_network(monkeypatch, tmp_path, capsys):
    env_path = _write_env(
        tmp_path,
        "SUPABASE_URL=https://exemplo.supabase.co\n"
        "SUPABASE_ANON_KEY=anon-key\n",
    )
    monkeypatch.setattr(keepalive, "ENV", env_path)

    def boom(req, timeout=None):
        raise AssertionError("dry-run não deve tocar na rede")

    monkeypatch.setattr("urllib.request.urlopen", boom)
    assert keepalive.main(["--dry-run"]) == 0
    out = capsys.readouterr().out.strip()
    assert out.startswith("keepalive dry-run: GET https://exemplo.supabase.co")
    assert "clinical_protocols" in out
    assert "anon-key" not in out  # a chave nunca é impressa


def test_main_missing_env_fails(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_ANON_KEY", raising=False)
    monkeypatch.setattr(keepalive, "ENV", tmp_path / ".env")
    assert keepalive.main([]) == 1
    assert "keepalive falhou" in capsys.readouterr().err


def test_load_config_rejects_service_role_and_http(tmp_path, monkeypatch):
    """Keep-alive nunca usa service_role nem manda chave por http."""
    import base64
    import json as _json

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_ANON_KEY", raising=False)

    def jwt(role):
        enc = lambda o: base64.urlsafe_b64encode(
            _json.dumps(o).encode()).decode().rstrip("=")
        return f"{enc({'alg': 'HS256'})}.{enc({'role': role})}.x"

    env_path = _write_env(
        tmp_path,
        "SUPABASE_URL=https://exemplo.supabase.co\n"
        f"SUPABASE_ANON_KEY={jwt('service_role')}\n",
    )
    with pytest.raises(keepalive.KeepaliveError, match="service_role"):
        keepalive.load_config(env_path)

    env_path = _write_env(
        tmp_path,
        "SUPABASE_URL=http://exemplo.supabase.co\n"
        "SUPABASE_ANON_KEY=anon-key\n",
    )
    with pytest.raises(keepalive.KeepaliveError, match="http"):
        keepalive.load_config(env_path)


def test_load_config_rejects_authenticated_token(tmp_path, monkeypatch):
    """Varredura nº 4: JWT de usuário (role authenticated) colado no
    lugar da anon key é recusado, não tratado como formato futuro."""
    import base64
    import json as _json

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_ANON_KEY", raising=False)
    enc = lambda o: base64.urlsafe_b64encode(  # noqa: E731
        _json.dumps(o).encode()).decode().rstrip("=")
    token = f"{enc({'alg': 'HS256'})}.{enc({'role': 'authenticated'})}.x"
    env_path = _write_env(
        tmp_path,
        "SUPABASE_URL=https://exemplo.supabase.co\n"
        f"SUPABASE_ANON_KEY={token}\n",
    )
    with pytest.raises(keepalive.KeepaliveError, match="authenticated"):
        keepalive.load_config(env_path)
