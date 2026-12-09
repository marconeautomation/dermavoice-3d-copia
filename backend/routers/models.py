"""DermaVoice 3D/4D — importação de modelos 3D reais do paciente.

Contrato (o frontend depende exatamente disto):

- POST   /clinics/{clinic_id}/models?kind=dental_arch|face|other
         &filename=<nome>[&patient_id=<uuid>][&session_id=<uuid>]
         com o CORPO BRUTO do arquivo (sem multipart — não há
         python-multipart no projeto e nenhuma dependência nova foi
         adicionada). 201 com {id, clinic_id, patient_id, session_id,
         kind, format, display_name, size_bytes, created_at,
         download_url}.
- GET    /clinics/{clinic_id}/models?limit&offset[&patient_id]
         lista do mesmo formato + header X-Total-Count; cada item
         traz também ``patient_anonymized`` (bool) p/ a UI
         desabilitar a exibição de modelo de paciente anonimizado
         (os metadados continuam listados; remover continua
         possível p/ owner/admin).
- GET    /clinics/{clinic_id}/models/{model_id}/download (bytes;
         HEAD -> 405, como nos documentos da Parte 4).
- DELETE /clinics/{clinic_id}/models/{model_id} -> {deleted: true}.

Regras que este módulo garante:

- Formatos stl/ply/glb/obj, teto de 30 MiB (31457280 bytes) por
  arquivo: corpo vazio -> 422, acima do teto -> 413. A validação é
  pelo CONTEÚDO, nunca pelo content-type declarado nem só pela
  extensão — e é ESTRUTURAL, não só de assinatura (varredura nº 3):
  GLB exige chunks íntegros, JSON parseável com asset 2.x, buffers/
  bufferViews/accessors consistentes entre si e com o chunk BIN,
  nenhum URI externo (buffer/imagem só embutidos ou data: — o
  GLTFLoader buscaria URI externo no navegador) e teto de bytes
  decodificados declarados (draco/meshopt não expandem sem limite);
  STL binário exige 84 + 50*n == tamanho com n > 0, STL ASCII exige
  solid/facet/vertex finitos/endsolid; PLY exige header ≤ 64 KiB
  com element vertex > 0 (com x/y/z) e contagens declaradas que
  cabem no corpo (vértice declarado sem byte correspondente não
  vira alocação gigante no PLYLoader); OBJ exige texto UTF-8 sem
  NUL, linhas ≤ 64 KiB, vértices finitos e faces referenciando só
  vértices já definidos. A extensão do filename tem que bater com
  o formato detectado, senão 422. A validação roda em threadpool
  (nunca no event loop: 30 MiB de OBJ/PLY travaria a voz).
- ``filename`` é sanitizado (basename, sem path nem caracteres de
  controle, teto de 120 caracteres preservando a extensão) e vira
  só o ``display_name``. O path no Storage usa só UUIDs:
  ``{clinic_id}/{session_id|sem-sessao}/{model_id}.{ext}`` no bucket
  privado ``patient-models`` (delta SQL 019). Nenhuma string do
  cliente entra no path e o download usa filename ``model-{id}.{ext}``
  (nunca o nome original, que pode conter nome de paciente).
- Papel relido SEM o cache de 120 s em todas as rotas (padrão
  documentos): upload owner/admin/professional; delete só
  owner/admin; listar/baixar qualquer membro (assistant incluído).
  Não-membro, clínica inexistente e modelo de outra clínica = mesmo
  404 genérico (A3, sem oráculo); membro sem papel = 403.
- Paciente opcional: da mesma clínica (senão 404) e não anonimizado
  (409). Sessão opcional: da mesma clínica (404); paciente+sessão
  exige sessão do paciente (422); só sessão deriva o patient_id da
  sessão (e o paciente derivado também não pode estar anonimizado).
- Paciente anonimizado DEPOIS do upload (rosto/arcada é dado
  biométrico): o download é bloqueado com 409 p/ qualquer kind
  quando o paciente vinculado — direto (patient_id) OU o paciente
  da sessão vinculada — estiver anonimizado (deleted_at não nulo).
  O bloqueio vem DEPOIS da checagem de pertinência: não-membro
  continua no 404 genérico, sem oráculo. Pertinência e bloqueio
  são RECONFERIDOS depois de baixar/validar os bytes e antes de
  auditar/entregar (varredura nº 4): anonimizar ou revogar o
  membro DURANTE o download do Storage (segundos p/ 30 MiB) não
  pode resultar em entrega — a janela residual é só entre a
  reconferência e os bytes saírem, sem lock que a feche. A
  listagem mantém os
  metadados com ``patient_anonymized`` e o DELETE owner/admin
  continua funcionando (é assim que o modelo é removido de vez).
  Falha ao consultar paciente/sessão = 503 (fail closed: nunca
  entregar sem conseguir verificar).
- Auditoria só com IDs (model.upload/model.download/model.delete,
  resource_type patient_models); download auditado ANTES de entregar
  os bytes; Cache-Control private no-store + nosniff. Compensação
  upload -> insert -> audit como nos documentos: insert falhou,
  remove o objeto; audit falhou, remove linha + objeto (503) — a
  retentativa não duplica nem deixa modelo sem trilha. Delete
  audita ANTES de apagar a linha e remove o objeto best-effort
  (log só com IDs).
- Limites: no máximo 100 modelos por clínica (409 ao exceder;
  contagem reconferida sob lock no insert e, desde o delta 021,
  também por trigger com trava consultiva no banco — o lock em
  memória é só por processo e INSERT direto via PostgREST não o
  via) e semáforo de 2 uploads simultâneos por processo
  (saturação -> 503 imediato), adquirido ANTES de ler o corpo p/
  limitar a memória com corpos de até 30 MiB. O corpo é lido em
  streaming com teto e prazo total (chunked sem Content-Length
  para no teto; cliente que goteja não segura o slot p/ sempre).
  Download tem semáforo próprio (4/processo): sem ele, dezenas de
  downloads de 30 MiB em threads somavam GBs de memória. O
  download confere tamanho e SHA-256 (``content_sha256``, delta
  021) contra a linha: objeto trocado/corrompido no bucket — mesmo
  formato e mesmo tamanho — não é entregue.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import struct
import threading
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from starlette.concurrency import run_in_threadpool

from deps import get_current_user
from routers.common import fetch_row, require_membership_or_404_fresh, service
from utils.audit import log_action

router = APIRouter(tags=["models"])

logger = logging.getLogger("dermavoice.models")

_BUCKET = "patient-models"
_WRITE_ROLES = ("owner", "admin", "professional")
_DELETE_ROLES = ("owner", "admin")
_KINDS = ("dental_arch", "face", "other")

# Teto do arquivo: 30 MiB. O middleware de main.py abre exceção de
# corpo até 32 MiB SÓ p/ esta rota; o teto que vale é este.
_MAX_MODEL_BYTES = 30 * 1024 * 1024  # 31457280
_MAX_MODELS_PER_CLINIC = 100
_DISPLAY_NAME_MAX_CHARS = 120

_MIME_BY_FORMAT = {
    "stl": "model/stl",
    "ply": "model/ply",
    "glb": "model/gltf-binary",
    "obj": "model/obj",
}

# 2 uploads simultâneos/processo: cada corpo pode ter 30 MiB em
# memória (mais a cópia no upload ao Storage). Saturação = 503
# imediato (padrão do semáforo de documentos/RAG), nunca enfileirar
# corpos grandes no threadpool.
_UPLOAD_SEMAPHORE = threading.BoundedSemaphore(2)
# Downloads simultâneos/processo: cada um carrega até 30 MiB do
# Storage + revalidação de conteúdo. Sem teto, o threadpool (40
# threads) permitia ~40 x 30 MiB residentes por um membro qualquer
# (assistant incluído) — o rate limit de escrita (120/min/IP) limita
# a taxa, não a concorrência. Saturação = 503 imediato.
_DOWNLOAD_SEMAPHORE = threading.BoundedSemaphore(4)
# Prazo total p/ receber o corpo do upload: 30 MiB a ~1 Mbit/s levam
# ~240 s; 300 s cobre conexão lenta legítima e impede slowloris
# segurando um dos 2 slots de upload indefinidamente.
_UPLOAD_BODY_TIMEOUT_SECONDS = 300.0
# Tetos estruturais da validação de conteúdo (varredura nº 3).
_GLB_JSON_MAX_BYTES = 16 * 1024 * 1024
_GLB_DECODED_MAX_BYTES = 256 * 1024 * 1024
_PLY_HEADER_MAX_BYTES = 64 * 1024
_OBJ_LINE_MAX_CHARS = 64 * 1024
# Serializa contagem-do-teto + insert + audit: sem ele, dois uploads
# concorrentes com 99 modelos passavam os dois na contagem e a
# clínica terminava com 101. O upload ao Storage fica FORA do lock
# (rede lenta não serializa); se o teto estourar na reconferência, o
# objeto recém-enviado é removido (compensação) e a resposta é 409.
_QUOTA_LOCK = threading.Lock()


def _http(status_code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail=detail)


def _not_found() -> HTTPException:
    # Genérico e idêntico p/ não-membro, clínica/paciente/sessão/
    # modelo inexistente ou de outra clínica (A3, sem oráculo).
    return _http(status.HTTP_404_NOT_FOUND, "Recurso não encontrado.")


def _unavailable(detail: str) -> HTTPException:
    return _http(status.HTTP_503_SERVICE_UNAVAILABLE, detail)


@contextmanager
def _upload_slot():
    """Slot de upload; saturação -> 503 (antes de ler o corpo)."""
    if not _UPLOAD_SEMAPHORE.acquire(blocking=False):
        raise _unavailable(
            "Envio de modelos temporariamente sobrecarregado. "
            "Tente novamente."
        )
    try:
        yield
    finally:
        _UPLOAD_SEMAPHORE.release()


@contextmanager
def _download_slot():
    """Slot de download; saturação -> 503 (antes de ler do Storage)."""
    if not _DOWNLOAD_SEMAPHORE.acquire(blocking=False):
        raise _unavailable(
            "Download de modelos temporariamente sobrecarregado. "
            "Tente novamente."
        )
    try:
        yield
    finally:
        _DOWNLOAD_SEMAPHORE.release()


# ---------------------------------------------------------------------------
# Filename -> display_name + extensão
# ---------------------------------------------------------------------------
def _sanitize_filename(filename: str) -> tuple[str, str]:
    """(display_name, extensão minúscula) a partir do filename bruto.

    Basename (``/`` e ``\\`` são separadores), caracteres de controle
    removidos, espaços/pontos das bordas aparados e teto de 120
    caracteres preservando a extensão. Sem nome ou sem extensão
    conhecida -> 422. O display_name nunca vira path nem header.
    """
    invalid = _http(
        422,
        "Nome de arquivo inválido: envie um arquivo .stl, .ply, "
        ".glb ou .obj.",
    )
    base = filename.replace("\\", "/").rsplit("/", 1)[-1]
    # Remove controles C0/C1 e formatação Unicode (categoria Cf:
    # bidi U+202A–202E/U+2066–2069, zero-width, BOM) — display_name
    # com override bidi inverte visualmente o nome na tela e pode
    # disfarçar a extensão real do arquivo.
    base = "".join(
        char
        for char in base
        if ord(char) >= 32
        and not 127 <= ord(char) <= 159
        and unicodedata.category(char) != "Cf"
    )
    base = base.strip().strip(".").strip()
    stem, dot, extension = base.rpartition(".")
    stem = stem.strip().strip(".").strip()
    extension_lower = extension.strip().lower()
    if not dot or not stem or extension_lower not in _MIME_BY_FORMAT:
        raise invalid
    display_name = f"{stem}.{extension.strip()}"
    if len(display_name) > _DISPLAY_NAME_MAX_CHARS:
        keep = _DISPLAY_NAME_MAX_CHARS - len(extension.strip()) - 1
        stem = stem[:keep].rstrip().rstrip(".").rstrip()
        if not stem:
            raise invalid
        display_name = f"{stem}.{extension.strip()}"
    return display_name, extension_lower


# ---------------------------------------------------------------------------
# Validação por conteúdo (nunca confiar em extensão/content-type)
# ---------------------------------------------------------------------------
def _is_int(value: Any) -> bool:
    """int de verdade (bool é subclasse de int e não conta)."""
    return type(value) is int


_GLB_COMPONENT_SIZES = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
_GLB_TYPE_COMPONENTS = {
    "SCALAR": 1,
    "VEC2": 2,
    "VEC3": 3,
    "VEC4": 4,
    "MAT2": 4,
    "MAT3": 9,
    "MAT4": 16,
}


def _glb_data_uri_capacity(uri: str) -> int | None:
    """Bytes que um data: URI base64 comporta, ou None se não for um.

    Só data: URI é aceito em buffer/imagem: URI externo (http ou
    relativo) faria o GLTFLoader buscar rede a partir do navegador
    do profissional ao abrir o modelo — e um GLB de scanner é
    sempre autocontido. A capacidade é o teto do base64 decodificado.
    """
    if not uri.startswith("data:"):
        return None
    comma = uri.find(",")
    if comma < 0 or not uri[:comma].endswith(";base64"):
        return None
    payload = uri[comma + 1 :]
    return (len(payload) * 3) // 4 + 3


def _is_glb(data: bytes) -> bool:
    """GLB estrutural: chunks íntegros + JSON consistente com o BIN.

    Além de magic/versão/comprimento (assinatura), valida o que o
    GLTFLoader vai confiar: chunk JSON primeiro e parseável (asset
    2.x), chunk BIN no máximo um e em segundo, buffers cabendo no
    BIN/data-URI, bufferViews cabendo nos buffers, accessors
    cabendo nos bufferViews (respeitando byteStride) e soma dos
    bytes decodificados declarados sob teto — accessor draco/
    meshopt ou aliasando o mesmo bufferView não declara GBs a
    partir de um arquivo de 30 MiB (decompression bomb no cliente).
    URI externo em buffer/imagem é rejeitado (ver
    _glb_data_uri_capacity).
    """
    if len(data) < 20 or data[:4] != b"glTF":
        return False
    version, length = struct.unpack_from("<II", data, 4)
    if version != 2 or length != len(data):
        return False
    # Chunks: [len u32][tipo 4 bytes][dados], len múltiplo de 4,
    # soma exata do arquivo. JSON primeiro; BIN (se houver) segundo.
    chunks: list[tuple[bytes, int, int]] = []  # (tipo, início, len)
    offset = 12
    while offset < len(data):
        if offset + 8 > len(data):
            return False
        (chunk_len,) = struct.unpack_from("<I", data, offset)
        chunk_type = data[offset + 4 : offset + 8]
        if chunk_len % 4 or offset + 8 + chunk_len > len(data):
            return False
        chunks.append((chunk_type, offset + 8, chunk_len))
        offset += 8 + chunk_len
    if not chunks or chunks[0][0] != b"JSON":
        return False
    bin_len: int | None = None
    for index, (chunk_type, _start, chunk_len) in enumerate(chunks):
        if chunk_type == b"BIN\x00":
            if index != 1 or bin_len is not None:
                return False
            bin_len = chunk_len
    json_len = chunks[0][2]
    if json_len == 0 or json_len > _GLB_JSON_MAX_BYTES:
        return False
    try:
        document = json.loads(
            data[chunks[0][1] : chunks[0][1] + json_len].decode("utf-8")
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        return False
    if not isinstance(document, dict):
        return False
    asset = document.get("asset")
    if not isinstance(asset, dict) or not str(
        asset.get("version", "")
    ).startswith("2"):
        return False

    buffers = document.get("buffers", [])
    buffer_views = document.get("bufferViews", [])
    accessors = document.get("accessors", [])
    images = document.get("images", [])
    if not all(
        isinstance(items, list)
        for items in (buffers, buffer_views, accessors, images)
    ):
        return False

    buffer_capacities: list[int] = []
    for index, buffer in enumerate(buffers):
        if not isinstance(buffer, dict):
            return False
        byte_length = buffer.get("byteLength")
        if not _is_int(byte_length) or byte_length <= 0:
            return False
        uri = buffer.get("uri")
        if uri is None:
            # Só o buffer 0 pode viver no chunk BIN (spec GLB).
            if index != 0 or bin_len is None or byte_length > bin_len:
                return False
        elif isinstance(uri, str):
            capacity = _glb_data_uri_capacity(uri)
            if capacity is None or byte_length > capacity:
                return False
        else:
            return False
        buffer_capacities.append(byte_length)

    view_lengths: list[int] = []
    view_strides: list[int | None] = []
    for view in buffer_views:
        if not isinstance(view, dict):
            return False
        buffer_index = view.get("buffer")
        byte_length = view.get("byteLength")
        byte_offset = view.get("byteOffset", 0)
        byte_stride = view.get("byteStride")
        if (
            not _is_int(buffer_index)
            or not 0 <= buffer_index < len(buffer_capacities)
            or not _is_int(byte_length)
            or byte_length <= 0
            or not _is_int(byte_offset)
            or byte_offset < 0
            or byte_offset + byte_length > buffer_capacities[buffer_index]
            or (
                byte_stride is not None
                and (not _is_int(byte_stride) or not 4 <= byte_stride <= 252)
            )
        ):
            return False
        # Meshopt: o bufferView guarda bytes comprimidos; quem
        # declara o tamanho expandido é a extensão. Valida os
        # campos dela p/ o accessor conferir contra o expandido.
        extensions = view.get("extensions")
        meshopt = (
            extensions.get("EXT_meshopt_compression")
            if isinstance(extensions, dict)
            else None
        )
        if meshopt is not None:
            if not isinstance(meshopt, dict):
                return False
            m_buffer = meshopt.get("buffer")
            m_offset = meshopt.get("byteOffset", 0)
            m_length = meshopt.get("byteLength")
            m_count = meshopt.get("count")
            m_stride = meshopt.get("byteStride")
            if (
                not _is_int(m_buffer)
                or not 0 <= m_buffer < len(buffer_capacities)
                or not _is_int(m_offset)
                or m_offset < 0
                or not _is_int(m_length)
                or m_length <= 0
                or m_offset + m_length > buffer_capacities[m_buffer]
                or not _is_int(m_count)
                or m_count < 0
                or not _is_int(m_stride)
                or m_stride <= 0
                or m_count * m_stride != byte_length
            ):
                return False
        view_lengths.append(byte_length)
        view_strides.append(byte_stride)

    decoded_total = 0
    for accessor in accessors:
        if not isinstance(accessor, dict):
            return False
        component_type = accessor.get("componentType")
        accessor_type = accessor.get("type")
        count = accessor.get("count")
        byte_offset = accessor.get("byteOffset", 0)
        if (
            component_type not in _GLB_COMPONENT_SIZES
            or accessor_type not in _GLB_TYPE_COMPONENTS
            or not _is_int(count)
            or count < 0
            or not _is_int(byte_offset)
            or byte_offset < 0
        ):
            return False
        element_size = (
            _GLB_COMPONENT_SIZES[component_type]
            * _GLB_TYPE_COMPONENTS[accessor_type]
        )
        decoded_total += count * element_size
        if decoded_total > _GLB_DECODED_MAX_BYTES:
            return False
        view_index = accessor.get("bufferView")
        if view_index is not None:
            if not _is_int(view_index) or not 0 <= view_index < len(
                view_lengths
            ):
                return False
            stride = view_strides[view_index]
            if count == 0:
                required = byte_offset
            elif stride is not None and stride > element_size:
                required = byte_offset + (count - 1) * stride + element_size
            else:
                required = byte_offset + count * element_size
            if required > view_lengths[view_index]:
                return False
        # Sem bufferView: draco (KHR_draco_mesh_compression) ou
        # sparse — o count já entrou no teto de decodificados.
        sparse = accessor.get("sparse")
        if sparse is not None:
            if not isinstance(sparse, dict):
                return False
            sparse_count = sparse.get("count")
            if (
                not _is_int(sparse_count)
                or sparse_count < 0
                or sparse_count > count
            ):
                return False
            for part in ("indices", "values"):
                part_data = sparse.get(part)
                if not isinstance(part_data, dict):
                    return False
                part_view = part_data.get("bufferView")
                if not _is_int(part_view) or not 0 <= part_view < len(
                    view_lengths
                ):
                    return False

    for image in images:
        if not isinstance(image, dict):
            return False
        uri = image.get("uri")
        view_index = image.get("bufferView")
        if uri is not None:
            if not isinstance(uri, str) or _glb_data_uri_capacity(uri) is None:
                return False
        elif view_index is not None:
            if not _is_int(view_index) or not 0 <= view_index < len(
                view_lengths
            ):
                return False
        else:
            return False
    return True


def _is_binary_stl(data: bytes) -> bool:
    """STL binário: header 80 + contagem uint32 LE + 50 bytes/triângulo.

    A igualdade exata amarra o nº de triângulos ao tamanho real:
    declarar triângulos a mais que o corpo não passa (o teto de
    30 MiB limita a ~629 mil triângulos).
    """
    if len(data) < 84:
        return False
    (triangles,) = struct.unpack_from("<I", data, 80)
    return triangles > 0 and 84 + 50 * triangles == len(data)


_STL_SOLID = re.compile(rb"(?im)^[ \t]*solid(?:[ \t]|$)")
_STL_FACET = re.compile(rb"(?im)^[ \t]*facet(?:[ \t]|$)")
_STL_ENDSOLID = re.compile(rb"(?im)^[ \t]*endsolid(?:[ \t]|$)")
_STL_VERTEX = re.compile(
    rb"(?im)^[ \t]*vertex[ \t]+([^ \t\r\n]+)[ \t]+([^ \t\r\n]+)"
    rb"[ \t]+([^ \t\r\n]+)[ \t]*\r?$"
)


def _is_ascii_stl(data: bytes) -> bool:
    """STL ASCII: solid/facet/vertex finitos/endsolid, sem NUL.

    Só solid+facet+endsolid aceitava arquivo sem nenhum vértice
    (geometria vazia/quebrada no viewer) e coordenadas NaN/Inf.
    Exige ≥ 3 vértices com coordenadas finitas entre o primeiro
    facet e o endsolid.
    """
    if b"\x00" in data:
        return False
    head = data.lstrip(b"\xef\xbb\xbf \t\r\n")
    if not _STL_SOLID.match(head):
        return False
    facet = _STL_FACET.search(data)
    endsolid = _STL_ENDSOLID.search(data)
    if facet is None or endsolid is None or facet.start() >= endsolid.start():
        return False
    vertices = 0
    for match in _STL_VERTEX.finditer(data, facet.start(), endsolid.start()):
        try:
            coords = [float(group) for group in match.groups()]
        except ValueError:
            return False
        if not all(math.isfinite(coord) for coord in coords):
            return False
        vertices += 1
    # Cada facet tem exatamente 3 vértices.
    return vertices >= 3 and vertices % 3 == 0


_NON_WHITESPACE = re.compile(rb"\S")
_PLY_FORMATS = (
    "format ascii 1.0",
    "format binary_little_endian 1.0",
    "format binary_big_endian 1.0",
)
_PLY_TYPE_SIZES = {
    "char": 1,
    "int8": 1,
    "uchar": 1,
    "uint8": 1,
    "short": 2,
    "int16": 2,
    "ushort": 2,
    "uint16": 2,
    "int": 4,
    "int32": 4,
    "uint": 4,
    "uint32": 4,
    "float": 4,
    "float32": 4,
    "double": 8,
    "float64": 8,
}


def _is_ply(data: bytes) -> bool:
    """PLY: header curto + contagens declaradas que cabem no corpo.

    O header é procurado só nos primeiros 64 KiB (antes, um
    ``end_header`` a 29 MiB fazia decodificar/splitar 29 MiB de
    "header"). Cada element/property é parseado e o tamanho MÍNIMO
    de cada registro (binário: soma dos tipos; ascii: tokens de
    ≥ 1 char separados por espaço) vezes a contagem declarada tem
    que caber no corpo — ``element vertex 2000000000`` com corpo de
    100 bytes não passa mais p/ o PLYLoader alocar pela declaração.
    Vertex exige propriedades x/y/z (sem elas não há modelo).
    """
    if not (data.startswith(b"ply\n") or data.startswith(b"ply\r\n")):
        return False
    head = data[: _PLY_HEADER_MAX_BYTES + 1]
    marker = head.find(b"\nend_header")
    if marker < 0:
        return False
    after = marker + len(b"\nend_header")
    if after < len(data) and data[after : after + 1] not in (
        b"\n",
        b"\r",
        b" ",
        b"\t",
    ):
        return False
    body_start = data.find(b"\n", marker + 1)
    if body_start < 0:
        return False
    try:
        header = data[:marker].decode("ascii")
    except UnicodeDecodeError:
        return False
    lines = [" ".join(line.split()) for line in header.splitlines()]
    if not lines or lines[0] != "ply":
        return False
    formats = [line for line in lines if line.startswith("format ")]
    if len(formats) != 1 or formats[0] not in _PLY_FORMATS:
        return False
    is_ascii = formats[0] == "format ascii 1.0"
    # elements: nome -> [contagem, bytes_mínimos_por_registro, props]
    elements: dict[str, list[Any]] = {}
    current: list[Any] | None = None
    for line in lines[1:]:
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "element":
            if len(parts) != 3 or parts[1] in elements:
                return False
            try:
                count = int(parts[2])
            except ValueError:
                return False
            if count < 0:
                return False
            current = [count, 0, []]
            elements[parts[1]] = current
        elif parts[0] == "property":
            if current is None:
                return False
            if len(parts) == 3 and parts[1] in _PLY_TYPE_SIZES:
                # Binário: tamanho do tipo. Ascii: 1 char de token
                # (+1 separador, somado abaixo por propriedade).
                current[1] += _PLY_TYPE_SIZES[parts[1]] if not is_ascii else 2
                current[2].append(parts[2])
            elif (
                len(parts) == 5
                and parts[1] == "list"
                and parts[2] in _PLY_TYPE_SIZES
                and parts[3] in _PLY_TYPE_SIZES
            ):
                # Lista pode vir vazia: mínimo é só o contador.
                current[1] += _PLY_TYPE_SIZES[parts[2]] if not is_ascii else 2
                current[2].append(parts[4])
            else:
                return False
        elif parts[0] in ("comment", "obj_info", "format"):
            # format já validado acima (exatamente um, conhecido).
            continue
        else:
            return False
    vertex = elements.get("vertex")
    if vertex is None or vertex[0] <= 0:
        return False
    if not {"x", "y", "z"}.issubset(vertex[2]):
        return False
    body_len = len(data) - (body_start + 1)
    if body_len <= 0 or _NON_WHITESPACE.search(data, body_start + 1) is None:
        return False
    minimum_body = 0
    for count, min_record, _props in elements.values():
        if min_record <= 0:
            return False
        # Ascii: o último token do registro não precisa de
        # separador final; o mínimo acima contou 2/propriedade.
        record = min_record - 1 if is_ascii else min_record
        minimum_body += count * record
        if minimum_body > body_len:
            return False
    return True


_OBJ_LINE = re.compile(r"^.*$", re.MULTILINE)


def _is_obj(data: bytes) -> bool:
    """OBJ: UTF-8 sem NUL, linhas curtas, faces dentro dos vértices.

    Varredura sequencial sem materializar a lista de linhas
    (splitlines de 30 MiB) e sem parar no primeiro v/f: linha
    gigante (sem newline, milhões de refs numa face só) é
    rejeitada, coordenada tem que ser finita e índice de face só
    pode referenciar vértice já definido (positivo ≤ definidos,
    negativo ≥ -definidos) — índice patológico não vira geometria
    quebrada/alocação no OBJLoader. ``mtllib`` não é rejeitado:
    o OBJLoader só registra o nome, não busca rede.
    """
    if b"\x00" in data:
        return False
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    vertices = 0
    faces = 0
    for match in _OBJ_LINE.finditer(text):
        line = match.group()
        if len(line) > _OBJ_LINE_MAX_CHARS:
            return False
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "v":
            if len(parts) < 4:
                return False
            try:
                coords = [float(part) for part in parts[1:4]]
            except ValueError:
                return False
            if not all(math.isfinite(coord) for coord in coords):
                return False
            vertices += 1
        elif parts[0] == "f":
            refs = parts[1:]
            if len(refs) < 3:
                return False
            for ref in refs:
                try:
                    index = int(ref.split("/", 1)[0])
                except ValueError:
                    return False
                if index == 0 or index > vertices or index < -vertices:
                    return False
            faces += 1
    return vertices > 0 and faces > 0


def _detect_format(data: bytes) -> str | None:
    """Formato pelo conteúdo, ou None se nenhum formato reconhecer.

    Ordem por assinatura mais específica primeiro (GLB/PLY têm
    magic/header próprios; STL ASCII antes de OBJ p/ um STL com
    linhas ``v``/``f`` no nome do sólido não virar OBJ).
    """
    if _is_glb(data):
        return "glb"
    if _is_ply(data):
        return "ply"
    if _is_binary_stl(data) or _is_ascii_stl(data):
        return "stl"
    if _is_obj(data):
        return "obj"
    return None


# ---------------------------------------------------------------------------
# Acesso a clínica/paciente/sessão, teto e Storage (A3/A4)
# ---------------------------------------------------------------------------
def _resolve_patient_session(
    client: Any,
    clinic_id: UUID,
    patient_id: UUID | None,
    session_id: UUID | None,
) -> tuple[UUID | None, UUID | None]:
    """(patient_id, session_id) coerentes com a clínica.

    Paciente de outra clínica/inexistente -> 404; anonimizado ->
    409; sessão de outra clínica/inexistente -> 404; sessão de
    outro paciente -> 422; só sessão deriva o paciente dela (que
    também não pode estar anonimizado). Selects explícitos só com
    IDs/deleted_at: nome/CPF do paciente nunca são lidos aqui.
    """
    session_patient_id: UUID | None = None
    if session_id is not None:
        session = fetch_row(
            client,
            "clinical_sessions",
            "id,clinic_id,patient_id",
            id=str(session_id),
        )
        if session is None or str(session.get("clinic_id")) != str(clinic_id):
            raise _not_found()
        try:
            session_patient_id = UUID(str(session.get("patient_id")))
        except (ValueError, AttributeError, TypeError):
            raise _unavailable("Falha ao verificar a sessão.") from None
        if patient_id is not None and session_patient_id != patient_id:
            raise _http(422, "A sessão informada pertence a outro paciente.")
    resolved_patient_id = patient_id or session_patient_id
    if resolved_patient_id is not None:
        patient = fetch_row(
            client,
            "patients",
            "id,clinic_id,deleted_at",
            id=str(resolved_patient_id),
        )
        if patient is None or str(patient.get("clinic_id")) != str(clinic_id):
            raise _not_found()
        if patient.get("deleted_at") is not None:
            raise _http(
                status.HTTP_409_CONFLICT,
                "Paciente anonimizado não pode receber novos modelos.",
            )
    return resolved_patient_id, session_id


def _count_models(client: Any, clinic_id: UUID) -> int:
    """Total de modelos da clínica (count exact, sem trazer linhas)."""
    try:
        result = (
            client.table("patient_models")
            .select("id", count="exact")
            .eq("clinic_id", str(clinic_id))
            .range(0, 0)
            .execute()
        )
    except Exception as exc:
        raise _unavailable("Falha ao verificar os modelos da clínica.") from exc
    total = getattr(result, "count", None)
    if not isinstance(total, int) or isinstance(total, bool) or total < 0:
        raise _unavailable("Falha ao verificar os modelos da clínica.")
    return total


def _check_quota(client: Any, clinic_id: UUID) -> None:
    if _count_models(client, clinic_id) >= _MAX_MODELS_PER_CLINIC:
        raise _http(
            status.HTTP_409_CONFLICT,
            f"Limite de {_MAX_MODELS_PER_CLINIC} modelos por clínica atingido.",
        )


def _bucket(client: Any) -> Any:
    try:
        return client.storage.from_(_BUCKET)
    except Exception as exc:
        raise _unavailable("Serviço de arquivos indisponível.") from exc


def _storage_upload(
    client: Any,
    path: str,
    data: bytes,
    content_type: str,
    clinic_id: UUID,
    model_id: str,
) -> None:
    """Upload via Storage API (sem upsert); falha -> 503 genérico.

    Timeout/erro de rede pode acontecer DEPOIS de o objeto ter sido
    criado no bucket: sem tentar remover, ficava objeto órfão sem
    linha (invisível p/ a quota e p/ a limpeza por sessão). A
    remoção é best-effort e o path é único por model_id, então
    nunca apaga objeto de outro modelo.
    """
    try:
        _bucket(client).upload(
            path,
            data,
            {"content-type": content_type, "upsert": False},
        )
    except HTTPException:
        raise
    except Exception as exc:
        _storage_remove_best_effort(client, path, clinic_id, model_id)
        raise _unavailable("Falha ao salvar o arquivo.") from exc


def _storage_download(client: Any, path: str) -> bytes:
    try:
        data = _bucket(client).download(path)
    except HTTPException:
        raise
    except Exception as exc:
        raise _unavailable("Falha ao baixar o arquivo.") from exc
    if (
        not isinstance(data, (bytes, bytearray))
        or not data
        or len(data) > _MAX_MODEL_BYTES
    ):
        raise _unavailable("Falha ao baixar o arquivo.")
    return bytes(data)


def _storage_remove_best_effort(
    client: Any, path: str, clinic_id: UUID, model_id: str
) -> None:
    """Remoção best-effort: log só com IDs/tipo de erro, nunca path."""
    try:
        _bucket(client).remove([path])
    except Exception as exc:
        logger.error(
            "models_storage_remove_failed clinic_id=%s model_id=%s "
            "bucket=%s error=%s",
            str(clinic_id),
            model_id,
            _BUCKET,
            type(exc).__name__,
        )


def _delete_row_best_effort(
    client: Any, model_id: str, clinic_id: UUID
) -> None:
    try:
        client.table("patient_models").delete().eq("id", model_id).execute()
    except Exception as exc:
        logger.error(
            "models_row_cleanup_failed clinic_id=%s model_id=%s error=%s",
            str(clinic_id),
            model_id,
            type(exc).__name__,
        )


def _audit(
    clinic_id: UUID, user_id: str, action: str, model_id: str
) -> None:
    """Auditoria só com IDs; falha -> 503 (dead-letter sem conteúdo)."""
    try:
        log_action(
            str(clinic_id), user_id, action, "patient_models", model_id
        )
    except Exception as exc:
        logger.error(
            "audit_dead_letter clinic_id=%s user_id=%s action=%s "
            "resource_type=patient_models resource_id=%s error=%s",
            str(clinic_id),
            user_id,
            action,
            model_id,
            type(exc).__name__,
        )
        raise _unavailable(
            "Ação aplicada, mas o registro de auditoria falhou."
        ) from None


def _model_storage_path(
    clinic_id: UUID, session_id: UUID | None, model_id: str, extension: str
) -> str:
    """Path só com UUIDs reais; sem sessão usa o segmento sem-sessao."""
    middle = str(session_id) if session_id is not None else "sem-sessao"
    return f"{clinic_id}/{middle}/{model_id}.{extension}"


def _expected_storage_path(
    clinic_id: UUID, model_id: UUID, row: dict[str, Any]
) -> str | None:
    """Path esperado da linha, ou None se a linha estiver corrompida.

    O download/delete nunca confia num storage_path arbitrário do
    banco: ele tem que ser exatamente o path que o upload geraria
    p/ esta clínica/sessão/modelo/formato.
    """
    model_format = row.get("format")
    if model_format not in _MIME_BY_FORMAT:
        return None
    session_id = row.get("session_id")
    if session_id is not None:
        try:
            session_uuid: UUID | None = UUID(str(session_id))
        except (ValueError, AttributeError, TypeError):
            return None
    else:
        session_uuid = None
    expected = _model_storage_path(
        clinic_id, session_uuid, str(model_id), str(model_format)
    )
    return expected if row.get("storage_path") == expected else None


def _model_response(
    row: dict[str, Any],
    clinic_id: UUID,
    patient_anonymized: bool | None = None,
) -> dict[str, Any]:
    """Linha de patient_models -> contrato da API (sem storage_path).

    ``patient_anonymized`` só entra quando informado (listagem): o
    upload já barra paciente anonimizado, então a resposta do POST
    mantém o contrato original sem o campo.
    """
    try:
        model_id = str(UUID(str(row["id"])))
        size_bytes = row["size_bytes"]
        if (
            isinstance(size_bytes, bool)
            or not isinstance(size_bytes, int)
            or not 1 <= size_bytes <= _MAX_MODEL_BYTES
        ):
            raise ValueError("size_bytes inválido")
        if row.get("kind") not in _KINDS or row.get("format") not in _MIME_BY_FORMAT:
            raise ValueError("kind/format inválido")
        if (
            not isinstance(row.get("display_name"), str)
            or not row["display_name"]
            or len(row["display_name"]) > _DISPLAY_NAME_MAX_CHARS
        ):
            raise ValueError("display_name inválido")
        # Linha de outra clínica nunca é servida como se fosse desta
        # (a query já filtra; isto é a segunda camada).
        if str(row.get("clinic_id")) != str(clinic_id):
            raise ValueError("clinic_id divergente")
        response = {
            "id": model_id,
            "clinic_id": str(clinic_id),
            "patient_id": (
                str(UUID(str(row["patient_id"])))
                if row.get("patient_id")
                else None
            ),
            "session_id": (
                str(UUID(str(row["session_id"])))
                if row.get("session_id")
                else None
            ),
            "kind": row["kind"],
            "format": row["format"],
            "display_name": row["display_name"],
            "size_bytes": size_bytes,
            "created_at": row.get("created_at"),
            "download_url": (
                f"/clinics/{clinic_id}/models/{model_id}/download"
            ),
        }
        if patient_anonymized is not None:
            response["patient_anonymized"] = bool(patient_anonymized)
        return response
    except (KeyError, TypeError, ValueError) as exc:
        raise _unavailable("Falha ao ler o modelo.") from exc


# ---------------------------------------------------------------------------
# Paciente anonimizado: resolução em lote (listagem e download)
# ---------------------------------------------------------------------------
_ANONYMIZED_DOWNLOAD_DETAIL = (
    "Modelo indisponível: o paciente foi anonimizado."
)
# IDs por query in_(): a página tem até 200 modelos e 200 UUIDs na
# URL do PostgREST passariam de 7 KB — lotes de 50 mantêm a URL
# curta e continuam sendo poucas queries (sem N+1).
_ANONYMIZED_LOOKUP_CHUNK = 50


def _fetch_rows_by_ids(
    client: Any,
    table: str,
    columns: str,
    clinic_id: UUID,
    ids: set[str],
) -> dict[str, dict[str, Any]]:
    """Linhas da clínica por IDs, em lotes; falha -> 503 genérico.

    Só IDs/deleted_at são lidos (nome/CPF nunca). Linha de outra
    clínica não entra no mapa mesmo se a query a devolvesse (a
    segunda camada é a mesma do _model_response).
    """
    found: dict[str, dict[str, Any]] = {}
    ordered = sorted(ids)
    for start in range(0, len(ordered), _ANONYMIZED_LOOKUP_CHUNK):
        chunk = ordered[start : start + _ANONYMIZED_LOOKUP_CHUNK]
        try:
            result = (
                client.table(table)
                .select(columns)
                .eq("clinic_id", str(clinic_id))
                .in_("id", chunk)
                .execute()
            )
        except Exception as exc:
            raise _unavailable(
                "Falha ao verificar o paciente do modelo."
            ) from exc
        rows = getattr(result, "data", None) or []
        if not isinstance(rows, list) or not all(
            isinstance(row, dict) for row in rows
        ):
            raise _unavailable("Falha ao verificar o paciente do modelo.")
        for row in rows:
            if str(row.get("clinic_id")) == str(clinic_id):
                found[str(row.get("id"))] = row
    return found


def _row_link_id(row: dict[str, Any], key: str) -> tuple[str | None, bool]:
    """(UUID do vínculo ou None, vínculo malformado?)."""
    value = row.get(key)
    if value is None or value == "":
        return None, False
    try:
        return str(UUID(str(value))), False
    except (ValueError, AttributeError, TypeError):
        return None, True


def _models_patient_anonymized(
    client: Any,
    clinic_id: UUID,
    rows: list[dict[str, Any]],
    *,
    strict: bool,
) -> dict[str, bool]:
    """model_id -> paciente vinculado anonimizado? (em lote)

    Considera o paciente direto (patient_id) E o paciente da
    sessão vinculada (session_id -> clinical_sessions.patient_id):
    qualquer um anonimizado (deleted_at não nulo) marca o modelo.
    No máximo 2 rodadas de queries em lotes (sessões, depois
    pacientes) p/ a página inteira — nunca uma query por modelo.

    Fail closed: falha de consulta -> 503 sempre. Vínculo que não
    resolve (sessão/paciente ausente ou malformado — a FK impede,
    mas dado inconsistente não pode virar liberação): no download
    (strict) -> 503; na listagem -> True (UI desabilita a exibição
    e mantém a remoção owner/admin).
    """
    per_model_patients: dict[str, set[str]] = {}
    per_model_unverifiable: dict[str, bool] = {}
    session_ids: set[str] = set()
    model_session: dict[str, str] = {}
    for row in rows:
        model_id = str(row.get("id"))
        patient_id, malformed = _row_link_id(row, "patient_id")
        session_id, session_malformed = _row_link_id(row, "session_id")
        per_model_patients[model_id] = (
            {patient_id} if patient_id else set()
        )
        per_model_unverifiable[model_id] = malformed or session_malformed
        if session_id:
            session_ids.add(session_id)
            model_session[model_id] = session_id

    if session_ids:
        sessions = _fetch_rows_by_ids(
            client,
            "clinical_sessions",
            "id,clinic_id,patient_id",
            clinic_id,
            session_ids,
        )
        for model_id, session_id in model_session.items():
            session = sessions.get(session_id)
            if session is None:
                per_model_unverifiable[model_id] = True
                continue
            session_patient_id, malformed = _row_link_id(
                session, "patient_id"
            )
            if session_patient_id is None:
                per_model_unverifiable[model_id] = True
            else:
                per_model_patients[model_id].add(session_patient_id)
            if malformed:
                per_model_unverifiable[model_id] = True

    all_patient_ids: set[str] = set()
    for patient_ids in per_model_patients.values():
        all_patient_ids.update(patient_ids)
    patients = (
        _fetch_rows_by_ids(
            client,
            "patients",
            "id,clinic_id,deleted_at",
            clinic_id,
            all_patient_ids,
        )
        if all_patient_ids
        else {}
    )

    result: dict[str, bool] = {}
    for row in rows:
        model_id = str(row.get("id"))
        patient_ids = per_model_patients[model_id]
        anonymized = any(
            patients[patient_id].get("deleted_at") is not None
            for patient_id in patient_ids
            if patient_id in patients
        )
        if anonymized:
            result[model_id] = True
            continue
        unverifiable = per_model_unverifiable[model_id] or any(
            patient_id not in patients for patient_id in patient_ids
        )
        if unverifiable and strict:
            raise _unavailable(
                "Falha ao verificar o paciente do modelo."
            )
        result[model_id] = unverifiable
    return result


# ---------------------------------------------------------------------------
# Upload: preparação (fail-fast), leitura em streaming e persistência
# ---------------------------------------------------------------------------
def _prepare_upload(
    clinic_id: UUID,
    user_id: str,
    patient_id: UUID | None,
    session_id: UUID | None,
) -> tuple[UUID | None, UUID | None]:
    """Papel fresco + paciente/sessão + teto, ANTES de ler o corpo.

    Fail-fast: quem não pode enviar (403/404/409/422) não faz o
    servidor ler até 30 MiB p/ depois recusar. A persistência
    repete as checagens (papel pode ser revogado durante a leitura
    do corpo; o teto é reconferido sob lock).
    """
    client = service()
    require_membership_or_404_fresh(client, clinic_id, user_id, _WRITE_ROLES, write=True)
    resolved = _resolve_patient_session(
        client, clinic_id, patient_id, session_id
    )
    _check_quota(client, clinic_id)
    return resolved


def _insert_model_row(
    client: Any, payload: dict[str, Any]
) -> dict[str, Any]:
    """INSERT da linha; devolve a linha gravada.

    - Delta 021 ainda não aplicado (coluna content_sha256 ausente):
      retenta sem o hash em vez de quebrar o upload — a ordem de
      deploy não pode ser uma armadilha (sem hash, o download volta
      a conferir só tamanho/formato até o delta ser aplicado).
    - Trigger de quota do 021 (corrida entre processos/INSERT
      direto) e coerência de anonimizado viram 409, não 503.
    - Erro de rede DEPOIS do commit: a linha existe; tratá-la como
      falha removeria o objeto e deixaria linha quebrada listada.
      Confere pela PK (id gerado aqui) antes de desistir.
    """
    try:
        response = client.table("patient_models").insert(payload).execute()
    except Exception as exc:
        message = str(exc).lower()
        if "content_sha256" in message and "content_sha256" in payload:
            retry_payload = {
                key: value
                for key, value in payload.items()
                if key != "content_sha256"
            }
            return _insert_model_row(client, retry_payload)
        if "limite de modelos" in message:
            raise _http(
                status.HTTP_409_CONFLICT,
                f"Limite de {_MAX_MODELS_PER_CLINIC} modelos por "
                "clínica atingido.",
            ) from None
        if "paciente anonimizado" in message:
            raise _http(
                status.HTTP_409_CONFLICT,
                "Paciente anonimizado não pode receber novos modelos.",
            ) from None
        try:
            existing = fetch_row(
                client, "patient_models", "id,created_at", id=payload["id"]
            )
        except HTTPException:
            existing = None
        if existing is not None:
            return existing
        raise _unavailable("Falha ao registrar o modelo.") from exc
    rows = getattr(response, "data", None) or []
    if not rows or not isinstance(rows[0], dict):
        raise _unavailable("Falha ao registrar o modelo.")
    return rows[0]


def _persist_upload(
    *,
    clinic_id: UUID,
    user_id: str,
    kind: str,
    display_name: str,
    model_format: str,
    data: bytes,
    patient_id: UUID | None,
    session_id: UUID | None,
) -> dict[str, Any]:
    """Upload -> insert -> audit, com compensação em cada falha."""
    client = service()
    # Papel/paciente/sessão reconferidos no ato de gravar: a leitura
    # de um corpo de 30 MiB pode demorar e uma revogação/anonimização
    # nesse meio-tempo tem que valer.
    require_membership_or_404_fresh(client, clinic_id, user_id, _WRITE_ROLES, write=True)
    resolved_patient_id, resolved_session_id = _resolve_patient_session(
        client, clinic_id, patient_id, session_id
    )
    model_id = str(uuid.uuid4())
    storage_path = _model_storage_path(
        clinic_id, resolved_session_id, model_id, model_format
    )
    _storage_upload(
        client,
        storage_path,
        data,
        _MIME_BY_FORMAT[model_format],
        clinic_id,
        model_id,
    )
    payload: dict[str, Any] = {
        "id": model_id,
        "clinic_id": str(clinic_id),
        "patient_id": (
            str(resolved_patient_id) if resolved_patient_id else None
        ),
        "session_id": (
            str(resolved_session_id) if resolved_session_id else None
        ),
        "kind": kind,
        "format": model_format,
        "display_name": display_name,
        "size_bytes": len(data),
        # Integridade do objeto (delta 021): o download confere o
        # hash; objeto trocado no bucket não é entregue. O hash
        # nunca sai na resposta da API.
        "content_sha256": hashlib.sha256(data).hexdigest(),
        "storage_path": storage_path,
        "created_by": user_id,
    }
    # Teto + insert + audit sob lock (ver _QUOTA_LOCK). Qualquer
    # falha depois do upload remove o objeto; falha de audit remove
    # também a linha — nada órfão e nada sem trilha.
    with _QUOTA_LOCK:
        try:
            _check_quota(client, clinic_id)
            row = _insert_model_row(client, payload)
        except HTTPException:
            _storage_remove_best_effort(
                client, storage_path, clinic_id, model_id
            )
            raise
        try:
            _audit(clinic_id, user_id, "model.upload", model_id)
        except HTTPException:
            _delete_row_best_effort(client, model_id, clinic_id)
            _storage_remove_best_effort(
                client, storage_path, clinic_id, model_id
            )
            raise
    return _model_response(
        {
            **payload,
            "created_at": row.get("created_at")
            or datetime.now(timezone.utc).isoformat(),
        },
        clinic_id,
    )


async def _read_upload_body(request: Request) -> bytes:
    """Corpo bruto em streaming, com teto e prazo total.

    O teto é conferido ANTES de anexar cada chunk (chunked sem
    Content-Length não aloca sem limite) e o prazo total impede
    slowloris segurando um slot de upload. A cópia final libera o
    bytearray: durante a persistência só existe UMA cópia de até
    30 MiB por upload, não duas.
    """
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError:
            declared = None
        if declared is not None and declared > _MAX_MODEL_BYTES:
            raise _http(
                status.HTTP_413_CONTENT_TOO_LARGE,
                "Arquivo muito grande: o limite é 30 MiB.",
            )
    body = bytearray()
    try:
        async with asyncio.timeout(_UPLOAD_BODY_TIMEOUT_SECONDS):
            async for chunk in request.stream():
                if len(body) + len(chunk) > _MAX_MODEL_BYTES:
                    raise _http(
                        status.HTTP_413_CONTENT_TOO_LARGE,
                        "Arquivo muito grande: o limite é 30 MiB.",
                    )
                body.extend(chunk)
    except TimeoutError:
        raise _http(
            status.HTTP_408_REQUEST_TIMEOUT,
            "Envio demorou demais e foi interrompido. Tente novamente.",
        ) from None
    data = bytes(body)
    del body
    return data


@router.post(
    "/clinics/{clinic_id}/models",
    status_code=status.HTTP_201_CREATED,
)
async def upload_model(
    request: Request,
    clinic_id: UUID,
    kind: str = Query(..., pattern="^(dental_arch|face|other)$"),
    filename: str = Query(..., max_length=1024),
    patient_id: UUID | None = Query(default=None),
    session_id: UUID | None = Query(default=None),
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    display_name, extension = _sanitize_filename(filename)
    # Checagens baratas (papel/paciente/sessão/teto) fora do
    # semáforo e antes do corpo; o corpo só é lido com slot livre.
    await run_in_threadpool(
        _prepare_upload, clinic_id, user_id, patient_id, session_id
    )
    with _upload_slot():
        data = await _read_upload_body(request)
        if not data:
            raise _http(422, "Arquivo vazio: envie o conteúdo do modelo.")
        # Validação estrutural de até 30 MiB é CPU: no event loop
        # travaria voz/WS de todos; vai p/ o threadpool (o slot de
        # upload continua segurando o teto de memória).
        detected = await run_in_threadpool(_detect_format, data)
        if detected is None or detected != extension:
            raise _http(
                422,
                "Conteúdo do arquivo não corresponde a um modelo "
                f".{extension} válido.",
            )
        return await run_in_threadpool(
            _persist_upload,
            clinic_id=clinic_id,
            user_id=user_id,
            kind=kind,
            display_name=display_name,
            model_format=detected,
            data=data,
            patient_id=patient_id,
            session_id=session_id,
        )


# ---------------------------------------------------------------------------
# Lista, download e delete
# ---------------------------------------------------------------------------
@router.get("/clinics/{clinic_id}/models")
def list_models(
    clinic_id: UUID,
    response: Response,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=10000),
    patient_id: UUID | None = Query(default=None),
    user_id: str = Depends(get_current_user),
) -> list[dict[str, Any]]:
    client = service()
    # Qualquer membro lê (assistant incluído, padrão documentos),
    # com papel fresco.
    require_membership_or_404_fresh(client, clinic_id, user_id)
    query = (
        client.table("patient_models")
        .select(
            "id,clinic_id,patient_id,session_id,kind,format,"
            "display_name,size_bytes,created_at",
            count="exact",
        )
        .eq("clinic_id", str(clinic_id))
    )
    if patient_id is not None:
        # Filtro dentro da clínica: paciente de outra clínica só
        # devolve lista vazia, sem oráculo de existência.
        query = query.eq("patient_id", str(patient_id))
    try:
        result = (
            query.order("created_at", desc=True)
            .order("id", desc=True)
            .range(offset, offset + limit - 1)
            .execute()
        )
    except Exception as exc:
        raise _unavailable("Falha ao listar modelos.") from exc
    rows = getattr(result, "data", None) or []
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) for row in rows
    ):
        raise _unavailable("Falha ao listar modelos.")
    total = getattr(result, "count", None)
    response.headers["X-Total-Count"] = str(
        int(total) if total is not None else len(rows)
    )
    # Metadados de modelo de paciente anonimizado CONTINUAM na
    # listagem (owner/admin precisa enxergar p/ remover); a flag
    # diz à UI p/ desabilitar a exibição/download. Resolução em
    # lote; falha de consulta = 503 (nunca listar como liberado).
    anonymized = _models_patient_anonymized(
        client, clinic_id, rows, strict=False
    )
    return [
        _model_response(
            row, clinic_id, patient_anonymized=anonymized[str(row.get("id"))]
        )
        for row in rows
    ]


@router.get("/clinics/{clinic_id}/models/{model_id}/download")
def download_model(
    request: Request,
    clinic_id: UUID,
    model_id: UUID,
    user_id: str = Depends(get_current_user),
) -> Response:
    if request.method == "HEAD":
        raise _http(405, "Método não permitido.")
    client = service()
    require_membership_or_404_fresh(client, clinic_id, user_id)
    try:
        row = fetch_row(
            client,
            "patient_models",
            "id,clinic_id,patient_id,session_id,format,storage_path,"
            "size_bytes,content_sha256",
            id=str(model_id),
            clinic_id=str(clinic_id),
        )
    except HTTPException as exc:
        # Delta 021 ainda não aplicado (sem content_sha256): tenta
        # sem a coluna — SÓ nesse erro (varredura nº 4). Banco
        # fora/timeout é 503 direto, sem dobrar a carga na falha.
        cause = str(exc.__cause__ or "").lower()
        if "content_sha256" not in cause or not any(
            marker in cause
            for marker in (
                "does not exist",
                "could not find",
                "schema cache",
                "42703",
                "pgrst204",
            )
        ):
            raise
        row = fetch_row(
            client,
            "patient_models",
            "id,clinic_id,patient_id,session_id,format,storage_path,"
            "size_bytes",
            id=str(model_id),
            clinic_id=str(clinic_id),
        )
    if row is None:
        raise _not_found()
    # Paciente anonimizado (direto ou via sessão) não baixa, p/
    # qualquer kind — DEPOIS da pertinência (não-membro já saiu no
    # 404 genérico acima, sem oráculo) e antes de tocar o Storage
    # ou auditar. Falha na verificação = 503 (fail closed).
    if _models_patient_anonymized(client, clinic_id, [row], strict=True)[
        str(row.get("id"))
    ]:
        raise _http(
            status.HTTP_409_CONFLICT, _ANONYMIZED_DOWNLOAD_DETAIL
        )
    storage_path = _expected_storage_path(clinic_id, model_id, row)
    if storage_path is None:
        raise _unavailable("Falha ao baixar o modelo.")
    # Slot só p/ a parte cara (Storage + revalidação em memória);
    # as checagens baratas acima não ocupam slot.
    with _download_slot():
        data = _storage_download(client, storage_path)
        # Objeto corrompido/adulterado no bucket não é entregue:
        # tamanho e hash têm que bater com a linha (troca por outro
        # modelo válido, mesmo formato/tamanho, é detectada pelo
        # hash) e o conteúdo continua sendo o formato registrado.
        # Linhas anteriores ao delta 021 têm hash NULL: conferem
        # tamanho/formato até serem reenviadas.
        expected_hash = row.get("content_sha256")
        if (
            len(data) != row.get("size_bytes")
            or (
                expected_hash is not None
                and hashlib.sha256(data).hexdigest() != expected_hash
            )
            or _detect_format(data) != row.get("format")
        ):
            raise _unavailable("Falha ao baixar o modelo.")
    # Reconferência pós-download (corrida anonimizar/revogar ×
    # download): baixar até 30 MiB do Storage leva tempo; se o
    # paciente foi anonimizado ou o membro revogado nesse meio,
    # os bytes são descartados (409/404) em vez de entregues.
    require_membership_or_404_fresh(client, clinic_id, user_id)
    if _models_patient_anonymized(client, clinic_id, [row], strict=True)[
        str(row.get("id"))
    ]:
        raise _http(
            status.HTTP_409_CONFLICT, _ANONYMIZED_DOWNLOAD_DETAIL
        )
    # Audit ANTES de entregar; se falhar, os bytes são descartados.
    _audit(clinic_id, user_id, "model.download", str(model_id))
    return Response(
        content=data,
        media_type=_MIME_BY_FORMAT[str(row["format"])],
        headers={
            # Filename só com o id: nunca nome original/paciente.
            "Content-Disposition": (
                f'attachment; filename="model-{model_id}.{row["format"]}"'
            ),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/clinics/{clinic_id}/models/{model_id}")
def delete_model(
    clinic_id: UUID,
    model_id: UUID,
    user_id: str = Depends(get_current_user),
) -> dict[str, bool]:
    client = service()
    require_membership_or_404_fresh(
        client, clinic_id, user_id, _DELETE_ROLES, write=True
    )
    row = fetch_row(
        client,
        "patient_models",
        "id,clinic_id,session_id,format,storage_path",
        id=str(model_id),
        clinic_id=str(clinic_id),
    )
    if row is None:
        raise _not_found()
    # Auditoria ANTES de apagar: se falhar, nada é apagado (503).
    # Se o delete falhar depois, a linha de auditoria fica como
    # registro da tentativa (mesmo padrão do DELETE de clínica).
    _audit(clinic_id, user_id, "model.delete", str(model_id))
    try:
        response = (
            client.table("patient_models")
            .delete()
            .eq("id", str(model_id))
            .eq("clinic_id", str(clinic_id))
            .execute()
        )
    except Exception as exc:
        raise _unavailable("Falha ao apagar o modelo.") from exc
    if not (getattr(response, "data", None) or []):
        raise _unavailable("Falha ao apagar o modelo.")
    # Objeto removido best-effort (falha não desfaz o delete; log só
    # com IDs). Path fora do padrão esperado nunca é removido.
    storage_path = _expected_storage_path(clinic_id, model_id, row)
    if storage_path is None:
        logger.error(
            "models_storage_path_unexpected clinic_id=%s model_id=%s",
            str(clinic_id),
            str(model_id),
        )
    else:
        _storage_remove_best_effort(
            client, storage_path, clinic_id, str(model_id)
        )
    return {"deleted": True}
