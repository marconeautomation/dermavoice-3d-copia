"""DermaVoice 3D/4D — Parte 4: TCLE/PDF, orçamento e logo da clínica.

Contrato (o frontend depende exatamente disto):

- POST /clinics/{clinic_id}/documents/tcle -> 201 com download_url
- GET  /clinics/{clinic_id}/documents (paginado, X-Total-Count)
- GET  /clinics/{clinic_id}/documents/{document_id}/download (PDF)
- POST /clinics/{clinic_id}/budgets -> 201 (cálculo no backend)
- GET  /clinics/{clinic_id}/budgets (paginado, X-Total-Count)
- GET  /clinics/{clinic_id}/budgets/{budget_id}/download (PDF)
- POST/GET/DELETE /clinics/{clinic_id}/logo

Regras que este módulo garante:

- LGPD: buckets privados (``clinical-docs`` p/ PDFs,
  ``clinic-assets`` p/ logo); download só autenticado e auditado
  ANTES da entrega; auditoria e log só com IDs/tipo de erro —
  nunca nome de paciente, conteúdo do documento ou bytes do PDF.
  CPF não existe aqui: o TCLE usa nome + nascimento do cadastro.
- Multi-tenant: pertinência verificada no backend antes de tudo,
  com papel relido sem cache (revogação vale na hora nestas rotas);
  não-membro/clínica inexistente = mesmo 404 genérico (A3), membro
  sem papel = 403. Escrita de documento/orçamento:
  owner/admin/professional. Logo: só owner/admin escreve, com
  mutações serializadas por clínica. Geração/decodificação de
  imagem limitada por semáforo (4 simultâneas/processo).
- A4: toda operação PostgREST/Storage com try/except -> 503
  genérico. M2: limites de payload nos schemas + tetos de imagem.
- Ordem e compensação na criação: gerar PDF -> upload -> insert da
  linha -> audit. Insert falhou: remove o objeto (best-effort) e
  503. Audit falhou: remove linha + objeto e 503 (padrão
  audit_or_cleanup estendido ao Storage) — a retentativa do cliente
  não duplica nem deixa documento sem trilha.
- Dinheiro é Decimal do início ao fim (conversão via str, nunca
  float binário), ROUND_HALF_UP, e a resposta devolve sempre
  string com 2 casas. Preço unitário é arredondado a centavos
  ANTES de multiplicar pela quantidade, para o total da linha
  conferir com o preço exibido; idem discount_value.
- Data de geração/validade: America/Fortaleza (zoneinfo) — a data
  impressa no documento é a data local da clínica no Brasil, não
  UTC. ``valid_until`` = data de geração + validity_days.
- Path no Storage só com UUIDs reais (clínica da rota, sessão do
  banco, id do documento gerado no backend): nenhuma string do
  cliente entra no path. Sem sessão: ``{clinic_id}/sem-sessao/...``.
- Imagens (snapshot/logo): base64 estrito sem data: URL, magic
  bytes PNG/JPEG conferidos (nunca o content-type declarado),
  abertura com PIL + verify()/load(), formato igual ao magic,
  teto de dimensões/pixels. Inválida = 422.
"""

from __future__ import annotations

import base64
import binascii
import io
import logging
import threading
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any
from uuid import UUID
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from PIL import Image, ImageOps
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    HRFlowable,
    Image as PdfImage,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

import subscription
from deps import get_current_user
from routers.common import fetch_row, require_membership_or_404_fresh, service
from routers.schemas import BudgetCreate, ClinicLogoUpdate, TcleCreate
from utils.audit import log_action

router = APIRouter(tags=["documents"])

logger = logging.getLogger("dermavoice.documents")

LEGAL_NOTICE = (
    "Apoio visual/documental. "
    "Não substitui a avaliação do profissional habilitado."
)

_DOCS_BUCKET = "clinical-docs"
_ASSETS_BUCKET = "clinic-assets"
_WRITE_ROLES = ("owner", "admin", "professional")
_LOGO_ROLES = ("owner", "admin")

_SNAPSHOT_MAX_BYTES = 4 * 1024 * 1024
_LOGO_MAX_BYTES = 2 * 1024 * 1024
_IMAGE_MAX_SIDE_PX = 8000
# 25 MP (ex.: 5000x5000) já é muito acima do snapshot do canvas e
# de qualquer logo exibida a 42 mm no PDF; 40 MP decodificados são
# ~160 MB de RAM por imagem — teto menor + semáforo abaixo limitam
# o pico de memória sob concorrência.
_IMAGE_MAX_PIXELS = 25_000_000
# Teto do PDF baixado pelo proxy: gerado aqui dentro (snapshot e
# logo são reduzidos/re-encodados p/ o PDF — ver _scaled_pdf_image),
# nunca chega perto disto; objeto maior no bucket é
# corrupção/adulteração — não entregar. 16 MiB cobre PDFs antigos
# (antes da redução, snapshot PNG de 4 MiB gerava PDF de ~6 MiB).
_PDF_DOWNLOAD_MAX_BYTES = 16 * 1024 * 1024
# Geração de documento decodifica imagem + monta PDF (CPU/RAM):
# no máximo 4 simultâneas por processo; saturação = 503 imediato
# (mesmo padrão do semáforo RAG F5), em vez de enfileirar no
# threadpool e estourar memória com imagens grandes em paralelo.
# Varredura 3: teto também POR USUÁRIO (2): sem ele, um usuário
# ocupava os 4 slots em loop e negava geração às outras clínicas.
_DOCUMENT_SEMAPHORE = threading.BoundedSemaphore(4)
_DOCUMENT_MAX_PER_USER = 2
_document_user_counts: dict[str, int] = {}
_document_user_lock = threading.Lock()
# Teto global do PIL contra decompression bomb: acima disto o PIL
# levanta DecompressionBombError já na abertura (cabeçalho).
Image.MAX_IMAGE_PIXELS = _IMAGE_MAX_PIXELS

_CENT = Decimal("0.01")
_FORTALEZA = ZoneInfo("America/Fortaleza")
_MONTHS_PT_BR = (
    "janeiro", "fevereiro", "março", "abril", "maio", "junho",
    "julho", "agosto", "setembro", "outubro", "novembro", "dezembro",
)

# Identidade visual do PDF: limpa e profissional, sem depender de
# fonte externa (Helvetica é fonte padrão embutida do PDF).
_INK = colors.HexColor("#16323f")
_TEAL = colors.HexColor("#0e7c86")
_MUTED = colors.HexColor("#5a6d75")
_LINE = colors.HexColor("#c9d6db")
_BAND = colors.HexColor("#eef4f5")


def _http(status_code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail=detail)


def _not_found() -> HTTPException:
    # Genérico e idêntico p/ não-membro, clínica/paciente/sessão/
    # documento inexistente ou de outra clínica (A3, sem oráculo).
    return _http(status.HTTP_404_NOT_FOUND, "Recurso não encontrado.")


def _unavailable(detail: str) -> HTTPException:
    return _http(status.HTTP_503_SERVICE_UNAVAILABLE, detail)


@contextmanager
def _document_slot(user_id: str | None = None):
    """Slot de geração/decodificação pesada; saturação -> 503.

    Com user_id, no máximo _DOCUMENT_MAX_PER_USER slots simultâneos
    do mesmo usuário (justiça entre clínicas — ver constantes).
    """
    if user_id is not None:
        with _document_user_lock:
            if (
                _document_user_counts.get(user_id, 0)
                >= _DOCUMENT_MAX_PER_USER
            ):
                raise _unavailable(
                    "Geração de documentos temporariamente "
                    "sobrecarregada. Tente novamente."
                )
            _document_user_counts[user_id] = (
                _document_user_counts.get(user_id, 0) + 1
            )
    try:
        if not _DOCUMENT_SEMAPHORE.acquire(blocking=False):
            raise _unavailable(
                "Geração de documentos temporariamente sobrecarregada. "
                "Tente novamente."
            )
        try:
            yield
        finally:
            _DOCUMENT_SEMAPHORE.release()
    finally:
        if user_id is not None:
            with _document_user_lock:
                remaining = _document_user_counts.get(user_id, 0) - 1
                if remaining > 0:
                    _document_user_counts[user_id] = remaining
                else:
                    _document_user_counts.pop(user_id, None)


# Serialização das mutações de logo da MESMA clínica: dois uploads
# concorrentes (png x jpg) ou upload x delete podiam intercalar
# upload/update/remoção do antigo e deixar logo_storage_path
# apontando para objeto apagado. Refcount p/ o registro não
# crescer sem limite (mesmo padrão dos locks de sessão da voz).
_logo_locks: dict[str, threading.Lock] = {}
_logo_lock_refs: dict[str, int] = {}
_logo_locks_guard = threading.Lock()


@contextmanager
def _clinic_logo_lock(clinic_id: UUID):
    key = str(clinic_id)
    with _logo_locks_guard:
        lock = _logo_locks.setdefault(key, threading.Lock())
        _logo_lock_refs[key] = _logo_lock_refs.get(key, 0) + 1
    try:
        with lock:
            yield
    finally:
        with _logo_locks_guard:
            refs = _logo_lock_refs.get(key, 0) - 1
            if refs > 0:
                _logo_lock_refs[key] = refs
            else:
                _logo_lock_refs.pop(key, None)
                _logo_locks.pop(key, None)


def _today_fortaleza() -> date:
    """Data local de geração (America/Fortaleza), não UTC."""
    return datetime.now(_FORTALEZA).date()


def _date_extenso(value: date) -> str:
    return (
        f"{value.day} de {_MONTHS_PT_BR[value.month - 1]} de {value.year}"
    )


def _format_date_br(value: Any) -> str:
    """dd/mm/aaaa a partir de date/datetime/ISO; inválido -> 'não informado'."""
    parsed = _parse_date(value)
    if parsed is None:
        return "não informado"
    return parsed.strftime("%d/%m/%Y")


def _parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _money(value: Decimal) -> Decimal:
    """Arredonda a centavos com ROUND_HALF_UP (regra do orçamento)."""
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _money_str(value: Decimal) -> str:
    """String com exatamente 2 casas (contrato da API)."""
    return format(_money(value), "f")


def _format_brl(value: Decimal) -> str:
    """R$ pt-BR: 1.234,56 (só apresentação no PDF)."""
    text = _money_str(value)
    sign = ""
    if text.startswith("-"):
        sign, text = "-", text[1:]
    whole, _, cents = text.partition(".")
    groups: list[str] = []
    while len(whole) > 3:
        groups.append(whole[-3:])
        whole = whole[:-3]
    groups.append(whole)
    return f"{sign}R$ {'.'.join(reversed(groups))},{cents}"


def _decimal_from_db(value: Any) -> Decimal:
    """Numeric do PostgREST (número ou string) -> Decimal via str."""
    if isinstance(value, bool) or value is None:
        raise ValueError("valor numérico ausente")
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("valor numérico não finito")
    return result


# ---------------------------------------------------------------------------
# Imagens: base64 estrito + magic bytes + PIL
# ---------------------------------------------------------------------------
def _image_format_from_magic(data: bytes) -> tuple[str, str, str] | None:
    """(formato PIL, mime, extensão) pelo magic, ou None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG", "image/png", "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "JPEG", "image/jpeg", "jpg"
    return None


def _validate_image_bytes(
    data: bytes, max_bytes: int
) -> tuple[str, str, str, int, int]:
    """Valida bytes de imagem; retorna (formato, mime, ext, largura, altura).

    Levanta HTTPException 422 para qualquer imagem inválida: tamanho,
    magic desconhecido, PIL não abre/verifica, formato divergente do
    magic ou dimensões/pixels acima do teto.
    """
    invalid = _http(
        422,
        "Imagem inválida: envie PNG ou JPEG válido dentro do limite de tamanho.",
    )
    if not data or len(data) > max_bytes:
        raise invalid
    magic = _image_format_from_magic(data)
    if magic is None:
        raise invalid
    expected_format, mime, extension = magic
    try:
        with Image.open(io.BytesIO(data)) as image:
            image_format = image.format
            width, height = image.size
            if (
                image_format != expected_format
                or width < 1
                or height < 1
                or width > _IMAGE_MAX_SIDE_PX
                or height > _IMAGE_MAX_SIDE_PX
                or width * height > _IMAGE_MAX_PIXELS
                # APNG/animada: a prévia animaria no navegador e o
                # PDF embutiria só o 1º frame — logo/snapshot são
                # imagens estáticas por contrato.
                or getattr(image, "is_animated", False)
            ):
                raise invalid
            image.verify()
        # verify() invalida o objeto; reabre e decodifica de fato
        # para garantir que o PDF consegue embutir a imagem.
        with Image.open(io.BytesIO(data)) as image:
            if image.format != expected_format or image.size != (width, height):
                raise invalid
            image.load()
    except HTTPException:
        raise
    except Exception:
        raise invalid from None
    return expected_format, mime, extension, width, height


def _decode_image_base64(
    value: str, max_bytes: int
) -> tuple[bytes, str, str, str, int, int]:
    """Base64 estrito (sem data: URL) -> bytes validados + metadados."""
    invalid = _http(
        422,
        "Imagem inválida: envie PNG ou JPEG válido dentro do limite de tamanho.",
    )
    if value.strip().lower().startswith("data:"):
        raise invalid
    # Teto antes de decodificar: string maior que o base64 do teto
    # de bytes nem é decodificada (M2).
    if len(value) > ((max_bytes + 2) // 3) * 4:
        raise invalid
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise invalid from None
    image_format, mime, extension, width, height = _validate_image_bytes(
        data, max_bytes
    )
    return data, image_format, mime, extension, width, height


# ---------------------------------------------------------------------------
# Acesso a clínica/paciente/sessão e Storage (A3/A4)
# ---------------------------------------------------------------------------
_CLINIC_COLUMNS = "id,name,cro_responsavel,logo_storage_path"


def _require_clinic(
    client: Any,
    clinic_id: UUID,
    user_id: str,
    roles: tuple[str, ...] | None = None,
    fetch_clinic: bool = True,
    write: bool = False,
) -> dict[str, Any] | None:
    """Pertinência/papel (404 não-membro, 403 papel) + linha da clínica.

    Papel relido SEM o cache de 120 s: download de PDF clínico,
    geração de documento e escrita de logo não podem acontecer com
    papel revogado ainda cacheado. `fetch_clinic=False` evita a
    query da linha quando o chamador não a usa (listas/download)
    ou vai buscá-la dentro de um lock (logo). write=True só nas
    escritas (TCLE/orçamento/logo): clínica suspensa (somente
    leitura) recebe 402; leituras/downloads nunca são gateados.
    """
    require_membership_or_404_fresh(client, clinic_id, user_id, roles, write=write)
    if not fetch_clinic:
        return None
    clinic = fetch_row(
        client, "clinics", _CLINIC_COLUMNS, id=str(clinic_id)
    )
    if clinic is None:
        raise _not_found()
    return clinic


def _validate_patient_session(
    client: Any,
    clinic_id: UUID,
    patient_id: UUID,
    session_id: UUID | None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Paciente/sessão coerentes com a clínica (contrato de erros).

    Paciente inexistente ou de outra clínica -> 404; anonimizado
    (deleted_at) -> 409; sessão inexistente/de outra clínica -> 404;
    sessão de outro paciente -> 422.
    """
    # Select explícito: nunca trazer cpf_hash p/ gerar documento.
    patient = fetch_row(
        client,
        "patients",
        "id,clinic_id,full_name,birth_date,deleted_at",
        id=str(patient_id),
    )
    if patient is None or str(patient.get("clinic_id")) != str(clinic_id):
        raise _not_found()
    if patient.get("deleted_at") is not None:
        raise _http(
            status.HTTP_409_CONFLICT,
            "Paciente anonimizado não pode receber novos documentos.",
        )
    session: dict[str, Any] | None = None
    if session_id is not None:
        session = fetch_row(
            client,
            "clinical_sessions",
            "id,clinic_id,patient_id",
            id=str(session_id),
        )
        if session is None or str(session.get("clinic_id")) != str(clinic_id):
            raise _not_found()
        if str(session.get("patient_id")) != str(patient_id):
            raise _http(
                422,
                "A sessão informada pertence a outro paciente.",
            )
    return patient, session


def _bucket(client: Any, bucket_id: str) -> Any:
    try:
        return client.storage.from_(bucket_id)
    except Exception as exc:
        raise _unavailable("Serviço de arquivos indisponível.") from exc


def _storage_upload(
    client: Any,
    bucket_id: str,
    path: str,
    data: bytes,
    content_type: str,
    upsert: bool = False,
) -> None:
    """Upload via Storage API; falha -> 503 genérico (A4).

    Assinatura conferida no supabase-py instalado (storage3):
    ``upload(path, file, file_options)`` com ``content-type`` e
    ``upsert`` (string "true" liga o x-upsert; False = sem upsert).
    """
    try:
        _bucket(client, bucket_id).upload(
            path,
            data,
            {
                "content-type": content_type,
                "upsert": "true" if upsert else False,
            },
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise _unavailable("Falha ao salvar o arquivo.") from exc


def _storage_download(
    client: Any, bucket_id: str, path: str, max_bytes: int
) -> bytes:
    try:
        data = _bucket(client, bucket_id).download(path)
    except HTTPException:
        raise
    except Exception as exc:
        raise _unavailable("Falha ao baixar o arquivo.") from exc
    if (
        not isinstance(data, (bytes, bytearray))
        or not data
        or len(data) > max_bytes
    ):
        raise _unavailable("Falha ao baixar o arquivo.")
    return bytes(data)


def _storage_remove_best_effort(
    client: Any, bucket_id: str, path: str, clinic_id: UUID
) -> None:
    """Compensação best-effort: log só IDs/tipo de erro, nunca path."""
    try:
        _bucket(client, bucket_id).remove([path])
    except Exception as exc:
        logger.error(
            "documents_storage_remove_failed clinic_id=%s bucket=%s error=%s",
            str(clinic_id),
            bucket_id,
            type(exc).__name__,
        )


def _delete_row_best_effort(
    client: Any, table: str, row_id: str, clinic_id: UUID
) -> None:
    try:
        client.table(table).delete().eq("id", row_id).execute()
    except Exception as exc:
        logger.error(
            "documents_row_cleanup_failed clinic_id=%s table=%s "
            "resource_id=%s error=%s",
            str(clinic_id),
            table,
            row_id,
            type(exc).__name__,
        )


def _audit(
    clinic_id: UUID,
    user_id: str,
    action: str,
    resource_type: str,
    resource_id: str,
) -> None:
    """Auditoria só com IDs; falha -> 503 (dead-letter sem conteúdo)."""
    try:
        log_action(
            str(clinic_id), user_id, action, resource_type, resource_id
        )
    except Exception as exc:
        logger.error(
            "audit_dead_letter clinic_id=%s user_id=%s action=%s "
            "resource_type=%s resource_id=%s error=%s",
            str(clinic_id),
            user_id,
            action,
            resource_type,
            resource_id,
            type(exc).__name__,
        )
        raise _unavailable(
            "Ação aplicada, mas o registro de auditoria falhou."
        ) from None


def _insert_row(client: Any, table: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        response = client.table(table).insert(payload).execute()
    except Exception as exc:
        raise _unavailable("Falha ao registrar o documento.") from exc
    rows = getattr(response, "data", None) or []
    if not rows or not isinstance(rows[0], dict):
        raise _unavailable("Falha ao registrar o documento.")
    return rows[0]


def _document_storage_path(
    clinic_id: UUID, session_id: UUID | None, document_id: str
) -> str:
    """Path só com UUIDs reais; sem sessão usa o segmento sem-sessao."""
    middle = str(session_id) if session_id is not None else "sem-sessao"
    return f"{clinic_id}/{middle}/{document_id}.pdf"


def _load_clinic_logo(
    client: Any, clinic: dict[str, Any], clinic_id: UUID
) -> bytes | None:
    """Logo p/ embutir no PDF; qualquer falha -> PDF sem logo.

    Fallback limpo e documentado: logo ausente, path fora do padrão
    esperado, download falho ou imagem inválida NÃO derrubam a
    geração do documento. Log só com clinic_id/tipo de erro.
    """
    path = clinic.get("logo_storage_path")
    if not path or not isinstance(path, str):
        return None
    if path not in (
        f"{clinic_id}/logo.png",
        f"{clinic_id}/logo.jpg",
    ):
        logger.error(
            "documents_logo_path_unexpected clinic_id=%s", str(clinic_id)
        )
        return None
    try:
        data = _bucket(client, _ASSETS_BUCKET).download(path)
        if (
            not isinstance(data, (bytes, bytearray))
            or not data
            or len(data) > _LOGO_MAX_BYTES
        ):
            return None
        _validate_image_bytes(bytes(data), _LOGO_MAX_BYTES)
        return bytes(data)
    except Exception as exc:
        logger.error(
            "documents_logo_load_failed clinic_id=%s error=%s",
            str(clinic_id),
            type(exc).__name__,
        )
        return None


# ---------------------------------------------------------------------------
# PDF (reportlab Platypus, Helvetica, A4)
# ---------------------------------------------------------------------------
def _styles() -> dict[str, ParagraphStyle]:
    return {
        "clinic": ParagraphStyle(
            "clinic", fontName="Helvetica-Bold", fontSize=15,
            leading=18, textColor=_INK,
        ),
        "clinic_sub": ParagraphStyle(
            "clinic_sub", fontName="Helvetica", fontSize=9,
            leading=12, textColor=_MUTED,
        ),
        "title": ParagraphStyle(
            "title", fontName="Helvetica-Bold", fontSize=14,
            leading=17, textColor=_INK, alignment=TA_CENTER,
            spaceBefore=10, spaceAfter=4,
        ),
        "subtitle": ParagraphStyle(
            "subtitle", fontName="Helvetica", fontSize=10,
            leading=13, textColor=_MUTED, alignment=TA_CENTER,
            spaceAfter=10,
        ),
        "heading": ParagraphStyle(
            "heading", fontName="Helvetica-Bold", fontSize=11,
            leading=14, textColor=_TEAL, spaceBefore=12, spaceAfter=4,
        ),
        "body": ParagraphStyle(
            "body", fontName="Helvetica", fontSize=10.5,
            leading=15, textColor=_INK, alignment=TA_JUSTIFY,
        ),
        "body_left": ParagraphStyle(
            "body_left", fontName="Helvetica", fontSize=10.5,
            leading=15, textColor=_INK, alignment=TA_LEFT,
        ),
        "small": ParagraphStyle(
            "small", fontName="Helvetica", fontSize=9,
            leading=12, textColor=_MUTED, alignment=TA_CENTER,
        ),
        "legal": ParagraphStyle(
            "legal", fontName="Helvetica-Bold", fontSize=9.5,
            leading=13, textColor=_INK, alignment=TA_CENTER,
        ),
        "cell": ParagraphStyle(
            "cell", fontName="Helvetica", fontSize=10,
            leading=13, textColor=_INK,
        ),
        "cell_bold": ParagraphStyle(
            "cell_bold", fontName="Helvetica-Bold", fontSize=10,
            leading=13, textColor=_INK,
        ),
        "cell_right": ParagraphStyle(
            "cell_right", fontName="Helvetica", fontSize=10,
            leading=13, textColor=_INK, alignment=TA_RIGHT,
        ),
        "cell_right_bold": ParagraphStyle(
            "cell_right_bold", fontName="Helvetica-Bold", fontSize=10.5,
            leading=13, textColor=_INK, alignment=TA_RIGHT,
        ),
        "cell_header": ParagraphStyle(
            "cell_header", fontName="Helvetica-Bold", fontSize=9.5,
            leading=12, textColor=colors.white,
        ),
        "cell_header_right": ParagraphStyle(
            "cell_header_right", fontName="Helvetica-Bold", fontSize=9.5,
            leading=12, textColor=colors.white, alignment=TA_RIGHT,
        ),
    }


def _p(text: Any, style: ParagraphStyle) -> Paragraph:
    """Paragraph com texto do usuário escapado (Paragraph usa XML)."""
    raw = str(text if text is not None else "")
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    # Controles C0/C1 (NUL, VT, FF, ...) vindos de JSON/cadastro não
    # têm glifo na Helvetica e sujam o documento legal: viram espaço
    # (tab idem). \n é preservado e vira <br/> abaixo.
    raw = "".join(
        char
        if char == "\n" or (ord(char) >= 0x20 and not 0x7F <= ord(char) <= 0x9F)
        else " "
        for char in raw
    )
    safe = xml_escape(raw)
    return Paragraph(safe.replace("\n", "<br/>"), style)


def _scaled_pdf_image(
    data: bytes, max_width_mm: float, max_height_mm: float
) -> PdfImage | None:
    """Imagem JÁ validada preparada p/ o PDF; inválida -> None.

    Pré-condição: `data` passou por _validate_image_bytes no
    chamador (snapshot decodificado / logo carregada).

    Varredura 3 (snapshot de modelo denso / imagem patológica):
    embutir os bytes originais fazia o reportlab decodificar e
    re-encodar o PNG inteiro na resolução de origem — medido:
    PNG 4000x3000 de 4,2 MB (dentro do teto) levava ~12 s de CPU e
    gerava PDF de ~6 MB, segurando 1 dos 4 slots de geração. A
    imagem é exibida a no máximo 150 mm (snapshot) / 42 mm (logo):
    reduz p/ ~300 dpi desse tamanho, aplica a orientação EXIF
    (logo de celular saía deitada no PDF; a prévia do navegador
    aplica EXIF, o reportlab não), converte CMYK/alfa p/ RGB sobre
    branco e re-encoda JPEG — o reportlab embute JPEG direto, sem
    decodificar. O arquivo ORIGINAL no Storage não muda (logo
    continua servida como enviada); só a cópia do PDF é preparada.
    """
    magic = _image_format_from_magic(data)
    if magic is None:
        return None
    # ~300 dpi do maior lado exibido: snapshot 150 mm -> 1772 px,
    # logo 42 mm -> 496 px. Acima disso é pixel que o papel não vê.
    max_side_px = max(64, int(max(max_width_mm, max_height_mm) * 300 / 25.4))
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format != magic[0]:
                return None
            width, height = image.size
            if (
                width < 1
                or height < 1
                or width > _IMAGE_MAX_SIDE_PX
                or height > _IMAGE_MAX_SIDE_PX
                or width * height > _IMAGE_MAX_PIXELS
            ):
                return None
            prepared = ImageOps.exif_transpose(image)
            if prepared.mode in ("RGBA", "LA", "P"):
                rgba = prepared.convert("RGBA")
                background = Image.new("RGB", rgba.size, (255, 255, 255))
                background.paste(rgba, mask=rgba.split()[3])
                prepared = background
            elif prepared.mode != "RGB":
                prepared = prepared.convert("RGB")
            if max(prepared.size) > max_side_px:
                prepared.thumbnail(
                    (max_side_px, max_side_px), Image.LANCZOS
                )
            width, height = prepared.size
            buffer = io.BytesIO()
            prepared.save(buffer, format="JPEG", quality=88)
            jpeg_bytes = buffer.getvalue()
    except Exception:
        return None
    max_width = max_width_mm * mm
    max_height = max_height_mm * mm
    scale = min(max_width / width, max_height / height)
    return PdfImage(
        io.BytesIO(jpeg_bytes), width=width * scale, height=height * scale
    )


def _header_flowables(
    clinic: dict[str, Any],
    logo_bytes: bytes | None,
    styles: dict[str, ParagraphStyle],
) -> list[Any]:
    clinic_name = str(clinic.get("name") or "Clínica")
    cro = clinic.get("cro_responsavel")
    text_cell: list[Any] = [_p(clinic_name, styles["clinic"])]
    if cro:
        text_cell.append(
            _p(f"Responsável técnico — CRO {cro}", styles["clinic_sub"])
        )
    logo = (
        _scaled_pdf_image(logo_bytes, 42, 22)
        if logo_bytes is not None
        else None
    )
    if logo is not None:
        table = Table(
            [[logo, text_cell]],
            colWidths=[48 * mm, 122 * mm],
        )
        table.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ]
            )
        )
        header: list[Any] = [table]
    else:
        header = text_cell
    header.append(Spacer(1, 4 * mm))
    header.append(HRFlowable(width="100%", thickness=0.7, color=_TEAL))
    return header


def _legal_notice_flowable(styles: dict[str, ParagraphStyle]) -> Table:
    table = Table([[_p(LEGAL_NOTICE, styles["legal"])]], colWidths=[170 * mm])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), _BAND),
                ("BOX", (0, 0), (-1, -1), 0.5, _LINE),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                ("TOPPADDING", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    return table


def _patient_flowables(
    patient: dict[str, Any], styles: dict[str, ParagraphStyle]
) -> list[Any]:
    rows = [
        [
            _p("Paciente", styles["cell_bold"]),
            _p(patient.get("full_name") or "não informado", styles["cell"]),
        ],
        [
            _p("Data de nascimento", styles["cell_bold"]),
            _p(_format_date_br(patient.get("birth_date")), styles["cell"]),
        ],
    ]
    table = Table(rows, colWidths=[48 * mm, 122 * mm])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, -1), _BAND),
                ("BOX", (0, 0), (-1, -1), 0.5, _LINE),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, _LINE),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    return [table]


def _signature_flowables(
    left_label: str,
    left_name: str | None,
    right_label: str,
    right_name: str | None,
    styles: dict[str, ParagraphStyle],
) -> list[Any]:
    def cell(label: str, name: str | None) -> list[Any]:
        parts: list[Any] = [
            Spacer(1, 14 * mm),
            HRFlowable(width="92%", thickness=0.6, color=_INK),
            Spacer(1, 2 * mm),
            _p(label, styles["small"]),
        ]
        if name:
            parts.append(_p(name, styles["small"]))
        return parts

    table = Table(
        [[cell(left_label, left_name), cell(right_label, right_name)]],
        colWidths=[85 * mm, 85 * mm],
    )
    table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    return [table]


def _build_pdf(
    story: list[Any], document_id: str, pdf_title: str
) -> bytes:
    """Monta o PDF A4 com rodapé (id do documento + página)."""

    def footer(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(_MUTED)
        canvas.drawString(
            20 * mm, 12 * mm, f"Documento {document_id}"
        )
        canvas.drawRightString(
            A4[0] - 20 * mm, 12 * mm, f"Página {doc.page}"
        )
        canvas.restoreState()

    buffer = io.BytesIO()
    template = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        # Metadados genéricos: nunca nome de paciente no PDF info.
        title=pdf_title,
        author="DermaVoice 3D/4D",
    )
    template.build(story, onFirstPage=footer, onLaterPages=footer)
    data = buffer.getvalue()
    if not data.startswith(b"%PDF"):
        raise ValueError("PDF gerado inválido")
    return data


def _generate_tcle_pdf(
    *,
    document_id: str,
    clinic: dict[str, Any],
    patient: dict[str, Any],
    payload: TcleCreate,
    snapshot_bytes: bytes | None,
    logo_bytes: bytes | None,
    generation_date: date,
) -> bytes:
    styles = _styles()
    story: list[Any] = []
    story.extend(_header_flowables(clinic, logo_bytes, styles))
    story.append(
        _p(
            "Termo de Consentimento Livre e Esclarecido (TCLE)",
            styles["title"],
        )
    )
    story.append(_p(payload.procedure_title, styles["subtitle"]))
    story.extend(_patient_flowables(patient, styles))

    sections = (
        ("Procedimento proposto", payload.procedure_description),
        ("Benefícios esperados", payload.benefits),
        ("Riscos e possíveis complicações", payload.risks),
        ("Alternativas", payload.alternatives),
    )
    for heading, text in sections:
        story.append(_p(heading, styles["heading"]))
        story.append(_p(text, styles["body"]))

    if snapshot_bytes is not None:
        image = _scaled_pdf_image(snapshot_bytes, 150, 105)
        if image is None:
            # Snapshot foi pedido e validado: gerar o TCLE SEM a
            # imagem em silêncio deixaria o profissional crer que ela
            # consta do documento legal. Falha explícita (503 no
            # chamador) p/ retentar, nunca omissão silenciosa. (A
            # logo, ao contrário, tem fallback documentado sem logo.)
            raise ValueError("snapshot não pôde ser preparado p/ o PDF")
        story.append(_p("Imagem de apoio visual", styles["heading"]))
        image.hAlign = "CENTER"
        story.append(image)
        if payload.snapshot_caption:
            story.append(Spacer(1, 2 * mm))
            story.append(_p(payload.snapshot_caption, styles["small"]))

    story.append(_p("Declaração", styles["heading"]))
    story.append(
        _p(
            "Declaro que recebi explicações sobre o procedimento "
            "descrito neste termo, incluindo benefícios, riscos e "
            "alternativas, que tive oportunidade de fazer perguntas "
            "e que consinto livremente com a sua realização.",
            styles["body"],
        )
    )
    story.append(Spacer(1, 5 * mm))
    story.append(_legal_notice_flowable(styles))
    story.append(Spacer(1, 8 * mm))

    date_text = _date_extenso(generation_date)
    place_date = (
        f"{payload.location}, {date_text}."
        if payload.location
        else f"{date_text[0].upper()}{date_text[1:]}."
    )
    story.append(_p(place_date, styles["body_left"]))

    cro = payload.professional_cro or clinic.get("cro_responsavel")
    professional_label = "Profissional responsável"
    if cro:
        professional_label = f"Profissional responsável — CRO {cro}"
    story.extend(
        _signature_flowables(
            "Paciente",
            str(patient.get("full_name") or "") or None,
            professional_label,
            payload.professional_name,
            styles,
        )
    )
    return _build_pdf(story, document_id, "TCLE — DermaVoice 3D/4D")


def _generate_budget_pdf(
    *,
    document_id: str,
    clinic: dict[str, Any],
    patient: dict[str, Any],
    items: list[dict[str, Any]],
    subtotal: Decimal,
    discount_type: str | None,
    discount_value: Decimal | None,
    discount_amount: Decimal,
    total: Decimal,
    validity_days: int,
    valid_until: date,
    notes: str | None,
    logo_bytes: bytes | None,
    generation_date: date,
) -> bytes:
    styles = _styles()
    story: list[Any] = []
    story.extend(_header_flowables(clinic, logo_bytes, styles))
    story.append(_p("Orçamento de tratamento", styles["title"]))
    story.append(
        _p(
            f"Emitido em {_format_date_br(generation_date)}",
            styles["subtitle"],
        )
    )
    story.extend(_patient_flowables(patient, styles))
    story.append(_p("Itens", styles["heading"]))

    rows: list[list[Any]] = [
        [
            _p("Descrição", styles["cell_header"]),
            _p("Qtd.", styles["cell_header_right"]),
            _p("Valor unitário", styles["cell_header_right"]),
            _p("Total", styles["cell_header_right"]),
        ]
    ]
    for item in items:
        rows.append(
            [
                _p(item["description"], styles["cell"]),
                _p(str(item["quantity"]), styles["cell_right"]),
                _p(
                    _format_brl(Decimal(item["unit_price"])),
                    styles["cell_right"],
                ),
                _p(
                    _format_brl(Decimal(item["line_total"])),
                    styles["cell_right"],
                ),
            ]
        )
    items_table = Table(
        rows, colWidths=[82 * mm, 18 * mm, 35 * mm, 35 * mm],
        repeatRows=1,
    )
    items_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), _TEAL),
                ("BOX", (0, 0), (-1, -1), 0.5, _LINE),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, _LINE),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, _BAND]),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(items_table)
    story.append(Spacer(1, 4 * mm))

    if discount_type == "percent" and discount_value is not None:
        percent_text = _money_str(discount_value).replace(".", ",")
        discount_label = f"Desconto ({percent_text}%)"
    elif discount_type == "amount":
        discount_label = "Desconto"
    else:
        discount_label = "Desconto"
    totals_rows = [
        [
            _p("Subtotal", styles["cell"]),
            _p(_format_brl(subtotal), styles["cell_right"]),
        ],
        [
            _p(discount_label, styles["cell"]),
            _p(f"- {_format_brl(discount_amount)}", styles["cell_right"]),
        ],
        [
            _p("Total", styles["cell_bold"]),
            _p(_format_brl(total), styles["cell_right_bold"]),
        ],
    ]
    totals_table = Table(totals_rows, colWidths=[100 * mm, 70 * mm])
    totals_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 2), (-1, 2), _BAND),
                ("LINEABOVE", (0, 2), (-1, 2), 0.7, _TEAL),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(totals_table)
    story.append(Spacer(1, 5 * mm))
    story.append(
        _p(
            f"Validade: {validity_days} dias "
            f"(até {_format_date_br(valid_until)}).",
            styles["body_left"],
        )
    )
    if notes:
        story.append(_p("Observações", styles["heading"]))
        story.append(_p(notes, styles["body"]))
    story.append(Spacer(1, 5 * mm))
    story.append(_legal_notice_flowable(styles))

    cro = clinic.get("cro_responsavel")
    professional_label = "Profissional responsável"
    if cro:
        professional_label = f"Profissional responsável — CRO {cro}"
    story.extend(
        _signature_flowables(
            professional_label,
            str(clinic.get("name") or "") or None,
            "Paciente (ciência)",
            str(patient.get("full_name") or "") or None,
            styles,
        )
    )
    return _build_pdf(
        story, document_id, "Orçamento — DermaVoice 3D/4D"
    )


# ---------------------------------------------------------------------------
# Serviços de criação (reutilizáveis: HTTP e tool de voz)
# ---------------------------------------------------------------------------
def _persist_document(
    *,
    client: Any,
    clinic_id: UUID,
    user_id: str,
    table: str,
    row_payload: dict[str, Any],
    storage_path: str,
    pdf_bytes: bytes,
    action: str,
    resource_type: str,
) -> dict[str, Any]:
    """Upload -> insert -> audit, com compensação em cada falha."""
    # Varredura nº 5 (defesa em profundidade): o gate de somente
    # leitura é reconferido no ato de persistir — cobre suspensão
    # durante a geração do PDF e qualquer chamador futuro de
    # create_tcle_record/create_budget_record que esqueça o gate
    # (a tool de voz generate_budget já gateia antes).
    subscription.require_writable(client, clinic_id)
    document_id = str(row_payload["id"])
    _storage_upload(
        client, _DOCS_BUCKET, storage_path, pdf_bytes, "application/pdf"
    )
    try:
        row = _insert_row(client, table, row_payload)
    except HTTPException:
        _storage_remove_best_effort(
            client, _DOCS_BUCKET, storage_path, clinic_id
        )
        raise
    try:
        _audit(clinic_id, user_id, action, resource_type, document_id)
    except HTTPException:
        _delete_row_best_effort(client, table, document_id, clinic_id)
        _storage_remove_best_effort(
            client, _DOCS_BUCKET, storage_path, clinic_id
        )
        raise
    return row


def create_tcle_record(
    client: Any,
    clinic_id: UUID,
    user_id: str,
    payload: TcleCreate,
    clinic: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Cria o TCLE (PDF + Storage + linha + audit).

    Pré-condição: pertinência/papel já verificados pelo chamador
    (endpoint HTTP, que passa a linha da clínica já buscada p/ não
    repetir a query). Levanta HTTPException nos erros do contrato.
    """
    if clinic is None:
        clinic = fetch_row(
            client, "clinics", _CLINIC_COLUMNS, id=str(clinic_id)
        )
        if clinic is None:
            raise _not_found()
    patient, _session = _validate_patient_session(
        client, clinic_id, payload.patient_id, payload.session_id
    )
    document_id = str(uuid.uuid4())
    storage_path = _document_storage_path(
        clinic_id, payload.session_id, document_id
    )
    # Decodificação do snapshot + logo + PDF sob o semáforo de
    # geração (CPU/RAM limitados sob concorrência).
    with _document_slot(user_id):
        snapshot_bytes: bytes | None = None
        if payload.snapshot_base64 is not None:
            snapshot_bytes = _decode_image_base64(
                payload.snapshot_base64, _SNAPSHOT_MAX_BYTES
            )[0]
        try:
            pdf_bytes = _generate_tcle_pdf(
                document_id=document_id,
                clinic=clinic,
                patient=patient,
                payload=payload,
                snapshot_bytes=snapshot_bytes,
                logo_bytes=_load_clinic_logo(client, clinic, clinic_id),
                generation_date=_today_fortaleza(),
            )
        except HTTPException:
            raise
        except Exception as exc:
            logger.error(
                "documents_tcle_pdf_failed clinic_id=%s error=%s",
                str(clinic_id),
                type(exc).__name__,
            )
            raise _unavailable("Falha ao gerar o documento.") from None
    row = _persist_document(
        client=client,
        clinic_id=clinic_id,
        user_id=user_id,
        table="consent_documents",
        row_payload={
            "id": document_id,
            "clinic_id": str(clinic_id),
            "patient_id": str(payload.patient_id),
            "session_id": (
                str(payload.session_id) if payload.session_id else None
            ),
            "storage_path": storage_path,
        },
        storage_path=storage_path,
        pdf_bytes=pdf_bytes,
        action="document.tcle.create",
        resource_type="consent_documents",
    )
    return {
        "id": str(row.get("id") or document_id),
        "clinic_id": str(clinic_id),
        "patient_id": str(payload.patient_id),
        "session_id": (
            str(payload.session_id) if payload.session_id else None
        ),
        "document_type": "tcle",
        "storage_path": storage_path,
        "created_at": row.get("created_at"),
        "download_url": (
            f"/clinics/{clinic_id}/documents/{document_id}/download"
        ),
    }


def _calculate_budget(
    payload: BudgetCreate,
) -> tuple[list[dict[str, Any]], Decimal, Decimal | None, Decimal, Decimal]:
    """Itens normalizados + subtotal/desconto/total (Decimal).

    Erros de faixa do desconto -> 422 (percent 0..100; amount
    0..subtotal). O pareamento tipo/valor já é do schema.
    """
    items: list[dict[str, Any]] = []
    subtotal = Decimal("0.00")
    for item in payload.items:
        unit_price = _money(item.unit_price)
        line_total = _money(unit_price * item.quantity)
        subtotal += line_total
        items.append(
            {
                "description": item.description,
                "quantity": item.quantity,
                "unit_price": _money_str(unit_price),
                "line_total": _money_str(line_total),
            }
        )
    subtotal = _money(subtotal)

    discount_value: Decimal | None = None
    discount_amount = Decimal("0.00")
    if payload.discount_type is not None:
        assert payload.discount_value is not None  # schema garante
        raw_value = payload.discount_value
        if payload.discount_type == "percent":
            if raw_value < 0 or raw_value > 100:
                raise _http(
                    422,
                    "Desconto percentual deve estar entre 0 e 100.",
                )
            discount_value = _money(raw_value)
            discount_amount = _money(subtotal * discount_value / 100)
        else:  # amount
            if raw_value < 0 or raw_value > subtotal:
                raise _http(
                    422,
                    "Desconto em valor não pode superar o subtotal.",
                )
            discount_value = _money(raw_value)
            discount_amount = min(discount_value, subtotal)
    total = _money(subtotal - discount_amount)
    return items, subtotal, discount_value, discount_amount, total


def _budget_response(
    row: dict[str, Any], clinic_id: UUID
) -> dict[str, Any]:
    """Linha de treatment_budgets -> contrato da API (dinheiro string)."""
    try:
        raw_items = row.get("items")
        if not isinstance(raw_items, list):
            raise ValueError("items inválido")
        items = []
        for item in raw_items:
            if not isinstance(item, dict):
                raise ValueError("item inválido")
            items.append(
                {
                    "description": str(item["description"]),
                    "quantity": int(item["quantity"]),
                    "unit_price": _money_str(
                        _decimal_from_db(item["unit_price"])
                    ),
                    "line_total": _money_str(
                        _decimal_from_db(item["line_total"])
                    ),
                }
            )
        discount_value = row.get("discount_value")
        valid_until = _parse_date(row.get("valid_until"))
        if valid_until is None:
            raise ValueError("valid_until inválido")
        budget_id = str(row["id"])
        return {
            "id": budget_id,
            "clinic_id": str(row.get("clinic_id") or clinic_id),
            "patient_id": (
                str(row["patient_id"]) if row.get("patient_id") else None
            ),
            "session_id": (
                str(row["session_id"]) if row.get("session_id") else None
            ),
            "items": items,
            "subtotal": _money_str(_decimal_from_db(row["subtotal"])),
            "discount_type": row.get("discount_type"),
            "discount_value": (
                _money_str(_decimal_from_db(discount_value))
                if discount_value is not None
                else None
            ),
            "discount_amount": _money_str(
                _decimal_from_db(row["discount_amount"])
            ),
            "total": _money_str(_decimal_from_db(row["total"])),
            "currency": "BRL",
            "validity_days": int(row["validity_days"]),
            "valid_until": valid_until.isoformat(),
            "storage_path": row.get("storage_path"),
            "created_at": row.get("created_at"),
            "download_url": (
                f"/clinics/{clinic_id}/budgets/{budget_id}/download"
            ),
        }
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise _unavailable("Falha ao ler o orçamento.") from exc


def create_budget_record(
    client: Any,
    clinic_id: UUID,
    user_id: str,
    payload: BudgetCreate,
    clinic: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Cria o orçamento (cálculo + PDF + Storage + linha + audit).

    Reutilizado pelo endpoint HTTP e pela tool de voz
    ``generate_budget``. Pré-condição: pertinência/papel de escrita
    já verificados pelo chamador (o HTTP passa a clínica já
    buscada). Levanta HTTPException nos erros do contrato
    (404/409/422/503).
    """
    if clinic is None:
        clinic = fetch_row(
            client, "clinics", _CLINIC_COLUMNS, id=str(clinic_id)
        )
        if clinic is None:
            raise _not_found()
    patient, _session = _validate_patient_session(
        client, clinic_id, payload.patient_id, payload.session_id
    )
    items, subtotal, discount_value, discount_amount, total = (
        _calculate_budget(payload)
    )
    generation_date = _today_fortaleza()
    valid_until = generation_date + timedelta(days=payload.validity_days)
    document_id = str(uuid.uuid4())
    storage_path = _document_storage_path(
        clinic_id, payload.session_id, document_id
    )
    with _document_slot(user_id):
        try:
            pdf_bytes = _generate_budget_pdf(
                document_id=document_id,
                clinic=clinic,
                patient=patient,
                items=items,
                subtotal=subtotal,
                discount_type=payload.discount_type,
                discount_value=discount_value,
                discount_amount=discount_amount,
                total=total,
                validity_days=payload.validity_days,
                valid_until=valid_until,
                notes=payload.notes,
                logo_bytes=_load_clinic_logo(client, clinic, clinic_id),
                generation_date=generation_date,
            )
        except HTTPException:
            raise
        except Exception as exc:
            logger.error(
                "documents_budget_pdf_failed clinic_id=%s error=%s",
                str(clinic_id),
                type(exc).__name__,
            )
            raise _unavailable("Falha ao gerar o documento.") from None
    row = _persist_document(
        client=client,
        clinic_id=clinic_id,
        user_id=user_id,
        table="treatment_budgets",
        row_payload={
            "id": document_id,
            "clinic_id": str(clinic_id),
            "patient_id": str(payload.patient_id),
            "session_id": (
                str(payload.session_id) if payload.session_id else None
            ),
            "items": items,
            # Numeric via string: o PostgREST grava o decimal exato,
            # sem passar por float JSON.
            "subtotal": _money_str(subtotal),
            "discount_type": payload.discount_type,
            "discount_value": (
                _money_str(discount_value)
                if discount_value is not None
                else None
            ),
            "discount_amount": _money_str(discount_amount),
            "total": _money_str(total),
            "validity_days": payload.validity_days,
            "valid_until": valid_until.isoformat(),
            "storage_path": storage_path,
            "created_by": user_id,
        },
        storage_path=storage_path,
        pdf_bytes=pdf_bytes,
        action="budget.create",
        resource_type="treatment_budgets",
    )
    # Resposta a partir dos valores calculados (não relê numeric do
    # banco): garante dinheiro string exato mesmo se o PostgREST
    # devolver number.
    return _budget_response(
        {
            **row,
            "id": document_id,
            "clinic_id": str(clinic_id),
            "patient_id": str(payload.patient_id),
            "session_id": (
                str(payload.session_id) if payload.session_id else None
            ),
            "items": items,
            "subtotal": _money_str(subtotal),
            "discount_type": payload.discount_type,
            "discount_value": (
                _money_str(discount_value)
                if discount_value is not None
                else None
            ),
            "discount_amount": _money_str(discount_amount),
            "total": _money_str(total),
            "validity_days": payload.validity_days,
            "valid_until": valid_until.isoformat(),
            "storage_path": storage_path,
        },
        clinic_id,
    )


# ---------------------------------------------------------------------------
# Endpoints: documentos (TCLE)
# ---------------------------------------------------------------------------
@router.post(
    "/clinics/{clinic_id}/documents/tcle",
    status_code=status.HTTP_201_CREATED,
)
def create_tcle(
    clinic_id: UUID,
    body: TcleCreate,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    client = service()
    clinic = _require_clinic(client, clinic_id, user_id, _WRITE_ROLES, write=True)
    return create_tcle_record(client, clinic_id, user_id, body, clinic)


def _list_rows(
    client: Any,
    table: str,
    columns: str,
    clinic_id: UUID,
    limit: int,
    offset: int,
) -> tuple[list[dict[str, Any]], int]:
    try:
        result = (
            client.table(table)
            .select(columns, count="exact")
            .eq("clinic_id", str(clinic_id))
            # id como desempate: created_at igual entre linhas
            # tornava a paginação instável (duplicar/pular itens).
            .order("created_at", desc=True)
            .order("id", desc=True)
            .range(offset, offset + limit - 1)
            .execute()
        )
    except Exception as exc:
        raise _unavailable("Falha ao listar documentos.") from exc
    rows = getattr(result, "data", None) or []
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) for row in rows
    ):
        raise _unavailable("Falha ao listar documentos.")
    total = getattr(result, "count", None)
    return rows, int(total) if total is not None else len(rows)


@router.get("/clinics/{clinic_id}/documents")
def list_documents(
    clinic_id: UUID,
    response: Response,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=10000),
    user_id: str = Depends(get_current_user),
) -> list[dict[str, Any]]:
    client = service()
    _require_clinic(client, clinic_id, user_id, fetch_clinic=False)
    rows, total = _list_rows(
        client,
        "consent_documents",
        "id,clinic_id,patient_id,session_id,storage_path,"
        "signed_at,created_at",
        clinic_id,
        limit,
        offset,
    )
    response.headers["X-Total-Count"] = str(total)
    return [
        {
            "id": str(row.get("id")),
            "clinic_id": str(row.get("clinic_id") or clinic_id),
            "patient_id": (
                str(row["patient_id"]) if row.get("patient_id") else None
            ),
            "session_id": (
                str(row["session_id"]) if row.get("session_id") else None
            ),
            "storage_path": row.get("storage_path"),
            "signed_at": row.get("signed_at"),
            "created_at": row.get("created_at"),
        }
        for row in rows
    ]


def _download_pdf(
    *,
    client: Any,
    clinic_id: UUID,
    user_id: str,
    table: str,
    document_id: UUID,
    filename_prefix: str,
    action: str,
    resource_type: str,
) -> Response:
    """Download autenticado: bytes -> audit -> entrega (nunca sem audit)."""
    _require_clinic(client, clinic_id, user_id, fetch_clinic=False)
    row = fetch_row(
        client,
        table,
        "id,clinic_id,storage_path",
        id=str(document_id),
        clinic_id=str(clinic_id),
    )
    if row is None:
        raise _not_found()
    storage_path = row.get("storage_path")
    if (
        not isinstance(storage_path, str)
        or not storage_path.startswith(f"{clinic_id}/")
        or ".." in storage_path.split("/")
        or not storage_path.endswith(".pdf")
    ):
        # Path corrompido no banco: nunca baixar fora do prefixo da
        # clínica nem confiar em path arbitrário.
        raise _unavailable("Falha ao baixar o documento.")
    pdf_bytes = _storage_download(
        client, _DOCS_BUCKET, storage_path, _PDF_DOWNLOAD_MAX_BYTES
    )
    if not pdf_bytes.startswith(b"%PDF"):
        raise _unavailable("Falha ao baixar o documento.")
    # Audit ANTES de entregar; se falhar, os bytes são descartados.
    _audit(clinic_id, user_id, action, resource_type, str(document_id))
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            # Filename só com o id: nunca nome de paciente (LGPD).
            "Content-Disposition": (
                f'attachment; filename="{filename_prefix}-{document_id}.pdf"'
            ),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/clinics/{clinic_id}/documents/{document_id}/download")
def download_document(
    request: Request,
    clinic_id: UUID,
    document_id: UUID,
    user_id: str = Depends(get_current_user),
) -> Response:
    if request.method == "HEAD":
        raise _http(405, "Método não permitido.")
    return _download_pdf(
        client=service(),
        clinic_id=clinic_id,
        user_id=user_id,
        table="consent_documents",
        document_id=document_id,
        filename_prefix="tcle",
        action="document.download",
        resource_type="consent_documents",
    )


# ---------------------------------------------------------------------------
# Endpoints: orçamentos
# ---------------------------------------------------------------------------
@router.post(
    "/clinics/{clinic_id}/budgets",
    status_code=status.HTTP_201_CREATED,
)
def create_budget(
    clinic_id: UUID,
    body: BudgetCreate,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    client = service()
    clinic = _require_clinic(client, clinic_id, user_id, _WRITE_ROLES, write=True)
    return create_budget_record(client, clinic_id, user_id, body, clinic)


@router.get("/clinics/{clinic_id}/budgets")
def list_budgets(
    clinic_id: UUID,
    response: Response,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=10000),
    user_id: str = Depends(get_current_user),
) -> list[dict[str, Any]]:
    client = service()
    _require_clinic(client, clinic_id, user_id, fetch_clinic=False)
    rows, total = _list_rows(
        client,
        "treatment_budgets",
        "id,clinic_id,patient_id,session_id,items,subtotal,"
        "discount_type,discount_value,discount_amount,total,"
        "validity_days,valid_until,storage_path,created_at",
        clinic_id,
        limit,
        offset,
    )
    response.headers["X-Total-Count"] = str(total)
    return [_budget_response(row, clinic_id) for row in rows]


@router.get("/clinics/{clinic_id}/budgets/{budget_id}/download")
def download_budget(
    request: Request,
    clinic_id: UUID,
    budget_id: UUID,
    user_id: str = Depends(get_current_user),
) -> Response:
    if request.method == "HEAD":
        raise _http(405, "Método não permitido.")
    return _download_pdf(
        client=service(),
        clinic_id=clinic_id,
        user_id=user_id,
        table="treatment_budgets",
        document_id=budget_id,
        filename_prefix="orcamento",
        action="budget.download",
        resource_type="treatment_budgets",
    )


# ---------------------------------------------------------------------------
# Endpoints: logo da clínica (bucket clinic-assets)
# ---------------------------------------------------------------------------
def _expected_logo_paths(clinic_id: UUID) -> tuple[str, str]:
    return f"{clinic_id}/logo.png", f"{clinic_id}/logo.jpg"


@router.post("/clinics/{clinic_id}/logo")
def update_clinic_logo(
    clinic_id: UUID,
    body: ClinicLogoUpdate,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    client = service()
    _require_clinic(
        client, clinic_id, user_id, _LOGO_ROLES, fetch_clinic=False,
        write=True,
    )
    # Lock por clínica cobre leitura do path antigo -> upload ->
    # update -> remoção do antigo: sem ele, uploads concorrentes
    # (png x jpg) podiam deixar o path apontando p/ objeto apagado.
    with _clinic_logo_lock(clinic_id):
        clinic = fetch_row(
            client, "clinics", _CLINIC_COLUMNS, id=str(clinic_id)
        )
        if clinic is None:
            raise _not_found()
        with _document_slot(user_id):
            data, _fmt, mime, extension, _w, _h = _decode_image_base64(
                body.image_base64, _LOGO_MAX_BYTES
            )
        new_path = f"{clinic_id}/logo.{extension}"
        old_path = clinic.get("logo_storage_path")
        # Audit ANTES da mutação (precedente do DELETE de clínica):
        # se a auditoria falhar, nada muda — nunca logo trocada sem
        # trilha. Se o Storage/banco falhar depois, a linha fica
        # como registro da tentativa.
        _audit(
            clinic_id, user_id, "clinic.logo.update", "clinics",
            str(clinic_id),
        )
        _storage_upload(
            client, _ASSETS_BUCKET, new_path, data, mime, upsert=True
        )
        try:
            result = (
                client.table("clinics")
                .update({"logo_storage_path": new_path})
                .eq("id", str(clinic_id))
                .execute()
            )
        except Exception as exc:
            if old_path != new_path:
                _storage_remove_best_effort(
                    client, _ASSETS_BUCKET, new_path, clinic_id
                )
            raise _unavailable("Falha ao salvar a logo.") from exc
        if not (getattr(result, "data", None) or []):
            if old_path != new_path:
                _storage_remove_best_effort(
                    client, _ASSETS_BUCKET, new_path, clinic_id
                )
            raise _unavailable("Falha ao salvar a logo.")
        # Troca de formato: remove o objeto antigo (best-effort;
        # órfão no bucket privado é o mal menor).
        if (
            isinstance(old_path, str)
            and old_path in _expected_logo_paths(clinic_id)
            and old_path != new_path
        ):
            _storage_remove_best_effort(
                client, _ASSETS_BUCKET, old_path, clinic_id
            )
        return {"clinic_id": str(clinic_id), "logo_storage_path": new_path}


@router.get("/clinics/{clinic_id}/logo")
def get_clinic_logo(
    request: Request,
    clinic_id: UUID,
    user_id: str = Depends(get_current_user),
) -> Response:
    if request.method == "HEAD":
        raise _http(405, "Método não permitido.")
    client = service()
    clinic = _require_clinic(client, clinic_id, user_id)
    assert clinic is not None
    path = clinic.get("logo_storage_path")
    if not path:
        raise _not_found()
    if path not in _expected_logo_paths(clinic_id):
        raise _unavailable("Falha ao baixar a logo.")
    data = _storage_download(
        client, _ASSETS_BUCKET, path, _LOGO_MAX_BYTES
    )
    try:
        with _document_slot(user_id):
            _fmt, mime, extension, _w, _h = _validate_image_bytes(
                data, _LOGO_MAX_BYTES
            )
    except HTTPException as exc:
        if exc.status_code == 503:
            raise
        raise _unavailable("Falha ao baixar a logo.") from None
    if not path.endswith(f".{extension}"):
        raise _unavailable("Falha ao baixar a logo.")
    return Response(
        content=data,
        media_type=mime,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/clinics/{clinic_id}/logo")
def delete_clinic_logo(
    clinic_id: UUID,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    client = service()
    _require_clinic(
        client, clinic_id, user_id, _LOGO_ROLES, fetch_clinic=False,
        write=True,
    )
    with _clinic_logo_lock(clinic_id):
        clinic = fetch_row(
            client, "clinics", _CLINIC_COLUMNS, id=str(clinic_id)
        )
        if clinic is None:
            raise _not_found()
        path = clinic.get("logo_storage_path")
        if not path:
            # Idempotente: sem logo também é 200 (sem mutação/audit).
            return {"deleted": True}
        # Audit antes da mutação, como no update/delete de clínica.
        _audit(
            clinic_id, user_id, "clinic.logo.delete", "clinics",
            str(clinic_id),
        )
        try:
            result = (
                client.table("clinics")
                .update({"logo_storage_path": None})
                .eq("id", str(clinic_id))
                .execute()
            )
        except Exception as exc:
            raise _unavailable("Falha ao apagar a logo.") from exc
        if not (getattr(result, "data", None) or []):
            raise _unavailable("Falha ao apagar a logo.")
        if isinstance(path, str) and path in _expected_logo_paths(clinic_id):
            _storage_remove_best_effort(
                client, _ASSETS_BUCKET, path, clinic_id
            )
        return {"deleted": True}
