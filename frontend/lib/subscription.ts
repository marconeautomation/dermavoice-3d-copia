/**
 * Assinatura da clínica (comercialização) — tipos, parse defensivo e
 * lógica pura do banner. Sem fetch aqui (mesmo padrão de
 * lib/patients.ts): quem busca é o Server Component, via
 * lib/subscription-server.ts, ou o painel /admin no cliente.
 *
 * Contrato com o backend:
 * - GET /clinics/{clinic_id}/subscription → SubscriptionStatus
 * - GET /admin/clinics?limit&offset → { clinics: AdminClinic[] }
 *   + X-Total-Count (não-admin recebe 404)
 * - POST  /admin/clinics/{id}/activate {days} → status
 * - POST  /admin/clinics/{id}/suspend → status
 * - PATCH /admin/clinics/{id}/voice-limit
 *         {voice_monthly_minutes_limit: int|null} → status
 * - Escrita com clínica suspensa → 402 (mensagem em lib/backend.ts)
 *
 * Ciclo: teste de 30 dias → carência de 7 dias → suspensa somente
 * leitura → ativa após reativação. O backend é a autoridade do
 * estado; aqui só se interpreta a resposta para exibição.
 */

export type SubscriptionState = "trial" | "active" | "grace" | "suspended";
export type SubscriptionPlan = "trial" | "active";

export interface SubscriptionStatus {
  clinic_id: string;
  state: SubscriptionState;
  plan: SubscriptionPlan;
  /** Vencimento do teste/assinatura (ISO), ou null se não houver. */
  deadline_at: string | null;
  /** Fim da carência (ISO), quando em carência/suspensa. */
  grace_ends_at: string | null;
  /**
   * Dias civis (America/Fortaleza) até o VENCIMENTO, ou null sem
   * vencimento. Na carência/suspensa o vencimento já passou e o
   * backend devolve 0 — dias de carência restantes se calculam de
   * grace_ends_at (daysUntilFortaleza), nunca daqui.
   */
  days_remaining: number | null;
  /** true = clínica somente leitura (suspensa). */
  read_only: boolean;
  manually_suspended: boolean;
  voice_monthly_minutes_limit: number;
  voice_minutes_used: number;
  voice_minutes_remaining: number;
  /** Como falar com o suporte p/ reativar, quando configurado. */
  support_contact: string | null;
}

/** Clínica na listagem de /admin (status + nome e criação). */
export interface AdminClinic {
  clinic_id: string;
  name: string;
  created_at: string | null;
  state: SubscriptionState;
  plan: SubscriptionPlan;
  deadline_at: string | null;
  grace_ends_at: string | null;
  days_remaining: number | null;
  read_only: boolean;
  manually_suspended: boolean;
  voice_monthly_minutes_limit: number;
  voice_minutes_used: number;
  voice_minutes_remaining: number;
}

/** Tamanho de página da listagem de /admin. */
export const ADMIN_CLINICS_PAGE_SIZE = 50;

/** Dias de antecedência do aviso de vencimento (teste/ativa). */
export const SUBSCRIPTION_WARNING_DAYS = 7;

const STATES: readonly SubscriptionState[] = [
  "trial",
  "active",
  "grace",
  "suspended",
];
const PLANS: readonly SubscriptionPlan[] = ["trial", "active"];

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

/** ISO válido ou null (data impossível não é exibida como real). */
function isoOrNull(value: unknown): string | null {
  if (typeof value !== "string" || !value) return null;
  return Number.isNaN(new Date(value).getTime()) ? null : value;
}

function intOrNull(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) ? value : null;
}

/** Número finito não-negativo; ausente/inválido vira 0 (só exibição). */
function nonNegativeNumber(value: unknown): number {
  return typeof value === "number" &&
    Number.isFinite(value) &&
    value >= 0
    ? value
    : 0;
}

function parseStateFields(record: Record<string, unknown>): {
  state: SubscriptionState;
  plan: SubscriptionPlan;
  deadline_at: string | null;
  grace_ends_at: string | null;
  days_remaining: number | null;
  read_only: boolean;
  manually_suspended: boolean;
  voice_monthly_minutes_limit: number;
  voice_minutes_used: number;
  voice_minutes_remaining: number;
} | null {
  const state = STATES.find((item) => item === record.state);
  const plan = PLANS.find((item) => item === record.plan);
  if (!state || !plan) return null;
  const daysRemaining = intOrNull(record.days_remaining);
  return {
    state,
    plan,
    deadline_at: isoOrNull(record.deadline_at),
    grace_ends_at: isoOrNull(record.grace_ends_at),
    // Backend nunca devolve negativo (piso 0); clamp p/ payload
    // malformado não exibir "-3 dias" no /admin.
    days_remaining:
      daysRemaining === null ? null : Math.max(0, daysRemaining),
    // Suspensa é somente leitura mesmo se o campo vier ausente/
    // malformado: falhar fechado na exibição (o backend continua
    // sendo quem recusa a escrita com 402). Suspensão manual idem:
    // no backend ela prevalece sobre as datas e o estado.
    read_only:
      record.read_only === true ||
      state === "suspended" ||
      record.manually_suspended === true,
    manually_suspended: record.manually_suspended === true,
    voice_monthly_minutes_limit: Math.round(
      nonNegativeNumber(record.voice_monthly_minutes_limit),
    ),
    voice_minutes_used: nonNegativeNumber(record.voice_minutes_used),
    voice_minutes_remaining: nonNegativeNumber(
      record.voice_minutes_remaining,
    ),
  };
}

/** Status de GET /clinics/{id}/subscription, ou null se malformado. */
export function parseSubscriptionStatus(
  data: unknown,
): SubscriptionStatus | null {
  const record = asRecord(data);
  if (!record || typeof record.clinic_id !== "string" || !record.clinic_id) {
    return null;
  }
  const fields = parseStateFields(record);
  if (!fields) return null;
  const support =
    typeof record.support_contact === "string"
      ? record.support_contact.trim().slice(0, 200)
      : "";
  return {
    clinic_id: record.clinic_id,
    ...fields,
    support_contact: support || null,
  };
}

/** Uma clínica de GET /admin/clinics, ou null se malformada. */
export function parseAdminClinic(data: unknown): AdminClinic | null {
  const record = asRecord(data);
  if (
    !record ||
    typeof record.clinic_id !== "string" ||
    !record.clinic_id ||
    typeof record.name !== "string" ||
    !record.name.trim()
  ) {
    return null;
  }
  const fields = parseStateFields(record);
  if (!fields) return null;
  return {
    clinic_id: record.clinic_id,
    name: record.name,
    created_at: isoOrNull(record.created_at),
    ...fields,
  };
}

/** Lista de GET /admin/clinics ({ clinics: [...] }, parse defensivo). */
export function parseAdminClinics(data: unknown): AdminClinic[] {
  const record = asRecord(data);
  const list = record && Array.isArray(record.clinics) ? record.clinics : null;
  if (!list) return [];
  const seen = new Set<string>();
  return list.flatMap((item) => {
    const clinic = parseAdminClinic(item);
    if (!clinic || seen.has(clinic.clinic_id)) return [];
    seen.add(clinic.clinic_id);
    return [clinic];
  });
}

/** Rótulo pt-BR do estado da assinatura. */
export function subscriptionStateLabel(state: SubscriptionState): string {
  switch (state) {
    case "trial":
      return "Período de teste";
    case "active":
      return "Ativa";
    case "grace":
      return "Carência";
    case "suspended":
      return "Suspensa (somente leitura)";
  }
}

/**
 * ISO do backend → instante. O backend sempre manda timestamptz com
 * fuso; defensivo p/ o resto: data pura (AAAA-MM-DD) é marco de
 * calendário (não meia-noite UTC, que em Fortaleza cairia no dia
 * anterior) e datetime sem fuso é lido como UTC (nunca no fuso de
 * quem renderiza — servidor na Vercel é UTC, navegador do admin
 * pode não ser, e a mesma data mudava conforme a tela).
 */
function parseSubscriptionInstant(
  iso: string,
): { dateOnly: string } | { instant: Date } | null {
  const text = iso.trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) {
    const [year, month, day] = text.split("-").map(Number);
    const check = new Date(Date.UTC(year, month - 1, day));
    if (
      check.getUTCFullYear() !== year ||
      check.getUTCMonth() !== month - 1 ||
      check.getUTCDate() !== day
    ) {
      return null;
    }
    return { dateOnly: text };
  }
  const hasTimezone = /(?:z|[+-]\d{2}:?\d{2})$/i.test(text);
  const parsed = new Date(hasTimezone ? text : `${text}Z`);
  return Number.isNaN(parsed.getTime()) ? null : { instant: parsed };
}

/**
 * Instante ISO → data pt-BR no fuso da clínica (America/Fortaleza),
 * ou null se inválido. Sem hora: vencimento é marco de calendário
 * para quem lê o banner.
 */
export function formatSubscriptionDate(iso: string | null): string | null {
  if (!iso) return null;
  const parsed = parseSubscriptionInstant(iso);
  if (!parsed) return null;
  if ("dateOnly" in parsed) {
    const [year, month, day] = parsed.dateOnly.split("-");
    return `${day}/${month}/${year}`;
  }
  return new Intl.DateTimeFormat("pt-BR", {
    timeZone: "America/Fortaleza",
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
  }).format(parsed.instant);
}

/** Data civil (AAAA-MM-DD) de um instante em America/Fortaleza. */
function fortalezaCivilDate(instant: Date): string {
  // en-CA formata como AAAA-MM-DD; o fuso é o que importa aqui.
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "America/Fortaleza",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(instant);
}

/**
 * Dias civis (America/Fortaleza) de hoje até o marco ISO — mesma
 * conta do backend p/ days_remaining (0 no dia do marco e depois
 * dele), ou null se o marco é inválido/ausente.
 *
 * Existe p/ a carência: days_remaining do backend conta até o
 * VENCIMENTO (já passado na carência, logo sempre 0) — os dias de
 * carência restantes saem de grace_ends_at, não de days_remaining.
 */
export function daysUntilFortaleza(
  iso: string | null,
  now: Date = new Date(),
): number | null {
  if (!iso) return null;
  const parsed = parseSubscriptionInstant(iso);
  if (!parsed) return null;
  const target =
    "dateOnly" in parsed
      ? parsed.dateOnly
      : fortalezaCivilDate(parsed.instant);
  const today = fortalezaCivilDate(now);
  const diffMs =
    Date.parse(`${target}T00:00:00Z`) - Date.parse(`${today}T00:00:00Z`);
  return Math.max(0, Math.round(diffMs / 86_400_000));
}

/** Minutos de voz p/ exibição: pt-BR, no máximo 1 casa decimal. */
export function formatVoiceMinutes(minutes: number): string {
  return minutes.toLocaleString("pt-BR", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 1,
  });
}

/** "1 dia" / "N dias" (N já validado pelo chamador). */
function daysLabel(days: number): string {
  return days === 1 ? "1 dia" : `${days} dias`;
}

/**
 * Trecho "em X dias (DD/MM/AAAA)" / "hoje (DD/MM/AAAA)" do próximo
 * marco, a partir de days_remaining + data. Sem dias nem data,
 * devolve só o que houver (ou string vazia).
 */
function deadlinePhrase(
  daysRemaining: number | null,
  iso: string | null,
): string {
  const date = formatSubscriptionDate(iso);
  const datePart = date ? ` (${date})` : "";
  if (daysRemaining === null) {
    return date ? ` em ${date}` : "";
  }
  if (daysRemaining <= 0) return ` hoje${datePart}`;
  if (daysRemaining === 1) return ` amanhã${datePart}`;
  return ` em ${daysLabel(daysRemaining)}${datePart}`;
}

export interface SubscriptionBannerContent {
  /** warn = aviso âmbar; error = aviso forte/vermelho. */
  tone: "warn" | "error";
  /** Rótulo HUD do banner (ex.: "Assinatura · Carência"). */
  label: string;
  message: string;
}

/**
 * Lógica pura do banner: quando mostrar e o que dizer.
 * - teste/ativa: só nos últimos SUBSCRIPTION_WARNING_DAYS dias;
 * - carência: sempre (aviso forte, com os dias restantes dela);
 * - suspensa: sempre (somente leitura + como reativar);
 * - sem status (falha ao buscar): null — banner ausente, página
 *   segue normal e o backend continua recusando escrita com 402.
 */
export function subscriptionBanner(
  status: SubscriptionStatus | null,
  now: Date = new Date(),
): SubscriptionBannerContent | null {
  if (!status) return null;

  const support = (verb: string) =>
    status.support_contact
      ? ` Fale com ${status.support_contact} para ${verb}.`
      : ` Fale com o suporte da plataforma para ${verb}.`;

  // Somente leitura prevalece sobre o estado exibido: payload com
  // read_only/suspensão manual fora do estado "suspended" (backend
  // inconsistente) não pode deixar os painéis desabilitados sem
  // explicação — nem o banner de vencimento próximo no lugar dela.
  if (
    status.read_only ||
    status.manually_suspended ||
    status.state === "suspended"
  ) {
    const deadline = formatSubscriptionDate(status.deadline_at);
    return {
      tone: "error",
      label: "Assinatura · Suspensa",
      message: status.manually_suspended
        ? `Esta clínica foi suspensa pela administração da plataforma e está em modo somente leitura: você pode consultar e baixar o que já existe, mas não criar ou alterar registros nem usar a voz.${support("reativar")}`
        : `A assinatura desta clínica venceu${deadline ? ` em ${deadline}` : ""} e ela está suspensa, em modo somente leitura: você pode consultar e baixar o que já existe, mas não criar ou alterar registros nem usar a voz.${support("reativar")}`,
    };
  }

  switch (status.state) {
    case "trial":
    case "active": {
      if (
        status.days_remaining === null ||
        status.days_remaining > SUBSCRIPTION_WARNING_DAYS
      ) {
        return null;
      }
      const when = deadlinePhrase(status.days_remaining, status.deadline_at);
      return {
        tone: "warn",
        label:
          status.state === "trial"
            ? "Assinatura · Período de teste"
            : "Assinatura · Vencimento próximo",
        message:
          status.state === "trial"
            ? `Seu período de teste termina${when}. Depois disso a clínica entra em carência por 7 dias e, em seguida, fica somente leitura até a reativação.${support("ativar a assinatura")}`
            : `A assinatura desta clínica vence${when}. Renove para evitar a carência e a suspensão somente leitura.${support("renovar")}`,
      };
    }
    case "grace": {
      const deadline = formatSubscriptionDate(status.deadline_at);
      const graceEnds = formatSubscriptionDate(status.grace_ends_at);
      // days_remaining conta até o VENCIMENTO (já passado aqui,
      // sempre 0 no backend) — quem diz quanta carência resta é
      // grace_ends_at. Usar days_remaining anunciava "a carência
      // termina hoje" durante os 7 dias inteiros.
      const graceDays = daysUntilFortaleza(status.grace_ends_at, now);
      const remaining =
        graceDays !== null && graceDays > 0
          ? ` Restam ${daysLabel(graceDays)} de carência${graceEnds ? ` (até ${graceEnds})` : ""} antes de a clínica ficar somente leitura.`
          : graceDays === 0
            ? " A carência termina hoje: a partir de amanhã a clínica fica somente leitura."
            : graceEnds
              ? ` A carência vai até ${graceEnds}; depois disso a clínica fica somente leitura.`
              : " Ao fim da carência, a clínica fica somente leitura.";
      return {
        tone: "error",
        label: "Assinatura · Carência",
        message: `A assinatura desta clínica venceu${deadline ? ` em ${deadline}` : ""} e ela está no período de carência.${remaining}${support("renovar")}`,
      };
    }
    default:
      // "suspended" é tratado acima (somente leitura prevalece).
      return null;
  }
}
