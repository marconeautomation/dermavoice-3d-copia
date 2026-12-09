#!/usr/bin/env python3
"""Keep-alive do projeto Supabase Free do DermaVoice 3D/4D.

O plano Free do Supabase pausa o projeto após 1 semana sem uso.
Este script faz UMA leitura barata no projeto ao vivo — um GET de
1 linha de `clinical_protocols` via PostgREST — o suficiente para
registrar atividade e evitar a pausa.

Só-leitura e idempotente: pode rodar quantas vezes quiser, não muda
nada no banco.

O que ele NUNCA faz:
- Nunca escreve nada no banco (só GET, sem POST/PATCH/DELETE).
- Nunca usa a service_role key — só a ANON key (`SUPABASE_ANON_KEY`).
- Nunca usa a chave do Gemini nem qualquer outro segredo.

Uso:
    python backend/scripts/keepalive.py            # ping ao vivo
    python backend/scripts/keepalive.py --dry-run  # só mostra a URL,
                                                   # sem chamar a rede

Lê SUPABASE_URL e SUPABASE_ANON_KEY de backend/.env (caminho
resolvido a partir da localização deste script; sem o arquivo, cai
para as variáveis de ambiente, para o cron poder injetar sem
arquivo). Imprime uma linha:
`keepalive ok` (saída 0) ou `keepalive falhou: <motivo>` (saída 1).

Agendamento: cron `dermavoice-keepalive` no workspace do agente (a
cada 48 h, silencioso quando ok, avisa o usuário se falhar). O
script continua usável manualmente; o agendamento NÃO vive no PC
do usuário nem vai no zip — se o cron for desativado, o projeto
pausa após 1 semana sem uso (ver GUIA-ENTREGA.md, "Se o projeto
pausar").
"""
import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from dotenv import dotenv_values

# backend/scripts/keepalive.py -> backend/
BASE = Path(__file__).resolve().parent.parent
ENV = BASE / ".env"

TIMEOUT_SECONDS = 10
# Leitura mínima: 1 coluna, 1 linha, da tabela pública de protocolos.
KEEPALIVE_PATH = "/rest/v1/clinical_protocols?select=id&limit=1"


class KeepaliveError(Exception):
    """Erro de configuração ou de rede do keep-alive."""


def _key_role(key):
    """Papel da chave (anon/service_role) ou None se desconhecido.

    Mesma checagem de scripts/gemini_embed.py:check_key_role,
    duplicada de propósito para este script continuar standalone
    (o cron o executa direto, sem pacote). Não verifica assinatura
    — é só "colou a chave certa?"; quem autentica é o Supabase.
    """
    if key.startswith("sb_secret_"):
        return "service_role"
    if key.startswith("sb_publishable_"):
        return "anon"
    parts = key.split(".")
    if len(parts) != 3:
        return None
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (ValueError, UnicodeDecodeError):
        return None
    role = claims.get("role") if isinstance(claims, dict) else None
    # Varredura nº 4: role conhecido mas errado (ex.: token de
    # usuário `authenticated`) volta como está p/ o chamador recusar
    # — antes virava None ("desconhecido") e passava.
    return role if isinstance(role, str) and role else None


def load_config(env_path=None):
    """Lê SUPABASE_URL e SUPABASE_ANON_KEY (ambiente ou backend/.env).

    Retorna (url, anon_key). Levanta KeepaliveError com mensagem
    clara se faltar URL/chave, se a URL não for https (http só em
    localhost) ou se a chave for a service_role — este script NUNCA
    usa service_role (auditoria Frente 4, 06/12/2026: antes, colar
    a service_role em SUPABASE_ANON_KEY passava em silêncio).
    """
    if env_path is None:
        env_path = ENV
    if env_path.exists():
        # Arquivo presente é autoritativo: variável de ambiente
        # velha/vazada de outro processo não pode sobrescrevê-lo.
        env = {
            key: value
            for key, value in dotenv_values(env_path).items()
            if key and value is not None
        }
    else:
        env = {
            name: os.environ[name]
            for name in ("SUPABASE_URL", "SUPABASE_ANON_KEY")
            if os.environ.get(name)
        }
    url = (env.get("SUPABASE_URL") or "").strip()
    key = (env.get("SUPABASE_ANON_KEY") or "").strip()
    if not url or not key or url == "PASTE_HERE" or key == "PASTE_HERE":
        raise KeepaliveError(
            "SUPABASE_URL ou SUPABASE_ANON_KEY ausente (ou ainda "
            "PASTE_HERE) no ambiente/backend/.env"
        )
    if any(ord(char) <= 0x20 or char == "\\" for char in url):
        raise KeepaliveError(
            "SUPABASE_URL inválida: não pode conter espaços, "
            "controles ou barra invertida."
        )
    if any(ord(char) <= 0x20 for char in key):
        # Header inválido ecoaria a chave na exceção do http.client.
        raise KeepaliveError(
            "SUPABASE_ANON_KEY contém espaço ou controle — confira "
            "a cópia no backend/.env (sem logar o valor)."
        )
    parsed = urllib.parse.urlparse(url)
    try:
        parsed.port  # noqa: B018 — acessa p/ validar (ValueError se inválida)
    except ValueError:
        raise KeepaliveError(
            "SUPABASE_URL inválida: porta fora do intervalo válido."
        ) from None
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise KeepaliveError(
            "SUPABASE_URL inválida: esperado https://<ref>.supabase.co"
        )
    if parsed.scheme == "http" and parsed.hostname not in (
        "localhost",
        "127.0.0.1",
        "::1",
    ):
        raise KeepaliveError(
            "SUPABASE_URL com http:// fora de localhost mandaria a "
            "chave em texto claro — use https://."
        )
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise KeepaliveError(
            "SUPABASE_URL não pode ter credencial, query ou fragmento."
        )
    if parsed.path not in ("", "/"):
        raise KeepaliveError(
            "SUPABASE_URL deve ser só a origem, sem path como /rest/v1."
        )
    role = _key_role(key)
    if role is not None and role != "anon":
        raise KeepaliveError(
            f"SUPABASE_ANON_KEY contém uma chave do papel '{role}' — "
            "o keep-alive usa só a anon/publishable key."
        )
    return url, key


def build_keepalive_url(base_url):
    """URL completa do GET de keep-alive (sem expor a chave)."""
    return base_url.rstrip("/") + KEEPALIVE_PATH


def ping(url, anon_key, timeout=TIMEOUT_SECONDS, max_retries=3):
    """Um GET no PostgREST com a ANON key.

    Retorna None em sucesso. Levanta KeepaliveError com o motivo em
    falha (HTTP, rede, timeout ou resposta inesperada). Resposta
    vazia ([]) também é sucesso: prova que o projeto respondeu.

    Auditoria (06/12/2026): antes era 1 única tentativa — um blip
    transitório de rede (ou um 503 momentâneo do Supabase) fazia o
    cron alertar o usuário, embora a pausa só venha após 7 dias sem
    atividade e a próxima execução seja em 48 h. Agora falhas
    transitórias (rede, timeout, 429/5xx) retentam até 3 vezes com
    backoff 1 s/2 s; erro 4xx (ex.: 401, chave errada) NÃO retenta —
    não é transitório e o alerta deve sair na hora.
    """
    if max_retries < 1:
        raise KeepaliveError("max_retries deve ser >= 1")
    last_error: KeepaliveError | None = None
    body: str | None = None
    retry_after: float | None = None
    for attempt in range(max_retries):
        req = urllib.request.Request(
            url,
            headers={
                "apikey": anon_key,
                "Authorization": f"Bearer {anon_key}",
                "Accept": "application/json",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                # Corpo com teto: a resposta esperada é 1 linha; um
                # proxy/página de erro gigante não vai para a RAM/log.
                body = resp.read(65536).decode(errors="replace")
            break
        except urllib.error.HTTPError as exc:
            detail = exc.read(65536).decode(errors="replace")[:200]
            if exc.code < 500 and exc.code != 429:
                raise KeepaliveError(f"HTTP {exc.code} — {detail}") from None
            last_error = KeepaliveError(f"HTTP {exc.code} — {detail}")
            # Respeitar Retry-After (429/503) com teto de 30 s: sem
            # isso o retry imediato só piora o rate limit.
            header = exc.headers.get("Retry-After") if exc.headers else None
            try:
                retry_after = min(float(header), 30.0) if header else None
            except ValueError:
                retry_after = None
        except urllib.error.URLError as exc:
            last_error = KeepaliveError(f"erro de rede — {exc.reason}")
        except TimeoutError:
            last_error = KeepaliveError(f"timeout após {timeout}s")
        if attempt < max_retries - 1:
            time.sleep(retry_after if retry_after else 2 ** attempt)
            retry_after = None
    else:
        raise last_error  # type: ignore[misc]
    try:
        payload = json.loads(body) if body else []
    except json.JSONDecodeError as exc:
        raise KeepaliveError(f"resposta inválida do Supabase: {exc}") from None
    if not isinstance(payload, list):
        # Sem repr do payload: log só com o tipo, nunca com dado.
        raise KeepaliveError(
            "resposta inesperada do Supabase "
            f"(esperado lista, veio {type(payload).__name__})"
        )
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(
        # allow_abbrev=False: --dry não pode virar --dry-run por
        # abreviação implícita (varredura nº 4) — argumento é exato.
        allow_abbrev=False,
        description="Keep-alive do Supabase Free: 1 GET barato em "
        "clinical_protocols (só-leitura, ANON key).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="só mostra a URL que seria chamada, sem tocar na rede",
    )
    args = parser.parse_args(argv)

    try:
        url, key = load_config()
    except KeepaliveError as exc:
        print(f"keepalive falhou: {exc}", file=sys.stderr)
        return 1

    target = build_keepalive_url(url)
    if args.dry_run:
        print(f"keepalive dry-run: GET {target}")
        return 0

    try:
        ping(target, key)
    except KeepaliveError as exc:
        print(f"keepalive falhou: {exc}", file=sys.stderr)
        return 1

    print("keepalive ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
