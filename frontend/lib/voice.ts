/**
 * Voz ao vivo (Parte 3) — tipos e helpers puros do cliente WebSocket.
 *
 * Contrato com o backend (WS /ws/voice):
 * - 1ª mensagem JSON: { type: "auth", access_token, clinic_id, session_id }
 * - O servidor responde { type: "ready" } antes de qualquer áudio.
 * - Áudio do microfone: binário PCM16 little-endian mono 16 kHz.
 * - Áudio de resposta: binário PCM16 mono 24 kHz.
 * - JSON do servidor: ready / error / interrupted / turn_complete /
 *   go_away / command. Comandos:
 *   { type: "command", command: "rotate_model" | "highlight_structure" |
 *     "clear_highlight" | "set_expression" | "set_timeline_day",
 *     payload: { ... } }
 * - Parar: enviar { type: "stop" } quando possível.
 *
 * Segurança/LGPD: nenhum áudio ou transcrição é persistido aqui (nem
 * localStorage/sessionStorage) e nenhuma chave (Gemini/service_role)
 * existe no frontend — só o access_token da sessão Supabase do próprio
 * usuário, enviado na 1ª mensagem do socket. Mensagens de erro exibidas
 * são FIXAS em pt-BR: detalhe cru do servidor nunca chega à tela.
 */

import { backendBaseUrl } from "@/lib/backend";
import type { ExpressionState, Marker3D, SessionMode, SpecialtyMode } from "@/types/dermavoice";

/** Dados mínimos da clínica passados do Server Component ao cliente. */
export interface VoiceClinic {
  id: string;
  name: string;
  specialty_mode: SpecialtyMode;
  role: string | null;
}

/** Paciente mínimo (só id + nome) para o seletor de nova sessão. */
export interface VoicePatient {
  id: string;
  full_name: string;
}

/** Sessão mínima para seleção/marcadores (sem notes/odontogram). */
export interface VoiceSession {
  id: string;
  patient_id: string;
  mode: SessionMode;
  created_at: string;
  timeline_day: number;
  expression_state: ExpressionState;
  markers_3d: Marker3D[];
}

/** Estado visual do viewer 3D, dirigido pelos comandos de voz. */
export interface ViewerState {
  /** Rotação horizontal em graus (eixo Y). */
  azimuthDeg: number;
  /** Rotação vertical em graus (eixo X), limitada a ±60. */
  elevationDeg: number;
  /** Fator de zoom (1 = padrão), limitado a 0,5–2,5. */
  zoom: number;
  highlight: {
    structureId: string | null;
    label: string | null;
    color: string;
  } | null;
  expression: ExpressionState;
  timelineDay: number;
}

export const INITIAL_VIEWER_STATE: ViewerState = {
  azimuthDeg: 0,
  elevationDeg: 0,
  zoom: 1,
  highlight: null,
  expression: "neutral",
  timelineDay: 0,
};

export type VoiceCommandName =
  | "rotate_model"
  | "highlight_structure"
  | "clear_highlight"
  | "set_expression"
  | "set_timeline_day";

export interface VoiceCommand {
  command: VoiceCommandName;
  payload: Record<string, unknown>;
}

/**
 * URL do WebSocket derivada de NEXT_PUBLIC_BACKEND_URL
 * (http→ws, https→wss) + /ws/voice. Credenciais embutidas na URL de
 * env nunca são repassadas; URL inválida cai no default de dev.
 */
export function backendWsUrl(): string {
  try {
    const parsed = new URL(backendBaseUrl());
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return "ws://localhost:8000/ws/voice";
    }
    const scheme = parsed.protocol === "https:" ? "wss:" : "ws:";
    const prefix = parsed.pathname.replace(/\/+$/, "");
    return `${scheme}//${parsed.host}${prefix}/ws/voice`;
  } catch {
    return "ws://localhost:8000/ws/voice";
  }
}

/**
 * Mensagem FIXA em pt-BR para cada close code do contrato. Nunca usa o
 * `reason` do fechamento (detalhe cru do servidor não vai à tela).
 * Retorna null para fechamento normal (1000/1001) — quem chama decide
 * o texto conforme o contexto (parada do usuário, go_away etc.).
 */
export function voiceCloseMessage(code: number): string | null {
  switch (code) {
    case 1000:
    case 1001:
      return null;
    case 4400:
      return "A sessão de voz foi encerrada por mensagens inválidas. Inicie novamente.";
    case 4401:
      return "Sessão expirada. Faça login novamente para usar a voz.";
    case 4402:
      // Comercialização: assinatura suspensa OU limite mensal de
      // minutos de voz atingido (mesmo close p/ os dois; o texto
      // cobre ambos sem afirmar a causa errada).
      return "Voz indisponível: a assinatura desta clínica está suspensa (somente leitura) ou o limite mensal de minutos de voz foi atingido. Veja o aviso de assinatura ou fale com o suporte da plataforma.";
    case 4403:
      return "Origem não permitida para a voz. Recarregue a página e tente novamente.";
    case 4404:
      return "Clínica ou sessão não encontrada para o seu usuário.";
    case 4408:
      // 4408 cobre timeout de auth, inatividade e duração máxima —
      // o texto não pode afirmar só inatividade.
      return "A sessão de voz expirou (inatividade ou duração máxima). Inicie novamente.";
    case 4413:
      return "Um trecho de áudio grande demais foi recusado. Inicie a voz novamente.";
    case 4429:
      return "Limite de sessões de voz atingido. Aguarde um pouco e tente novamente.";
    case 4502:
      return "O serviço de voz encontrou um erro. Tente novamente mais tarde.";
    case 4503:
      return "Voz indisponível no momento. Tente novamente mais tarde.";
    case 1006:
      return "Conexão de voz interrompida. Verifique sua rede e tente novamente.";
    default:
      return "A sessão de voz foi encerrada. Tente novamente.";
  }
}

const EXPRESSIONS: readonly ExpressionState[] = [
  "neutral",
  "smile",
  "frown",
  "open_mouth",
  "closed_eyes",
  "speaking",
];

export function isExpressionState(value: unknown): value is ExpressionState {
  return (
    typeof value === "string" &&
    (EXPRESSIONS as readonly string[]).includes(value)
  );
}

const COMMANDS: readonly VoiceCommandName[] = [
  "rotate_model",
  "highlight_structure",
  "clear_highlight",
  "set_expression",
  "set_timeline_day",
];

/** Valida/normaliza uma mensagem JSON do servidor como comando, ou null. */
export function parseVoiceCommand(data: unknown): VoiceCommand | null {
  if (typeof data !== "object" || data === null) return null;
  const record = data as Record<string, unknown>;
  if (record.type !== "command") return null;
  if (
    typeof record.command !== "string" ||
    !(COMMANDS as readonly string[]).includes(record.command)
  ) {
    return null;
  }
  const payload =
    typeof record.payload === "object" && record.payload !== null
      ? (record.payload as Record<string, unknown>)
      : {};
  return { command: record.command as VoiceCommandName, payload };
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

/** Primeiro número finito entre os nomes aceitos do payload, ou undefined. */
function pickNumber(
  payload: Record<string, unknown>,
  names: readonly string[],
): number | undefined {
  for (const name of names) {
    const value = payload[name];
    if (typeof value === "number" && Number.isFinite(value)) return value;
  }
  return undefined;
}

/** Primeira string não vazia (aparada, teto de 200) entre os nomes aceitos. */
function pickString(
  payload: Record<string, unknown>,
  names: readonly string[],
): string | null {
  for (const name of names) {
    const value = payload[name];
    if (typeof value === "string" && value.trim()) {
      return value.trim().slice(0, 200);
    }
  }
  return null;
}

/** Cor CSS simples e segura (hex ou nome curto), ou o padrão âmbar. */
export function safeColor(value: unknown, fallback = "#f59e0b"): string {
  if (typeof value !== "string") return fallback;
  const color = value.trim();
  if (/^#[0-9a-fA-F]{3}([0-9a-fA-F]{3}([0-9a-fA-F]{2})?)?$/.test(color)) {
    return color;
  }
  if (/^[a-zA-Z]{3,20}$/.test(color)) return color.toLowerCase();
  return fallback;
}

/**
 * Aplica um comando ao estado do viewer (função pura).
 *
 * Os nomes de campo canônicos do payload são azimuth_degrees/
 * elevation_degrees/zoom, structure/structure_id/label, expression e
 * timeline_day (contrato do backend). Aliases comuns são aceitos por
 * tolerância — valores fora de faixa são limitados, nunca quebram a tela.
 */
export function applyVoiceCommand(
  state: ViewerState,
  { command, payload }: VoiceCommand,
): ViewerState {
  switch (command) {
    case "rotate_model": {
      const azimuth = pickNumber(payload, [
        "azimuth_degrees",
        "azimuth_deg",
        "azimuth",
        "azimuthDeg",
        "yaw_deg",
        "rotation_y_deg",
      ]);
      const elevation = pickNumber(payload, [
        "elevation_degrees",
        "elevation_deg",
        "elevation",
        "elevationDeg",
        "pitch_deg",
        "rotation_x_deg",
      ]);
      const zoom = pickNumber(payload, ["zoom", "scale"]);
      return {
        ...state,
        azimuthDeg:
          azimuth === undefined ? state.azimuthDeg : clamp(azimuth, -360, 360),
        elevationDeg:
          elevation === undefined
            ? state.elevationDeg
            : clamp(elevation, -60, 60),
        zoom: zoom === undefined ? state.zoom : clamp(zoom, 0.5, 2.5),
      };
    }
    case "highlight_structure": {
      const structure = pickString(payload, ["structure"]);
      const structureId = pickString(payload, [
        "structure_id",
        "structureId",
        "id",
        "name",
        "structure",
      ]);
      const label = pickString(payload, [
        "label",
        "name",
        "structure_id",
        "structure",
      ]);
      const structureColors: Record<string, string> = {
        nerve: "#facc15",
        vessel: "#ef4444",
        muscle: "#f97316",
        bone: "#e7e5e4",
        tooth: "#38bdf8",
        gingiva: "#ec4899",
        skin: "#f59e0b",
        region: "#22c55e",
      };
      return {
        ...state,
        highlight: {
          structureId,
          label,
          color: safeColor(
            payload.color,
            structure ? (structureColors[structure] ?? "#f59e0b") : "#f59e0b",
          ),
        },
      };
    }
    case "clear_highlight":
      return { ...state, highlight: null };
    case "set_expression": {
      const raw =
        payload.expression ?? payload.expression_state ?? payload.state ?? payload.value;
      return isExpressionState(raw) ? { ...state, expression: raw } : state;
    }
    case "set_timeline_day": {
      const day = pickNumber(payload, ["timeline_day", "day", "days", "value"]);
      return day === undefined
        ? state
        : { ...state, timelineDay: clamp(Math.round(day), 0, 36500) };
    }
  }
}

/**
 * Parsers defensivos das respostas do backend (GET /patients,
 * GET /sessions, POST /sessions) para os tipos mínimos acima.
 * Aceitam array direto ou objeto com a lista numa chave conhecida;
 * itens malformados são descartados, nunca quebram a tela. Campos
 * clínicos extras (notes, odontogram, CPF...) NÃO são copiados.
 */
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

export function parseVoicePatients(data: unknown): VoicePatient[] {
  const seen = new Set<string>();
  return asRecordList(data, ["patients", "items", "results"]).flatMap(
    (item) => {
      if (typeof item !== "object" || item === null) return [];
      const record = item as Record<string, unknown>;
      if (typeof record.id !== "string" || typeof record.full_name !== "string") {
        return [];
      }
      if (seen.has(record.id)) return [];
      seen.add(record.id);
      return [{ id: record.id, full_name: record.full_name }];
    },
  );
}

function parseMarkers(data: unknown): Marker3D[] {
  if (!Array.isArray(data)) return [];
  const seen = new Set<string>();
  return data.slice(0, 200).flatMap((item) => {
    if (typeof item !== "object" || item === null) return [];
    const record = item as Record<string, unknown>;
    const position = record.position;
    if (
      typeof record.id !== "string" ||
      typeof record.label !== "string" ||
      !Array.isArray(position) ||
      position.length !== 3 ||
      !position.every((n) => typeof n === "number" && Number.isFinite(n))
    ) {
      return [];
    }
    if (seen.has(record.id)) return [];
    seen.add(record.id);
    return [
      {
        id: record.id,
        label: record.label.slice(0, 200),
        // Posição limitada ao espaço do modelo (backend valida
        // -10..10 nos marcadores de voz): coordenada absurda vinda
        // da API não pode quebrar a renderização.
        position: position.map((n) =>
          Math.min(10, Math.max(-10, n as number)),
        ) as [number, number, number],
        ...(typeof record.color === "string" ? { color: record.color } : {}),
      },
    ];
  });
}

export function parseVoiceSession(data: unknown): VoiceSession | null {
  if (typeof data !== "object" || data === null) return null;
  const record = data as Record<string, unknown>;
  if (
    typeof record.id !== "string" ||
    typeof record.patient_id !== "string" ||
    (record.mode !== "odonto" && record.mode !== "hof")
  ) {
    return null;
  }
  return {
    id: record.id,
    patient_id: record.patient_id,
    mode: record.mode,
    created_at:
      typeof record.created_at === "string" &&
      !Number.isNaN(new Date(record.created_at).getTime())
        ? record.created_at
        : "",
    timeline_day:
      typeof record.timeline_day === "number" &&
      Number.isFinite(record.timeline_day)
        ? clamp(Math.round(record.timeline_day), 0, 36500)
        : 0,
    expression_state: isExpressionState(record.expression_state)
      ? record.expression_state
      : "neutral",
    markers_3d: parseMarkers(record.markers_3d),
  };
}

export function parseVoiceSessions(data: unknown): VoiceSession[] {
  const seen = new Set<string>();
  return asRecordList(data, ["sessions", "items", "results"]).flatMap(
    (item) => {
      const session = parseVoiceSession(item);
      if (!session || seen.has(session.id)) return [];
      seen.add(session.id);
      return [session];
    },
  );
}

/** Rótulo pt-BR da expressão para a legenda do viewer. */
export function expressionLabel(expression: ExpressionState): string {
  switch (expression) {
    case "smile":
      return "sorriso";
    case "frown":
      return "expressão franzida";
    case "open_mouth":
      return "boca aberta";
    case "closed_eyes":
      return "olhos fechados";
    case "speaking":
      return "falando";
    case "neutral":
      return "neutra";
  }
}
