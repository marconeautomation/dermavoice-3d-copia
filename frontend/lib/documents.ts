/**
 * Documentos clínicos (Parte 4: TCLE/PDF, orçamento e logo) — tipos
 * mínimos e helpers do cliente.
 *
 * Contrato com o backend:
 * - POST /clinics/{clinic_id}/documents/tcle → 201 {id, download_url, ...}
 * - GET  /clinics/{clinic_id}/documents?limit=50&offset=0 → lista
 * - GET  /clinics/{clinic_id}/documents/{id}/download → PDF (blob)
 * - POST /clinics/{clinic_id}/budgets → 201 (dinheiro como string
 *   "1234.56"; total oficial calculado no servidor)
 * - GET  /clinics/{clinic_id}/budgets → lista; .../{id}/download → PDF
 * - POST /clinics/{clinic_id}/logo {image_base64} (owner/admin)
 * - GET  /clinics/{clinic_id}/logo → imagem (blob) ou 404
 * - DELETE /clinics/{clinic_id}/logo → {deleted: true}
 *
 * Segurança/LGPD: snapshot 3D e logo trafegam só em memória (nunca
 * localStorage/sessionStorage) e erro exibido é sempre mensagem
 * fixa pt-BR (backendErrorMessage) — detalhe cru do
 * servidor nunca chega à tela. Sem lógica de servidor neste módulo.
 */

import { backendFetch } from "@/lib/backend";
import type {
  BudgetItem,
  ConsentDocument,
  SessionMode,
  SpecialtyMode,
  TreatmentBudget,
} from "@/types/dermavoice";

/** Dados mínimos da clínica passados do Server Component ao cliente. */
export interface DocumentsClinic {
  id: string;
  name: string;
  specialty_mode: SpecialtyMode;
  cro_responsavel: string | null;
  role: string | null;
}

/** Paciente mínimo (id + nome + nascimento) para o seletor. */
export interface DocumentPatient {
  id: string;
  full_name: string;
  birth_date: string | null;
}

/** Sessão mínima (id + paciente + modo + data) para vínculo opcional. */
export interface DocumentSession {
  id: string;
  patient_id: string;
  mode: SessionMode;
  created_at: string;
}

/** Teto do logo aceito no cliente (o servidor valida de novo). */
export const LOGO_MAX_BYTES = 2 * 1024 * 1024;
export const LOGO_ACCEPTED_TYPES: readonly string[] = [
  "image/png",
  "image/jpeg",
];

/** Teto do snapshot 3D no backend (4 MiB de imagem). */
export const SNAPSHOT_MAX_BYTES = 4 * 1024 * 1024;
/** Teto do valor unitário de item de orçamento no backend. */
export const UNIT_PRICE_MAX = 1_000_000;
/** Teto de itens por orçamento no backend. */
export const BUDGET_ITEMS_MAX = 50;

// ---------------------------------------------------------------------------
// Moeda pt-BR
// ---------------------------------------------------------------------------

/**
 * Converte texto monetário pt-BR para número, ou null se inválido.
 *
 * Aceita "1.234,56", "1234,56", "1234.56", "1.234" (milhar pt-BR),
 * "1234", "0,99", com "R$" e espaços opcionais. Rejeita negativo,
 * mais de 2 casas decimais, separadores fora de lugar ("12.34,56",
 * "1,234.56") e qualquer outro caractere. A conversão passa por
 * centavos inteiros para não introduzir erro de float.
 */
export function parseMoneyPtBr(input: string): number | null {
  const text = input
    .trim()
    .replace(/^R\$\s*/i, "")
    .replace(/[\s ]/g, "");
  if (!text || text.startsWith("-") || text.startsWith("+")) return null;

  let cents: number | null = null;
  if (text.includes(",")) {
    // Decimal com vírgula: parte inteira com ou sem milhar por ponto.
    const match = /^(\d{1,3}(?:\.\d{3})+|\d+),(\d{1,2})$/.exec(text);
    if (!match) return null;
    const integer = match[1].replace(/\./g, "");
    cents = Number(integer) * 100 + Number(match[2].padEnd(2, "0"));
  } else if (/^\d{1,3}(?:\.\d{3})+$/.test(text)) {
    // Só pontos em grupos de 3: milhar pt-BR ("1.234" = 1234).
    cents = Number(text.replace(/\./g, "")) * 100;
  } else if (/^\d+\.\d{1,2}$/.test(text)) {
    // Ponto decimal ("1234.56"), tolerado para quem digita assim.
    const [integer, fraction] = text.split(".");
    cents = Number(integer) * 100 + Number(fraction.padEnd(2, "0"));
  } else if (/^\d+$/.test(text)) {
    cents = Number(text) * 100;
  } else {
    return null;
  }

  if (!Number.isSafeInteger(cents) || cents < 0 || cents > 99_999_999_999) {
    return null;
  }
  return cents / 100;
}

/** Centavos inteiros de um valor já parseado (prévia sem erro de float). */
export function moneyToCents(value: number): number {
  return Math.round(value * 100);
}

const BRL_FORMAT = new Intl.NumberFormat("pt-BR", {
  style: "currency",
  currency: "BRL",
});

/**
 * Formata dinheiro para exibição ("R$ 1.234,56"). Aceita número ou a
 * string decimal do backend ("1234.56"); inválido vira "—".
 */
export function formatMoneyPtBr(
  value: number | string | null | undefined,
): string {
  const numeric =
    typeof value === "string" ? Number(value) : (value ?? Number.NaN);
  if (!Number.isFinite(numeric)) return "—";
  return BRL_FORMAT.format(numeric);
}

// ---------------------------------------------------------------------------
// Datas (exibição pt-BR)
// ---------------------------------------------------------------------------

/**
 * Data pt-BR sem deslocamento de fuso: "2026-12-06" (birth_date /
 * valid_until só-data) é formatado pelos componentes; datetime ISO
 * passa pelo Date. Inválido/ausente vira "".
 */
export function formatDatePtBr(value: string | null | undefined): string {
  if (!value) return "";
  const dateOnly = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value.trim());
  if (dateOnly) {
    const year = Number(dateOnly[1]);
    const month = Number(dateOnly[2]);
    const day = Number(dateOnly[3]);
    // Data impossível (31/02) não é exibida como se fosse real.
    const parsed = new Date(Date.UTC(year, month - 1, day));
    if (
      parsed.getUTCFullYear() !== year ||
      parsed.getUTCMonth() !== month - 1 ||
      parsed.getUTCDate() !== day
    ) {
      return "";
    }
    return `${dateOnly[3]}/${dateOnly[2]}/${dateOnly[1]}`;
  }
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "";
  return parsed.toLocaleDateString("pt-BR");
}

/** Data + hora pt-BR para created_at; inválido/ausente vira "". */
export function formatDateTimePtBr(
  value: string | null | undefined,
): string {
  if (!value) return "";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "";
  return parsed.toLocaleString("pt-BR");
}

// ---------------------------------------------------------------------------
// Base64 (snapshot/logo — só em memória, sem prefixo data:)
// ---------------------------------------------------------------------------

/** Remove o prefixo "data:...;base64," de uma data URL, se houver. */
export function dataUrlToBase64(dataUrl: string): string {
  const comma = dataUrl.indexOf(",");
  return dataUrl.startsWith("data:") && comma >= 0
    ? dataUrl.slice(comma + 1)
    : dataUrl;
}

/**
 * PNG do canvas do viewer 3D como base64 puro (sem prefixo), ou null
 * se o canvas ainda não desenhou / o navegador recusou a leitura.
 * Exige preserveDrawingBuffer no Canvas (ModelViewer, Parte 4).
 *
 * Varredura 3: canvas grande (janela ampla, DPR alto, modelo
 * importado denso) gerava PNG acima do teto de 4 MiB do backend e a
 * captura simplesmente falhava. Reduz p/ no máximo 1920 px no maior
 * lado antes de codificar — o TCLE exibe a imagem a 150 mm, ou seja,
 * ~325 dpi, sem perda visível no papel.
 */
export function canvasToPngBase64(canvas: HTMLCanvasElement): string | null {
  try {
    if (canvas.width === 0 || canvas.height === 0) return null;
    const maxBase64Chars = Math.ceil((SNAPSHOT_MAX_BYTES * 4) / 3);
    // 1920 px basta p/ o papel; se o PNG ainda passar de 4 MiB
    // (mesh muito densa/ruído), reduz em degraus em vez de falhar a
    // captura pedindo p/ "reduzir a janela" (o canvas já estava
    // limitado a 1920 — a janela não mudava nada).
    for (const maxSide of [1920, 1440, 1080, 800, 560]) {
      let source: HTMLCanvasElement = canvas;
      if (Math.max(canvas.width, canvas.height) > maxSide) {
        const scale = maxSide / Math.max(canvas.width, canvas.height);
        const scaled = document.createElement("canvas");
        scaled.width = Math.max(1, Math.round(canvas.width * scale));
        scaled.height = Math.max(1, Math.round(canvas.height * scale));
        const context = scaled.getContext("2d");
        if (!context) return null;
        context.drawImage(canvas, 0, 0, scaled.width, scaled.height);
        source = scaled;
      }
      const base64 = dataUrlToBase64(source.toDataURL("image/png"));
      if (base64.length > 0 && base64.length <= maxBase64Chars) {
        return base64;
      }
      if (Math.max(canvas.width, canvas.height) <= maxSide) {
        // Canvas já menor que o degrau e mesmo assim grande demais:
        // os degraus seguintes reduzem de verdade, então continua.
        continue;
      }
    }
    return null;
  } catch {
    return null;
  }
}

/** Arquivo (logo) como base64 puro, em blocos p/ não estourar a pilha. */
export async function fileToBase64(file: Blob): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  const chunkSize = 0x8000;
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    binary += String.fromCharCode(
      ...bytes.subarray(offset, offset + chunkSize),
    );
  }
  return btoa(binary);
}

/**
 * Valida o logo no cliente antes do upload. Retorna a mensagem fixa
 * pt-BR do problema, ou null se o arquivo está aceitável (o servidor
 * valida tipo/tamanho de novo — isto é só retorno rápido).
 */
export function logoFileError(file: File): string | null {
  if (!LOGO_ACCEPTED_TYPES.includes(file.type)) {
    return "Envie uma imagem PNG ou JPEG de até 2 MiB.";
  }
  if (file.size === 0 || file.size > LOGO_MAX_BYTES) {
    return "Envie uma imagem PNG ou JPEG de até 2 MiB.";
  }
  return null;
}

// ---------------------------------------------------------------------------
// Download autenticado (blob)
// ---------------------------------------------------------------------------

/** Teto do PDF baixado (o backend também limita a 16 MiB). */
export const PDF_DOWNLOAD_MAX_BYTES = 16 * 1024 * 1024;

/**
 * Lê o corpo como Blob com teto DURANTE a leitura: `res.blob()`
 * sem teto acumulava um corpo patológico inteiro na memória antes
 * de qualquer conferência. Acima do teto devolve null.
 */
async function readBlobCapped(
  res: Response,
  maxBytes: number,
): Promise<Blob | null> {
  const declared = Number(res.headers.get("content-length") ?? "0");
  if (declared > maxBytes) {
    await res.body?.cancel().catch(() => undefined);
    return null;
  }
  const type = (res.headers.get("content-type") ?? "")
    .split(";")[0]
    .trim()
    .toLowerCase();
  if (!res.body) {
    const blob = await res.blob();
    return blob.size > 0 && blob.size <= maxBytes ? blob : null;
  }
  const reader = res.body.getReader();
  const chunks: Uint8Array[] = [];
  let received = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    received += value.byteLength;
    if (received > maxBytes) {
      await reader.cancel().catch(() => undefined);
      return null;
    }
    chunks.push(value);
  }
  if (received === 0) return null;
  return new Blob(chunks as BlobPart[], { type });
}

export type BackendBlobResult =
  | { ok: true; blob: Blob }
  | { ok: false; status: number | null };

/**
 * GET autenticado que devolve blob (PDF do TCLE/orçamento, imagem do
 * logo). Erro de rede/timeout vira status null — quem chama exibe a
 * mensagem fixa correspondente, nunca detalhe cru.
 */
export async function fetchBackendBlob(
  path: string,
  accessToken: string,
  timeoutMs = 60_000,
  maxBytes: number = PDF_DOWNLOAD_MAX_BYTES,
): Promise<BackendBlobResult> {
  try {
    const res = await backendFetch(
      path,
      accessToken,
      { method: "GET", cache: "no-store" },
      // Sem retry: 503 aqui pode ser saturação do semáforo de
      // documentos — retentar em seguida só amplifica a saturação.
      { timeoutMs, retries: 0 },
    );
    if (!res.ok) return { ok: false, status: res.status };
    const blob = await readBlobCapped(res, maxBytes);
    return blob ? { ok: true, blob } : { ok: false, status: null };
  } catch {
    return { ok: false, status: null };
  }
}

/** Nome de arquivo do Content-Disposition, se o backend mandar um seguro. */
function filenameFromDisposition(header: string | null): string | null {
  if (!header) return null;
  const encoded = /filename\*=UTF-8''([^;]+)/i.exec(header);
  const plain = /filename="?([^";]+)"?/i.exec(header);
  const raw = encoded?.[1] ?? plain?.[1];
  if (!raw) return null;
  try {
    // Só o nome final, sem caminho nem caracteres de controle.
    const name = decodeURIComponent(raw)
      .split(/[\\/]/)
      .pop()
      ?.replace(/[\u0000-\u001f\u007f]/g, "")
      .trim();
    return name && name.length <= 200 ? name : null;
  } catch {
    return null;
  }
}

export type BackendDownloadResult =
  | { ok: true }
  | { ok: false; status: number | null };

/**
 * Baixa um arquivo do backend com o token da sessão (o PDF não é
 * público: link direto sem Authorization não funciona) e dispara o
 * download no navegador via object URL temporária, revogada em
 * seguida. `fallbackFilename` vale quando não há Content-Disposition.
 */
export async function downloadBackendFile(
  path: string,
  accessToken: string,
  fallbackFilename: string,
  timeoutMs = 60_000,
): Promise<BackendDownloadResult> {
  let res: Response;
  try {
    res = await backendFetch(
      path,
      accessToken,
      { method: "GET", cache: "no-store" },
      // Sem retry automático: o download é AUDITADO no servidor —
      // retentar após timeout/5xx duplicaria a linha de auditoria e
      // o download do Storage. Quem retenta é o usuário, no botão.
      { timeoutMs, retries: 0 },
    );
  } catch {
    return { ok: false, status: null };
  }
  if (!res.ok) return { ok: false, status: res.status };

  try {
    const blob = await readBlobCapped(res, PDF_DOWNLOAD_MAX_BYTES);
    if (!blob) return { ok: false, status: null };
    // 200 com HTML/JSON (proxy/página de erro) não é o PDF: não
    // salvar lixo com nome .pdf fingindo sucesso.
    if (
      blob.type &&
      blob.type !== "application/pdf" &&
      blob.type !== "application/octet-stream"
    ) {
      return { ok: false, status: null };
    }
    const filename =
      filenameFromDisposition(res.headers.get("Content-Disposition")) ??
      fallbackFilename;
    const objectUrl = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = objectUrl;
    anchor.download = filename;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    // Revoga depois do clique ter sido processado pelo navegador.
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 5000);
    return { ok: true };
  } catch {
    return { ok: false, status: null };
  }
}

// ---------------------------------------------------------------------------
// Parsers defensivos das respostas do backend
// ---------------------------------------------------------------------------

function asRecordList(data: unknown, keys: readonly string[]): unknown[] {
  if (Array.isArray(data)) return data;
  if (typeof data === "object" && data !== null) {
    const record = data as Record<string, unknown>;
    for (const key of keys) {
      if (Array.isArray(record[key])) return record[key] as unknown[];
    }
  }
  return [];
}

function asRecord(data: unknown): Record<string, unknown> | null {
  return typeof data === "object" && data !== null
    ? (data as Record<string, unknown>)
    : null;
}

function stringOrNull(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

/** Dinheiro do backend: string decimal; número tolerado e normalizado. */
function moneyString(value: unknown): string | null {
  if (typeof value === "string" && /^-?\d+(\.\d+)?$/.test(value.trim())) {
    return value.trim();
  }
  if (typeof value === "number" && Number.isFinite(value)) {
    return value.toFixed(2);
  }
  return null;
}

/**
 * Pacientes mínimos de GET /patients. Campos extras (notas, hash,
 * consentimento...) NÃO são copiados para o cliente.
 */
export function parseDocumentPatients(data: unknown): DocumentPatient[] {
  return asRecordList(data, ["patients", "items", "results"]).flatMap(
    (item) => {
      const record = asRecord(item);
      if (
        !record ||
        typeof record.id !== "string" ||
        typeof record.full_name !== "string"
      ) {
        return [];
      }
      return [
        {
          id: record.id,
          full_name: record.full_name,
          birth_date: stringOrNull(record.birth_date),
        },
      ];
    },
  );
}

/** Sessões mínimas de GET /sessions (sem notes/odontogram/markers). */
export function parseDocumentSessions(data: unknown): DocumentSession[] {
  return asRecordList(data, ["sessions", "items", "results"]).flatMap(
    (item) => {
      const record = asRecord(item);
      if (
        !record ||
        typeof record.id !== "string" ||
        typeof record.patient_id !== "string" ||
        (record.mode !== "odonto" && record.mode !== "hof")
      ) {
        return [];
      }
      return [
        {
          id: record.id,
          patient_id: record.patient_id,
          mode: record.mode,
          created_at:
            typeof record.created_at === "string" ? record.created_at : "",
        },
      ];
    },
  );
}

/** Um TCLE da resposta (POST ou item da lista), ou null se malformado. */
export function parseConsentDocument(data: unknown): ConsentDocument | null {
  const outer = asRecord(data);
  const record = outer
    ? (asRecord(outer.document) ?? asRecord(outer.consent_document) ?? outer)
    : null;
  // Só o id é indispensável (download): a resposta do POST pode não
  // repetir patient_id, e mesmo assim o documento foi gerado.
  if (!record || typeof record.id !== "string") {
    return null;
  }
  return {
    id: record.id,
    ...(stringOrNull(record.clinic_id)
      ? { clinic_id: record.clinic_id as string }
      : {}),
    patient_id:
      typeof record.patient_id === "string" ? record.patient_id : "",
    session_id: stringOrNull(record.session_id),
    storage_path:
      typeof record.storage_path === "string" ? record.storage_path : "",
    signed_at: stringOrNull(record.signed_at),
    created_at:
      typeof record.created_at === "string" ? record.created_at : "",
    ...(stringOrNull(record.download_url)
      ? { download_url: record.download_url as string }
      : {}),
  };
}

export function parseConsentDocuments(data: unknown): ConsentDocument[] {
  return asRecordList(data, ["documents", "items", "results"]).flatMap(
    (item) => {
      const document = parseConsentDocument(item);
      return document ? [document] : [];
    },
  );
}

function parseBudgetItems(data: unknown): BudgetItem[] {
  if (!Array.isArray(data)) return [];
  return data.flatMap((item) => {
    const record = asRecord(item);
    if (!record || typeof record.description !== "string") return [];
    const quantity =
      typeof record.quantity === "number" &&
      Number.isFinite(record.quantity)
        ? record.quantity
        : 1;
    const unitPrice = moneyString(record.unit_price) ?? "0.00";
    const lineTotal =
      moneyString(record.line_total) ??
      (quantity * Number(unitPrice)).toFixed(2);
    return [
      {
        description: record.description,
        quantity,
        unit_price: unitPrice,
        line_total: lineTotal,
      },
    ];
  });
}

/** Um orçamento da resposta (POST ou item da lista), ou null. */
export function parseTreatmentBudget(data: unknown): TreatmentBudget | null {
  const outer = asRecord(data);
  const record = outer
    ? (asRecord(outer.budget) ?? asRecord(outer.treatment_budget) ?? outer)
    : null;
  if (!record || typeof record.id !== "string") return null;
  const total = moneyString(record.total);
  if (total === null) return null;
  return {
    id: record.id,
    ...(stringOrNull(record.clinic_id)
      ? { clinic_id: record.clinic_id as string }
      : {}),
    ...(stringOrNull(record.patient_id)
      ? { patient_id: record.patient_id as string }
      : {}),
    session_id: stringOrNull(record.session_id),
    items: parseBudgetItems(record.items),
    subtotal: moneyString(record.subtotal) ?? total,
    discount_type:
      record.discount_type === "percent" ||
      record.discount_type === "amount"
        ? record.discount_type
        : null,
    discount_value:
      moneyString(record.discount_value) ??
      (typeof record.discount_value === "number" &&
      Number.isFinite(record.discount_value)
        ? record.discount_value
        : null),
    discount_amount: moneyString(record.discount_amount) ?? "0.00",
    total,
    currency: stringOrNull(record.currency) ?? "BRL",
    validity_days:
      typeof record.validity_days === "number" &&
      Number.isFinite(record.validity_days)
        ? record.validity_days
        : 0,
    valid_until:
      typeof record.valid_until === "string" ? record.valid_until : "",
    notes: stringOrNull(record.notes),
    ...(typeof record.created_at === "string"
      ? { created_at: record.created_at }
      : {}),
    ...(stringOrNull(record.download_url)
      ? { download_url: record.download_url as string }
      : {}),
  };
}

export function parseTreatmentBudgets(data: unknown): TreatmentBudget[] {
  return asRecordList(data, ["budgets", "items", "results"]).flatMap(
    (item) => {
      const budget = parseTreatmentBudget(item);
      return budget ? [budget] : [];
    },
  );
}
