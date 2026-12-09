#!/usr/bin/env python3
"""DermaVoice 3D/4D — Parte 1: gera os embeddings dos chunks do seed.

Prompt: PROMPT-1-MELHORADO.md v1.7 (Tarefa 1 / Tarefa 5).

O que faz:
  1. Busca em `public.protocol_chunks` só os chunks com `embedding IS NULL`
     (o seed 003 deixa o embedding NULL por desenho).
  2. Gera os embeddings com o Gemini `gemini-embedding-001`
     (768 dims, via `outputDimensionality: 768` — o modelo novo tem
     3072 dims por padrão; sem isso a validação de 768 falharia).
     (2026-12-05: `text-embedding-004` foi aposentado pelo Google;
     a geração real dos 4 chunks do seed usou `gemini-embedding-001`.)
     Auditoria de scripts (05/12/2026): em lotes de até 50 textos por
     chamada batchEmbedContents — 1 chamada por chunk era o gargalo
     dominante (100 chunks = 100 round-trips sequenciais).
  3. Grava com 1 POST de upsert por lote
     (`resolution=merge-duplicates` pela PK id) em vez de 1 PATCH por
     chunk — os PATCHes virariam o custo dominante depois do batch.

Idempotente (v1.4): a seleção usa `embedding IS NULL`, então rodar 2 vezes
não chama a API do Gemini de novo nem duplica custo. Sem rodar este script,
`match_clinical_protocols` retorna vazio por desenho — o teste do RAG fica
marcado como "não verificado", não como "passou". (O teste 002 usa vetor
sintético de uns e não depende deste script.)

Biblioteca padrão do Python 3.11+ + python-dotenv (já dependência do
backend, via gemini_embed.py).

Variáveis de ambiente (ler de `backend/.env` se existir, senão do ambiente):
  SUPABASE_URL               ex.: https://<ref>.supabase.co
  SUPABASE_SERVICE_ROLE_KEY  chave service_role (bypassa o RLS; NUNCA usar
                             a anon key aqui e NUNCA expor no frontend)
  GEMINI_API_KEY             chave da API do Gemini

Uso:
  python backend/scripts/embed_seed.py           # gera e grava os embeddings
  python backend/scripts/embed_seed.py --dry-run  # só lista os chunks pendentes
  python backend/scripts/embed_seed.py --help     # ajuda (não toca rede/.env)

Nenhuma chave é impressa no log — só ids dos chunks e contagens.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

# Parte 2: a lógica de embedding/REST vive no módulo compartilhado
# scripts/gemini_embed.py (reutilizado por ingest_protocol.py e pelo
# endpoint de busca RAG). Este script mantém a mesma CLI e as mesmas
# mensagens de erro — só converte as exceções do módulo em sys.exit(1).
try:
    from gemini_embed import (
        EXPECTED_DIMS,
        GEMINI_BATCH_SIZE,
        GEMINI_URL,
        MODEL,
        GeminiEmbedError,
        SupabaseRequestError,
        check_key_role,
        gemini_embed as _gemini_embed,
        validate_supabase_url,
    )
    from gemini_embed import gemini_embed_batch as _gemini_embed_batch
    from gemini_embed import load_dotenv as _load_dotenv
    from gemini_embed import supabase_request as _supabase_request
except ModuleNotFoundError as _exc:
    # Só cai para o import de pacote se o que faltou foi o módulo
    # irmão; se faltou uma dependência dele (ex.: python-dotenv), o
    # erro original é o útil — o fallback mascarava com
    # "No module named 'scripts'" (auditoria Frente 4, 06/12/2026).
    if _exc.name not in ("gemini_embed", "scripts", "scripts.gemini_embed"):
        raise
    from scripts.gemini_embed import (
        EXPECTED_DIMS,
        GEMINI_BATCH_SIZE,
        GEMINI_URL,
        MODEL,
        GeminiEmbedError,
        SupabaseRequestError,
        check_key_role,
        gemini_embed as _gemini_embed,
        validate_supabase_url,
    )
    from scripts.gemini_embed import gemini_embed_batch as _gemini_embed_batch
    from scripts.gemini_embed import load_dotenv as _load_dotenv
    from scripts.gemini_embed import supabase_request as _supabase_request

__all__ = [
    "MODEL",
    "EXPECTED_DIMS",
    "GEMINI_URL",
    "GEMINI_BATCH_SIZE",
    "load_dotenv",
    "require_env",
    "supabase_request",
    "gemini_embed",
    "gemini_embed_batch",
    "main",
]


def load_dotenv() -> None:
    """Carrega backend/.env (arquivo presente é autoritativo)."""
    _load_dotenv()


def require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value or value == "PASTE_HERE":
        print(f"ERRO: variável {name} não definida (ambiente ou backend/.env).",
              file=sys.stderr)
        sys.exit(1)
    # Auditoria Frente 4 (06/12/2026): URL http fora de localhost
    # mandaria a service_role em texto claro; anon key no lugar da
    # service_role enxergava 0 chunks (RLS) e o script saía 0 com
    # "nada a fazer" — sucesso falso. Validar antes da rede.
    error = None
    if name == "SUPABASE_URL":
        error = validate_supabase_url(value)
    elif name == "SUPABASE_SERVICE_ROLE_KEY":
        error = check_key_role(value, "service_role")
    if error:
        print(f"ERRO: {name}: {error}", file=sys.stderr)
        sys.exit(1)
    return value


def supabase_request(method: str, path: str, supabase_url: str,
                     service_key: str, payload: dict | list | None = None,
                     prefer: str | None = None) -> list | dict:
    """Wrapper CLI: erro do Supabase vira mensagem + sys.exit(1).

    Auditoria (06/12/2026): o wrapper NÃO aceitava `prefer` — o
    `_upsert_embeddings()` chamava com
    `prefer="resolution=merge-duplicates"` e toda execução real
    (não-dry-run) morria com `TypeError` antes de tocar no banco.
    O teste existente mascarava o bug porque substituía o wrapper
    por um fake que aceitava `prefer`. O parâmetro agora é repassado
    ao `gemini_embed.supabase_request` (que já o suportava).
    """
    try:
        return _supabase_request(method, path, supabase_url, service_key,
                                 payload, prefer=prefer)
    except SupabaseRequestError as exc:
        print(f"ERRO Supabase {method} {path}: HTTP {exc.status} — {exc.detail}",
              file=sys.stderr)
        sys.exit(1)


def gemini_embed(text: str, api_key: str) -> list[float]:
    """Wrapper CLI: erro do Gemini vira mensagem + sys.exit(1).

    Mantém o retry em 429/5xx com backoff (ver gemini_embed.py).
    """
    try:
        return _gemini_embed(text, api_key)
    except GeminiEmbedError as exc:
        print(f"ERRO Gemini embedContent: {exc}", file=sys.stderr)
        sys.exit(1)


def gemini_embed_batch(texts: list[str], api_key: str) -> list[list[float]]:
    """Wrapper CLI do batchEmbedContents (até GEMINI_BATCH_SIZE textos
    por chamada — ver gemini_embed.py). Erro vira mensagem + exit(1)."""
    try:
        return _gemini_embed_batch(texts, api_key)
    except GeminiEmbedError as exc:
        print(f"ERRO Gemini batchEmbedContents: {exc}", file=sys.stderr)
        sys.exit(1)


def _vector_literal(values: list[float]) -> str:
    """pgvector aceita o vetor como string "[v1, v2, ...]" via PostgREST."""
    return "[" + ",".join(repr(v) for v in values) + "]"


def _upsert_embeddings(
    rows: list[dict], supabase_url: str, service_key: str
) -> None:
    """Grava os embeddings de um lote com 1 POST (upsert).

    GARGALO (auditoria de scripts, 05/12/2026): o loop antigo fazia
    1 PATCH por chunk — com o embedding em lote, os PATCHes virariam
    o custo dominante (1000 chunks ≈ 1000 round-trips ≈ 2–4 min).
    `Prefer: resolution=merge-duplicates` faz upsert pela PK (id):
    como as linhas acabaram de ser lidas do banco, o conflito sempre
    existe e o merge atualiza só a coluna `embedding`; se uma linha
    sumiu no meio da execução, o INSERT parcial falha com 400 (coluna
    NOT NULL ausente) — erro visível, fail closed, nada é gravado
    pela metade sem aviso. A resposta (return=representation) é
    conferida: tem que trazer exatamente as linhas do lote.
    """
    result = supabase_request(
        "POST",
        "/rest/v1/protocol_chunks",
        supabase_url, service_key,
        rows,
        prefer="resolution=merge-duplicates",
    )
    if not isinstance(result, list) or len(result) != len(rows):
        print(
            "ERRO: upsert de embeddings devolveu "
            f"{len(result) if isinstance(result, list) else 0} linhas "
            f"para um lote de {len(rows)} — nada deste lote foi "
            "confirmado; reexecute (idempotente).",
            file=sys.stderr,
        )
        sys.exit(1)


def main(argv: list[str]) -> int:
    # argparse (auditoria Frente 4, 06/12/2026): antes, qualquer
    # argumento desconhecido — inclusive `--help` ou um typo como
    # `--dryrun` — era ignorado e o script executava de verdade
    # (rede + escrita). Agora --help mostra a ajuda e argumento
    # inválido sai com código 2, antes de ler .env ou tocar a rede.
    parser = argparse.ArgumentParser(
        # allow_abbrev=False: abreviação implícita (--dry) não pode
        # mudar o modo de execução (varredura nº 4).
        allow_abbrev=False,
        description="Gera os embeddings dos chunks do seed "
        "(protocol_chunks com embedding NULL).",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="só lista os chunks pendentes, sem chamar o Gemini nem gravar",
    )
    dry_run = parser.parse_args(argv).dry_run
    load_dotenv()
    supabase_url = require_env("SUPABASE_URL")
    service_key = require_env("SUPABASE_SERVICE_ROLE_KEY")
    # GEMINI_API_KEY só é exigida quando há embedding de verdade:
    # o --dry-run nunca chama o Gemini, então não deve falhar sem ela.
    api_key = "" if dry_run else require_env("GEMINI_API_KEY")

    # M11 (revisão cirúrgica 05/12/2026): o PostgREST trunca a
    # resposta em 1000 linhas por padrão — sem paginação, um seed
    # com mais de 1000 chunks pendentes perderia o restante em
    # silêncio. Lê em páginas de 1000.
    #
    # Auditoria de scripts (05/12/2026): a versão anterior acumulava
    # TODAS as páginas em `chunks` antes de embutir — para um seed
    # grande isso segura o banco inteiro em RAM e só mostra progresso
    # no fim. Agora cada página é processada na hora, e a próxima é
    # buscada sempre com offset=0: ao embutir a página, as linhas
    # saem do conjunto `embedding IS NULL`, então offset>0 PULARIA
    # linhas (o erro clássico de paginar sobre um conjunto que
    # encolhe). O loop termina quando uma página vem vazia.
    # Exceção: no --dry-run nada é gravado, o conjunto NÃO encolhe —
    # aí o offset avança normalmente (offset=0 repetido listaria a
    # mesma página para sempre). Idempotência: interromper (Ctrl+C,
    # erro) deixa os lotes já gravados com embedding; reexecutar
    # retoma só os NULL.
    started = time.monotonic()
    done = 0
    dry_listed = 0
    page_no = 0
    offset = 0
    previous_first_id: str | None = None
    try:
        while True:
            page_no += 1
            page = supabase_request(
                "GET",
                "/rest/v1/protocol_chunks"
                "?select=id,content&embedding=is.null&order=id.asc"
                f"&limit=1000&offset={offset}",
                supabase_url, service_key,
            )
            if not isinstance(page, list):
                # Sem repr da resposta: ela pode conter conteúdo de
                # chunk (texto clínico) — log só com contagens/ids.
                print("ERRO: resposta inesperada do Supabase ao listar "
                      "chunks pendentes.", file=sys.stderr)
                return 1
            if not page:
                break
            if not all(
                isinstance(chunk, dict)
                and isinstance(chunk.get("id"), str)
                and isinstance(chunk.get("content"), str)
                for chunk in page
            ):
                print("ERRO: chunk em formato inesperado na resposta "
                      "do Supabase (esperado id/content).", file=sys.stderr)
                return 1
            pending = len(page)
            print(f"Página {page_no}: {pending} chunk(s) com embedding NULL.")
            if not dry_run:
                # Guarda anti-loop: processada a página, os ids dela
                # saem do conjunto NULL; se a próxima página começa
                # com o MESMO id, o upsert não está gravando e o
                # loop pagaria Gemini para sempre (Frente 4).
                if page[0]["id"] == previous_first_id:
                    print("ERRO: chunk continua com embedding NULL após "
                          "o upsert (sem progresso) — abortando para "
                          "não repetir chamadas ao Gemini.", file=sys.stderr)
                    return 1
                previous_first_id = page[0]["id"]
                empty = [c["id"] for c in page if not c["content"].strip()]
                if empty:
                    print(f"ERRO: {len(empty)} chunk(s) com conteúdo "
                          f"vazio (ex.: {empty[0]}) — corrija/remova "
                          "antes de gerar embeddings.", file=sys.stderr)
                    return 1
            if dry_run:
                for chunk in page:
                    print(f"  pendente: {chunk['id']}")
                dry_listed += pending
                offset += 1000
                continue
            # Embedding em lote (até GEMINI_BATCH_SIZE textos por
            # chamada) + upsert em lote: 1000 chunks custam 20
            # chamadas Gemini e 20 POSTs, não 1000+1000.
            for start in range(0, pending, GEMINI_BATCH_SIZE):
                batch = page[start:start + GEMINI_BATCH_SIZE]
                vectors = gemini_embed_batch(
                    [chunk["content"] for chunk in batch], api_key
                )
                _upsert_embeddings(
                    [
                        {"id": chunk["id"], "embedding": _vector_literal(values)}
                        for chunk, values in zip(batch, vectors)
                    ],
                    supabase_url, service_key,
                )
                done += len(batch)
                print(f"  lote {done - len(batch) + 1}–{done}: "
                      f"{len(batch)} embedding(s) gravado(s) "
                      f"({EXPECTED_DIMS} dims)")
    except KeyboardInterrupt:
        elapsed = time.monotonic() - started
        print(
            f"\nInterrompido (Ctrl+C) após {done} embedding(s) em "
            f"{elapsed:.1f}s. Reexecute para continuar — só os chunks "
            "ainda com embedding NULL serão processados.",
            file=sys.stderr,
        )
        return 130

    if dry_run:
        if dry_listed == 0:
            print("Nada a fazer: nenhum chunk com embedding NULL. "
                  "RAG do seed já está gerado (rodar de novo não custa nada).")
        else:
            print(f"Dry-run: {dry_listed} chunk(s) pendente(s) — nenhum "
                  "embedding foi gerado nem gravado.")
        return 0
    if done == 0:
        print("Nada a fazer: nenhum chunk com embedding NULL. "
              "RAG do seed já está gerado (rodar de novo não custa nada).")
        return 0

    elapsed = time.monotonic() - started
    print(f"Concluído: {done} embedding(s) gravado(s) em {elapsed:.1f}s. "
          "Verifique com match_clinical_protocols (deve retornar chunks "
          "com similarity).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
