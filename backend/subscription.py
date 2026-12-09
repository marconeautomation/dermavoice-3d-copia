"""DermaVoice 3D/4D — comercialização: assinatura por clínica.

Lógica aprovada (não redesenhar sem decisão do Marcone):
- A assinatura é POR CLÍNICA (clinic_subscriptions, delta 027).
  Clínica nova nasce em trial de 30 dias com uso completo (trigger
  no banco); clínicas existentes ganham trial de 30 dias a partir
  da aplicação do delta (backfill).
- Estados DERIVADOS das datas (nenhum job/cron muda estado):
    trial     -> dentro do prazo (trial ou período pago futuro);
    active    -> plano pago dentro do período;
    grace     -> até 7 dias após o vencimento, uso COMPLETO;
    suspended -> depois da graça (ou suspensão manual): somente
                 leitura — não cria/edita paciente, sessão,
                 protocolo nem modelo, sem voz, sem TCLE/orçamento,
                 sem logo; leituras e downloads continuam.
  A reativação é manual: o admin da plataforma ativa/renova com um
  novo vencimento (POST /admin/clinics/{id}/activate). Cobrança
  automática NÃO existe neste módulo.
- Voz tem limite de minutos/mês por clínica (padrão da env
  VOICE_MONTHLY_MINUTES, sobrescrevível por clínica): a soma das
  durações das sessões de voz no mês corrente (America/Fortaleza)
  fica em voice_usage_monthly; atingido o limite, NOVAS sessões de
  voz são recusadas e o resto do sistema segue.
- Admin da plataforma: e-mail validado pelo Supabase Auth presente
  em PLATFORM_ADMIN_EMAILS (vazio = ninguém, fail-closed).

Bordas de calendário (America/Fortaleza, UTC-3 sem horário de verão):
- O mês de uso da voz é o mês civil em Fortaleza: a sessão é
  contabilizada no mês em que TERMINA (registro ao encerrar).
- days_remaining conta dias civis em Fortaleza até o vencimento
  (0 no dia do vencimento e depois dele; None sem vencimento).
  O estado em si compara instantes (timestamptz), sem fuso.

FALLBACK PRÉ-DELTA (padrão do projeto, deltas 021/023): se a tabela
ainda não existe (deploy do backend antes do delta 027) ou a linha
da clínica ainda não existe, o status é um trial legado sem
vencimento e a escrita é liberada — o deploy não quebra clínica
nenhuma. Depois do delta, trigger + backfill garantem a linha.
Erro REAL de banco (rede, permissão, formato inesperado) é 503
(A4): nunca fail-open genérico disfarçado de trial.
"""

from __future__ import annotations

import logging
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status

from config import get_settings

logger = logging.getLogger("dermavoice.subscription")

FORTALEZA = ZoneInfo("America/Fortaleza")

TRIAL_DAYS = 30
GRACE_DAYS = 7

SUSPENDED_CODE = "subscription_suspended"
SUSPENDED_MESSAGE = (
    "Assinatura suspensa: a clínica está em modo somente leitura. "
    "Leituras e downloads continuam disponíveis; para voltar a "
    "criar e editar, regularize a assinatura para reativar o "
    "acesso completo."
)
VOICE_LIMIT_CODE = "voice_limit_reached"
VOICE_LIMIT_MESSAGE = (
    "Limite mensal de minutos de voz atingido para esta clínica. "
    "As demais funções continuam disponíveis; novos minutos são "
    "liberados no próximo mês ou com o ajuste do limite pela "
    "administração."
)

SUBSCRIPTION_COLUMNS = (
    "clinic_id,plan,trial_ends_at,current_period_ends_at,"
    "manually_suspended,voice_monthly_minutes_limit"
)

# Erros que significam "tabela ainda não existe" (pré-delta 027):
# PGRST205 = tabela fora do schema cache do PostgREST;
# 42P01 = undefined_table do Postgres. A mensagem com o nome da
# tabela só conta junto de um marcador de ausência — um erro real
# (ex.: permissão negada) também cita o nome da tabela e NÃO pode
# virar fallback silencioso.
_MISSING_TABLE_CODES = ("PGRST205", "42P01")
_MISSING_TABLE_MARKERS = (
    "does not exist",
    "could not find",
    "schema cache",
    # Varredura nº 5: "not found" genérico saiu — erro real
    # citando a tabela + "not found" (ex.: linha/relacionamento
    # não encontrado) virava trial legado fail-open. As mensagens
    # reais de tabela ausente (PGRST205/42P01) já casam acima.
)


def _postgrest_code(exc: Exception) -> str | None:
    """Código estruturado do erro PostgREST (mesmo padrão de common)."""
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return code
    for arg in getattr(exc, "args", ()):
        if isinstance(arg, dict) and isinstance(arg.get("code"), str):
            return arg["code"]
    return None


def is_missing_table(exc: Exception, table: str) -> bool:
    if _postgrest_code(exc) in _MISSING_TABLE_CODES:
        return True
    message = str(exc).lower()
    return table in message and any(
        marker in message for marker in _MISSING_TABLE_MARKERS
    )


def _unavailable(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail
    )


def _settings() -> Any:
    try:
        return get_settings()
    except Exception:
        raise _unavailable("Serviço temporariamente indisponível.") from None


# ---------------------------------------------------------------------------
# Admin da plataforma
# ---------------------------------------------------------------------------
def platform_admin_emails(settings: Any | None = None) -> frozenset[str]:
    """E-mails admin normalizados (strip + lower); vazio = ninguém."""
    raw = getattr(settings or _settings(), "platform_admin_emails", "") or ""
    return frozenset(
        item.strip().lower() for item in str(raw).split(",") if item.strip()
    )


def is_platform_admin(email: str | None, settings: Any | None = None) -> bool:
    """True só se o e-mail VALIDADO está em PLATFORM_ADMIN_EMAILS.

    Fail-closed: e-mail ausente/vazio ou lista vazia = não-admin.
    """
    if not isinstance(email, str) or not email.strip():
        return False
    return email.strip().lower() in platform_admin_emails(settings)


# ---------------------------------------------------------------------------
# Calendário / derivação de estado
# ---------------------------------------------------------------------------
def current_month_start(now: datetime | None = None) -> date:
    """1º dia do mês corrente em America/Fortaleza (mês de uso)."""
    moment = now or datetime.now(timezone.utc)
    local = moment.astimezone(FORTALEZA)
    return date(local.year, local.month, 1)


def _parse_datetime(value: Any) -> datetime | None:
    """timestamptz do PostgREST (ISO) ou datetime -> aware UTC.

    None continua None; valor presente mas ilegível levanta
    ValueError (o chamador traduz p/ 503 — linha malformada não
    pode virar trial liberado).
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        parsed = datetime.fromisoformat(text)
    else:
        raise ValueError("datetime inválido")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _days_remaining(deadline: datetime | None, now: datetime) -> int | None:
    """Dias civis (Fortaleza) até o vencimento; 0 se já venceu."""
    if deadline is None:
        return None
    delta = (
        deadline.astimezone(FORTALEZA).date()
        - now.astimezone(FORTALEZA).date()
    ).days
    return max(0, delta)


def derive_state(
    plan: str,
    deadline: datetime | None,
    manually_suspended: bool,
    now: datetime,
) -> tuple[str, datetime | None, bool]:
    """(state, grace_ends_at, read_only) a partir das datas.

    - manually_suspended vence qualquer data (suspensão imediata);
    - sem vencimento (trial legado pré-delta): trial liberado;
    - agora <= vencimento: trial/active conforme o plano;
    - vencimento < agora <= vencimento+7d: grace (uso completo);
    - depois: suspended (somente leitura).
    """
    grace_ends_at = (
        deadline + timedelta(days=GRACE_DAYS) if deadline else None
    )
    if manually_suspended:
        return "suspended", grace_ends_at, True
    if deadline is None:
        return "trial", None, False
    if now <= deadline:
        return ("active" if plan == "active" else "trial"), grace_ends_at, False
    if grace_ends_at is not None and now <= grace_ends_at:
        return "grace", grace_ends_at, False
    return "suspended", grace_ends_at, True


def _voice_limit_minutes(row: dict[str, Any] | None, settings: Any) -> int:
    """Limite da clínica (linha) ou o padrão da env.

    Varredura nº 5: limite PRESENTE mas inválido na linha (0,
    negativo, float, texto, bool — o CHECK do delta 027 barra
    <= 0, mas linha malformada não pode virar "padrão da env" em
    silêncio) é 503, igual ao resto da linha malformada em
    build_status. Só NULL/ausente significa "usa o padrão".
    """
    if row is not None:
        value = row.get("voice_monthly_minutes_limit")
        if value is not None:
            if (
                isinstance(value, int)
                and not isinstance(value, bool)
                and value > 0
            ):
                return value
            raise _unavailable("Falha ao verificar a assinatura.")
    default = getattr(settings, "voice_monthly_minutes", 300)
    if isinstance(default, int) and not isinstance(default, bool) and default > 0:
        return default
    return 300


def build_status(
    clinic_id: str | UUID,
    row: dict[str, Any] | None,
    usage_seconds: int,
    settings: Any | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Status da assinatura no shape do contrato da API.

    `row=None` = trial legado (pré-delta ou linha ainda ausente):
    plan trial, sem vencimento, escrita liberada. Linha presente
    mas malformada (plano fora do CHECK, data ilegível, trial sem
    trial_ends_at) levanta 503 — nunca libera por acidente.
    """
    settings = settings or _settings()
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)

    if row is None:
        plan = "trial"
        deadline = None
        manually_suspended = False
    else:
        plan = row.get("plan")
        if plan not in ("trial", "active"):
            raise _unavailable("Falha ao verificar a assinatura.")
        try:
            trial_ends_at = _parse_datetime(row.get("trial_ends_at"))
            period_ends_at = _parse_datetime(
                row.get("current_period_ends_at")
            )
        except (ValueError, TypeError):
            raise _unavailable(
                "Falha ao verificar a assinatura."
            ) from None
        if plan == "active":
            # Plano pago sem período é linha inconsistente: o
            # vencimento é o período; sem ele, 503 (fail-closed),
            # nunca "active para sempre".
            if period_ends_at is None:
                raise _unavailable("Falha ao verificar a assinatura.")
            deadline = period_ends_at
        else:
            if trial_ends_at is None:
                raise _unavailable("Falha ao verificar a assinatura.")
            deadline = trial_ends_at
        # Varredura nº 5: suspensão manual presente mas não-bool
        # (ex.: "true" em texto) era lida como False — fail-open
        # silencioso numa linha malformada. Ausente/None = False
        # (coluna NOT NULL com default no delta 027); qualquer
        # outro tipo é 503, como plano/data inválidos.
        raw_suspended = row.get("manually_suspended")
        if raw_suspended is None:
            manually_suspended = False
        elif isinstance(raw_suspended, bool):
            manually_suspended = raw_suspended
        else:
            raise _unavailable("Falha ao verificar a assinatura.")

    try:
        state, grace_ends_at, read_only = derive_state(
            plan, deadline, manually_suspended, moment
        )
    except OverflowError:
        # Vencimento perto do ano 9999: deadline + 7 dias estoura
        # o datetime. Linha assim é malformada p/ a API: 503
        # genérico (A4), nunca exceção solta/500.
        raise _unavailable("Falha ao verificar a assinatura.") from None
    limit_minutes = _voice_limit_minutes(row, settings)
    # Uso malformado (bool/NaN/infinito/texto) também é 503:
    # int(NaN) levantava ValueError solto e bool virava 1 segundo.
    if isinstance(usage_seconds, bool) or not isinstance(
        usage_seconds, (int, float)
    ):
        raise _unavailable("Falha ao verificar o uso de voz.")
    if isinstance(usage_seconds, float) and not math.isfinite(usage_seconds):
        raise _unavailable("Falha ao verificar o uso de voz.")
    used_seconds = max(0, int(usage_seconds))
    remaining_seconds = max(0, limit_minutes * 60 - used_seconds)
    support = getattr(settings, "support_contact", "") or ""
    support_contact = support.strip() if isinstance(support, str) else ""
    return {
        "clinic_id": str(clinic_id),
        "state": state,
        "plan": plan,
        "deadline_at": deadline.isoformat() if deadline else None,
        "grace_ends_at": (
            grace_ends_at.isoformat() if grace_ends_at else None
        ),
        "days_remaining": _days_remaining(deadline, moment),
        "read_only": read_only,
        "manually_suspended": manually_suspended,
        "voice_monthly_minutes_limit": limit_minutes,
        "voice_minutes_used": round(used_seconds / 60, 2),
        "voice_minutes_remaining": round(remaining_seconds / 60, 2),
        "support_contact": support_contact or None,
    }


# ---------------------------------------------------------------------------
# Leitura (assinatura + uso do mês), com fallback pré-delta
# ---------------------------------------------------------------------------
def fetch_subscription_row(
    client: Any, clinic_id: str | UUID
) -> dict[str, Any] | None:
    """Linha de clinic_subscriptions, ou None (pré-delta/sem linha).

    Erro real de banco/formato -> 503 (A4).
    """
    try:
        response = (
            client.table("clinic_subscriptions")
            .select(SUBSCRIPTION_COLUMNS)
            .eq("clinic_id", str(clinic_id))
            .limit(1)
            .execute()
        )
    except Exception as exc:
        if is_missing_table(exc, "clinic_subscriptions"):
            return None
        raise _unavailable("Falha ao verificar a assinatura.") from None
    rows = getattr(response, "data", None) or []
    if not isinstance(rows, list) or (rows and not isinstance(rows[0], dict)):
        raise _unavailable("Falha ao verificar a assinatura.")
    return rows[0] if rows else None


def fetch_voice_usage_seconds(
    client: Any,
    clinic_id: str | UUID,
    month: date | None = None,
    now: datetime | None = None,
) -> int:
    """Segundos de voz usados no mês (Fortaleza); 0 sem linha/pré-delta."""
    month_start = month or current_month_start(now)
    try:
        response = (
            client.table("voice_usage_monthly")
            .select("seconds_used")
            .eq("clinic_id", str(clinic_id))
            .eq("month", month_start.isoformat())
            .limit(1)
            .execute()
        )
    except Exception as exc:
        if is_missing_table(exc, "voice_usage_monthly"):
            return 0
        raise _unavailable("Falha ao verificar o uso de voz.") from None
    rows = getattr(response, "data", None) or []
    if not isinstance(rows, list) or (rows and not isinstance(rows[0], dict)):
        raise _unavailable("Falha ao verificar o uso de voz.")
    if not rows:
        return 0
    value = rows[0].get("seconds_used")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _unavailable("Falha ao verificar o uso de voz.")
    if isinstance(value, float) and not math.isfinite(value):
        raise _unavailable("Falha ao verificar o uso de voz.")
    return max(0, int(value))


def get_subscription_status(
    client: Any,
    clinic_id: str | UUID,
    now: datetime | None = None,
    settings: Any | None = None,
) -> dict[str, Any]:
    """Status completo (assinatura + uso de voz do mês corrente)."""
    moment = now or datetime.now(timezone.utc)
    row = fetch_subscription_row(client, clinic_id)
    usage = fetch_voice_usage_seconds(client, clinic_id, now=moment)
    return build_status(clinic_id, row, usage, settings=settings, now=moment)


# ---------------------------------------------------------------------------
# Gates
# ---------------------------------------------------------------------------
def require_writable(
    client: Any, clinic_id: str | UUID
) -> dict[str, Any]:
    """Libera a escrita ou levanta 402 (clínica somente leitura).

    Chamado DEPOIS da checagem de pertinência/papel (common.py):
    não-membro continua 404/403 e nunca aprende o estado da
    assinatura de outra clínica.
    """
    # Só a linha da assinatura: o uso de voz do mês não decide
    # escrita (e buscar seria 1 round-trip a mais por mutação).
    row = fetch_subscription_row(client, clinic_id)
    status_payload = build_status(clinic_id, row, 0)
    if status_payload["read_only"]:
        raise HTTPException(
            status_code=402,
            detail={"code": SUSPENDED_CODE, "message": SUSPENDED_MESSAGE},
        )
    return status_payload


def require_voice_allowed(
    client: Any, clinic_id: str | UUID
) -> float:
    """Libera uma nova sessão de voz; devolve os segundos restantes.

    Suspensa -> 402 subscription_suspended; limite do mês atingido
    -> 402 voice_limit_reached. O retorno é o teto de duração da
    sessão (a voz usa min(teto configurado, restantes)).
    """
    moment = datetime.now(timezone.utc)
    row = fetch_subscription_row(client, clinic_id)
    usage_seconds = fetch_voice_usage_seconds(client, clinic_id, now=moment)
    status_payload = build_status(
        clinic_id, row, usage_seconds, now=moment
    )
    if status_payload["read_only"]:
        raise HTTPException(
            status_code=402,
            detail={"code": SUSPENDED_CODE, "message": SUSPENDED_MESSAGE},
        )
    # Segundos EXATOS (o status arredonda minutos p/ exibição; o
    # teto da sessão não pode herdar esse arredondamento).
    remaining_seconds = float(
        status_payload["voice_monthly_minutes_limit"] * 60 - usage_seconds
    )
    if remaining_seconds <= 0:
        raise HTTPException(
            status_code=402,
            detail={
                "code": VOICE_LIMIT_CODE,
                "message": VOICE_LIMIT_MESSAGE,
            },
        )
    return remaining_seconds


def record_voice_usage(
    client: Any,
    clinic_id: str | UUID,
    seconds: float,
    now: datetime | None = None,
) -> None:
    """Registra os segundos de uma sessão de voz (best-effort).

    Incremento atômico via RPC record_voice_usage (delta 027) no
    mês corrente de Fortaleza (mês em que a sessão terminou).
    Falha NÃO derruba o encerramento da sessão: log só com
    clinic_id + tipo do erro (nunca conteúdo). Pré-delta, a RPC
    não existe e o registro é simplesmente perdido — o limite
    passa a valer quando o delta for aplicado.
    """
    # Varredura nº 5: teto (ceil), não piso. Com int() uma sessão
    # de 0,9 s registrava 0 — reconectar em loop rendia voz grátis
    # sem nunca encostar no limite mensal. O epsilon evita cobrar
    # 1 s a mais por erro de ponto flutuante num inteiro exato.
    try:
        if isinstance(seconds, bool) or not math.isfinite(float(seconds)):
            return
        whole_seconds = math.ceil(float(seconds) - 1e-9)
    except (TypeError, ValueError, OverflowError):
        return
    if whole_seconds <= 0:
        return
    month_start = current_month_start(now)
    try:
        client.rpc(
            "record_voice_usage",
            {
                "p_clinic_id": str(clinic_id),
                "p_month": month_start.isoformat(),
                "p_seconds": whole_seconds,
            },
        ).execute()
    except Exception as exc:
        logger.error(
            "voice_usage_record_failed clinic_id=%s error=%s",
            str(clinic_id),
            type(exc).__name__,
        )
