"use client";

/**
 * Painel de voz ao vivo (Parte 3) — cliente do WS /ws/voice.
 *
 * Fluxo: selecionar sessão existente, criar uma nova (paciente + modo,
 * POST /sessions) ou usar sem sessão (voz/3D/RAG funcionam; marcadores
 * exigem sessão) → Iniciar: permissão de microfone → WebSocket →
 * 1ª mensagem {type:"auth", access_token, clinic_id, session_id} →
 * aguardar {type:"ready"} → só então enviar áudio binário PCM16 mono
 * 16 kHz (chunks ~32 ms via AudioWorklet; fallback ScriptProcessorNode
 * documentado abaixo). Resposta binária PCM16 24 kHz é reproduzida com
 * fila/jitter buffer simples; JSON traz ready/error/interrupted/
 * turn_complete/go_away/command (comandos dirigem o viewer 3D).
 *
 * LGPD: áudio e transcrição NUNCA são gravados nem persistidos (sem
 * localStorage/sessionStorage, sem download) — só trafegam em memória.
 * Nenhuma chave Gemini/service_role existe no frontend. Erros exibidos
 * são mensagens fixas em pt-BR, nunca detalhe cru do servidor.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { backendErrorMessage, backendFetch } from "@/lib/backend";
import { getAccessToken } from "@/lib/client-session";
import {
  INITIAL_VIEWER_STATE,
  applyVoiceCommand,
  backendWsUrl,
  parseVoiceCommand,
  parseVoicePatients,
  parseVoiceSession,
  parseVoiceSessions,
  voiceCloseMessage,
  type ViewerState,
  type VoiceClinic,
  type VoicePatient,
  type VoiceSession,
} from "@/lib/voice";
import { buildPatientsListPath } from "@/lib/patients";
import type { SessionMode } from "@/types/dermavoice";
import type { ModelKind } from "@/components/voice/ModelViewer";
import ModelsPanel from "@/components/voice/ModelsPanel";
import type { ImportedModel } from "@/lib/models";
import { LegalNotice, MicIcon, StopIcon } from "@/components/Brand";

// Canvas/R3F só roda no navegador.
const ModelViewer = dynamic(() => import("@/components/voice/ModelViewer"), {
  ssr: false,
  loading: () => (
    <div className="panel corners flex h-[26rem] w-full items-center justify-center gap-3 font-mono text-xs tracking-[0.2em] text-fog uppercase lg:h-[34rem]">
      <span aria-hidden="true" className="status-dot status-dot--pulse blink-soft" />
      Carregando modelo 3D…
    </div>
  ),
});

type VoiceStatus =
  | "idle"
  | "connecting"
  | "listening"
  | "speaking"
  | "error"
  | "stopped";

const STATUS_LABELS: Record<VoiceStatus, string> = {
  idle: "Pronto para iniciar",
  connecting: "Conectando…",
  listening: "Ouvindo…",
  speaking: "Falando…",
  error: "Erro na sessão de voz",
  stopped: "Sessão de voz encerrada",
};

const CAPTURE_SAMPLE_RATE = 16000;
const PLAYBACK_SAMPLE_RATE = 24000;
/** Tempo máximo aguardando o {type:"ready"} após o auth. */
const READY_TIMEOUT_MS = 20000;
/**
 * Teto de áudio enfileirado no socket (~8 s a 32 KiB/s). Com a rede
 * travada, enviar sem olhar o bufferedAmount acumulava áudio sem
 * limite na memória do navegador — e áudio velho não serve p/ uma
 * conversa ao vivo: acima do teto, o chunk é descartado.
 */
const MAX_SOCKET_BUFFERED_BYTES = 256 * 1024;

function socketReadyForAudio(socket: WebSocket | null): socket is WebSocket {
  return (
    socket !== null &&
    socket.readyState === WebSocket.OPEN &&
    socket.bufferedAmount <= MAX_SOCKET_BUFFERED_BYTES
  );
}

/** Recursos vivos de uma sessão de voz (limpos em stop/erro/unmount). */
interface VoiceResources {
  stream: MediaStream | null;
  audioContext: AudioContext | null;
  source: MediaStreamAudioSourceNode | null;
  workletNode: AudioWorkletNode | null;
  scriptNode: ScriptProcessorNode | null;
  muteGain: GainNode | null;
  socket: WebSocket | null;
  ready: boolean;
  nextPlayTime: number;
  activeSources: Set<AudioBufferSourceNode>;
  resolveReady: (() => void) | null;
  rejectReady: ((err: Error) => void) | null;
}

function newResources(): VoiceResources {
  return {
    stream: null,
    audioContext: null,
    source: null,
    workletNode: null,
    scriptNode: null,
    muteGain: null,
    socket: null,
    ready: false,
    nextPlayTime: 0,
    activeSources: new Set(),
    resolveReady: null,
    rejectReady: null,
  };
}

/** Limpeza completa e idempotente (tracks, nós, contexto, socket). */
function cleanupResources(resources: VoiceResources) {
  resources.ready = false;
  // Destrava quem aguarda o {type:"ready"} (stop/erro fatal durante
  // a conexão deixava a promise pendurada até o timeout de 20 s).
  resources.rejectReady?.(new Error("cleanup"));
  resources.resolveReady = null;
  resources.rejectReady = null;
  resources.activeSources.forEach((source) => {
    source.onended = null;
    try {
      source.stop();
    } catch {
      // Já parado: nada a fazer.
    }
    source.disconnect();
  });
  resources.activeSources.clear();
  resources.nextPlayTime = 0;
  if (resources.workletNode) {
    resources.workletNode.port.onmessage = null;
    resources.workletNode.disconnect();
    resources.workletNode = null;
  }
  if (resources.scriptNode) {
    resources.scriptNode.onaudioprocess = null;
    resources.scriptNode.disconnect();
    resources.scriptNode = null;
  }
  resources.source?.disconnect();
  resources.source = null;
  resources.muteGain?.disconnect();
  resources.muteGain = null;
  resources.stream?.getTracks().forEach((track) => {
    track.onended = null;
    track.stop();
  });
  resources.stream = null;
  if (resources.socket) {
    resources.socket.onopen = null;
    resources.socket.onmessage = null;
    resources.socket.onerror = null;
    resources.socket.onclose = null;
    if (
      resources.socket.readyState === WebSocket.OPEN ||
      resources.socket.readyState === WebSocket.CONNECTING
    ) {
      resources.socket.close(1000);
    }
    resources.socket = null;
  }
  if (resources.audioContext) {
    const context = resources.audioContext;
    resources.audioContext = null;
    void context.close().catch(() => undefined);
  }
}

function modeLabel(mode: SessionMode): string {
  return mode === "odonto" ? "Odontologia" : "Harmonização Orofacial";
}

export default function VoicePanel({
  clinic,
  patients,
  initialSessions,
  loadWarning,
  readOnly = false,
  voiceLimitReached = false,
}: {
  clinic: VoiceClinic;
  patients: VoicePatient[];
  initialSessions: VoiceSession[];
  loadWarning: string | null;
  /**
   * Clínica suspensa (assinatura): voz indisponível e modelos só
   * p/ exibição. O banner de assinatura acima do painel explica;
   * o backend também recusa a sessão de voz.
   */
  readOnly?: boolean;
  /**
   * Limite mensal de minutos de voz já atingido (status buscado no
   * servidor): iniciar é desabilitado aqui p/ não pedir microfone
   * nem criar sessão clínica que o WS recusaria com 4402. Modelos
   * e o resto seguem normais (só a voz pausa). Sem status, false —
   * quem decide é o backend.
   */
  voiceLimitReached?: boolean;
}) {
  const [status, setStatus] = useState<VoiceStatus>("idle");
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [sessions, setSessions] = useState<VoiceSession[]>(initialSessions);
  // Pacientes conhecidos: lista inicial (teto 200) + achados da
  // busca por nome no servidor ao criar sessão.
  const [knownPatients, setKnownPatients] =
    useState<VoicePatient[]>(patients);
  const [patientSearchText, setPatientSearchText] = useState("");
  const [patientSearchResults, setPatientSearchResults] = useState<
    VoicePatient[] | null
  >(null);
  const [patientSearching, setPatientSearching] = useState(false);
  const [patientSearchFailed, setPatientSearchFailed] = useState(false);
  const patientSearchGenerationRef = useRef(0);
  // "none" = sem sessão; "new" = criar; "session:<id>" = existente.
  const [selection, setSelection] = useState<string>("none");
  const [patientId, setPatientId] = useState<string>(patients[0]?.id ?? "");
  const [newMode, setNewMode] = useState<SessionMode>(
    clinic.specialty_mode === "hof" ? "hof" : "odonto",
  );
  const [viewerState, setViewerState] =
    useState<ViewerState>(INITIAL_VIEWER_STATE);
  // Modelo 3D importado em exibição (bytes só em memória).
  const [importedModel, setImportedModel] = useState<ImportedModel | null>(
    null,
  );
  // Importação de modelo em curso: a seleção de sessão (vínculo do
  // upload) fica travada até terminar/cancelar.
  const [importingModel, setImportingModel] = useState(false);
  const handleImportingChange = useCallback((importing: boolean) => {
    setImportingModel(importing);
  }, []);
  // Troca direta de clínica na URL reaproveita este componente:
  // modelo importado da clínica anterior nunca fica em exibição.
  useEffect(() => {
    setImportedModel(null);
  }, [clinic.id]);
  const resetViewerOrientation = useCallback(() => {
    setViewerState((prev) => ({
      ...prev,
      azimuthDeg: 0,
      elevationDeg: 0,
      zoom: 1,
    }));
  }, []);
  const clearViewerHighlight = useCallback(() => {
    setViewerState((prev) => ({ ...prev, highlight: null }));
  }, []);
  // Incrementar recentra a câmera do viewer (botão abaixo).
  const [recenterSignal, setRecenterSignal] = useState(0);

  const resourcesRef = useRef<VoiceResources | null>(null);
  const generationRef = useRef(0);
  const statusRef = useRef<VoiceStatus>("idle");
  const goAwayRef = useRef(false);
  const userStoppedRef = useRef(false);
  const startingRef = useRef(false);
  const refreshGenerationRef = useRef(0);
  const selectedSessionRef = useRef<string | null>(null);

  const updateStatus = useCallback((next: VoiceStatus) => {
    statusRef.current = next;
    setStatus(next);
  }, []);

  const busy =
    status === "connecting" || status === "listening" || status === "speaking";

  const selectedSession = useMemo(() => {
    if (!selection.startsWith("session:")) return null;
    const id = selection.slice("session:".length);
    return sessions.find((session) => session.id === id) ?? null;
  }, [selection, sessions]);
  useEffect(() => {
    selectedSessionRef.current = selectedSession?.id ?? null;
  }, [selectedSession]);

  const patientName = useCallback(
    (id: string) =>
      knownPatients.find((patient) => patient.id === id)?.full_name ??
      "Paciente",
    [knownPatients],
  );

  const searchPatients = useCallback(
    async (term: string): Promise<VoicePatient[] | null> => {
      try {
        const token = await getAccessToken();
        if (!token) return null;
        const res = await backendFetch(
          buildPatientsListPath(clinic.id, {
            query: term.slice(0, 100),
            limit: 50,
          }),
          token,
          { method: "GET", cache: "no-store" },
        );
        if (!res.ok) return null;
        const found = parseVoicePatients(
          await res.json().catch(() => null),
        );
        setKnownPatients((prev) => {
          const seen = new Set(prev.map((patient) => patient.id));
          return [
            ...prev,
            ...found.filter((patient) => !seen.has(patient.id)),
          ];
        });
        return found;
      } catch {
        return null;
      }
    },
    [clinic.id],
  );

  // Busca por nome no servidor com debounce (a lista inicial tem
  // teto de 200: sem busca, paciente além disso não criava sessão).
  useEffect(() => {
    const term = patientSearchText.trim();
    const generation = ++patientSearchGenerationRef.current;
    if (!term) {
      setPatientSearchResults(null);
      setPatientSearching(false);
      setPatientSearchFailed(false);
      return;
    }
    const timer = window.setTimeout(() => {
      setPatientSearching(true);
      void searchPatients(term).then((results) => {
        if (patientSearchGenerationRef.current !== generation) return;
        setPatientSearching(false);
        if (results === null) {
          setPatientSearchFailed(true);
        } else {
          setPatientSearchFailed(false);
          setPatientSearchResults(results);
        }
      });
    }, 300);
    return () => window.clearTimeout(timer);
  }, [patientSearchText, searchPatients]);

  const patientOptions = useMemo(() => {
    const base = patientSearchResults ?? knownPatients;
    const selected = knownPatients.find(
      (patient) => patient.id === patientId,
    );
    return selected && !base.some((patient) => patient.id === selected.id)
      ? [selected, ...base]
      : base;
  }, [patientSearchResults, knownPatients, patientId]);

  const preferredModel: ModelKind = useMemo(() => {
    const mode =
      selectedSession?.mode ??
      (selection === "new" ? newMode : clinic.specialty_mode);
    return mode === "odonto" ? "dental" : "face";
  }, [selectedSession, selection, newMode, clinic.specialty_mode]);

  /** Sincroniza o viewer com a sessão escolhida (timeline/expressão). */
  const syncViewerToSession = useCallback((session: VoiceSession | null) => {
    setViewerState({
      ...INITIAL_VIEWER_STATE,
      timelineDay: session?.timeline_day ?? 0,
      expression: session?.expression_state ?? "neutral",
    });
  }, []);

  function handleSelectionChange(value: string) {
    setSelection(value);
    const session = value.startsWith("session:")
      ? (sessions.find((s) => s.id === value.slice("session:".length)) ??
        null)
      : null;
    syncViewerToSession(session);
  }

  /**
   * Recarrega as sessões após encerrar a voz: marcadores/timeline que o
   * backend persistiu durante a conversa aparecem sem recarregar a
   * página. Melhor esforço — falha aqui não vira erro na tela.
   */
  const refreshSessions = useCallback(
    async (keepSessionId: string | null) => {
      const generation = refreshGenerationRef.current + 1;
      refreshGenerationRef.current = generation;
      const token = await getAccessToken();
      if (!token || refreshGenerationRef.current !== generation) return;
      try {
        const res = await backendFetch(
          `/sessions?clinic_id=${encodeURIComponent(clinic.id)}&limit=200`,
          token,
          { method: "GET", cache: "no-store" },
        );
        if (!res.ok || refreshGenerationRef.current !== generation) return;
        const fresh = parseVoiceSessions(await res.json());
        if (refreshGenerationRef.current !== generation) return;
        setSessions(fresh);
        if (keepSessionId) {
          const current = fresh.find((s) => s.id === keepSessionId);
          if (current) syncViewerToSession(current);
        }
      } catch {
        // Silencioso: a lista antiga continua válida.
      }
    },
    [clinic.id, syncViewerToSession],
  );

  /** Para a reprodução e esvazia a fila (interrupted/stop/erro). */
  const clearPlayback = useCallback((resources: VoiceResources) => {
    resources.activeSources.forEach((source) => {
      source.onended = null;
      try {
        source.stop();
      } catch {
        // Já parado.
      }
      source.disconnect();
    });
    resources.activeSources.clear();
    resources.nextPlayTime = 0;
  }, []);

  /**
   * Reproduz um chunk PCM16 24 kHz com fila/jitter buffer simples:
   * cada chunk é agendado logo após o anterior; se a fila esvaziou,
   * agenda com uma folga inicial de 60 ms p/ absorver jitter de rede.
   */
  const playChunk = useCallback(
    (resources: VoiceResources, data: ArrayBuffer) => {
      const context = resources.audioContext;
      // Teto por chunk (~21 s de áudio) e de fila (~12 s à frente):
      // servidor/rede anômalos não podem acumular áudio sem limite
      // na memória nem deixar a fala minutos atrasada.
      if (!context || data.byteLength < 2 || data.byteLength > 1024 * 1024) {
        return;
      }
      if (resources.nextPlayTime > context.currentTime + 12) return;
      const samples = new Int16Array(
        data,
        0,
        Math.floor(data.byteLength / 2),
      );
      const buffer = context.createBuffer(
        1,
        samples.length,
        PLAYBACK_SAMPLE_RATE,
      );
      const channel = buffer.getChannelData(0);
      for (let i = 0; i < samples.length; i += 1) {
        channel[i] = samples[i] / 32768;
      }
      const source = context.createBufferSource();
      source.buffer = buffer;
      source.connect(context.destination);
      const now = context.currentTime;
      const startAt =
        resources.nextPlayTime > now
          ? resources.nextPlayTime
          : now + 0.06;
      resources.nextPlayTime = startAt + buffer.duration;
      resources.activeSources.add(source);
      source.onended = () => {
        resources.activeSources.delete(source);
        source.disconnect();
        if (
          resources.activeSources.size === 0 &&
          statusRef.current === "speaking"
        ) {
          updateStatus("listening");
        }
      };
      source.start(startAt);
      if (statusRef.current === "listening") updateStatus("speaking");
    },
    [updateStatus],
  );

  /** Mensagem JSON do servidor (nunca exibe detalhe cru). */
  const handleServerMessage = useCallback(
    (resources: VoiceResources, raw: string) => {
      let data: unknown;
      try {
        data = JSON.parse(raw);
      } catch {
        return;
      }
      if (typeof data !== "object" || data === null) return;
      const type = (data as { type?: unknown }).type;
      switch (type) {
        case "ready":
          resources.ready = true;
          resources.resolveReady?.();
          if (statusRef.current === "connecting") updateStatus("listening");
          break;
        case "interrupted":
          // Usuário interrompeu o assistente: corta a fala na hora.
          clearPlayback(resources);
          if (statusRef.current === "speaking") updateStatus("listening");
          break;
        case "turn_complete":
          if (resources.activeSources.size === 0) {
            updateStatus("listening");
          }
          break;
        case "go_away":
          goAwayRef.current = true;
          setNotice(
            "O servidor vai encerrar esta sessão de voz em instantes. Você poderá iniciar outra em seguida.",
          );
          break;
        case "command": {
          const command = parseVoiceCommand(data);
          if (command) {
            setViewerState((prev) => applyVoiceCommand(prev, command));
          }
          break;
        }
        case "error": {
          // O backend usa JSON error tanto para recusas não fatais
          // (frame/mensagem inválida) quanto antes de fechar com um
          // close code fatal. Nos fatais, não mostra aviso genérico:
          // o onclose exibe a mensagem fixa específica do código.
          const code = (data as { code?: unknown }).code;
          const fatalCodes = new Set([
            "unauthorized",
            "not_found",
            "origin_not_allowed",
            "auth_timeout",
            "idle_timeout",
            "session_limit",
            "frame_too_large",
            "rate_limited",
            "voice_unavailable",
            "gemini_error",
            "invalid_message",
            // Comercialização (close 4402): sem estes, o erro JSON
            // virava aviso genérico "recusou uma ação" antes do
            // onclose mostrar a mensagem específica.
            "subscription_suspended",
            "voice_limit_reached",
          ]);
          if (typeof code === "string" && fatalCodes.has(code)) {
            break;
          }
          const fatal = (data as { fatal?: unknown }).fatal === true;
          if (fatal) {
            generationRef.current += 1;
            if (resourcesRef.current === resources) {
              resourcesRef.current = null;
            }
            cleanupResources(resources);
            setErrorMessage(
              "A sessão de voz encontrou um erro e foi encerrada. Tente novamente.",
            );
            updateStatus("error");
            void refreshSessions(selectedSessionRef.current);
          } else {
            setNotice(
              "O servidor recusou uma ação da voz. A conversa continua.",
            );
          }
          break;
        }
        default:
          break;
      }
    },
    [clearPlayback, refreshSessions, updateStatus],
  );

  /**
   * Fallback de captura sem AudioWorklet (navegadores antigos):
   * ScriptProcessorNode (API depreciada, mas ainda presente) com o
   * mesmo downsample linear + PCM16 do worklet, feito no cliente.
   */
  const attachScriptProcessorCapture = useCallback(
    (resources: VoiceResources, context: AudioContext) => {
      const node = context.createScriptProcessor(4096, 1, 1);
      const ratio = context.sampleRate / CAPTURE_SAMPLE_RATE;
      let pending = new Float32Array(0);
      let nextPos = 0;
      node.onaudioprocess = (event) => {
        if (!resources.ready || !socketReadyForAudio(resources.socket)) {
          return;
        }
        const channel = event.inputBuffer.getChannelData(0);
        const merged = new Float32Array(pending.length + channel.length);
        merged.set(pending, 0);
        merged.set(channel, pending.length);
        const out: number[] = [];
        let pos = nextPos;
        while (pos + 1 < merged.length) {
          const index = Math.floor(pos);
          const fraction = pos - index;
          out.push(
            merged[index] * (1 - fraction) + merged[index + 1] * fraction,
          );
          pos += ratio;
        }
        const consumed = Math.floor(pos);
        pending = merged.slice(consumed);
        nextPos = pos - consumed;
        if (out.length === 0) return;
        const pcm = new Int16Array(out.length);
        out.forEach((value, i) => {
          const clamped = Math.max(-1, Math.min(1, value));
          pcm[i] = clamped < 0 ? clamped * 32768 : clamped * 32767;
        });
        resources.socket.send(pcm.buffer);
      };
      resources.scriptNode = node;
      return node;
    },
    [],
  );

  async function start() {
    // Guard por ref: `busy` é estado e um clique duplo rápido podia
    // disparar dois start() antes do re-render (dois microfones/WS).
    if (readOnly || voiceLimitReached || busy || startingRef.current) return;
    startingRef.current = true;
    try {
      await startInner();
    } finally {
      startingRef.current = false;
    }
  }

  async function startInner() {
    const generation = generationRef.current + 1;
    generationRef.current = generation;
    const isCurrent = () => generationRef.current === generation;
    userStoppedRef.current = false;
    goAwayRef.current = false;
    setErrorMessage(null);
    setNotice(null);
    updateStatus("connecting");

    const resources = newResources();
    resourcesRef.current = resources;
    let sessionId: string | null = selectedSession?.id ?? null;

    const fail = (message: string) => {
      if (!isCurrent()) return;
      generationRef.current += 1;
      if (resourcesRef.current === resources) resourcesRef.current = null;
      cleanupResources(resources);
      setErrorMessage(message);
      updateStatus("error");
    };

    try {
      // AudioContext criado no gesto do clique (política de autoplay).
      if (typeof AudioContext === "undefined") {
        fail("Este navegador não suporta áudio para a voz ao vivo.");
        return;
      }
      const context = new AudioContext();
      resources.audioContext = context;
      void context.resume().catch(() => undefined);

      const token = await getAccessToken();
      if (!isCurrent()) return;
      if (!token) {
        fail("Sessão expirada. Faça login novamente para usar a voz.");
        return;
      }

      // Nova sessão: cria via backend ANTES de abrir a voz.
      if (selection === "new") {
        if (!patientId) {
          fail("Selecione um paciente para criar a sessão.");
          return;
        }
        const res = await backendFetch("/sessions", token, {
          method: "POST",
          body: JSON.stringify({
            clinic_id: clinic.id,
            patient_id: patientId,
            mode: newMode,
          }),
        });
        if (!res.ok) {
          if (!isCurrent()) return;
          fail(
            res.status === 401
              ? "Sessão expirada. Faça login novamente para usar a voz."
              : res.status === 402
                ? // Suspensa depois do carregamento (ou status não
                  // buscado): mensagem fixa de somente leitura, não
                  // o genérico "confira os dados".
                  backendErrorMessage(402)
                : res.status === 403
                  ? "Você não tem permissão para criar sessões nesta clínica."
                  : res.status === 503
                    ? "Serviço temporariamente indisponível. Tente novamente."
                    : "Não foi possível criar a sessão. Confira os dados e tente novamente.",
          );
          return;
        }
        const created = parseVoiceSession(await res.json());
        if (!created) {
          if (isCurrent()) {
            fail("Não foi possível criar a sessão. Tente novamente.");
          }
          return;
        }
        if (!isCurrent()) {
          // Parou durante a criação: a sessão existe no servidor —
          // entra na lista (sem trocar a seleção do usuário).
          setSessions((prev) =>
            prev.some((session) => session.id === created.id)
              ? prev
              : [created, ...prev],
          );
          return;
        }
        sessionId = created.id;
        setSessions((prev) => [created, ...prev]);
        setSelection(`session:${created.id}`);
        syncViewerToSession(created);
      }

      // Microfone (permissão) antes do socket: não segura sessão do
      // servidor enquanto o navegador pergunta ao usuário.
      if (!navigator.mediaDevices?.getUserMedia) {
        fail(
          "Microfone indisponível neste navegador/contexto. Use HTTPS ou localhost.",
        );
        return;
      }
      let stream: MediaStream;
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
            channelCount: 1,
          },
        });
      } catch (err) {
        if (!isCurrent()) return;
        const name = err instanceof DOMException ? err.name : "";
        fail(
          name === "NotAllowedError" || name === "SecurityError"
            ? "Permissão de microfone negada. Libere o microfone no navegador para usar a voz."
            : name === "NotFoundError" || name === "OverconstrainedError"
              ? "Nenhum microfone encontrado neste dispositivo."
              : "Não foi possível acessar o microfone. Tente novamente.",
        );
        return;
      }
      if (!isCurrent()) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      resources.stream = stream;
      // Microfone desconectado/revogado no meio da conversa: sem
      // isto a UI ficava "Ouvindo…" sem enviar áudio até o idle do
      // servidor fechar.
      stream.getAudioTracks().forEach((track) => {
        track.onended = () => {
          if (isCurrent()) {
            fail(
              "O microfone foi desconectado. Verifique o dispositivo e inicie a voz novamente.",
            );
          }
        };
      });
      await context.resume().catch(() => undefined);

      // Grafo de captura: fonte → worklet (ou fallback) → ganho 0 →
      // destino (o ganho mudo faz o grafo "puxar" o áudio sem eco).
      const source = context.createMediaStreamSource(stream);
      resources.source = source;
      const muteGain = context.createGain();
      muteGain.gain.value = 0;
      resources.muteGain = muteGain;
      muteGain.connect(context.destination);

      let captureNode: AudioNode | null = null;
      if (context.audioWorklet) {
        try {
          await context.audioWorklet.addModule(
            "/worklets/pcm-capture-worklet.js",
          );
          if (!isCurrent()) return;
          const workletNode = new AudioWorkletNode(context, "pcm-capture", {
            numberOfInputs: 1,
            numberOfOutputs: 1,
            outputChannelCount: [1],
            processorOptions: {
              targetSampleRate: CAPTURE_SAMPLE_RATE,
              chunkSamples: 512, // ~32 ms a 16 kHz
            },
          });
          workletNode.port.onmessage = (event: MessageEvent) => {
            // Áudio só sai depois do {type:"ready"}; antes disso os
            // chunks são descartados (nunca bufferizados/gravados).
            if (
              resources.ready &&
              socketReadyForAudio(resources.socket) &&
              event.data instanceof ArrayBuffer
            ) {
              resources.socket.send(event.data);
            }
          };
          resources.workletNode = workletNode;
          captureNode = workletNode;
        } catch {
          captureNode = null; // cai para o fallback abaixo
        }
      }
      if (!captureNode) {
        captureNode = attachScriptProcessorCapture(resources, context);
      }
      source.connect(captureNode);
      captureNode.connect(muteGain);

      // Token relido na hora do socket: o buscado no início pode
      // ter vencido durante a permissão do microfone/sessão nova.
      const freshToken = await getAccessToken();
      if (!isCurrent()) return;
      if (!freshToken) {
        fail("Sessão expirada. Faça login novamente para usar a voz.");
        return;
      }

      // WebSocket + auth como 1ª mensagem; áudio só após "ready".
      const socket = new WebSocket(backendWsUrl());
      socket.binaryType = "arraybuffer";
      resources.socket = socket;

      const readyPromise = new Promise<void>((resolve, reject) => {
        resources.resolveReady = resolve;
        resources.rejectReady = reject;
      });
      const readyTimeout = window.setTimeout(() => {
        resources.rejectReady?.(new Error("ready-timeout"));
      }, READY_TIMEOUT_MS);

      socket.onopen = () => {
        socket.send(
          JSON.stringify({
            type: "auth",
            access_token: freshToken,
            clinic_id: clinic.id,
            session_id: sessionId,
          }),
        );
      };
      socket.onmessage = (event: MessageEvent) => {
        if (!isCurrent()) return;
        if (event.data instanceof ArrayBuffer) {
          playChunk(resources, event.data);
        } else if (typeof event.data === "string") {
          handleServerMessage(resources, event.data);
        }
      };
      socket.onerror = () => {
        // O navegador emite close logo depois do error; deixar o
        // onclose tratar preserva a mensagem específica do código
        // (4401/4404/4503...) em vez de um erro genérico prematuro.
      };
      socket.onclose = (event: CloseEvent) => {
        resources.rejectReady?.(new Error("socket-closed"));
        if (!isCurrent() || userStoppedRef.current) return;
        generationRef.current += 1;
        if (resourcesRef.current === resources) resourcesRef.current = null;
        cleanupResources(resources);
        const message = voiceCloseMessage(event.code);
        if (message) {
          setErrorMessage(message);
          updateStatus("error");
        } else {
          if (goAwayRef.current) {
            setNotice(
              "Sessão de voz encerrada pelo servidor. Você pode iniciar outra quando quiser.",
            );
          }
          updateStatus("stopped");
        }
        void refreshSessions(sessionId);
      };

      try {
        await readyPromise;
      } catch {
        window.clearTimeout(readyTimeout);
        if (!isCurrent()) return;
        // Se o onclose já tratou (erro com close code), não sobrescreve.
        if (statusRef.current === "connecting") {
          fail(
            "Não foi possível iniciar a voz. Verifique sua conexão e tente novamente.",
          );
        }
        return;
      }
      window.clearTimeout(readyTimeout);
      if (!isCurrent()) return;
      updateStatus("listening");
    } catch {
      fail("Não foi possível iniciar a voz. Tente novamente.");
    }
  }

  function stop() {
    if (!busy) return;
    userStoppedRef.current = true;
    generationRef.current += 1;
    const resources = resourcesRef.current;
    resourcesRef.current = null;
    const sessionId = selectedSession?.id ?? null;
    if (resources) {
      if (resources.socket?.readyState === WebSocket.OPEN) {
        try {
          resources.socket.send(JSON.stringify({ type: "stop" }));
        } catch {
          // Socket já caindo: a limpeza abaixo fecha de qualquer forma.
        }
      }
      cleanupResources(resources);
    }
    updateStatus("stopped");
    void refreshSessions(sessionId);
  }

  // Cleanup completo ao desmontar (sem setState).
  useEffect(() => {
    return () => {
      generationRef.current += 1;
      const resources = resourcesRef.current;
      resourcesRef.current = null;
      if (resources) {
        if (resources.socket?.readyState === WebSocket.OPEN) {
          try {
            resources.socket.send(JSON.stringify({ type: "stop" }));
          } catch {
            // Ignora: fecha logo abaixo.
          }
        }
        cleanupResources(resources);
      }
    };
  }, []);

  const modeOptions: SessionMode[] =
    clinic.specialty_mode === "both"
      ? ["odonto", "hof"]
      : [clinic.specialty_mode];

  return (
    <div className="flex w-full flex-col gap-4">
      <div className="panel relative overflow-hidden px-5 py-4 text-sm">
        <span
          aria-hidden="true"
          className="absolute inset-y-0 left-0 w-[3px] bg-amber"
        />
        <LegalNotice className="font-medium text-ink" />
        <p className="mt-1 leading-relaxed text-mist">
          O áudio do microfone é enviado em tempo real ao Gemini para
          processamento e não é gravado nem armazenado pelo DermaVoice.
        </p>
      </div>

      {loadWarning && (
        <p
          role="alert"
          className="alert-error"
        >
          {loadWarning}
        </p>
      )}

      <div className="grid w-full items-start gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,24rem)]">
        <section className="panel corners order-2 flex flex-col gap-5 p-5 sm:p-6 lg:order-2">
          <div className="flex items-center justify-between gap-3">
            <h2 className="text-base font-semibold tracking-tight">
              Sessão clínica
            </h2>
            <span className="hud-label">Controle</span>
          </div>

          <label className="flex flex-col gap-2 text-sm">
            <span className="hud-label">Vincular a voz a</span>
            <select
              value={selection}
              onChange={(event) => handleSelectionChange(event.target.value)}
              disabled={busy || importingModel}
              className="field"
            >
              <option value="none">Sem sessão (só voz, 3D e protocolos)</option>
              <option value="new" disabled={knownPatients.length === 0}>
                Nova sessão (paciente + modo)
              </option>
              {sessions.map((session) => (
                <option key={session.id} value={`session:${session.id}`}>
                  {patientName(session.patient_id)} · {modeLabel(session.mode)}
                  {session.created_at
                    ? ` · ${new Date(session.created_at).toLocaleString("pt-BR")}`
                    : ""}
                </option>
              ))}
            </select>
          </label>

          {selection === "new" && (
            <>
              <label
                htmlFor="voice-patient-search"
                className="flex flex-col gap-2 text-sm"
              >
                <span className="hud-label">Buscar paciente por nome</span>
                <input
                  id="voice-patient-search"
                  type="search"
                  value={patientSearchText}
                  onChange={(event) =>
                    setPatientSearchText(event.target.value)
                  }
                  placeholder="Ex.: joao (encontra João)"
                  maxLength={100}
                  disabled={busy}
                  className="field"
                />
              </label>
              {patientSearching && (
                <p className="text-sm text-mist" role="status">
                  Buscando pacientes…
                </p>
              )}
              {patientSearchFailed && !patientSearching && (
                <p className="text-sm text-danger" role="alert">
                  Não foi possível buscar pacientes. A lista inicial
                  continua disponível abaixo.
                </p>
              )}
              {patientSearchResults !== null &&
                !patientSearching &&
                !patientSearchFailed && (
                  <p className="text-sm text-mist" role="status">
                    {patientSearchResults.length === 0
                      ? "Nenhum paciente encontrado para esta busca."
                      : patientSearchResults.length >= 50
                        ? "Mostrando os 50 primeiros resultados — refine a busca."
                        : `${patientSearchResults.length} paciente(s) encontrado(s).`}
                  </p>
                )}
              <label className="flex flex-col gap-2 text-sm">
                <span className="hud-label">Paciente</span>
                <select
                  value={patientId}
                  onChange={(event) => setPatientId(event.target.value)}
                  disabled={busy}
                  className="field"
                >
                  {patientOptions.map((patient) => (
                    <option key={patient.id} value={patient.id}>
                      {patient.full_name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex flex-col gap-2 text-sm">
                <span className="hud-label">Modo</span>
                <select
                  value={newMode}
                  onChange={(event) =>
                    setNewMode(event.target.value as SessionMode)
                  }
                  disabled={busy}
                  className="field"
                >
                  {modeOptions.map((mode) => (
                    <option key={mode} value={mode}>
                      {modeLabel(mode)}
                    </option>
                  ))}
                </select>
              </label>
            </>
          )}

          {knownPatients.length === 0 && sessions.length === 0 && (
            <p className="text-sm leading-relaxed text-mist">
              Nenhum paciente ou sessão cadastrado nesta clínica. A voz, o 3D
              e a consulta a protocolos funcionam sem sessão; marcadores
              exigem uma sessão.
            </p>
          )}
          {selection === "none" &&
            (knownPatients.length > 0 || sessions.length > 0) && (
              <p className="text-sm leading-relaxed text-mist">
                Sem sessão selecionada: marcadores e registros da conversa
                não serão salvos. Selecione ou crie uma sessão para
                registrá-los.
              </p>
            )}
          {clinic.role === "assistant" && !readOnly && (
            <p className="text-sm leading-relaxed text-mist">
              Seu papel nesta clínica é assistant: você pode usar a voz, o 3D
              e os protocolos, mas o registro de marcadores na sessão é
              recusado pelo servidor.
            </p>
          )}

          <div className="border-t border-line pt-5">
            <p
              role="status"
              className="flex items-center gap-3 text-sm font-medium text-ink"
            >
              <span
                aria-hidden="true"
                className={`status-dot ${
                  status === "listening"
                    ? "status-dot--ok"
                    : status === "speaking"
                      ? "status-dot--pulse"
                      : status === "connecting"
                        ? "status-dot--warn blink-soft"
                        : status === "error"
                          ? "status-dot--danger"
                          : "status-dot--idle"
                }`}
              />
              {STATUS_LABELS[status]}
              <span
                aria-hidden="true"
                className={`voice-wave ml-auto ${
                  status === "listening" || status === "speaking"
                    ? "voice-wave--active"
                    : ""
                }`}
              >
                <span />
                <span />
                <span />
                <span />
                <span />
                <span />
                <span />
              </span>
            </p>
            {busy ? (
              <button
                type="button"
                onClick={stop}
                className="btn-danger mt-4 w-full"
              >
                <StopIcon />
                Parar
              </button>
            ) : (
              <button
                type="button"
                onClick={() => void start()}
                className="btn-primary mt-4 w-full"
                disabled={readOnly || voiceLimitReached}
              >
                <MicIcon />
                Iniciar voz
              </button>
            )}
            {readOnly && !busy && (
              <p className="mt-3 text-sm leading-relaxed text-mist">
                Voz indisponível: esta clínica está em modo somente
                leitura (assinatura suspensa). Veja o aviso de
                assinatura acima para reativar.
              </p>
            )}
            {!readOnly && voiceLimitReached && !busy && (
              <p className="mt-3 text-sm leading-relaxed text-mist">
                Voz indisponível: o limite mensal de minutos de voz
                desta clínica foi atingido. Novos minutos são liberados
                no próximo mês ou com o ajuste do limite pela
                administração da plataforma; as demais funções seguem
                disponíveis.
              </p>
            )}
          </div>

          {notice && (
            <p
              role="status"
              className="alert-info"
            >
              {notice}
            </p>
          )}
          {errorMessage && (
            <p
              role="alert"
              className="alert-error"
            >
              {errorMessage}
            </p>
          )}

          <button
            type="button"
            onClick={() => {
              setViewerState((prev) => ({
                ...prev,
                azimuthDeg: 0,
                elevationDeg: 0,
                zoom: 1,
                highlight: null,
              }));
              // Também recentra a câmera manipulável do viewer.
              setRecenterSignal((prev) => prev + 1);
            }}
            className="link-quiet self-start"
          >
            Recentrar modelo e limpar destaque
          </button>
        </section>

        <div className="order-1 min-w-0 lg:order-1">
          <ModelViewer
            state={viewerState}
            markers={selectedSession?.markers_3d ?? []}
            specialty={clinic.specialty_mode}
            preferredModel={preferredModel}
            importedModel={importedModel}
            onClearImported={() => setImportedModel(null)}
            onRecenter={clearViewerHighlight}
            onResetOrientation={resetViewerOrientation}
            recenterSignal={recenterSignal}
          />
        </div>
      </div>

      <ModelsPanel
        // Clínica nova = painel novo (arquivo/lista/confirmação da
        // anterior não vazam na troca direta de URL).
        key={clinic.id}
        clinic={clinic}
        patients={knownPatients}
        sessionId={selectedSession?.id ?? null}
        sessionPatientId={selectedSession?.patient_id ?? null}
        importedModel={importedModel}
        onSelectImported={setImportedModel}
        onImportingChange={handleImportingChange}
        readOnly={readOnly}
      />
    </div>
  );
}
