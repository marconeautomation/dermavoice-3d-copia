/**
 * Modelos 3D importados da clínica — tipos e helpers puros do cliente.
 *
 * Contrato com o backend:
 * - POST   /clinics/{clinic_id}/models?kind&filename&patient_id?
 *          &session_id? com corpo BRUTO (bytes do arquivo)
 *          → 201 {id, clinic_id, patient_id, session_id, kind, format,
 *          display_name, size_bytes, created_at, download_url}
 * - GET    /clinics/{clinic_id}/models?limit&offset → lista +
 *          X-Total-Count
 * - GET    /clinics/{clinic_id}/models/{model_id}/download → bytes
 * - DELETE /clinics/{clinic_id}/models/{model_id} → {deleted: true}
 *
 * Papéis (backend é a autoridade; a UI só reflete): importar
 * owner/admin/professional, remover owner/admin, assistant só
 * lê/baixa/exibe. Formatos stl/ply/glb/obj, teto de envio de
 * 30 MiB. STL acima disso (até 128 MiB) é reduzido no cliente
 * antes do envio (lib/model-decimate.ts); PLY/GLB/OBJ acima de
 * 30 MiB são recusados com orientação. Item da lista pode trazer
 * `patient_anonymized: true`: exibição bloqueada (download 409),
 * remoção continua p/ owner/admin.
 *
 * As chamadas HTTP ficam nos componentes (backendFetch +
 * getAccessToken, padrão do projeto); aqui só tipos, constantes,
 * parse defensivo e formatação. Erro exibido é sempre mensagem fixa
 * pt-BR (backendErrorMessage) — detalhe cru nunca chega à tela.
 * Bytes do modelo exibido vivem só em memória (nunca
 * localStorage/sessionStorage). Exceção: uploadModelFile (XHR com
 * progresso) mora aqui por ser específico de modelo.
 */

import { backendBaseUrl } from "./backend";

/** Tipo clínico do modelo importado (query `kind` do upload). */
export type ModelKindImport = "dental_arch" | "face" | "other";

/** Formato do arquivo importado (extensão validada no servidor). */
export type ModelFormat = "stl" | "ply" | "glb" | "obj";

/** Modelo da clínica como a lista o usa (sem bytes). */
export interface ClinicModel {
  id: string;
  clinic_id: string | null;
  patient_id: string | null;
  session_id: string | null;
  kind: ModelKindImport;
  format: ModelFormat;
  display_name: string;
  size_bytes: number;
  created_at: string;
  download_url: string | null;
  /** Paciente vinculado anonimizado: exibição bloqueada. */
  patient_anonymized: boolean;
}

/** Modelo baixado e pronto para o viewer (bytes só em memória). */
export interface ImportedModel {
  id: string;
  display_name: string;
  kind: ModelKindImport;
  format: ModelFormat;
  data: ArrayBuffer;
}

/** Teto do arquivo ENVIADO: 30 MiB (cliente e servidor). */
export const MODEL_MAX_BYTES = 30 * 1024 * 1024;

/**
 * Teto de ENTRADA de STL p/ redução automática no cliente: 128 MiB.
 * Acima de MODEL_MAX_BYTES e até aqui, o STL é decimado antes do
 * upload (lib/model-decimate.ts); acima daqui, recusa clara.
 */
export const MODEL_STL_INPUT_MAX_BYTES = 128 * 1024 * 1024;

/** Extensões aceitas (sem ponto, minúsculas). */
export const MODEL_EXTENSIONS: readonly ModelFormat[] = [
  "stl",
  "ply",
  "glb",
  "obj",
];

/** Valor do atributo `accept` do seletor de arquivo. */
export const MODEL_ACCEPT = ".stl,.ply,.glb,.obj";

/** Tamanho de página da listagem de modelos. */
export const MODELS_PAGE_SIZE = 50;

/** Timeout (ms) de upload/download de modelo (arquivo de até 30 MiB). */
export const MODEL_TRANSFER_TIMEOUT_MS = 120_000;

export const MODEL_KIND_LABELS: Record<ModelKindImport, string> = {
  dental_arch: "Arcada dentária",
  face: "Rosto",
  other: "Outro",
};

/** Rótulo pt-BR do tipo do modelo. */
export function modelKindLabel(kind: ModelKindImport): string {
  return MODEL_KIND_LABELS[kind];
}

/** Rótulo do formato para exibição ("STL", "PLY", "GLB", "OBJ"). */
export function modelFormatLabel(format: ModelFormat): string {
  return format.toUpperCase();
}

/** Importar: owner/admin/professional. */
export function canImportModels(role: string | null): boolean {
  return role === "owner" || role === "admin" || role === "professional";
}

/** Remover: só owner/admin. */
export function canRemoveModels(role: string | null): boolean {
  return role === "owner" || role === "admin";
}

/** Extensão (minúsculas, sem ponto) do nome do arquivo, ou null. */
export function modelFileExtension(filename: string): string | null {
  const dot = filename.lastIndexOf(".");
  if (dot <= 0 || dot === filename.length - 1) return null;
  return filename.slice(dot + 1).toLowerCase();
}

/**
 * STL acima do teto de envio, mas dentro do teto de entrada: será
 * reduzido automaticamente no cliente antes do upload.
 */
export function modelFileNeedsReduction(file: {
  name: string;
  size: number;
}): boolean {
  return (
    modelFileExtension(file.name) === "stl" &&
    file.size > MODEL_MAX_BYTES &&
    file.size <= MODEL_STL_INPUT_MAX_BYTES
  );
}

/**
 * Triângulos estimados de um STL binário pelo tamanho (84 + 50n),
 * ou null se o tamanho não fecha com binário (provável ASCII —
 * contagem só depois de ler o arquivo).
 */
export function estimateBinaryStlTriangles(sizeBytes: number): number | null {
  if (sizeBytes < 84 || (sizeBytes - 84) % 50 !== 0) return null;
  return (sizeBytes - 84) / 50;
}

/**
 * Valida o arquivo no cliente antes do upload. Retorna a mensagem
 * fixa pt-BR do problema, ou null se aceitável (o servidor valida
 * extensão/tamanho/conteúdo de novo — isto é só retorno rápido).
 * STL de até 128 MiB é aceitável: acima de 30 MiB ele é reduzido
 * no cliente antes do envio, não recusado.
 */
export function modelFileError(file: { name: string; size: number }): string | null {
  const extension = modelFileExtension(file.name);
  if (
    extension === null ||
    !(MODEL_EXTENSIONS as readonly string[]).includes(extension)
  ) {
    return "Formato não suportado. Envie um arquivo STL, PLY, GLB ou OBJ.";
  }
  if (file.size === 0) {
    return "O arquivo selecionado está vazio. Escolha outro arquivo.";
  }
  if (extension === "stl" && file.size > MODEL_STL_INPUT_MAX_BYTES) {
    return "Arquivo STL grande demais: mesmo com redução automática, o limite de entrada é 128 MiB. Exporte o modelo com menos detalhes e tente novamente.";
  }
  if (extension !== "stl" && file.size > MODEL_MAX_BYTES) {
    return `Arquivo ${extension.toUpperCase()} grande demais: o limite é 30 MiB e a redução automática só vale para STL. Exporte o modelo em STL (ele será reduzido aqui antes do envio) ou reduza os detalhes no software de origem e tente novamente.`;
  }
  return null;
}

// ---------------------------------------------------------------------------
// Parse defensivo das respostas do backend
// ---------------------------------------------------------------------------

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function stringOrNull(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function isModelKind(value: unknown): value is ModelKindImport {
  return value === "dental_arch" || value === "face" || value === "other";
}

function isModelFormat(value: unknown): value is ModelFormat {
  return (
    value === "stl" || value === "ply" || value === "glb" || value === "obj"
  );
}

/** Um modelo da resposta (POST ou item da lista), ou null se malformado. */
export function parseClinicModel(data: unknown): ClinicModel | null {
  const outer = asRecord(data);
  const record = outer ? (asRecord(outer.model) ?? outer) : null;
  if (
    !record ||
    typeof record.id !== "string" ||
    !record.id ||
    !isModelKind(record.kind) ||
    !isModelFormat(record.format)
  ) {
    return null;
  }
  const displayName =
    typeof record.display_name === "string" && record.display_name.trim()
      ? record.display_name.trim().slice(0, 200)
      : "Modelo importado";
  return {
    id: record.id,
    clinic_id: stringOrNull(record.clinic_id),
    patient_id: stringOrNull(record.patient_id),
    session_id: stringOrNull(record.session_id),
    kind: record.kind,
    format: record.format,
    display_name: displayName,
    size_bytes:
      typeof record.size_bytes === "number" &&
      Number.isFinite(record.size_bytes) &&
      record.size_bytes >= 0
        ? Math.round(record.size_bytes)
        : 0,
    created_at:
      typeof record.created_at === "string" ? record.created_at : "",
    download_url: stringOrNull(record.download_url),
    // Parse defensivo: ausente/malformado = false (backend antigo).
    patient_anonymized: record.patient_anonymized === true,
  };
}

/** Lista de modelos de GET /clinics/{id}/models (parse defensivo). */
export function parseClinicModels(data: unknown): ClinicModel[] {
  let items: unknown[] = [];
  if (Array.isArray(data)) {
    items = data;
  } else {
    const record = asRecord(data);
    if (record) {
      for (const key of ["models", "items", "results"]) {
        if (Array.isArray(record[key])) {
          items = record[key] as unknown[];
          break;
        }
      }
    }
  }
  const seen = new Set<string>();
  return items.flatMap((item) => {
    const model = parseClinicModel(item);
    if (!model || seen.has(model.id)) return [];
    seen.add(model.id);
    return [model];
  });
}

/** Total de X-Total-Count, ou null se ausente/inválido. */
export function parseModelTotalCount(header: string | null): number | null {
  if (header === null) return null;
  const total = Number(header);
  return Number.isInteger(total) && total >= 0 ? total : null;
}

export type ModelDownloadBodyResult =
  | { ok: true; data: ArrayBuffer }
  | { ok: false; reason: "too_large" | "empty" | "truncated" };

/**
 * Lê o corpo do download de um modelo com teto DURANTE a leitura
 * (voz e documentos compartilham: a lógica duplicada nos painéis
 * divergia). Content-Length acima do teto recusa antes de baixar;
 * sem Content-Length (proxy/chunked), a leitura em fluxo aborta ao
 * passar do teto — `res.arrayBuffer()` sem teto acumulava o corpo
 * inteiro na memória antes de conferir o tamanho. Progresso 0–1 só
 * quando o total é declarado. Erro de rede/abort rejeita (quem
 * chama traduz p/ mensagem fixa).
 */
export async function readModelDownloadBody(
  res: Response,
  onProgress?: (fraction: number) => void,
): Promise<ModelDownloadBodyResult> {
  const declared = Number(res.headers.get("content-length") ?? "0");
  if (declared > MODEL_MAX_BYTES) {
    await res.body?.cancel().catch(() => undefined);
    return { ok: false, reason: "too_large" };
  }
  if (!res.body) {
    const data = await res.arrayBuffer();
    if (data.byteLength === 0) return { ok: false, reason: "empty" };
    if (data.byteLength > MODEL_MAX_BYTES) {
      return { ok: false, reason: "too_large" };
    }
    return { ok: true, data };
  }
  const reader = res.body.getReader();
  // Com total declarado, lê direto p/ o buffer final (sem cópia
  // dupla de até 30 MiB); sem total, junta os chunks com teto.
  const preallocated =
    declared > 0 ? new Uint8Array(declared) : null;
  const chunks: Uint8Array[] = [];
  let received = 0;
  let lastProgressPercent = -1;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    received += value.byteLength;
    if (received > MODEL_MAX_BYTES) {
      await reader.cancel().catch(() => undefined);
      return { ok: false, reason: "too_large" };
    }
    if (declared > 0 && received > declared) {
      await reader.cancel().catch(() => undefined);
      return { ok: false, reason: "truncated" };
    }
    if (preallocated) {
      const offset = received - value.byteLength;
      if (offset < declared) {
        preallocated.set(value.subarray(0, declared - offset), offset);
      }
    } else {
      chunks.push(value);
    }
    if (declared > 0 && onProgress) {
      // Só avisa quando o percentual inteiro muda: chunk pequeno
      // em rede rápida gerava um re-render por chunk.
      const percent = Math.min(100, Math.floor((received / declared) * 100));
      if (percent !== lastProgressPercent) {
        lastProgressPercent = percent;
        onProgress(percent / 100);
      }
    }
  }
  if (received === 0) return { ok: false, reason: "empty" };
  if (preallocated) {
    // Corpo divergente do Content-Length (truncado ou maior que o
    // declarado): entregar os bytes parciais ao viewer gerava erro
    // de parse confuso ou modelo cortado em silêncio.
    if (received !== declared) return { ok: false, reason: "truncated" };
    return { ok: true, data: preallocated.buffer as ArrayBuffer };
  }
  const joined = new Uint8Array(received);
  let offset = 0;
  for (const chunk of chunks) {
    joined.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return { ok: true, data: joined.buffer as ArrayBuffer };
}

// ---------------------------------------------------------------------------
// Formatação pt-BR
// ---------------------------------------------------------------------------

/** Tamanho legível ("850 B", "412 KiB", "3,4 MiB"). */
export function formatModelSize(sizeBytes: number): string {
  if (!Number.isFinite(sizeBytes) || sizeBytes < 0) return "—";
  if (sizeBytes < 1024) return `${Math.round(sizeBytes)} B`;
  const kib = sizeBytes / 1024;
  if (kib < 1024) {
    return `${kib.toLocaleString("pt-BR", { maximumFractionDigits: 0 })} KiB`;
  }
  const mib = kib / 1024;
  return `${mib.toLocaleString("pt-BR", {
    minimumFractionDigits: mib < 10 ? 1 : 0,
    maximumFractionDigits: 1,
  })} MiB`;
}

/** Instante ISO → data/hora pt-BR, ou "" se inválido/ausente. */
export function formatModelDate(iso: string | null | undefined): string {
  if (!iso) return "";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return "";
  return parsed.toLocaleString("pt-BR");
}

// ---------------------------------------------------------------------------
// Upload com progresso (XHR: fetch não reporta progresso de envio)
// ---------------------------------------------------------------------------

export interface ModelUploadResult {
  status: number;
  /** JSON da resposta já parseado, ou null se ilegível. */
  data: unknown;
}

/**
 * POST do arquivo (corpo bruto) com progresso de envio, timeout e
 * cancelamento via AbortSignal. Arquivo de até 30 MiB em rede lenta
 * sem progresso/cancelar era espera cega. Resolve com status+JSON
 * (erro HTTP não rejeita, igual ao backendFetch); rejeita só em
 * falha de rede (Error), timeout (Error name "TimeoutError") ou
 * cancelamento (Error name "AbortError").
 */
export function uploadModelFile({
  path,
  accessToken,
  file,
  timeoutMs,
  onProgress,
  signal,
}: {
  path: string;
  accessToken: string;
  /** Arquivo original ou Blob do STL já reduzido no cliente. */
  file: Blob;
  timeoutMs: number;
  /** Fração enviada 0–1, ou null se o navegador não souber o total. */
  onProgress: (fraction: number | null) => void;
  signal?: AbortSignal;
}): Promise<ModelUploadResult> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const fail = (name: string, message: string) => {
      const err = new Error(message);
      err.name = name;
      reject(err);
    };
    const onAbort = () => xhr.abort();
    if (signal) {
      if (signal.aborted) {
        fail("AbortError", "upload cancelado");
        return;
      }
      signal.addEventListener("abort", onAbort, { once: true });
    }
    const cleanup = () => signal?.removeEventListener("abort", onAbort);
    xhr.open("POST", `${backendBaseUrl()}${path}`);
    xhr.setRequestHeader("Authorization", `Bearer ${accessToken}`);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.timeout = timeoutMs;
    xhr.upload.onprogress = (event) => {
      onProgress(
        event.lengthComputable && event.total > 0
          ? Math.min(1, event.loaded / event.total)
          : null,
      );
    };
    xhr.onload = () => {
      cleanup();
      let data: unknown = null;
      try {
        data = JSON.parse(xhr.responseText) as unknown;
      } catch {
        data = null;
      }
      resolve({ status: xhr.status, data });
    };
    xhr.onerror = () => {
      cleanup();
      fail("NetworkError", "falha de rede no upload");
    };
    xhr.ontimeout = () => {
      cleanup();
      fail("TimeoutError", "tempo limite do upload");
    };
    xhr.onabort = () => {
      cleanup();
      fail("AbortError", "upload cancelado");
    };
    xhr.send(file);
  });
}
