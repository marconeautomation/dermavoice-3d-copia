/**
 * Gestão de pacientes — tipos mínimos e helpers do cliente.
 *
 * Contrato com o backend (backend/routers/patients.py):
 * - GET    /patients?clinic_id&q?&limit&offset → lista + X-Total-Count
 *          (`q` opcional: busca por nome no servidor, sem diferenciar
 *          caixa nem acentos, em todas as páginas; o total é o do
 *          resultado filtrado)
 * - POST   /patients {clinic_id, full_name, birth_date?,
 *          lgpd_consent_at?} → 201 (owner/admin/professional)
 * - PATCH  /patients/{id} {full_name?, birth_date?,
 *          lgpd_consent_at?} — null explícito limpa campo nullable
 * - DELETE /patients/{id} → anonimização irreversível
 *          (owner/admin; nunca DELETE físico)
 *
 * LGPD: o frontend NUNCA envia CPF (não há campo de CPF na tela) e
 * nenhum endpoint devolve cpf_hash. Erro exibido é sempre mensagem
 * fixa pt-BR (backendErrorMessage).
 */

import type { SpecialtyMode } from "@/types/dermavoice";

/** Dados mínimos da clínica passados do Server Component ao cliente. */
export interface PatientsClinic {
  id: string;
  name: string;
  specialty_mode: SpecialtyMode;
  role: string | null;
}

/** Paciente ativo como a tela o usa (sem hash, sem deleted_at). */
export interface PatientListItem {
  id: string;
  full_name: string;
  birth_date: string | null;
  lgpd_consent_at: string | null;
  created_at: string;
}

/** Tamanho de página da listagem (backend aceita 1–200). */
export const PATIENTS_PAGE_SIZE = 25;

/** Teto do nome no schema do backend (PatientCreate.full_name). */
export const PATIENT_NAME_MAX = 200;

/** Teto do termo de busca `q` no backend (q ≤ 100). */
export const PATIENT_SEARCH_MAX = 100;

/**
 * Caminho de GET /patients com busca opcional no servidor.
 *
 * O termo vai aparado e limitado ao teto do backend; vazio/só espaços
 * omite o `q` (lista completa). A normalização de caixa/acentos é do
 * servidor — o cliente não altera o termo além de aparar as pontas.
 */
export function buildPatientsListPath(
  clinicId: string,
  options: { query?: string; limit?: number; offset?: number } = {},
): string {
  const params = new URLSearchParams({
    clinic_id: clinicId,
    limit: String(options.limit ?? PATIENTS_PAGE_SIZE),
    offset: String(options.offset ?? 0),
  });
  const query = (options.query ?? "").trim().slice(0, PATIENT_SEARCH_MAX);
  if (query) params.set("q", query);
  return `/patients?${params.toString()}`;
}

/** Escrita (criar/editar): owner/admin/professional. */
export function canWritePatients(role: string | null): boolean {
  return role === "owner" || role === "admin" || role === "professional";
}

/** Anonimizar: só owner/admin (matriz do backend). */
export function canAnonymizePatients(role: string | null): boolean {
  return role === "owner" || role === "admin";
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function stringOrNull(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

/** Um paciente da resposta, ou null se malformado. */
export function parsePatient(data: unknown): PatientListItem | null {
  const record = asRecord(data);
  if (
    !record ||
    typeof record.id !== "string" ||
    !record.id ||
    typeof record.full_name !== "string" ||
    !record.full_name.trim()
  ) {
    return null;
  }
  return {
    id: record.id,
    full_name: record.full_name,
    birth_date: stringOrNull(record.birth_date),
    lgpd_consent_at: stringOrNull(record.lgpd_consent_at),
    created_at: typeof record.created_at === "string" ? record.created_at : "",
  };
}

/** Lista de pacientes de GET /patients (parse defensivo). */
export function parsePatients(data: unknown): PatientListItem[] {
  if (!Array.isArray(data)) return [];
  const seen = new Set<string>();
  return data.flatMap((item) => {
    const patient = parsePatient(item);
    if (!patient || seen.has(patient.id)) return [];
    seen.add(patient.id);
    return [patient];
  });
}

/** Total de X-Total-Count, ou null se ausente/inválido. */
export function parseTotalCount(header: string | null): number | null {
  if (header === null) return null;
  const total = Number(header);
  return Number.isInteger(total) && total >= 0 ? total : null;
}

/** "1990-05-12" → "12/05/1990" (sem fuso: é data de calendário). */
export function formatBirthDate(isoDate: string | null): string {
  if (!isoDate) return "Não informado";
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(isoDate);
  if (!match) return "Não informado";
  // Data impossível (40/13/2026) não é exibida como se fosse real.
  const [year, month, day] = [Number(match[1]), Number(match[2]), Number(match[3])];
  const parsed = new Date(Date.UTC(year, month - 1, day));
  if (
    parsed.getUTCFullYear() !== year ||
    parsed.getUTCMonth() !== month - 1 ||
    parsed.getUTCDate() !== day
  ) {
    return "Não informado";
  }
  return `${match[3]}/${match[2]}/${match[1]}`;
}

/** Instante ISO → data/hora pt-BR, ou null se inválido. */
export function formatConsentAt(iso: string | null): string | null {
  if (!iso) return null;
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return null;
  return parsed.toLocaleString("pt-BR");
}

