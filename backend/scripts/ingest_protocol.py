#!/usr/bin/env python3
"""DermaVoice 3D/4D — Parte 2: ingestão de protocolos clínicos (CLI service_role).

Divide o texto de um protocolo em chunks de 800–1200 caracteres com
overlap de 150–200, gera os embeddings com o Gemini
`gemini-embedding-001` (768 dims) e insere em `public.protocol_chunks`
com chunk_index sequencial.

Auditoria de scripts (05/12/2026): embeddings em lotes de até 50
textos por chamada batchEmbedContents (antes: 1 chamada por chunk —
um documento de 200k chars ≈ 242 chunks ≈ 242 round-trips) e INSERT
em lote (1 POST por lote, não 1 por chunk). Reingestão com conteúdo
alterado reaproveita por hash SHA-256 os chunks idênticos (antes:
apagava TODOS e re-embedia tudo, mesmo o que não mudou).

Idempotente: o INSERT usa `Prefer: resolution=ignore-duplicates` —
reingestão do mesmo protocolo não duplica chunks
(UNIQUE(protocol_id, chunk_index)).

Modos:
  1. Protocolo existente: --protocol-id <uuid> [--file F | --text T]
     (sem --file/--text, usa o `content` já gravado no protocolo).
     O clinic_id é herdado do protocolo (NULL = global).
  2. Criar protocolo: (--clinic-id <uuid> | --global) --title T
     --area odonto|hof [--source-ref R] (--file F | --text T).

Só usa a biblioteca padrão do Python 3.11 + python-dotenv (já
dependência do backend, via gemini_embed.py — B12): nenhuma
dependência nova no requirements.txt. Nenhuma chave é impressa no log.

Variáveis de ambiente (ler de `backend/.env` se existir):
  SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, GEMINI_API_KEY
  (GEMINI_API_KEY só é exigida sem --dry-run.)

ATENÇÃO — ferramenta do OPERADOR (varredura nº 5): roda com
service_role direto no banco, então NÃO passa pelo gate de
assinatura da API (clínica suspensa/somente leitura recebe 402 nas
rotas, mas esta CLI grava mesmo assim) nem gera audit_logs. É
intencional para o dono cadastrar protocolos, mas não use para
entregar conteúdo a clínica suspensa sem decisão consciente — e
nunca entregue a service_role key ao cliente.

Uso:
  python backend/scripts/ingest_protocol.py --protocol-id <uuid> --file protocolo.txt
  python backend/scripts/ingest_protocol.py --global --title "Profilaxia" --area odonto --file p.txt
  python backend/scripts/ingest_protocol.py --protocol-id <uuid> --dry-run
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import quote

try:
    from gemini_embed import (
        EXPECTED_DIMS,  # mantido: compatibilidade com importadores externos
        GEMINI_BATCH_SIZE,
        GeminiEmbedError,
        SupabaseRequestError,
        check_key_role,
        gemini_embed,  # mantido importado: testes o substituem via monkeypatch
        gemini_embed_batch,
        load_dotenv,
        supabase_request,
        validate_supabase_url,
    )
except ModuleNotFoundError as _exc:
    # Só cai para o import de pacote se faltou o módulo irmão; se
    # faltou uma dependência dele (ex.: python-dotenv), o erro
    # original é o útil (auditoria Frente 4, 06/12/2026).
    if _exc.name not in ("gemini_embed", "scripts", "scripts.gemini_embed"):
        raise
    from scripts.gemini_embed import (
        EXPECTED_DIMS,  # mantido: compatibilidade com importadores externos
        GEMINI_BATCH_SIZE,
        GeminiEmbedError,
        SupabaseRequestError,
        check_key_role,
        gemini_embed,  # mantido importado: testes o substituem via monkeypatch
        gemini_embed_batch,
        load_dotenv,
        supabase_request,
        validate_supabase_url,
    )

MIN_CHUNK_SIZE = 800
MAX_CHUNK_SIZE = 1200
MIN_OVERLAP = 150
MAX_OVERLAP = 200
# Mesmo teto do ProtocolCreate.content na API (M2, revisão cirúrgica):
# a CLI não pode criar/ingerir um protocolo que a API rejeitaria com
# 422 — sem teto, um arquivo gigante geraria milhares de chunks e
# chamadas ao Gemini sem limite (auditoria de comunicação, 05/12/2026).
MAX_CONTENT_CHARS = 200_000
# B11: arquivo acima de 1 MB é recusado SEM ler (o teto de conteúdo
# é 200_000 chars; um arquivo maior nunca seria aceito).
MAX_FILE_BYTES = 1_048_576
MAX_TITLE_CHARS = 300
MAX_SOURCE_REF_CHARS = 500


def validate_chunk_params(chunk_size: int, overlap: int) -> None:
    """Valida os limites de chunking (800–1200 / 150–200)."""
    if not MIN_CHUNK_SIZE <= chunk_size <= MAX_CHUNK_SIZE:
        raise ValueError(
            f"--chunk-size deve estar entre {MIN_CHUNK_SIZE} e "
            f"{MAX_CHUNK_SIZE} (recebido {chunk_size})."
        )
    if not MIN_OVERLAP <= overlap <= MAX_OVERLAP:
        raise ValueError(
            f"--overlap deve estar entre {MIN_OVERLAP} e {MAX_OVERLAP} "
            f"(recebido {overlap})."
        )
    if overlap >= chunk_size:
        raise ValueError("--overlap deve ser menor que --chunk-size.")


def chunk_text(text: str, chunk_size: int = 1000, overlap: int = 175) -> list[str]:
    """Divide o texto em chunks com overlap, sem cortar palavra no meio.

    Normaliza espaços em branco e corta preferencialmente no último
    espaço dentro da janela (só aceita o corte se ele ficar na segunda
    metade da janela, para não gerar chunks minúsculos).
    """
    validate_chunk_params(chunk_size, overlap)
    normalized = " ".join(text.split())
    if not normalized:
        return []
    chunks: list[str] = []
    start = 0
    total = len(normalized)
    while start < total:
        end = min(start + chunk_size, total)
        if end < total:
            cut = normalized.rfind(" ", start, end)
            if cut > start + chunk_size // 2:
                end = cut
        piece = normalized[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= total:
            break
        start = max(end - overlap, start + 1)
    return chunks


def require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value or value == "PASTE_HERE":
        print(f"ERRO: variável {name} não definida (ambiente ou backend/.env).",
              file=sys.stderr)
        sys.exit(1)
    # Auditoria Frente 4 (06/12/2026): URL http fora de localhost
    # mandaria a service_role em texto claro; anon key no lugar da
    # service_role faria as escritas falharem no RLS (ou, pior, a
    # leitura voltar vazia). Validar antes da rede.
    error = None
    if name == "SUPABASE_URL":
        error = validate_supabase_url(value)
    elif name == "SUPABASE_SERVICE_ROLE_KEY":
        error = check_key_role(value, "service_role")
    if error:
        print(f"ERRO: {name}: {error}", file=sys.stderr)
        sys.exit(1)
    return value


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        # allow_abbrev=False: abreviação implícita (--dry, --prot)
        # não pode mudar o modo de execução (varredura nº 4).
        allow_abbrev=False,
        description="Ingere um protocolo clínico em chunks com embeddings.",
    )
    parser.add_argument("--protocol-id", default=None,
                        help="UUID de protocolo existente (herda clinic_id).")
    parser.add_argument("--clinic-id", default=None,
                        help="UUID da clínica (criação de protocolo).")
    parser.add_argument("--global", dest="is_global", action="store_true",
                        help="Protocolo global (clinic_id NULL).")
    parser.add_argument("--title", default=None)
    parser.add_argument("--area", default=None, choices=["odonto", "hof"])
    parser.add_argument("--source-ref", default=None)
    parser.add_argument("--file", default=None,
                        help="Arquivo de texto com o conteúdo do protocolo.")
    parser.add_argument("--text", default=None,
                        help="Conteúdo do protocolo em linha de comando "
                        "(prefira --file: o texto em argv fica visível "
                        "no histórico do shell e na lista de processos).")
    parser.add_argument("--chunk-size", type=int, default=1000)
    parser.add_argument("--overlap", type=int, default=175)
    parser.add_argument("--dry-run", action="store_true",
                        help="Só lista os chunks, sem gravar nem chamar o Gemini "
                        "(com --protocol-id, lê o protocolo no Supabase).")
    args = parser.parse_args(argv)

    try:
        validate_chunk_params(args.chunk_size, args.overlap)
    except ValueError as exc:
        parser.error(str(exc))

    if args.file and args.text:
        parser.error("Use --file OU --text, não os dois.")
    # B11: --protocol-id e --clinic-id devem ser UUIDs válidos.
    # Varredura nº 4: normaliza p/ a forma canônica — uuid.UUID()
    # aceita {chaves}/urn:uuid:/sem hífens, que o PostgREST
    # recusaria com erro confuso na query.
    for label, attr in (
        ("--protocol-id", "protocol_id"),
        ("--clinic-id", "clinic_id"),
    ):
        value = getattr(args, attr)
        if value is not None:
            try:
                setattr(args, attr, str(uuid.UUID(value)))
            except ValueError:
                parser.error(f"{label} inválido: esperado UUID (recebido {value!r}).")
    # Título só de espaços: a API apara e rejeita com 422
    # (_strip_field); a CLI não pode criar o que a API rejeitaria.
    if args.title is not None:
        args.title = args.title.strip()
        if not args.title and not args.protocol_id:
            parser.error("--title não pode ser só espaços.")
    if args.source_ref is not None:
        args.source_ref = args.source_ref.strip() or None
    # B11: mesmos tetos da API (title ≤ 300, source_ref ≤ 500).
    if args.title is not None and len(args.title) > MAX_TITLE_CHARS:
        parser.error(
            f"--title com {len(args.title)} caracteres excede o limite "
            f"de {MAX_TITLE_CHARS} (mesmo teto do POST /protocols)."
        )
    if args.source_ref is not None and len(args.source_ref) > MAX_SOURCE_REF_CHARS:
        parser.error(
            f"--source-ref com {len(args.source_ref)} caracteres excede "
            f"o limite de {MAX_SOURCE_REF_CHARS} (mesmo teto da API)."
        )
    if args.protocol_id:
        for forbidden in ("clinic_id", "is_global", "title", "area", "source_ref"):
            if getattr(args, forbidden):
                parser.error(
                    f"--{forbidden.replace('_', '-')} não pode ser usado com "
                    "--protocol-id."
                )
    else:
        if not args.title:
            parser.error("--title é obrigatório ao criar um protocolo.")
        if not args.area:
            parser.error("--area é obrigatório ao criar um protocolo.")
        if bool(args.clinic_id) == bool(args.is_global):
            parser.error("Informe --clinic-id OU --global (exatamente um).")
        if not args.file and not args.text:
            parser.error("Informe --file ou --text com o conteúdo do protocolo.")
    return args


def _fetch_existing_indices(
    supabase_url: str, service_key: str, protocol_id: str
) -> set[int]:
    """Índices de chunks já gravados para o protocolo.

    GARGALO corrigido (auditoria Parte 2, 05/12/2026): a reingestão
    embutia TODOS os chunks no Gemini antes do INSERT com
    ignore-duplicates descartá-los — cada reingestão pagava o custo
    total da API de novo. Agora os existentes são pulados ANTES de
    qualquer chamada ao Gemini.
    """
    try:
        # M11 (revisão cirúrgica 05/12/2026): o PostgREST trunca em
        # 1000 linhas — sem paginação, um protocolo com mais de 1000
        # chunks teria os índices além de 1000 re-embutidos à toa.
        indices: set[int] = set()
        offset = 0
        while True:
            rows = supabase_request(
                "GET",
                "/rest/v1/protocol_chunks"
                f"?select=chunk_index&protocol_id=eq.{quote(protocol_id)}"
                f"&order=chunk_index.asc&limit=1000&offset={offset}",
                supabase_url, service_key,
            )
            if not isinstance(rows, list):
                # Não silenciar: retornar set() re-embederia tudo à
                # toa e esconderia uma resposta quebrada do PostgREST.
                raise SupabaseRequestError(
                    0, "resposta inesperada ao listar chunks existentes"
                )
            for row in rows:
                index = row.get("chunk_index") if isinstance(row, dict) else None
                if not isinstance(index, int) or isinstance(index, bool):
                    raise SupabaseRequestError(
                        0, "chunk existente em formato inesperado"
                    )
                indices.add(index)
            if len(rows) < 1000:
                break
            offset += 1000
        return indices
    except SupabaseRequestError as exc:
        print(f"ERRO Supabase ao listar chunks existentes: "
              f"HTTP {exc.status} — {exc.detail}", file=sys.stderr)
        sys.exit(1)


def _chunk_sha256(text: str) -> str:
    """Hash do conteúdo normalizado do chunk (mesmo hash do dry-run)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _vector_literal(values: list[float]) -> str:
    """pgvector aceita o vetor como string "[v1, v2, ...]" via PostgREST."""
    return "[" + ",".join(repr(v) for v in values) + "]"


def _fetch_existing_chunk_hashes(
    supabase_url: str, service_key: str, protocol_id: str
) -> dict[int, str]:
    """chunk_index → sha256(content) dos chunks já gravados.

    GARGALO (auditoria de scripts, 05/12/2026): na reingestão com
    conteúdo alterado, o script apagava TODOS os chunks e re-embedia
    tudo — uma correção de um parágrafo no fim de um protocolo de
    200 chunks pagava 200 chamadas ao Gemini de novo. Com o hash,
    só os índices cujo texto mudou (ou sumiu) são apagados e
    re-embutidos; os idênticos ficam no banco com o embedding
    original (o embedding é função pura do texto — mesmo texto,
    mesmo vetor — então reaproveitar é correto). Paginado em 1000
    (M11), igual a _fetch_existing_indices.
    """
    hashes: dict[int, str] = {}
    offset = 0
    while True:
        rows = supabase_request(
            "GET",
            "/rest/v1/protocol_chunks"
            f"?select=chunk_index,content&protocol_id=eq.{quote(protocol_id)}"
            f"&order=chunk_index.asc&limit=1000&offset={offset}",
            supabase_url, service_key,
        )
        if not isinstance(rows, list):
            # Não silenciar: {} faria a reconciliação pular o DELETE
            # dos chunks defasados e o script sairia 0 com chunk velho.
            raise SupabaseRequestError(
                0, "resposta inesperada ao listar hashes dos chunks"
            )
        for row in rows:
            index = row.get("chunk_index") if isinstance(row, dict) else None
            content = row.get("content") if isinstance(row, dict) else None
            if (
                not isinstance(index, int)
                or isinstance(index, bool)
                or not isinstance(content, str)
            ):
                raise SupabaseRequestError(
                    0, "chunk existente em formato inesperado"
                )
            hashes[index] = _chunk_sha256(content)
        if len(rows) < 1000:
            break
        offset += 1000
    return hashes


def _fetch_null_embedding_indices(
    supabase_url: str, service_key: str, protocol_id: str
) -> set[int]:
    """Índices de chunks gravados SEM embedding (embedding IS NULL).

    Auditoria Frente 4 (06/12/2026): um chunk idêntico por hash mas
    com embedding NULL (ex.: seed, ou insert interrompido) era
    "reaproveitado" pela reconciliação e pulado como já existente —
    o script saía 0 e o chunk continuava fora do RAG para sempre.
    Esses índices entram no DELETE seletivo e são re-inseridos com
    embedding. Paginado em 1000 (M11).
    """
    indices: set[int] = set()
    offset = 0
    while True:
        rows = supabase_request(
            "GET",
            "/rest/v1/protocol_chunks"
            f"?select=chunk_index&protocol_id=eq.{quote(protocol_id)}"
            f"&embedding=is.null&order=chunk_index.asc"
            f"&limit=1000&offset={offset}",
            supabase_url, service_key,
        )
        if not isinstance(rows, list):
            raise SupabaseRequestError(
                0, "resposta inesperada ao listar chunks sem embedding"
            )
        for row in rows:
            index = row.get("chunk_index") if isinstance(row, dict) else None
            if not isinstance(index, int) or isinstance(index, bool):
                raise SupabaseRequestError(
                    0, "chunk sem embedding em formato inesperado"
                )
            indices.add(index)
        if len(rows) < 1000:
            break
        offset += 1000
    return indices


def _delete_chunk_indices(
    supabase_url: str, service_key: str, protocol_id: str, indices: list[int]
) -> None:
    """Apaga só os chunk_index listados (reingestão parcial).

    DELETE com `chunk_index=in.(...)` em grupos de 100 para a URL não
    crescer sem limite (um protocolo no teto tem ~242 chunks; grupos
    de 100 cobrem qualquer caso em ≤ 3 chamadas). Levanta
    SupabaseRequestError — o chamador decide.
    """
    for start in range(0, len(indices), 100):
        group = indices[start:start + 100]
        deleted = supabase_request(
            "DELETE",
            "/rest/v1/protocol_chunks"
            f"?protocol_id=eq.{quote(protocol_id)}"
            f"&chunk_index=in.({','.join(str(i) for i in group)})",
            supabase_url, service_key,
        )
        # Conferir a contagem: se o DELETE não removeu tudo (RLS,
        # corrida), o INSERT ignore-duplicates manteria o chunk
        # velho e o script sairia 0 com texto defasado (Frente 4).
        if not isinstance(deleted, list) or len(deleted) != len(group):
            raise SupabaseRequestError(
                0,
                f"DELETE removeu "
                f"{len(deleted) if isinstance(deleted, list) else 0} de "
                f"{len(group)} chunk(s) divergentes — abortando para "
                "não manter chunk velho em silêncio.",
            )


def _read_text(args: argparse.Namespace) -> str | None:
    if args.file:
        path = Path(args.file)
        if not path.exists():
            print(f"ERRO: arquivo não encontrado: {args.file}", file=sys.stderr)
            sys.exit(1)
        if not path.is_file():
            print(f"ERRO: {args.file} não é um arquivo.", file=sys.stderr)
            sys.exit(1)
        # B11 + varredura nº 4: lê no máximo MAX_FILE_BYTES+1 — o
        # stat() anterior tinha corrida (arquivo crescendo entre o
        # stat e a leitura, ou arquivo especial tipo /dev/zero com
        # tamanho 0) e o read_bytes() sem teto alocava tudo.
        # Auditoria (06/12/2026): ler como UTF-8 puro quebrava com
        # UnicodeDecodeError (traceback, sem mensagem útil) num
        # arquivo ANSI/Windows-1252 — o padrão antigo do Bloco de
        # Notas para texto com acentos — e o BOM do UTF-8 do Bloco
        # de Notas ficava grudado no 1º chunk (\ufeff). utf-8-sig
        # remove o BOM; se não for UTF-8, tenta Windows-1252 e
        # avisa (só os 5 bytes indefinidos do cp1252 ainda falham,
        # com mensagem clara em vez de traceback).
        try:
            with path.open("rb") as handle:
                raw = handle.read(MAX_FILE_BYTES + 1)
        except OSError as exc:
            print(f"ERRO: não foi possível ler {args.file}: {exc}", file=sys.stderr)
            sys.exit(1)
        if len(raw) > MAX_FILE_BYTES:
            print(
                f"ERRO: arquivo excede o limite de {MAX_FILE_BYTES} "
                "bytes (1 MB). Divida o protocolo em partes menores.",
                file=sys.stderr,
            )
            sys.exit(1)
        try:
            return raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            pass
        try:
            text = raw.decode("cp1252")
        except UnicodeDecodeError:
            print(
                f"ERRO: {args.file} não está em UTF-8 nem em "
                "Windows-1252 — salve o arquivo como UTF-8.",
                file=sys.stderr,
            )
            sys.exit(1)
        print(
            f"Aviso: {args.file} decodificado como Windows-1252 "
            "(não UTF-8) — considere salvar o arquivo como UTF-8."
        )
        return text
    return args.text


def _check_content_size(text: str) -> bool:
    """Conteúdo dentro do teto da API (M2)? False = erro já impresso."""
    if len(text) > MAX_CONTENT_CHARS:
        print(
            f"ERRO: conteúdo com {len(text)} caracteres excede o limite "
            f"de {MAX_CONTENT_CHARS} (mesmo teto do POST /protocols). "
            "Divida o protocolo em partes menores.",
            file=sys.stderr,
        )
        return False
    return True


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    load_dotenv()

    dry_run = args.dry_run
    text = _read_text(args)
    # Auditoria Frente 4 (06/12/2026): --file vazio (ou --text só com
    # espaços) com --protocol-id apagava o `content` do protocolo
    # (PATCH com texto vazio) ANTES do erro "conteúdo vazio" — erro
    # destrutivo. Validar aqui, antes de qualquer rede/escrita.
    if text is not None and not text.strip():
        print("ERRO: conteúdo do protocolo vazio (--file/--text).",
              file=sys.stderr)
        return 1
    # Teto verificado ANTES de qualquer require_env: um --file/--text
    # gigante é erro de entrada, não deve falhar por falta de chave.
    if text is not None and not _check_content_size(text):
        return 1

    # O Supabase só é necessário quando há leitura/escrita real:
    # --dry-run com --file/--text não toca no banco — exceto com
    # --protocol-id, que precisa ler o protocolo (conteúdo atual e
    # comparação com o --file/--text, B11).
    needs_supabase = (not dry_run) or bool(args.protocol_id)
    supabase_url = service_key = ""
    if needs_supabase:
        supabase_url = require_env("SUPABASE_URL")
        service_key = require_env("SUPABASE_SERVICE_ROLE_KEY")
    api_key = "" if dry_run else require_env("GEMINI_API_KEY")

    protocol_id = args.protocol_id
    clinic_id: str | None = None
    # Reingestão com conteúdo alterado: os hashes dos chunks atuais
    # são lidos ANTES de qualquer DELETE — depois do chunking, só os
    # índices divergentes são apagados e re-embutidos (ver abaixo).
    existing_hashes: dict[int, str] = {}
    if protocol_id:
        try:
            protocol = supabase_request(
                "GET",
                "/rest/v1/clinical_protocols"
                f"?select=id,clinic_id,title,area,content&id=eq.{quote(protocol_id)}",
                supabase_url, service_key,
            )
        except SupabaseRequestError as exc:
            print(f"ERRO Supabase ao buscar protocolo: "
                  f"HTTP {exc.status} — {exc.detail}", file=sys.stderr)
            return 1
        if (
            not isinstance(protocol, list)
            or not protocol
            or not isinstance(protocol[0], dict)
        ):
            print(f"ERRO: protocolo não encontrado: {protocol_id}", file=sys.stderr)
            return 1
        protocol = protocol[0]
        # Varredura nº 4: tipos da linha conferidos — content não-
        # string (resposta quebrada/proxy) virava TypeError com
        # traceback no _check_content_size/chunk_text.
        if protocol.get("content") is not None and not isinstance(
            protocol.get("content"), str
        ):
            print("ERRO: conteúdo do protocolo em formato inesperado.",
                  file=sys.stderr)
            return 1
        if protocol.get("clinic_id") is not None and not isinstance(
            protocol.get("clinic_id"), str
        ):
            print("ERRO: clinic_id do protocolo em formato inesperado.",
                  file=sys.stderr)
            return 1
        clinic_id = protocol.get("clinic_id")
        if text is None:
            text = protocol.get("content") or ""
        elif text != (protocol.get("content") or ""):
            # B11: reingestão com --file/--text de protocolo existente
            # — o `content` armazenado é atualizado com o texto do
            # arquivo ANTES de chunkar. Auditoria de scripts
            # (05/12/2026): a versão anterior apagava TODOS os chunks
            # aqui e re-embedia tudo; agora só o `content` é atualizado
            # e os hashes dos chunks atuais são guardados — o DELETE
            # seletivo (só índices divergentes) acontece depois do
            # chunking, quando dá para comparar por hash. Em dry-run,
            # nada é lido nem gravado.
            if not dry_run:
                try:
                    patched = supabase_request(
                        "PATCH",
                        "/rest/v1/clinical_protocols"
                        f"?id=eq.{quote(protocol_id)}",
                        supabase_url, service_key,
                        {"content": text},
                    )
                    if not isinstance(patched, list) or not patched:
                        print("ERRO: PATCH do conteúdo não atualizou "
                              "nenhuma linha (protocolo removido?).",
                              file=sys.stderr)
                        return 1
                except SupabaseRequestError as exc:
                    print(
                        "ERRO Supabase ao atualizar o conteúdo do "
                        f"protocolo: HTTP {exc.status} — {exc.detail}",
                        file=sys.stderr,
                    )
                    return 1
                print(
                    "Conteúdo do protocolo atualizado com o texto do "
                    "arquivo; chunks idênticos serão reaproveitados "
                    "(hash) e só os divergentes serão re-embutidos."
                )
            else:
                print(
                    "Dry-run: o conteúdo do protocolo divergiria do "
                    "texto do arquivo (nada foi atualizado)."
                )
        # Auditoria (06/12/2026): os hashes são buscados SEMPRE (não
        # só quando o conteúdo mudou). Antes, se uma execução
        # anterior atualizava o `content` e morria (Ctrl+C, erro,
        # queda de rede) antes do DELETE/re-embeder, a reexecução
        # via o conteúdo já igual ao novo, não buscava hashes e
        # pulava TODOS os chunks como "já existentes" — o chunk
        # divergente ficava no banco com texto e embedding velhos
        # e o script terminava com exit 0. Com os hashes sempre
        # buscados, a reconciliação abaixo apaga e re-embeda os
        # divergentes mesmo nesse caso; com conteúdo inalterado os
        # hashes batem e nada é apagado (custo: 1 GET paginado).
        # Varredura nº 4: também no --dry-run (só leitura) — sem
        # isso o dry-run listava os chunks mas não dizia quantos
        # seriam reaproveitados/removidos, que é justamente a
        # prévia que o operador quer antes de re-ingerir.
        try:
            existing_hashes = _fetch_existing_chunk_hashes(
                supabase_url, service_key, protocol_id
            )
        except SupabaseRequestError as exc:
            print(
                "ERRO Supabase ao listar hashes dos chunks: "
                f"HTTP {exc.status} — {exc.detail}", file=sys.stderr
            )
            return 1
        # Título é dado do banco: sem quebra de linha e com teto no
        # log (não injetar linhas falsas no stdout do script).
        safe_title = " ".join(str(protocol.get('title') or "").split())[:80]
        print(f"Protocolo: {safe_title} "
              f"({'global' if clinic_id is None else 'clínica ' + str(clinic_id)})")
    else:
        clinic_id = None if args.is_global else args.clinic_id

    if not text or not text.strip():
        print("ERRO: conteúdo do protocolo vazio.", file=sys.stderr)
        return 1

    # Conteúdo vindo do banco (--protocol-id sem --file/--text) também
    # passa pelo teto (o da API); o de --file/--text já foi checado
    # antes, no início do main().
    if not _check_content_size(text):
        return 1

    chunks = chunk_text(text, args.chunk_size, args.overlap)
    print(f"{len(chunks)} chunk(s) "
          f"(chunk_size={args.chunk_size}, overlap={args.overlap}).")
    if dry_run:
        for index, chunk in enumerate(chunks):
            # B11: nunca imprimir texto clínico no stdout — só
            # índice, tamanho e hash do chunk.
            digest = hashlib.sha256(chunk.encode("utf-8")).hexdigest()[:12]
            print(f"  [{index}] ({len(chunk)} chars, sha256={digest})")
        if protocol_id is not None:
            # Prévia da reconciliação (varredura nº 4), mesma conta
            # da execução real, sem DELETE/embedding.
            try:
                null_embedding = _fetch_null_embedding_indices(
                    supabase_url, service_key, protocol_id
                )
            except SupabaseRequestError as exc:
                print(f"ERRO Supabase ao listar chunks sem embedding: "
                      f"HTTP {exc.status} — {exc.detail}", file=sys.stderr)
                return 1
            kept = {
                index
                for index, chunk in enumerate(chunks)
                if _chunk_sha256(chunk) == existing_hashes.get(index)
                and index not in null_embedding
            }
            stale = sorted((set(existing_hashes) - kept) | null_embedding)
            print(f"Dry-run: {len(kept)} chunk(s) seriam reaproveitado(s), "
                  f"{len(stale)} removido(s)/re-embutido(s), "
                  f"{len(chunks) - len(kept)} embedding(s) novo(s).")
        print("Dry-run: nenhum chunk foi gravado nem embedding gerado.")
        return 0

    if protocol_id is None:
        # Varredura nº 4: criação IDEMPOTENTE. O supabase_request
        # retenta 429/5xx/rede — com id gerado no servidor, um POST
        # que commitou mas perdeu a resposta criava um SEGUNDO
        # protocolo idêntico no retry. Com UUID gerado aqui +
        # ignore-duplicates, o retry colide na PK e devolve [];
        # aí confirmamos a linha pelo id antes de seguir.
        new_id = str(uuid.uuid4())
        try:
            created = supabase_request(
                "POST",
                "/rest/v1/clinical_protocols",
                supabase_url, service_key,
                {
                    "id": new_id,
                    "clinic_id": clinic_id,
                    "title": args.title,
                    "area": args.area,
                    "source_ref": args.source_ref,
                    "content": text,
                },
                prefer="resolution=ignore-duplicates",
            )
            if isinstance(created, list) and not created:
                created = supabase_request(
                    "GET",
                    "/rest/v1/clinical_protocols"
                    f"?select=id&id=eq.{quote(new_id)}",
                    supabase_url, service_key,
                )
        except SupabaseRequestError as exc:
            print(f"ERRO Supabase ao criar protocolo: "
                  f"HTTP {exc.status} — {exc.detail}", file=sys.stderr)
            print(f"Se o protocolo tiver sido criado apesar do erro, "
                  f"retome com: --protocol-id {new_id} "
                  "(não repita a criação, p/ não duplicar).",
                  file=sys.stderr)
            return 1
        if (
            not isinstance(created, list)
            or not created
            or not isinstance(created[0], dict)
            or created[0].get("id") != new_id
        ):
            print("ERRO: falha ao criar o protocolo.", file=sys.stderr)
            return 1
        protocol_id = new_id
        print(f"Protocolo criado: {protocol_id}")

    inserted = skipped = 0
    # Reingestão com conteúdo alterado: apaga SÓ os índices cujo texto
    # mudou (ou que sumiram) — os idênticos ficam no banco com o
    # embedding original e serão pulados pelo `existing` abaixo.
    # A reconciliação NÃO depende de o conteúdo ter mudado nesta
    # execução (ver acima):
    # com o conteúdo já atualizado por uma execução interrompida,
    # os hashes são a única coisa que revela os chunks defasados.
    if protocol_id is not None and existing_hashes:
        try:
            null_embedding = _fetch_null_embedding_indices(
                supabase_url, service_key, protocol_id
            )
        except SupabaseRequestError as exc:
            print(f"ERRO Supabase ao listar chunks sem embedding: "
                  f"HTTP {exc.status} — {exc.detail}", file=sys.stderr)
            return 1
        kept = {
            index
            for index, chunk in enumerate(chunks)
            if _chunk_sha256(chunk) == existing_hashes.get(index)
            and index not in null_embedding
        }
        stale = sorted((set(existing_hashes) - kept) | null_embedding)
        if stale:
            try:
                _delete_chunk_indices(
                    supabase_url, service_key, protocol_id, stale
                )
            except SupabaseRequestError as exc:
                print(f"ERRO Supabase ao remover chunks divergentes: "
                      f"HTTP {exc.status} — {exc.detail}", file=sys.stderr)
                return 1
        print(f"Reingestão: {len(kept)} chunk(s) idêntico(s) "
              f"reaproveitado(s) sem novo embedding, {len(stale)} "
              "removido(s) para re-embeder.")
    # Pula os chunks já gravados ANTES de chamar o Gemini (ver
    # _fetch_existing_indices): reingestão não paga embedding de novo.
    existing = set()
    if protocol_id is not None:
        try:
            existing = _fetch_existing_indices(
                supabase_url, service_key, protocol_id
            )
        except SupabaseRequestError as exc:
            print(f"ERRO Supabase ao listar chunks existentes: "
                  f"HTTP {exc.status} — {exc.detail}", file=sys.stderr)
            return 1
    pending = [
        (index, chunk)
        for index, chunk in enumerate(chunks)
        if index not in existing
    ]
    skipped = len(chunks) - len(pending)
    for index, chunk in enumerate(chunks):
        if index in existing:
            print(f"  ignorado (já existia): chunk {index}")
    # Embedding em lote + INSERT em lote (auditoria de scripts,
    # 05/12/2026): o loop antigo fazia 1 chamada Gemini + 1 POST por
    # chunk — um documento de 200k chars (≈242 chunks) custava 242
    # chamadas Gemini e 242 POSTs. Agora são lotes de até
    # GEMINI_BATCH_SIZE: ~5 chamadas Gemini e ~5 POSTs. O POST em
    # lote devolve só as linhas inseridas (ignore-duplicates): a
    # contagem de inseridos é len(resultado); o resto do lote já
    # existia (corrida ou reingestão parcial). Erro num lote aborta
    # o script (return 1) — os lotes já gravados ficam, e reexecutar
    # retoma só o que falta (idempotente).
    started = time.monotonic()
    try:
        for start in range(0, len(pending), GEMINI_BATCH_SIZE):
            batch = pending[start:start + GEMINI_BATCH_SIZE]
            try:
                vectors = gemini_embed_batch(
                    [chunk for _index, chunk in batch], api_key
                )
            except GeminiEmbedError as exc:
                print(f"ERRO Gemini nos chunks "
                      f"{batch[0][0]}–{batch[-1][0]}: {exc}", file=sys.stderr)
                print(f"Para retomar sem duplicar o protocolo: "
                      f"--protocol-id {protocol_id}", file=sys.stderr)
                return 1
            rows = [
                {
                    "protocol_id": protocol_id,
                    "clinic_id": clinic_id,
                    "chunk_index": index,
                    "content": chunk,
                    "embedding": _vector_literal(values),
                }
                for (index, chunk), values in zip(batch, vectors)
            ]
            try:
                result = supabase_request(
                    "POST",
                    "/rest/v1/protocol_chunks",
                    supabase_url, service_key,
                    rows,
                    prefer="resolution=ignore-duplicates",
                )
            except SupabaseRequestError as exc:
                print(f"ERRO Supabase ao inserir chunks "
                      f"{batch[0][0]}–{batch[-1][0]}: "
                      f"HTTP {exc.status} — {exc.detail}", file=sys.stderr)
                # Sem isto, repetir o comando de CRIAÇÃO duplicava o
                # protocolo (varredura nº 4; o erro do Gemini já
                # mostrava a retomada, o do Supabase não).
                print(f"Para retomar sem duplicar o protocolo: "
                      f"--protocol-id {protocol_id}", file=sys.stderr)
                return 1
            if not isinstance(result, list) or len(result) > len(batch):
                print(f"ERRO: resposta inesperada do Supabase ao inserir "
                      f"chunks {batch[0][0]}–{batch[-1][0]}.",
                      file=sys.stderr)
                return 1
            inserted += len(result)
            skipped += len(batch) - len(result)
            print(f"  lote {batch[0][0]}–{batch[-1][0]}: "
                  f"{len(result)} inserido(s), "
                  f"{len(batch) - len(result)} já existia(m)")
    except KeyboardInterrupt:
        elapsed = time.monotonic() - started
        print(
            f"\nInterrompido (Ctrl+C) após {inserted} chunk(s) inserido(s) "
            f"em {elapsed:.1f}s. Para continuar sem duplicar o "
            f"protocolo: --protocol-id {protocol_id} — só os chunks "
            "ainda não gravados serão processados.",
            file=sys.stderr,
        )
        return 130

    elapsed = time.monotonic() - started
    print(f"Concluído: {inserted} chunk(s) inserido(s), "
          f"{skipped} já existente(s) em {elapsed:.1f}s. "
          f"Protocolo: {protocol_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
