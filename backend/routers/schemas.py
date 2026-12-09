"""DermaVoice 3D/4D — Parte 2: modelos Pydantic dos endpoints.

Regras:
- Nenhum modelo aceita CPF em texto claro como campo de saída; o CPF
  só entra no POST /patients e é hasheado imediatamente no router
  (nunca persistido nem logado).
- clinic_id de protocolo é `UUID | None` de propósito: o router
  rejeita None com HTTP 400 (protocolos globais NUNCA via API).
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

_NON_DIGITS = re.compile(r"\D")

# B3: teto de tamanho serializado e profundidade máxima para os
# campos JSON livres (markers_3d / odontogram_data).
_MAX_JSON_BYTES = 100_000
_MAX_JSON_DEPTH = 10


def _json_depth(value: Any) -> int:
    """Profundidade de aninhamento: escalar = 0, lista/dict vazio = 1."""
    if isinstance(value, dict):
        return 1 + max((_json_depth(v) for v in value.values()), default=0)
    if isinstance(value, (list, tuple)):
        return 1 + max((_json_depth(v) for v in value), default=0)
    return 0


def _contains_nul(value: Any) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(
            _contains_nul(key) or _contains_nul(item)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(_contains_nul(item) for item in value)
    return False


def _check_json_size_and_depth(value: Any, field_name: str) -> Any:
    """Rejeita JSON livre grande demais ou aninhado demais (422)."""
    if value is None:
        return value
    if _json_depth(value) > _MAX_JSON_DEPTH:
        raise ValueError(
            f"{field_name} inválido: profundidade máxima "
            f"{_MAX_JSON_DEPTH} excedida."
        )
    try:
        # allow_nan=False: NaN/Infinity passam no parse do JSON
        # (json.loads aceita os literais NaN/Infinity), mas o jsonb
        # do Postgres os rejeita — sem isto, o INSERT falhava com
        # 503 em vez de 422 na validação.
        # jsonb também rejeita \u0000 em string/chave (503 sem isto).
        if _contains_nul(value):
            raise ValueError(
                f"{field_name} inválido: contém caractere NUL."
            )
        size = len(
            json.dumps(
                value, default=str, ensure_ascii=False, allow_nan=False
            ).encode("utf-8")
        )
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} inválido: não serializável em JSON.") from None
    if size > _MAX_JSON_BYTES:
        raise ValueError(
            f"{field_name} inválido: tamanho serializado acima de "
            f"{_MAX_JSON_BYTES} bytes."
        )
    return value


def _as_plain(value: Any) -> Any:
    """Converte modelos Pydantic (ex.: Marker3D) para dicts/listas
    antes de medir tamanho/profundidade — o que vai para o jsonb é
    a forma serializada, não o modelo."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, list):
        return [_as_plain(item) for item in value]
    if isinstance(value, dict):
        return {key: _as_plain(item) for key, item in value.items()}
    return value


def _has_valid_cnpj_check_digits(digits: str) -> bool:
    """Valida os dois dígitos verificadores do CNPJ (módulo 11).

    Mesmo padrão do M1 para o CPF: um CNPJ com dígitos verificadores
    errados é erro de digitação e deve ser rejeitado na entrada (422),
    não gravado. O CNPJ "12.345.678/0001-90" usado nos testes antigos
    NÃO passa (o 2º dígito correto é 5) — o válido é .../0001-95.
    """
    if len(set(digits)) == 1:
        return False
    for base, weights in (
        (12, (5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)),
        (13, (6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)),
    ):
        total = sum(int(digits[i]) * weights[i] for i in range(base))
        remainder = total % 11
        check = 0 if remainder < 2 else 11 - remainder
        if check != int(digits[base]):
            return False
    return True


# Controles bidi (U+200E/200F, U+202A–202E, U+2066–2069): invertem
# visualmente nome/título na tela e no PDF (disfarce de identidade,
# mesmo motivo da limpeza no display_name de modelos). ZWJ/ZWNJ
# (U+200C/200D, legítimos em nomes) NÃO entram aqui.
_BIDI_CONTROLS = frozenset(
    "\u200e\u200f\u202a\u202b\u202c\u202d\u202e"
    "\u2066\u2067\u2068\u2069"
)


def _reject_unstorable_text(value: str) -> None:
    """NUL/bidi em texto: 422 na validação, nunca 503 do banco.

    O Postgres rejeita \\x00 em text/jsonb — sem isto, nome/nota
    com NUL virava 503 genérico. Bidi é rejeitado pelo disfarce
    visual (ver _BIDI_CONTROLS).
    """
    if "\x00" in value or _BIDI_CONTROLS.intersection(value):
        raise ValueError("O campo contém caracteres não permitidos.")


def _strip_required(value: str | None) -> str | None:
    """Remove espaços das pontas e rejeita texto só de espaços.

    Auditoria de comunicação (05/12/2026): `min_length=1` aceita
    "   " (só espaços) — o nome ia para a RPC, que faz btrim e
    levantava 'p_name é obrigatório', virando 503 em vez de 422.
    Nome/título vazio é erro de validação (422), não falha do servidor.
    """
    if value is None:
        return None
    _reject_unstorable_text(value)
    stripped = value.strip()
    if not stripped:
        raise ValueError("O campo não pode estar vazio.")
    return stripped


def _strip_field(field_name: str):
    """Cria um field_validator que apara e rejeita texto só de espaços."""

    @field_validator(field_name)
    @classmethod
    def _validate(cls, value: str | None) -> str | None:
        return _strip_required(value)

    return _validate

SpecialtyMode = Literal["odonto", "hof", "both"]
SessionMode = Literal["odonto", "hof"]
ProtocolArea = Literal["odonto", "hof"]
ExpressionState = Literal[
    "neutral", "smile", "frown", "open_mouth", "closed_eyes", "speaking"
]


# ---------------------------------------------------------------------------
# Clínicas
# ---------------------------------------------------------------------------
class ClinicCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    # max_length=18: CNPJ formatado ("12.345.678/0001-95") tem 18
    # caracteres; sem o teto, uma string gigante passava pela
    # validação e só era rejeitada depois do regex (o README da
    # revisão de segurança afirmava que o teto existia — não existia).
    cnpj: str | None = Field(default=None, max_length=18)
    # B3: teto de 100 caracteres.
    cro_responsavel: str | None = Field(default=None, max_length=100)
    specialty_mode: SpecialtyMode = "both"

    _strip_name = _strip_field("name")
    # B3: rejeita só-espaços (mesmo padrão de name/full_name/title).
    _strip_cro_responsavel = _strip_field("cro_responsavel")

    @field_validator("cnpj")
    @classmethod
    def _normalize_cnpj(cls, value: str | None) -> str | None:
        if value is None:
            return None
        # B3: só-espaços é erro de validação (422), não "ausente".
        if not value.strip():
            raise ValueError("O campo não pode estar vazio.")
        digits = _NON_DIGITS.sub("", value)
        if not digits:
            # Valor sem nenhum dígito ("abc") NÃO é "ausente": antes
            # virava None em silêncio e a clínica nascia sem CNPJ
            # apesar do cliente ter enviado um.
            raise ValueError("CNPJ inválido: esperado 14 dígitos.")
        if len(digits) != 14:
            raise ValueError("CNPJ inválido: esperado 14 dígitos.")
        if not _has_valid_cnpj_check_digits(digits):
            raise ValueError("CNPJ inválido: dígitos verificadores não conferem.")
        return digits


# ---------------------------------------------------------------------------
# Pacientes
# ---------------------------------------------------------------------------
def _validate_birth_date(value: date | None) -> date | None:
    """Nascimento plausível: sem futuro, sem ano absurdo (erro de digitação
    virava idade negativa no TCLE/orçamento)."""
    if value is None:
        return None
    if value > date.today() or value.year < 1900:
        raise ValueError("Data de nascimento inválida.")
    return value


def _validate_lgpd_consent_at(value: datetime | None) -> datetime | None:
    """Consentimento LGPD não pode estar no futuro (folga de 1 dia p/
    fuso/relógio do cliente)."""
    if value is None:
        return None
    aware = value if value.tzinfo is not None else value.replace(
        tzinfo=timezone.utc
    )
    if aware > datetime.now(timezone.utc) + timedelta(days=1):
        raise ValueError("Data de consentimento LGPD inválida.")
    return value


class PatientCreate(BaseModel):
    clinic_id: UUID
    full_name: str = Field(min_length=1, max_length=200)
    # B3: teto de 20 caracteres (CPF com máscara tem 14).
    cpf: str | None = Field(default=None, max_length=20)
    birth_date: date | None = None
    lgpd_consent_at: datetime | None = None

    _strip_full_name = _strip_field("full_name")
    _check_birth_date = field_validator("birth_date")(
        classmethod(lambda cls, v: _validate_birth_date(v))
    )
    _check_lgpd_consent_at = field_validator("lgpd_consent_at")(
        classmethod(lambda cls, v: _validate_lgpd_consent_at(v))
    )


class PatientUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=1, max_length=200)
    birth_date: date | None = None
    lgpd_consent_at: datetime | None = None

    _strip_full_name = _strip_field("full_name")
    _check_birth_date = field_validator("birth_date")(
        classmethod(lambda cls, v: _validate_birth_date(v))
    )
    _check_lgpd_consent_at = field_validator("lgpd_consent_at")(
        classmethod(lambda cls, v: _validate_lgpd_consent_at(v))
    )


# ---------------------------------------------------------------------------
# Sessões clínicas
# ---------------------------------------------------------------------------
class Marker3D(BaseModel):
    """Um marcador 3D de sessão — espelha `frontend/types/dermavoice.ts`.

    Auditoria de gargalos (05/12/2026): markers_3d era `list[Any]` —
    qualquer JSON passava (ex.: `{"pad": ...}`, string solta) e só
    quebrava no render 3D da Parte 3, longe da origem do erro.
    A validação é leniente de propósito: campos extras são ignorados
    (`extra="ignore"`) para não quebrar clientes futuros que enviem
    campos novos; só a forma mínima (id/label/position [x, y, z]) é
    exigida. Custo: ~0 na validação; benefício: lixo não chega ao
    jsonb. `odontogram_data` continua livre (chave = dente, valor =
    estado arbitrário) — sem schema canônico para validar contra.
    """

    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=200)
    # Varredura 3: mesma faixa da tool de voz (±10, finito) — antes
    # posição 1e308/NaN passava aqui e só era limitada no render do
    # frontend (clamp ±10), ou seja, o dado gravado não era o exibido.
    position: tuple[
        Annotated[float, Field(ge=-10, le=10, allow_inf_nan=False)],
        Annotated[float, Field(ge=-10, le=10, allow_inf_nan=False)],
        Annotated[float, Field(ge=-10, le=10, allow_inf_nan=False)],
    ]
    color: str | None = Field(default=None, max_length=50)
    note: str | None = Field(default=None, max_length=1000)

    _strip_id = _strip_field("id")
    _strip_label = _strip_field("label")

    @field_validator("color", "note")
    @classmethod
    def _strip_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        _reject_unstorable_text(value)
        return value.strip() or None


class SessionCreate(BaseModel):
    clinic_id: UUID
    patient_id: UUID
    mode: SessionMode
    # B3: 36500 dias = 100 anos (antes sem teto).
    timeline_day: int = Field(default=0, ge=0, le=36500)
    expression_state: ExpressionState = "neutral"
    # M2 (revisão cirúrgica 05/12/2026): limites contra payloads
    # gigantes — sem eles, um JSON de MBs ia direto para o jsonb do
    # banco e para o RAG/voz das Partes 3/4.
    markers_3d: list[Marker3D] = Field(default_factory=list, max_length=200)
    odontogram_data: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = Field(default=None, max_length=5000)

    # B3: rejeita só-espaços (mesmo padrão de name/full_name/title).
    _strip_notes = _strip_field("notes")

    @field_validator("markers_3d")
    @classmethod
    def _limit_markers(cls, value: list[Marker3D]) -> list[Marker3D]:
        # B3: tamanho serializado ≤ 100 KB e profundidade ≤ 10
        # (medidos na forma plana que vai para o jsonb).
        _check_json_size_and_depth(_as_plain(value), "markers_3d")
        return value

    @field_validator("odontogram_data")
    @classmethod
    def _limit_odontogram(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > 500:
            raise ValueError("odontogram_data inválido: no máximo 500 chaves.")
        # B3: tamanho serializado ≤ 100 KB e profundidade ≤ 10.
        return _check_json_size_and_depth(value, "odontogram_data")


class SessionUpdate(BaseModel):
    mode: SessionMode | None = None
    # B3: mesmo teto do create (36500 dias = 100 anos).
    timeline_day: int | None = Field(default=None, ge=0, le=36500)
    expression_state: ExpressionState | None = None
    markers_3d: list[Marker3D] | None = Field(default=None, max_length=200)
    odontogram_data: dict[str, Any] | None = None
    notes: str | None = Field(default=None, max_length=5000)

    _strip_notes = _strip_field("notes")

    @field_validator("markers_3d")
    @classmethod
    def _limit_markers(cls, value: list[Marker3D] | None) -> list[Marker3D] | None:
        # B3: tamanho serializado ≤ 100 KB e profundidade ≤ 10.
        _check_json_size_and_depth(_as_plain(value), "markers_3d")
        return value

    @field_validator("odontogram_data")
    @classmethod
    def _limit_odontogram(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None and len(value) > 500:
            raise ValueError("odontogram_data inválido: no máximo 500 chaves.")
        # B3: tamanho serializado ≤ 100 KB e profundidade ≤ 10.
        return _check_json_size_and_depth(value, "odontogram_data")


# ---------------------------------------------------------------------------
# Protocolos clínicos
# ---------------------------------------------------------------------------
class ProtocolCreate(BaseModel):
    # None de propósito: o router rejeita com 400 (global só via
    # service_role/SQL Editor — nunca via API autenticada).
    clinic_id: UUID | None = None
    title: str = Field(min_length=1, max_length=300)
    area: ProtocolArea
    # B3: teto de 500 caracteres.
    source_ref: str | None = Field(default=None, max_length=500)
    # M2: 200000 caracteres (~200 KB) — protocolo maior que isso deve
    # ser dividido na ingestão, não enviado num único POST.
    content: str = Field(min_length=1, max_length=200000)

    _strip_title = _strip_field("title")
    # B3: rejeita só-espaços (mesmo padrão de name/full_name/title).
    _strip_source_ref = _strip_field("source_ref")

    @field_validator("content")
    @classmethod
    def _reject_blank_content(cls, value: str) -> str:
        # Conteúdo só de espaços passava no min_length=1 e criava um
        # protocolo vazio — a ingestão depois gastaria chamadas ao
        # Gemini chunkando whitespace. O valor NÃO é aparado (o
        # documento pode ter quebras de linha legítimas nas pontas);
        # só o conteúdo sem nenhum caractere visível é rejeitado.
        if "\x00" in value:
            raise ValueError("O conteúdo contém caractere NUL.")
        if not value.strip():
            raise ValueError("O conteúdo não pode estar vazio.")
        return value


class ProtocolUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    area: ProtocolArea | None = None
    # B3: teto de 500 caracteres.
    source_ref: str | None = Field(default=None, max_length=500)
    content: str | None = Field(default=None, min_length=1, max_length=200000)

    _strip_title = _strip_field("title")
    _strip_source_ref = _strip_field("source_ref")

    @field_validator("content")
    @classmethod
    def _reject_blank_content(cls, value: str | None) -> str | None:
        # Mesmo guarda do create; None (campo ausente no PATCH) passa.
        if value is not None and "\x00" in value:
            raise ValueError("O conteúdo contém caractere NUL.")
        if value is not None and not value.strip():
            raise ValueError("O conteúdo não pode estar vazio.")
        return value


class SearchHit(BaseModel):
    protocol_id: UUID
    chunk_id: UUID
    title: str
    source_ref: str | None = None
    content: str
    similarity: float


# ---------------------------------------------------------------------------
# Parte 4 — TCLE, orçamento e logo da clínica
# ---------------------------------------------------------------------------
# Tetos de base64 (M2): snapshot ≤ 4 MiB e logo ≤ 2 MiB DEPOIS de
# decodificados; o teto da string é o tamanho base64 correspondente
# (4 caracteres por 3 bytes, com padding). A decodificação estrita e
# a conferência de magic bytes/PIL ficam em routers/documents.py.
_SNAPSHOT_B64_MAX_CHARS = ((4 * 1024 * 1024 + 2) // 3) * 4
_LOGO_B64_MAX_CHARS = ((2 * 1024 * 1024 + 2) // 3) * 4

_MONEY_TEXT_RE = re.compile(
    r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$"
)


def _strip_optional(value: str | None) -> str | None:
    """Texto opcional da Parte 4: apara; vazio/só espaços vira None.

    Diferente dos campos obrigatórios (422 se só espaços), um campo
    opcional vindo como "" do formulário é tratado como ausente —
    o contrato da Parte 4 só exige não-vazio nos textos obrigatórios.
    """
    if value is None:
        return None
    _reject_unstorable_text(value)
    return value.strip() or None


def _strip_optional_field(field_name: str):
    """field_validator que apara texto opcional (vazio -> None)."""

    @field_validator(field_name)
    @classmethod
    def _validate(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    return _validate


def _validate_money_input(value: Any) -> Decimal:
    """Converte número|string para Decimal SEM float binário.

    - bool é rejeitado (True viraria 1 em silêncio);
    - float é convertido via str() (repr mais curto), nunca via
      Decimal(float), que exporia a expansão binária;
    - string precisa ser decimal puro ("123.45"): vírgula, espaços
      internos, underscores e texto livre são 422;
    - NaN/Infinity (número ou string) são rejeitados: dinheiro não
      pode ser não-finito, e o jsonb/numeric do Postgres também não
      os aceita.
    A faixa (>= 0 e tetos) é validada no campo/serviço.
    """
    if isinstance(value, bool):
        raise ValueError("Valor monetário inválido: booleano não é número.")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, float):
        result = Decimal(str(value))
    elif isinstance(value, str):
        text = value.strip()
        # Teto de comprimento antes do Decimal: dinheiro legítimo
        # cabe em 64 chars; string de MBs de dígitos só custa CPU.
        if len(text) > 64 or not _MONEY_TEXT_RE.fullmatch(text):
            raise ValueError(
                "Valor monetário inválido: esperado número decimal "
                "(ex.: \"123.45\")."
            )
        try:
            result = Decimal(text)
        except InvalidOperation:
            raise ValueError("Valor monetário inválido.") from None
    else:
        raise ValueError("Valor monetário inválido: esperado número ou string.")
    if not result.is_finite():
        raise ValueError("Valor monetário inválido: NaN/Infinity não são aceitos.")
    return result


# Dinheiro/percentual de entrada: Decimal exato a partir de número ou
# string. A resposta da API devolve SEMPRE string com 2 casas
# (routers/documents.py) — float nunca representa dinheiro aqui.
MoneyInput = Annotated[Decimal, BeforeValidator(_validate_money_input)]


def _reject_bool_int(value: Any) -> Any:
    """Quantidade/validade: bool não é inteiro válido (True != 1)."""
    if isinstance(value, bool):
        raise ValueError("Valor inteiro inválido: booleano não é número.")
    return value


_IntNotBool = Annotated[int, BeforeValidator(_reject_bool_int)]

DiscountType = Literal["percent", "amount"]


class TcleCreate(BaseModel):
    """POST /clinics/{clinic_id}/documents/tcle.

    Sem CPF em nenhum campo (LGPD): o TCLE identifica o paciente por
    nome + data de nascimento, lidos do cadastro no backend.
    """

    patient_id: UUID
    session_id: UUID | None = None
    procedure_title: str = Field(min_length=1, max_length=200)
    procedure_description: str = Field(min_length=1, max_length=5000)
    benefits: str = Field(min_length=1, max_length=5000)
    risks: str = Field(min_length=1, max_length=5000)
    alternatives: str = Field(min_length=1, max_length=5000)
    professional_name: str | None = Field(default=None, max_length=200)
    professional_cro: str | None = Field(default=None, max_length=100)
    location: str | None = Field(default=None, max_length=200)
    # Base64 PURO (sem prefixo data: URL) de PNG/JPEG ≤ 4 MiB; a
    # validação de imagem é do router (magic bytes + PIL).
    snapshot_base64: str | None = Field(
        default=None, max_length=_SNAPSHOT_B64_MAX_CHARS
    )
    snapshot_caption: str | None = Field(default=None, max_length=300)

    _strip_procedure_title = _strip_field("procedure_title")
    _strip_procedure_description = _strip_field("procedure_description")
    _strip_benefits = _strip_field("benefits")
    _strip_risks = _strip_field("risks")
    _strip_alternatives = _strip_field("alternatives")
    _strip_professional_name = _strip_optional_field("professional_name")
    _strip_professional_cro = _strip_optional_field("professional_cro")
    _strip_location = _strip_optional_field("location")
    _strip_snapshot_caption = _strip_optional_field("snapshot_caption")


class BudgetItem(BaseModel):
    description: str = Field(min_length=1, max_length=200)
    quantity: Annotated[_IntNotBool, Field(ge=1, le=10000)]
    unit_price: Annotated[MoneyInput, Field(ge=0, le=Decimal("1000000"))]

    _strip_description = _strip_field("description")


class BudgetCreate(BaseModel):
    """POST /clinics/{clinic_id}/budgets (e tool de voz generate_budget).

    O cálculo (subtotal/desconto/total) é SEMPRE do backend, com
    Decimal e ROUND_HALF_UP — o cliente nunca envia total.
    discount_value é obrigatório se e somente se discount_type
    estiver presente; a faixa fina (percent 0..100; amount
    0..subtotal) é conferida no serviço, que conhece o subtotal.
    """

    patient_id: UUID
    session_id: UUID | None = None
    items: list[BudgetItem] = Field(min_length=1, max_length=50)
    discount_type: DiscountType | None = None
    discount_value: Annotated[MoneyInput, Field(ge=0)] | None = None
    validity_days: Annotated[_IntNotBool, Field(ge=1, le=365)] = 30
    notes: str | None = Field(default=None, max_length=2000)

    _strip_notes = _strip_optional_field("notes")

    @model_validator(mode="after")
    def _discount_pairing(self) -> "BudgetCreate":
        if self.discount_type is None and self.discount_value is not None:
            raise ValueError(
                "discount_value só pode ser enviado com discount_type."
            )
        if self.discount_type is not None and self.discount_value is None:
            raise ValueError(
                "discount_value é obrigatório quando discount_type "
                "está presente."
            )
        return self


class ClinicLogoUpdate(BaseModel):
    """POST /clinics/{clinic_id}/logo — base64 puro de PNG/JPEG ≤ 2 MiB."""

    image_base64: str = Field(min_length=1, max_length=_LOGO_B64_MAX_CHARS)
