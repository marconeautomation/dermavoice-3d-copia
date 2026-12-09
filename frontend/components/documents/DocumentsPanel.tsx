"use client";

/**
 * Painel de documentos (Parte 4) — TCLE, orçamento e logo da clínica.
 *
 * Contrato (backend): POST .../documents/tcle, GET .../documents,
 * GET .../documents/{id}/download (PDF blob), POST/GET .../budgets,
 * GET .../budgets/{id}/download, POST/GET/DELETE .../logo.
 * Dinheiro da resposta é string decimal; o total oficial do orçamento
 * é calculado no servidor (aqui só há prévia rotulada).
 *
 * LGPD/segurança: snapshot 3D e logo ficam só em memória (nunca
 * localStorage/sessionStorage), o download é autenticado via blob
 * (token da sessão Supabase) e o erro exibido é
 * sempre mensagem fixa pt-BR — detalhe cru do servidor nunca aparece.
 * Gerar TCLE/orçamento é owner/admin/professional (assistant vê o
 * aviso e o botão desabilitado); logo é só owner/admin.
 *
 * Snapshot do TCLE: modelo ilustrativo (placeholder/.glb) ou modelo
 * importado da clínica (GET .../models + download autenticado dos
 * bytes, exibido no mesmo ModelViewer da voz). Modelo vinculado a
 * paciente anonimizado (`patient_anonymized: true`) nunca é exibido
 * nem capturado aqui; assistant não exibe modelo importado nesta
 * tela (não gera TCLE). A captura só é liberada com o modelo atual
 * de fato renderizado (prontidão do viewer) e fica vinculada ao
 * modelo/paciente de origem: trocar paciente, modelo ou fonte
 * invalida a captura, e a legenda do PDF declara a origem.
 * Paciente: lista inicial (200) + busca por nome no servidor.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { backendErrorMessage, backendFetch } from "@/lib/backend";
import { getAccessToken } from "@/lib/client-session";
import { LegalNotice } from "@/components/Brand";
import {
  BUDGET_ITEMS_MAX,
  LOGO_MAX_BYTES,
  SNAPSHOT_MAX_BYTES,
  UNIT_PRICE_MAX,
  canvasToPngBase64,
  downloadBackendFile,
  fetchBackendBlob,
  fileToBase64,
  formatDatePtBr,
  formatDateTimePtBr,
  formatMoneyPtBr,
  logoFileError,
  moneyToCents,
  parseConsentDocument,
  parseConsentDocuments,
  parseDocumentPatients,
  parseMoneyPtBr,
  parseTreatmentBudget,
  parseTreatmentBudgets,
  type DocumentPatient,
  type DocumentSession,
  type DocumentsClinic,
} from "@/lib/documents";
import { INITIAL_VIEWER_STATE } from "@/lib/voice";
import { buildPatientsListPath } from "@/lib/patients";
import {
  MODEL_TRANSFER_TIMEOUT_MS,
  MODELS_PAGE_SIZE,
  formatModelDate,
  formatModelSize,
  modelFormatLabel,
  modelKindLabel,
  parseClinicModels,
  parseModelTotalCount,
  readModelDownloadBody,
  type ClinicModel,
  type ImportedModel,
} from "@/lib/models";
import type { ModelKind } from "@/components/voice/ModelViewer";
import type {
  ConsentDocument,
  SessionMode,
  TreatmentBudget,
} from "@/types/dermavoice";

// Canvas/R3F só roda no navegador (mesmo padrão do VoicePanel).
const ModelViewer = dynamic(() => import("@/components/voice/ModelViewer"), {
  ssr: false,
  loading: () => (
    <div className="panel corners flex h-[26rem] w-full items-center justify-center gap-3 font-mono text-xs tracking-[0.2em] text-fog uppercase lg:h-[34rem]">
      <span
        aria-hidden="true"
        className="status-dot status-dot--pulse blink-soft"
      />
      Carregando modelo 3D…
    </div>
  ),
});

type DocumentsTab = "tcle" | "budget" | "logo";

interface BudgetItemDraft {
  key: number;
  description: string;
  quantity: string;
  unitPrice: string;
}

const SMALL_BUTTON_CLASS =
  "inline-flex min-h-9 shrink-0 items-center justify-center gap-2 rounded-[3px] border border-line-strong bg-panel-2/60 px-3.5 py-1.5 text-sm font-medium text-mist transition-colors duration-150 hover:border-pulse-dim hover:text-ink disabled:cursor-not-allowed disabled:opacity-45";

function modeLabel(mode: SessionMode): string {
  return mode === "odonto" ? "Odontologia" : "Harmonização Orofacial";
}

/** Fonte da imagem 3D capturada p/ o TCLE. */
type SnapshotSource = "placeholder" | "imported";

/** Modelo importado oferecido p/ snapshot, com a trava de anonimizado. */
interface SnapshotModelOption {
  model: ClinicModel;
  patientAnonymized: boolean;
}

const ANONYMIZED_MODEL_WARNING =
  "Este modelo está vinculado a um paciente anonimizado e não pode ser exibido nem capturado para o TCLE.";

/**
 * Mensagem fixa de erro da geração: 409 aqui é paciente anonimizado
 * (a mensagem genérica de 409 do backendErrorMessage fala de CNPJ,
 * que não se aplica a documentos).
 */
function generationErrorMessage(status: number): string {
  if (status === 409) {
    return "Paciente anonimizado não pode receber novos documentos.";
  }
  return backendErrorMessage(status);
}

/** Quantidade inteira válida do item (1–10000), ou null. */
function parseQuantity(input: string): number | null {
  const text = input.trim();
  if (!/^\d+$/.test(text)) return null;
  const value = Number(text);
  return value >= 1 && value <= 10000 ? value : null;
}

function PatientSessionSelect({
  idPrefix,
  patients,
  sessions,
  patientId,
  sessionId,
  onPatientChange,
  onSessionChange,
  onSearchPatients,
}: {
  idPrefix: string;
  patients: DocumentPatient[];
  sessions: DocumentSession[];
  patientId: string;
  sessionId: string;
  onPatientChange: (patientId: string) => void;
  onSessionChange: (sessionId: string) => void;
  /**
   * Busca por nome no servidor (GET /patients?q=): a lista inicial
   * tem teto de 200 — sem busca, paciente além disso não gerava
   * TCLE/orçamento. null = busca falhou (lista inicial continua).
   */
  onSearchPatients: (term: string) => Promise<DocumentPatient[] | null>;
}) {
  const patientSessions = useMemo(
    () =>
      patientId
        ? sessions.filter((session) => session.patient_id === patientId)
        : [],
    [patientId, sessions],
  );
  const [searchText, setSearchText] = useState("");
  const [searchResults, setSearchResults] = useState<
    DocumentPatient[] | null
  >(null);
  const [searching, setSearching] = useState(false);
  const [searchFailed, setSearchFailed] = useState(false);
  const searchGenerationRef = useRef(0);

  useEffect(() => {
    const term = searchText.trim();
    const generation = ++searchGenerationRef.current;
    if (!term) {
      setSearchResults(null);
      setSearching(false);
      setSearchFailed(false);
      return;
    }
    const timer = window.setTimeout(() => {
      setSearching(true);
      void onSearchPatients(term).then((results) => {
        if (searchGenerationRef.current !== generation) return;
        setSearching(false);
        if (results === null) {
          setSearchFailed(true);
        } else {
          setSearchFailed(false);
          setSearchResults(results);
        }
      });
    }, 300);
    return () => window.clearTimeout(timer);
  }, [searchText, onSearchPatients]);

  const options = useMemo(() => {
    const base = searchResults ?? patients;
    // O paciente já selecionado nunca some das opções (busca nova
    // sem ele não pode "desselecionar" em silêncio).
    const selected = patients.find((patient) => patient.id === patientId);
    return selected && !base.some((patient) => patient.id === selected.id)
      ? [selected, ...base]
      : base;
  }, [searchResults, patients, patientId]);

  return (
    <div className="flex flex-col gap-4">
      <label
        htmlFor={`${idPrefix}-patient-search`}
        className="flex flex-col gap-2 text-sm"
      >
        <span className="hud-label">Buscar paciente por nome</span>
        <input
          id={`${idPrefix}-patient-search`}
          type="search"
          value={searchText}
          onChange={(event) => setSearchText(event.target.value)}
          placeholder="Ex.: joao (encontra João)"
          maxLength={100}
          className="field"
        />
      </label>
      {searching && (
        <p className="text-sm text-mist" role="status">
          Buscando pacientes…
        </p>
      )}
      {searchFailed && !searching && (
        <p className="text-sm text-danger" role="alert">
          Não foi possível buscar pacientes. A lista inicial continua
          disponível abaixo.
        </p>
      )}
      {searchResults !== null && !searching && !searchFailed && (
        <p className="text-sm text-mist" role="status">
          {searchResults.length === 0
            ? "Nenhum paciente encontrado para esta busca."
            : searchResults.length >= 50
              ? "Mostrando os 50 primeiros resultados — refine a busca."
              : `${searchResults.length} paciente(s) encontrado(s).`}
        </p>
      )}
      <div className="grid gap-4 sm:grid-cols-2">
        <label
          htmlFor={`${idPrefix}-patient`}
          className="flex flex-col gap-2 text-sm"
        >
          <span className="hud-label">Paciente *</span>
          <select
            id={`${idPrefix}-patient`}
            value={patientId}
            onChange={(event) => onPatientChange(event.target.value)}
            className="field"
          >
            <option value="">Selecione o paciente</option>
            {options.map((patient) => (
              <option key={patient.id} value={patient.id}>
                {patient.full_name}
                {patient.birth_date
                  ? ` · nasc. ${formatDatePtBr(patient.birth_date)}`
                  : ""}
              </option>
            ))}
          </select>
        </label>
        <label
          htmlFor={`${idPrefix}-session`}
          className="flex flex-col gap-2 text-sm"
        >
          <span className="hud-label">Sessão (opcional)</span>
          <select
            id={`${idPrefix}-session`}
            value={sessionId}
            onChange={(event) => onSessionChange(event.target.value)}
            disabled={!patientId}
            className="field"
          >
            <option value="">
              {patientId
                ? "Sem sessão vinculada"
                : "Selecione o paciente primeiro"}
            </option>
            {patientSessions.map((session) => (
              <option key={session.id} value={session.id}>
                {modeLabel(session.mode)}
                {session.created_at
                  ? ` · ${formatDateTimePtBr(session.created_at)}`
                  : ""}
              </option>
            ))}
          </select>
        </label>
      </div>
    </div>
  );
}

function TextField({
  id,
  label,
  value,
  onChange,
  required = false,
  placeholder,
  maxLength,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  required?: boolean;
  placeholder?: string;
  maxLength?: number;
}) {
  return (
    <label htmlFor={id} className="flex flex-col gap-2 text-sm">
      <span className="hud-label">
        {label}
        {required ? " *" : ""}
      </span>
      <input
        id={id}
        type="text"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        maxLength={maxLength}
        aria-required={required || undefined}
        className="field"
      />
    </label>
  );
}

function TextAreaField({
  id,
  label,
  value,
  onChange,
  required = false,
  placeholder,
  rows = 3,
  maxLength = 5000,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  required?: boolean;
  placeholder?: string;
  rows?: number;
  maxLength?: number;
}) {
  return (
    <label htmlFor={id} className="flex flex-col gap-2 text-sm">
      <span className="hud-label">
        {label}
        {required ? " *" : ""}
      </span>
      <textarea
        id={id}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        rows={rows}
        maxLength={maxLength}
        aria-required={required || undefined}
        className="field resize-y"
      />
    </label>
  );
}

export default function DocumentsPanel({
  clinic,
  patients,
  sessions,
  loadWarning,
  readOnly = false,
}: {
  clinic: DocumentsClinic;
  patients: DocumentPatient[];
  sessions: DocumentSession[];
  loadWarning: string | null;
  /**
   * Clínica suspensa (assinatura): gerar TCLE/orçamento
   * desabilitados e aba de logo oculta; listagem e download
   * seguem. O banner de assinatura acima do painel explica.
   */
  readOnly?: boolean;
}) {
  const isAssistant = clinic.role === "assistant";
  const canManageLogo =
    !readOnly && (clinic.role === "owner" || clinic.role === "admin");
  const [tab, setTab] = useState<DocumentsTab>("tcle");
  // Pacientes conhecidos: lista inicial (teto 200) + achados da
  // busca por nome no servidor, mesclados sem duplicar — nome do
  // paciente buscado também resolve nas listas/mensagens.
  const [knownPatients, setKnownPatients] =
    useState<DocumentPatient[]>(patients);

  const patientName = useCallback(
    (id: string | null | undefined) =>
      knownPatients.find((patient) => patient.id === id)?.full_name ??
      "Paciente",
    [knownPatients],
  );

  const searchPatients = useCallback(
    async (term: string): Promise<DocumentPatient[] | null> => {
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
        const found = parseDocumentPatients(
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

  // -- Listas recentes + download -------------------------------------------
  const [documents, setDocuments] = useState<ConsentDocument[]>([]);
  const [budgets, setBudgets] = useState<TreatmentBudget[]>([]);
  const [listsLoading, setListsLoading] = useState(true);
  const [listsError, setListsError] = useState<string | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [downloadingKey, setDownloadingKey] = useState<string | null>(null);
  const downloadingKeyRef = useRef<string | null>(null);

  const listsGenerationRef = useRef(0);
  const refreshLists = useCallback(async () => {
    const generation = listsGenerationRef.current + 1;
    listsGenerationRef.current = generation;
    const isCurrent = () => listsGenerationRef.current === generation;
    setListsLoading(true);
    const token = await getAccessToken();
    if (!isCurrent()) return;
    if (!token) {
      setListsError(backendErrorMessage(401));
      setListsLoading(false);
      return;
    }
    const clinicPath = `/clinics/${encodeURIComponent(clinic.id)}`;
    // Em paralelo (antes era sequencial: 2 round-trips em série) e
    // com guarda de geração (refresh antigo não sobrescreve o novo).
    const [documentsResult, budgetsResult] = await Promise.all([
      backendFetch(`${clinicPath}/documents?limit=50&offset=0`, token, {
        method: "GET",
        cache: "no-store",
      })
        .then(async (res) =>
          res.ok ? parseConsentDocuments(await res.json()) : null,
        )
        .catch(() => null),
      backendFetch(`${clinicPath}/budgets?limit=50&offset=0`, token, {
        method: "GET",
        cache: "no-store",
      })
        .then(async (res) =>
          res.ok ? parseTreatmentBudgets(await res.json()) : null,
        )
        .catch(() => null),
    ]);
    if (!isCurrent()) return;
    if (documentsResult !== null) setDocuments(documentsResult);
    if (budgetsResult !== null) setBudgets(budgetsResult);
    setListsError(
      documentsResult === null || budgetsResult === null
        ? "Não foi possível carregar os documentos recentes. Tente atualizar a lista."
        : null,
    );
    setListsLoading(false);
  }, [clinic.id]);

  useEffect(() => {
    void refreshLists();
  }, [refreshLists]);

  const downloadPdf = useCallback(
    async (kind: "tcle" | "budget", id: string) => {
      if (downloadingKeyRef.current) return;
      const key = `${kind}:${id}`;
      downloadingKeyRef.current = key;
      setDownloadingKey(key);
      setDownloadError(null);
      try {
        const token = await getAccessToken();
        if (!token) {
          setDownloadError(backendErrorMessage(401));
          return;
        }
        const clinicPath = `/clinics/${encodeURIComponent(clinic.id)}`;
        const path =
          kind === "tcle"
            ? `${clinicPath}/documents/${encodeURIComponent(id)}/download`
            : `${clinicPath}/budgets/${encodeURIComponent(id)}/download`;
        const result = await downloadBackendFile(
          path,
          token,
          kind === "tcle" ? "tcle.pdf" : "orcamento.pdf",
          60_000,
        );
        if (!result.ok) {
          setDownloadError(
            result.status === null
              ? backendErrorMessage(503)
              : backendErrorMessage(result.status),
          );
        }
      } finally {
        downloadingKeyRef.current = null;
        setDownloadingKey(null);
      }
    },
    [clinic.id],
  );

  // -- TCLE ------------------------------------------------------------------
  const [tclePatientId, setTclePatientId] = useState("");
  const [tcleSessionId, setTcleSessionId] = useState("");
  const [procedureTitle, setProcedureTitle] = useState("");
  const [procedureDescription, setProcedureDescription] = useState("");
  const [benefits, setBenefits] = useState("");
  const [risks, setRisks] = useState("");
  const [alternatives, setAlternatives] = useState("");
  const [professionalName, setProfessionalName] = useState("");
  const [professionalCro, setProfessionalCro] = useState(
    clinic.cro_responsavel ?? "",
  );
  const [location, setLocation] = useState("");
  const [snapshot, setSnapshot] = useState<{
    base64: string;
    previewUrl: string;
    /** Origem da captura ("Modelo ilustrativo" / nome do importado). */
    sourceLabel: string;
    source: SnapshotSource;
    /** Modelo importado capturado (null no ilustrativo). */
    modelId: string | null;
    /** Paciente vinculado ao modelo capturado, se houver. */
    modelPatientId: string | null;
  } | null>(null);
  const snapshotRef = useRef<typeof snapshot>(null);
  snapshotRef.current = snapshot;
  // Canvas de fato exibindo o modelo atual (ModelViewer avisa):
  // capturar durante parse/carregamento gerava imagem vazia ou do
  // modelo anterior rotulada como o escolhido.
  const [viewerCaptureReady, setViewerCaptureReady] = useState(false);
  const [snapshotCaption, setSnapshotCaption] = useState("");
  const clearSnapshot = useCallback(() => {
    setSnapshot(null);
    setSnapshotCaption("");
  }, []);
  const [snapshotError, setSnapshotError] = useState<string | null>(null);
  const [tcleGenerating, setTcleGenerating] = useState(false);
  const tcleGeneratingRef = useRef(false);
  const [generatedTclePatientName, setGeneratedTclePatientName] =
    useState("");
  const [tcleError, setTcleError] = useState<string | null>(null);
  const [generatedTcle, setGeneratedTcle] = useState<ConsentDocument | null>(
    null,
  );
  const viewerContainerRef = useRef<HTMLDivElement>(null);

  const tcleSession = useMemo(
    () => sessions.find((session) => session.id === tcleSessionId) ?? null,
    [sessions, tcleSessionId],
  );
  const preferredModel: ModelKind =
    (tcleSession?.mode ?? clinic.specialty_mode) === "odonto"
      ? "dental"
      : "face";

  // -- Snapshot a partir de modelo importado --------------------------------
  // Lista sob demanda (só ao escolher a fonte "importado"): quem só
  // gera orçamento/logo não paga a requisição. Bytes do modelo
  // exibido vivem só em memória, como na tela de voz.
  const [snapshotSource, setSnapshotSource] =
    useState<SnapshotSource>("placeholder");
  const [modelOptions, setModelOptions] = useState<SnapshotModelOption[]>([]);
  const [modelsTotal, setModelsTotal] = useState<number | null>(null);
  const [modelsLoading, setModelsLoading] = useState(false);
  const [modelsError, setModelsError] = useState<string | null>(null);
  const [modelsLoaded, setModelsLoaded] = useState(false);
  const [failedModelsAppend, setFailedModelsAppend] = useState(false);
  const [selectedModelId, setSelectedModelId] = useState("");
  const [importedModel, setImportedModel] = useState<ImportedModel | null>(
    null,
  );
  const [modelDownloading, setModelDownloading] = useState(false);
  const [modelDownloadProgress, setModelDownloadProgress] = useState<
    number | null
  >(null);
  const [modelActionError, setModelActionError] = useState<string | null>(
    null,
  );
  const modelsLoadingRef = useRef(false);
  const modelsGenerationRef = useRef(0);
  const modelDownloadingRef = useRef(false);
  const modelDownloadAbortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      modelDownloadAbortRef.current?.abort();
    };
  }, []);

  const selectedModelOption = useMemo(
    () =>
      modelOptions.find((option) => option.model.id === selectedModelId) ??
      null,
    [modelOptions, selectedModelId],
  );
  const importedDisplayed =
    importedModel !== null && importedModel.id === selectedModelId;

  const loadModelOptions = useCallback(
    async (append = false, currentCount = 0): Promise<boolean> => {
      if (modelsLoadingRef.current) return false;
      modelsLoadingRef.current = true;
      const generation = ++modelsGenerationRef.current;
      const isCurrent = () => modelsGenerationRef.current === generation;
      setModelsLoading(true);
      setModelsError(null);
      const fail = (status: number) => {
        if (isCurrent()) {
          setModelsError(backendErrorMessage(status));
          setFailedModelsAppend(append);
        }
        return false;
      };
      try {
        const token = await getAccessToken();
        if (!isCurrent()) return false;
        if (!token) return fail(401);
        const offset = append ? currentCount : 0;
        const res = await backendFetch(
          `/clinics/${encodeURIComponent(clinic.id)}/models` +
            `?limit=${MODELS_PAGE_SIZE}&offset=${offset}`,
          token,
          { method: "GET", cache: "no-store" },
        );
        if (!isCurrent()) return false;
        if (!res.ok) return fail(res.status);
        const data: unknown = await res.json().catch(() => null);
        if (!isCurrent()) return false;
        const options = parseClinicModels(data).map((model) => ({
          model,
          patientAnonymized: model.patient_anonymized,
        }));
        // Snapshot já capturado de modelo que a lista agora marca
        // como anonimizado sai na hora: imagem de paciente
        // anonimizado não entra em TCLE novo.
        const captured = snapshotRef.current;
        if (
          captured?.modelId &&
          options.some(
            (option) =>
              option.model.id === captured.modelId &&
              option.patientAnonymized,
          )
        ) {
          clearSnapshot();
          setSnapshotError(ANONYMIZED_MODEL_WARNING);
        }
        const headerTotal = parseModelTotalCount(
          res.headers.get("X-Total-Count"),
        );
        if (append) {
          setModelOptions((prev) => {
            const seen = new Set(prev.map((option) => option.model.id));
            return [
              ...prev,
              ...options.filter((option) => !seen.has(option.model.id)),
            ];
          });
          if (headerTotal !== null) setModelsTotal(headerTotal);
        } else {
          setModelOptions(options);
          setModelsTotal(headerTotal ?? options.length);
          setModelsLoaded(true);
          // Seleção que sumiu da lista (removido em outra aba) não
          // pode continuar "selecionada" nem exibida p/ captura.
          setSelectedModelId((prev) =>
            options.some((option) => option.model.id === prev) ? prev : "",
          );
          setImportedModel((prev) =>
            prev &&
            options.some(
              (option) =>
                option.model.id === prev.id && !option.patientAnonymized,
            )
              ? prev
              : null,
          );
        }
        setFailedModelsAppend(false);
        return true;
      } catch {
        return fail(503);
      } finally {
        modelsLoadingRef.current = false;
        if (isCurrent()) setModelsLoading(false);
      }
    },
    [clinic.id, clearSnapshot],
  );

  function chooseSnapshotSource(source: SnapshotSource) {
    if (modelDownloadingRef.current) return;
    // Assistant não gera TCLE: não baixa/exibe modelo de paciente
    // nesta tela (na voz a exibição continua permitida).
    if (isAssistant && source === "imported") return;
    // Trocar a fonte invalida a captura anterior: imagem capturada
    // de uma fonte não pode ir ao TCLE como se fosse da outra.
    if (snapshotRef.current && snapshotRef.current.source !== source) {
      clearSnapshot();
    }
    setSnapshotSource(source);
    setSnapshotError(null);
    if (source === "imported" && !modelsLoaded) {
      void loadModelOptions();
    }
  }

  function selectModelOption(modelId: string) {
    if (modelDownloadingRef.current) return;
    // Captura de outro modelo não sobrevive à troca de seleção.
    if (
      snapshotRef.current?.modelId &&
      snapshotRef.current.modelId !== modelId
    ) {
      clearSnapshot();
    }
    setSelectedModelId(modelId);
    setModelActionError(null);
    setSnapshotError(null);
    // Trocar a seleção tira o modelo anterior da tela: capturar com
    // um modelo exibido e outro selecionado geraria imagem errada
    // no TCLE. O novo só entra após "Exibir modelo".
    setImportedModel((prev) => (prev?.id === modelId ? prev : null));
  }

  async function displaySelectedModel() {
    const option = selectedModelOption;
    if (!option || modelDownloadingRef.current) return;
    if (option.patientAnonymized) {
      setModelActionError(ANONYMIZED_MODEL_WARNING);
      return;
    }
    modelDownloadingRef.current = true;
    setModelDownloading(true);
    setModelDownloadProgress(null);
    setModelActionError(null);
    setSnapshotError(null);
    const abort = new AbortController();
    modelDownloadAbortRef.current = abort;
    try {
      const token = await getAccessToken();
      if (!token) {
        setModelActionError(backendErrorMessage(401));
        return;
      }
      const res = await backendFetch(
        `/clinics/${encodeURIComponent(clinic.id)}/models/` +
          `${encodeURIComponent(option.model.id)}/download`,
        token,
        { method: "GET", cache: "no-store", signal: abort.signal },
        { timeoutMs: MODEL_TRANSFER_TIMEOUT_MS, retries: 0 },
      );
      if (!mountedRef.current) return;
      if (!res.ok) {
        if (res.status === 409) {
          // Anonimizado depois da listagem: marca a opção (trava a
          // exibição), tira modelo/snapshot da tela e explica —
          // 409 genérico não diria a causa.
          setModelOptions((prev) =>
            prev.map((item) =>
              item.model.id === option.model.id
                ? { ...item, patientAnonymized: true }
                : item,
            ),
          );
          setImportedModel((prev) =>
            prev?.id === option.model.id ? null : prev,
          );
          if (snapshotRef.current?.modelId === option.model.id) {
            clearSnapshot();
          }
          setModelActionError(ANONYMIZED_MODEL_WARNING);
          return;
        }
        setModelActionError(
          res.status === 404
            ? "Modelo não encontrado. Ele pode ter sido removido — atualize a lista de modelos."
            : backendErrorMessage(res.status),
        );
        return;
      }
      const body = await readModelDownloadBody(res, (fraction) => {
        if (mountedRef.current) setModelDownloadProgress(fraction);
      });
      if (!mountedRef.current) return;
      if (!body.ok) {
        setModelActionError(
          backendErrorMessage(body.reason === "too_large" ? 413 : 503),
        );
        return;
      }
      const data = body.data;
      setImportedModel({
        id: option.model.id,
        display_name: option.model.display_name,
        kind: option.model.kind,
        format: option.model.format,
        data,
      });
    } catch {
      if (mountedRef.current && !abort.signal.aborted) {
        setModelActionError(backendErrorMessage(503));
      }
    } finally {
      modelDownloadingRef.current = false;
      modelDownloadAbortRef.current = null;
      if (mountedRef.current) {
        setModelDownloading(false);
        setModelDownloadProgress(null);
      }
    }
  }

  function captureSnapshot() {
    setSnapshotError(null);
    if (snapshotSource === "imported") {
      // Nunca capturar o placeholder achando que é o modelo
      // importado, nem modelo de paciente anonimizado.
      if (isAssistant) {
        setSnapshotError(
          "Modelo importado para o TCLE é exibido só para quem gera o documento (owner, admin ou professional).",
        );
        return;
      }
      if (selectedModelOption?.patientAnonymized) {
        setSnapshotError(ANONYMIZED_MODEL_WARNING);
        return;
      }
      if (!importedDisplayed) {
        setSnapshotError(
          "Selecione um modelo importado e clique em “Exibir modelo” antes de capturar a imagem.",
        );
        return;
      }
    }
    if (!viewerCaptureReady) {
      // Parse do importado/.glb ainda em curso, erro de exibição ou
      // viewer fora da tela: o canvas pode estar vazio ou com o
      // modelo anterior — capturar agora rotularia a imagem errada.
      setSnapshotError(
        "Aguarde o modelo terminar de carregar e ficar visível no viewer antes de capturar a imagem.",
      );
      return;
    }
    const canvas =
      viewerContainerRef.current?.querySelector<HTMLCanvasElement>("canvas");
    if (!canvas) {
      setSnapshotError(
        "O modelo 3D ainda está carregando. Aguarde e tente capturar novamente.",
      );
      return;
    }
    const base64 = canvasToPngBase64(canvas);
    if (
      !base64 ||
      base64.length > Math.ceil((SNAPSHOT_MAX_BYTES * 4) / 3)
    ) {
      setSnapshotError(
        "Não foi possível capturar a imagem 3D dentro do limite de 4 MiB. Tente novamente.",
      );
      return;
    }
    const modelPatientId =
      snapshotSource === "imported"
        ? (selectedModelOption?.model.patient_id ?? null)
        : null;
    // Só em memória: a prévia é a própria data URL do PNG capturado.
    setSnapshot({
      base64,
      previewUrl: `data:image/png;base64,${base64}`,
      sourceLabel:
        snapshotSource === "imported" && importedModel
          ? `Modelo importado: ${importedModel.display_name}` +
            (modelPatientId
              ? ` · vinculado a ${patientName(modelPatientId)}`
              : " · sem vínculo de paciente — confira se é o modelo deste paciente")
          : "Modelo ilustrativo (não é imagem do paciente)",
      source: snapshotSource,
      modelId:
        snapshotSource === "imported" ? (importedModel?.id ?? null) : null,
      modelPatientId,
    });
  }

  async function generateTcle() {
    if (readOnly || tcleGeneratingRef.current) return;
    tcleGeneratingRef.current = true;
    try {
      await generateTcleInner();
    } finally {
      tcleGeneratingRef.current = false;
    }
  }

  async function generateTcleInner() {
    setTcleError(null);
    setGeneratedTcle(null);
    if (!tclePatientId) {
      setTcleError("Selecione o paciente para gerar o TCLE.");
      return;
    }
    if (snapshot?.modelPatientId && snapshot.modelPatientId !== tclePatientId) {
      // Segunda camada (a troca de paciente já invalida a captura):
      // imagem de modelo vinculado a outro paciente nunca entra no
      // TCLE deste paciente.
      setTcleError(
        "A imagem capturada é de um modelo vinculado a outro paciente. Remova a imagem ou selecione o paciente do modelo.",
      );
      return;
    }
    if (
      !procedureTitle.trim() ||
      !procedureDescription.trim() ||
      !benefits.trim() ||
      !risks.trim() ||
      !alternatives.trim()
    ) {
      setTcleError(
        "Preencha os campos obrigatórios: procedimento, descrição, benefícios, riscos e alternativas.",
      );
      return;
    }
    const token = await getAccessToken();
    if (!token) {
      setTcleError(backendErrorMessage(401));
      return;
    }
    setTcleGenerating(true);
    try {
      const body: Record<string, unknown> = {
        patient_id: tclePatientId,
        session_id: tcleSessionId || null,
        procedure_title: procedureTitle.trim(),
        procedure_description: procedureDescription.trim(),
        benefits: benefits.trim(),
        risks: risks.trim(),
        alternatives: alternatives.trim(),
      };
      if (professionalName.trim())
        body.professional_name = professionalName.trim();
      if (professionalCro.trim())
        body.professional_cro = professionalCro.trim();
      if (location.trim()) body.location = location.trim();
      if (snapshot) {
        body.snapshot_base64 = snapshot.base64;
        // Origem SEMPRE na legenda do PDF: ilustrativo não pode
        // passar por imagem do paciente, e importado se declara.
        // (Sem nome de arquivo/paciente na legenda.)
        const originCaption =
          snapshot.source === "imported"
            ? "Imagem do modelo 3D importado exibido na tela de documentos."
            : "Imagem ilustrativa do modelo 3D (não é imagem do paciente).";
        body.snapshot_caption = snapshotCaption.trim()
          ? `${originCaption} ${snapshotCaption.trim()}`.slice(0, 300)
          : originCaption;
      }
      const res = await backendFetch(
        `/clinics/${encodeURIComponent(clinic.id)}/documents/tcle`,
        token,
        { method: "POST", body: JSON.stringify(body) },
        { timeoutMs: 60_000 },
      );
      if (!res.ok) {
        setTcleError(generationErrorMessage(res.status));
        return;
      }
      const created = parseConsentDocument(await res.json());
      if (!created) {
        setTcleError(
          "O TCLE foi gerado, mas não foi possível identificá-lo para download. Atualize a lista de documentos recentes.",
        );
      } else {
        setGeneratedTcle(created);
        setGeneratedTclePatientName(patientName(tclePatientId));
      }
      void refreshLists();
    } catch {
      setTcleError(backendErrorMessage(503));
    } finally {
      setTcleGenerating(false);
    }
  }

  // -- Orçamento -------------------------------------------------------------
  const [budgetPatientId, setBudgetPatientId] = useState("");
  const [budgetSessionId, setBudgetSessionId] = useState("");
  const [items, setItems] = useState<BudgetItemDraft[]>([
    { key: 1, description: "", quantity: "1", unitPrice: "" },
  ]);
  const nextItemKeyRef = useRef(2);
  const [discountType, setDiscountType] = useState<
    "none" | "percent" | "amount"
  >("none");
  const [discountValue, setDiscountValue] = useState("");
  const [validityDays, setValidityDays] = useState("30");
  const [budgetNotes, setBudgetNotes] = useState("");
  const [budgetGenerating, setBudgetGenerating] = useState(false);
  const budgetGeneratingRef = useRef(false);
  const [generatedBudgetPatientName, setGeneratedBudgetPatientName] =
    useState("");
  const [budgetError, setBudgetError] = useState<string | null>(null);
  const [generatedBudget, setGeneratedBudget] =
    useState<TreatmentBudget | null>(null);

  const preview = useMemo(() => {
    let subtotalCents = 0;
    let hasInvalidItem = false;
    const lines = items.map((item) => {
      const quantity = parseQuantity(item.quantity);
      const unitPrice = parseMoneyPtBr(item.unitPrice);
      if (quantity === null || unitPrice === null) {
        hasInvalidItem = true;
        return null;
      }
      const lineCents = quantity * moneyToCents(unitPrice);
      subtotalCents += lineCents;
      return lineCents;
    });
    let discountCents = 0;
    let discountInvalid = false;
    if (discountType !== "none") {
      const parsed = parseMoneyPtBr(discountValue);
      if (parsed === null) {
        discountInvalid = true;
      } else if (discountType === "percent") {
        if (parsed > 100) discountInvalid = true;
        else discountCents = Math.round((subtotalCents * parsed) / 100);
      } else {
        discountCents = Math.min(moneyToCents(parsed), subtotalCents);
        if (moneyToCents(parsed) > subtotalCents && !hasInvalidItem) {
          discountInvalid = true;
        }
      }
    }
    return {
      lines,
      subtotalCents,
      discountCents,
      totalCents: subtotalCents - discountCents,
      hasInvalidItem,
      discountInvalid,
    };
  }, [items, discountType, discountValue]);

  function updateItem(key: number, patch: Partial<BudgetItemDraft>) {
    setItems((prev) =>
      prev.map((item) => (item.key === key ? { ...item, ...patch } : item)),
    );
  }

  async function generateBudget() {
    if (readOnly || budgetGeneratingRef.current) return;
    budgetGeneratingRef.current = true;
    try {
      await generateBudgetInner();
    } finally {
      budgetGeneratingRef.current = false;
    }
  }

  async function generateBudgetInner() {
    setBudgetError(null);
    setGeneratedBudget(null);
    if (!budgetPatientId) {
      setBudgetError("Selecione o paciente para gerar o orçamento.");
      return;
    }
    const parsedItems: {
      description: string;
      quantity: number;
      unit_price: number;
    }[] = [];
    for (const item of items) {
      const quantity = parseQuantity(item.quantity);
      const unitPrice = parseMoneyPtBr(item.unitPrice);
      if (
        !item.description.trim() ||
        quantity === null ||
        unitPrice === null ||
        unitPrice > UNIT_PRICE_MAX
      ) {
        setBudgetError(
          "Confira os itens: descrição, quantidade inteira e valor unitário válido (ex.: 1.234,56).",
        );
        return;
      }
      parsedItems.push({
        description: item.description.trim(),
        quantity,
        unit_price: unitPrice,
      });
    }
    let discount: { discount_type: "percent" | "amount"; discount_value: number } | null =
      null;
    if (discountType !== "none") {
      const parsed = parseMoneyPtBr(discountValue);
      if (
        parsed === null ||
        (discountType === "percent" && parsed > 100) ||
        preview.discountInvalid
      ) {
        setBudgetError(
          discountType === "percent"
            ? "Confira o desconto: percentual entre 0 e 100."
            : "Confira o desconto: valor válido e não maior que o subtotal.",
        );
        return;
      }
      discount = { discount_type: discountType, discount_value: parsed };
    }
    const validity = parseQuantity(validityDays);
    if (validity === null || validity > 365) {
      setBudgetError("Confira a validade: número de dias entre 1 e 365.");
      return;
    }
    const token = await getAccessToken();
    if (!token) {
      setBudgetError(backendErrorMessage(401));
      return;
    }
    setBudgetGenerating(true);
    try {
      const body: Record<string, unknown> = {
        patient_id: budgetPatientId,
        items: parsedItems,
        validity_days: validity,
      };
      if (budgetSessionId) body.session_id = budgetSessionId;
      if (discount) {
        body.discount_type = discount.discount_type;
        body.discount_value = discount.discount_value;
      }
      if (budgetNotes.trim()) body.notes = budgetNotes.trim();
      const res = await backendFetch(
        `/clinics/${encodeURIComponent(clinic.id)}/budgets`,
        token,
        { method: "POST", body: JSON.stringify(body) },
        { timeoutMs: 60_000 },
      );
      if (!res.ok) {
        setBudgetError(generationErrorMessage(res.status));
        return;
      }
      const created = parseTreatmentBudget(await res.json());
      if (!created) {
        setBudgetError(
          "O orçamento foi gerado, mas não foi possível identificá-lo para download. Atualize a lista de documentos recentes.",
        );
      } else {
        setGeneratedBudget(created);
        setGeneratedBudgetPatientName(patientName(budgetPatientId));
      }
      void refreshLists();
    } catch {
      setBudgetError(backendErrorMessage(503));
    } finally {
      setBudgetGenerating(false);
    }
  }

  // -- Logo da clínica ---------------------------------------------------------
  const [logoUrl, setLogoUrl] = useState<string | null>(null);
  const [logoState, setLogoState] = useState<
    "idle" | "loading" | "none" | "present" | "error"
  >("idle");
  const [logoError, setLogoError] = useState<string | null>(null);
  const [logoNotice, setLogoNotice] = useState<string | null>(null);
  const [logoBusy, setLogoBusy] = useState(false);
  const logoBusyRef = useRef(false);
  const [selectedLogo, setSelectedLogo] = useState<File | null>(null);
  const [selectedLogoUrl, setSelectedLogoUrl] = useState<string | null>(null);
  const logoUrlRef = useRef<string | null>(null);
  const selectedLogoUrlRef = useRef<string | null>(null);
  const logoFileInputRef = useRef<HTMLInputElement>(null);
  // Geração da prévia: loadLogo concorrente (efeito + botão + pós-
  // upload) ou load em voo durante a remoção não pode sobrescrever
  // o estado mais novo com a resposta antiga.
  const logoGenerationRef = useRef(0);

  const replaceLogoUrl = useCallback((next: string | null) => {
    if (logoUrlRef.current) URL.revokeObjectURL(logoUrlRef.current);
    logoUrlRef.current = next;
    setLogoUrl(next);
  }, []);

  const replaceSelectedLogoUrl = useCallback((next: string | null) => {
    if (selectedLogoUrlRef.current)
      URL.revokeObjectURL(selectedLogoUrlRef.current);
    selectedLogoUrlRef.current = next;
    setSelectedLogoUrl(next);
  }, []);

  // Object URLs da logo/prévia são revogadas ao desmontar.
  useEffect(() => {
    return () => {
      if (logoUrlRef.current) URL.revokeObjectURL(logoUrlRef.current);
      if (selectedLogoUrlRef.current)
        URL.revokeObjectURL(selectedLogoUrlRef.current);
    };
  }, []);

  const loadLogo = useCallback(async () => {
    const generation = logoGenerationRef.current + 1;
    logoGenerationRef.current = generation;
    const isCurrent = () => logoGenerationRef.current === generation;
    setLogoState("loading");
    setLogoError(null);
    const token = await getAccessToken();
    if (!isCurrent()) return;
    if (!token) {
      setLogoState("error");
      setLogoError(backendErrorMessage(401));
      return;
    }
    const result = await fetchBackendBlob(
      `/clinics/${encodeURIComponent(clinic.id)}/logo`,
      token,
      30_000,
      LOGO_MAX_BYTES,
    );
    if (!isCurrent()) return;
    if (result.ok && result.blob.type && !result.blob.type.startsWith("image/")) {
      setLogoState("error");
      setLogoError(backendErrorMessage(503));
      return;
    }
    if (!result.ok) {
      if (result.status === 404) {
        replaceLogoUrl(null);
        setLogoState("none");
      } else {
        setLogoState("error");
        setLogoError(backendErrorMessage(result.status ?? 503));
      }
      return;
    }
    replaceLogoUrl(URL.createObjectURL(result.blob));
    setLogoState("present");
  }, [clinic.id, replaceLogoUrl]);

  // Prévia da logo é buscada ao abrir a aba pela primeira vez.
  useEffect(() => {
    if (tab === "logo" && canManageLogo && logoState === "idle") {
      void loadLogo();
    }
  }, [tab, canManageLogo, logoState, loadLogo]);

  function handleLogoFile(file: File | null) {
    setLogoError(null);
    setLogoNotice(null);
    if (!file) {
      setSelectedLogo(null);
      replaceSelectedLogoUrl(null);
      return;
    }
    const error = logoFileError(file);
    if (error) {
      setSelectedLogo(null);
      replaceSelectedLogoUrl(null);
      setLogoError(error);
      return;
    }
    setSelectedLogo(file);
    replaceSelectedLogoUrl(URL.createObjectURL(file));
  }

  async function uploadLogo() {
    if (readOnly || !selectedLogo || logoBusyRef.current) return;
    logoBusyRef.current = true;
    try {
      await uploadLogoInner();
    } finally {
      logoBusyRef.current = false;
    }
  }

  async function uploadLogoInner() {
    if (!selectedLogo) return;
    setLogoError(null);
    setLogoNotice(null);
    const token = await getAccessToken();
    if (!token) {
      setLogoError(backendErrorMessage(401));
      return;
    }
    setLogoBusy(true);
    try {
      const imageBase64 = await fileToBase64(selectedLogo);
      const res = await backendFetch(
        `/clinics/${encodeURIComponent(clinic.id)}/logo`,
        token,
        {
          method: "POST",
          body: JSON.stringify({ image_base64: imageBase64 }),
        },
        { timeoutMs: 60_000 },
      );
      if (!res.ok) {
        setLogoError(backendErrorMessage(res.status));
        return;
      }
      setSelectedLogo(null);
      replaceSelectedLogoUrl(null);
      if (logoFileInputRef.current) logoFileInputRef.current.value = "";
      setLogoNotice("Logo atualizada. Ela passa a aparecer nos PDFs gerados.");
      await loadLogo();
    } catch {
      setLogoError(backendErrorMessage(503));
    } finally {
      setLogoBusy(false);
    }
  }

  async function removeLogo() {
    if (readOnly || logoBusyRef.current) return;
    if (
      !window.confirm(
        "Remover a logo da clínica? Os PDFs gerados depois disso saem sem logo.",
      )
    ) {
      return;
    }
    logoBusyRef.current = true;
    try {
      await removeLogoInner();
    } finally {
      logoBusyRef.current = false;
    }
  }

  async function removeLogoInner() {
    // Invalida qualquer loadLogo em voo: a resposta antiga não pode
    // ressuscitar a prévia depois da remoção.
    logoGenerationRef.current += 1;
    setLogoError(null);
    setLogoNotice(null);
    const token = await getAccessToken();
    if (!token) {
      setLogoError(backendErrorMessage(401));
      return;
    }
    setLogoBusy(true);
    try {
      const res = await backendFetch(
        `/clinics/${encodeURIComponent(clinic.id)}/logo`,
        token,
        { method: "DELETE" },
        { timeoutMs: 30_000 },
      );
      if (!res.ok) {
        setLogoError(backendErrorMessage(res.status));
        return;
      }
      replaceLogoUrl(null);
      setLogoState("none");
      setLogoNotice("Logo removida.");
    } catch {
      setLogoError(backendErrorMessage(503));
    } finally {
      setLogoBusy(false);
    }
  }

  // -- Render ------------------------------------------------------------------
  const tabs: { id: DocumentsTab; label: string }[] = [
    { id: "tcle", label: "TCLE" },
    { id: "budget", label: "Orçamento" },
    ...(canManageLogo
      ? [{ id: "logo" as DocumentsTab, label: "Logo da clínica" }]
      : []),
  ];

  return (
    <div className="flex w-full flex-col gap-4">
      <div className="panel relative overflow-hidden px-5 py-4">
        <span
          aria-hidden="true"
          className="absolute inset-y-0 left-0 w-[3px] bg-amber"
        />
        <LegalNotice />
      </div>

      {loadWarning && (
        <p role="alert" className="alert-error">
          {loadWarning}
        </p>
      )}
      {knownPatients.length === 0 && !loadWarning && !readOnly && (
        <p role="alert" className="alert-warn">
          Nenhum paciente cadastrado nesta clínica. Cadastre um
          paciente na{" "}
          <Link
            href={`/clinics/${clinic.id}/patients`}
            className="underline underline-offset-2"
          >
            tela de pacientes
          </Link>{" "}
          para gerar TCLE ou orçamento.
        </p>
      )}
      {isAssistant && !readOnly && (
        <p role="alert" className="alert-warn">
          Seu papel nesta clínica é assistant: a geração de TCLE e
          orçamento é feita por owner, admin ou professional. Você pode
          consultar e baixar os documentos recentes abaixo.
        </p>
      )}
      {readOnly && (
        <p className="alert-info">
          Clínica em modo somente leitura (assinatura suspensa): gerar
          TCLE, orçamento e alterar a logo estão indisponíveis; você
          pode consultar e baixar os documentos recentes abaixo. Veja o
          aviso de assinatura acima para reativar.
        </p>
      )}
      {downloadError && (
        <p role="alert" className="alert-error">
          {downloadError}
        </p>
      )}

      <div
        role="tablist"
        aria-label="Documentos da clínica"
        className="flex flex-wrap gap-1"
        onKeyDown={(event) => {
          if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
          event.preventDefault();
          const index = tabs.findIndex((item) => item.id === tab);
          const next =
            tabs[
              (index + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) %
                tabs.length
            ];
          setTab(next.id);
          document.getElementById(`documents-tab-${next.id}`)?.focus();
        }}
      >
        {tabs.map((item) => (
          <button
            key={item.id}
            id={`documents-tab-${item.id}`}
            type="button"
            role="tab"
            aria-selected={tab === item.id}
            aria-controls={`documents-panel-${item.id}`}
            tabIndex={tab === item.id ? 0 : -1}
            onClick={() => setTab(item.id)}
            className={`min-h-11 rounded-[3px] border px-5 py-2.5 font-mono text-[11px] tracking-[0.16em] uppercase transition-colors duration-150 ${
              tab === item.id
                ? "border-pulse-dim bg-pulse/12 text-pulse"
                : "border-line bg-panel-2/60 text-fog hover:border-line-strong hover:text-mist"
            }`}
          >
            {item.label}
          </button>
        ))}
      </div>

      {tab === "tcle" && (
        <section
          id="documents-panel-tcle"
          role="tabpanel"
          aria-labelledby="documents-tab-tcle"
          className="panel corners flex flex-col gap-5 p-5 sm:p-6"
        >
          <div className="flex items-center justify-between gap-3">
            <h2 className="text-base font-semibold tracking-tight">
              Termo de consentimento (TCLE)
            </h2>
            <span className="hud-label">PDF</span>
          </div>

          <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,28rem)]">
            <div className="flex flex-col gap-4">
              <PatientSessionSelect
                idPrefix="tcle"
                patients={knownPatients}
                onSearchPatients={searchPatients}
                sessions={sessions}
                patientId={tclePatientId}
                sessionId={tcleSessionId}
                onPatientChange={(value) => {
                  // Captura de modelo de outro paciente não
                  // sobrevive à troca do paciente do TCLE.
                  if (
                    snapshotRef.current?.modelPatientId &&
                    snapshotRef.current.modelPatientId !== value
                  ) {
                    clearSnapshot();
                  }
                  setTclePatientId(value);
                  setTcleSessionId("");
                }}
                onSessionChange={setTcleSessionId}
              />
              <TextField
                id="tcle-procedure-title"
                label="Procedimento"
                value={procedureTitle}
                onChange={setProcedureTitle}
                required
                maxLength={200}
                placeholder="Ex.: Implante dentário unitário"
              />
              <TextAreaField
                id="tcle-procedure-description"
                label="Descrição do procedimento"
                value={procedureDescription}
                onChange={setProcedureDescription}
                required
                rows={4}
              />
              <TextAreaField
                id="tcle-benefits"
                label="Benefícios esperados"
                value={benefits}
                onChange={setBenefits}
                required
              />
              <TextAreaField
                id="tcle-risks"
                label="Riscos e possíveis complicações"
                value={risks}
                onChange={setRisks}
                required
              />
              <TextAreaField
                id="tcle-alternatives"
                label="Alternativas"
                value={alternatives}
                onChange={setAlternatives}
                required
              />
              <div className="grid gap-4 sm:grid-cols-2">
                <TextField
                  id="tcle-professional-name"
                  label="Profissional responsável"
                  value={professionalName}
                  onChange={setProfessionalName}
                  maxLength={200}
                />
                <TextField
                  id="tcle-professional-cro"
                  label="CRO do profissional"
                  value={professionalCro}
                  onChange={setProfessionalCro}
                  maxLength={100}
                />
              </div>
              <TextField
                id="tcle-location"
                label="Local"
                value={location}
                onChange={setLocation}
                maxLength={200}
                placeholder="Ex.: São Paulo/SP"
              />
            </div>

            <div className="flex flex-col gap-4">
              <div className="flex flex-col gap-3">
                <p className="hud-label">Imagem 3D do TCLE</p>
                <div
                  className="flex flex-wrap gap-1.5"
                  role="group"
                  aria-label="Fonte da imagem 3D do TCLE"
                >
                  {(
                    [
                      { id: "placeholder", label: "Modelo ilustrativo" },
                      { id: "imported", label: "Modelo importado" },
                    ] as { id: SnapshotSource; label: string }[]
                  ).map((option) => (
                    <button
                      key={option.id}
                      type="button"
                      onClick={() => chooseSnapshotSource(option.id)}
                      aria-pressed={snapshotSource === option.id}
                      disabled={
                        modelDownloading ||
                        (isAssistant && option.id === "imported")
                      }
                      className={`min-h-11 rounded-[3px] border px-3.5 py-2 font-mono text-[11px] tracking-[0.14em] uppercase transition-colors duration-150 disabled:cursor-not-allowed disabled:opacity-45 ${
                        snapshotSource === option.id
                          ? "border-pulse-dim bg-pulse/12 text-pulse"
                          : "border-line bg-panel-2/60 text-fog hover:border-line-strong hover:text-mist"
                      }`}
                    >
                      {option.label}
                    </button>
                  ))}
                </div>
                {isAssistant && (
                  <p className="text-sm leading-relaxed text-mist">
                    Modelo importado para o snapshot é exibido só para
                    quem gera o TCLE (owner, admin ou professional).
                  </p>
                )}

                {snapshotSource === "imported" && (
                  <div className="flex flex-col gap-3 rounded-[3px] border border-line bg-panel-2/40 p-4">
                    {modelsLoading && modelOptions.length === 0 ? (
                      <p
                        className="flex items-center gap-3 text-sm text-mist"
                        role="status"
                      >
                        <span
                          aria-hidden="true"
                          className="status-dot status-dot--pulse blink-soft"
                        />
                        Carregando modelos importados…
                      </p>
                    ) : modelsError && modelOptions.length === 0 ? (
                      <div className="flex flex-col gap-3">
                        <p role="alert" className="alert-error">
                          {modelsError}
                        </p>
                        <button
                          type="button"
                          onClick={() => void loadModelOptions()}
                          disabled={modelsLoading}
                          className={`${SMALL_BUTTON_CLASS} self-start`}
                        >
                          {modelsLoading
                            ? "Tentando…"
                            : "Tentar novamente"}
                        </button>
                      </div>
                    ) : modelOptions.length === 0 ? (
                      <p className="text-sm leading-relaxed text-mist">
                        Nenhum modelo importado nesta clínica. Importe um
                        modelo na tela de voz para usá-lo aqui, ou capture
                        o modelo ilustrativo.
                      </p>
                    ) : (
                      <>
                        <label
                          htmlFor="tcle-imported-model"
                          className="flex flex-col gap-2 text-sm"
                        >
                          <span className="hud-label">
                            Modelo importado da clínica
                          </span>
                          <select
                            id="tcle-imported-model"
                            value={selectedModelId}
                            onChange={(event) =>
                              selectModelOption(event.target.value)
                            }
                            disabled={modelDownloading}
                            className="field"
                          >
                            <option value="">Selecione o modelo</option>
                            {modelOptions.map((option) => (
                              <option
                                key={option.model.id}
                                value={option.model.id}
                              >
                                {option.model.display_name} ·{" "}
                                {modelKindLabel(option.model.kind)} ·{" "}
                                {modelFormatLabel(option.model.format)}
                                {option.patientAnonymized
                                  ? " · paciente anonimizado"
                                  : ""}
                              </option>
                            ))}
                          </select>
                        </label>

                        {selectedModelOption && (
                          <p className="font-mono text-[11px] leading-relaxed tracking-[0.08em] text-fog">
                            {modelKindLabel(selectedModelOption.model.kind)}{" "}
                            ·{" "}
                            {modelFormatLabel(
                              selectedModelOption.model.format,
                            )}{" "}
                            ·{" "}
                            {formatModelSize(
                              selectedModelOption.model.size_bytes,
                            )}
                            {formatModelDate(
                              selectedModelOption.model.created_at,
                            )
                              ? ` · ${formatModelDate(selectedModelOption.model.created_at)}`
                              : ""}
                            {selectedModelOption.model.patient_id &&
                            !selectedModelOption.patientAnonymized &&
                            knownPatients.some(
                              (patient) =>
                                patient.id ===
                                selectedModelOption.model.patient_id,
                            )
                              ? ` · ${patientName(selectedModelOption.model.patient_id)}`
                              : ""}
                          </p>
                        )}

                        {selectedModelOption?.patientAnonymized && (
                          <p role="alert" className="alert-warn">
                            {ANONYMIZED_MODEL_WARNING} Escolha outro modelo
                            ou capture o modelo ilustrativo.
                          </p>
                        )}
                        {selectedModelOption &&
                          !selectedModelOption.patientAnonymized &&
                          selectedModelOption.model.patient_id &&
                          tclePatientId &&
                          selectedModelOption.model.patient_id !==
                            tclePatientId && (
                            <p role="alert" className="alert-warn">
                              Este modelo está vinculado a outro paciente,
                              diferente do selecionado para o TCLE. Confira
                              antes de capturar a imagem.
                            </p>
                          )}
                        {modelsError && (
                          <div className="flex flex-wrap items-center gap-3">
                            <p role="alert" className="alert-error flex-1">
                              {modelsError}
                            </p>
                            <button
                              type="button"
                              onClick={() =>
                                void loadModelOptions(
                                  failedModelsAppend,
                                  modelOptions.length,
                                )
                              }
                              disabled={modelsLoading}
                              className={SMALL_BUTTON_CLASS}
                            >
                              {modelsLoading
                                ? "Tentando…"
                                : "Tentar novamente"}
                            </button>
                          </div>
                        )}
                        {modelActionError && (
                          <p role="alert" className="alert-error">
                            {modelActionError}
                          </p>
                        )}

                        <div className="flex flex-wrap items-center gap-3">
                          <button
                            type="button"
                            onClick={() => void displaySelectedModel()}
                            disabled={
                              !selectedModelOption ||
                              selectedModelOption.patientAnonymized ||
                              modelDownloading ||
                              importedDisplayed
                            }
                            className="btn-ghost min-h-11"
                          >
                            {modelDownloading
                              ? modelDownloadProgress !== null
                                ? `Baixando modelo… ${Math.round(modelDownloadProgress * 100)}%`
                                : "Baixando modelo…"
                              : importedDisplayed
                                ? "Modelo em exibição"
                                : "Exibir modelo"}
                          </button>
                          {modelDownloading && (
                            <button
                              type="button"
                              onClick={() =>
                                modelDownloadAbortRef.current?.abort()
                              }
                              className="btn-ghost min-h-11"
                            >
                              Cancelar download
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => void loadModelOptions()}
                            disabled={modelsLoading || modelDownloading}
                            className={SMALL_BUTTON_CLASS}
                          >
                            {modelsLoading
                              ? "Atualizando…"
                              : "Atualizar lista"}
                          </button>
                          {modelsTotal !== null &&
                            modelsTotal > modelOptions.length && (
                              <button
                                type="button"
                                onClick={() =>
                                  void loadModelOptions(
                                    true,
                                    modelOptions.length,
                                  )
                                }
                                disabled={modelsLoading}
                                className={SMALL_BUTTON_CLASS}
                              >
                                {modelsLoading
                                  ? "Carregando…"
                                  : "Carregar mais modelos"}
                              </button>
                            )}
                          {modelsTotal !== null &&
                            modelsTotal > modelOptions.length && (
                              <p className="text-xs leading-relaxed text-fog">
                                Mostrando {modelOptions.length} de{" "}
                                {modelsTotal} modelos.
                              </p>
                            )}
                        </div>
                        <p className="text-sm leading-relaxed text-mist">
                          Exiba o modelo, gire e aproxime no viewer abaixo
                          para enquadrar, e capture a imagem.
                        </p>
                      </>
                    )}
                  </div>
                )}
              </div>

              <div ref={viewerContainerRef}>
                <ModelViewer
                  state={INITIAL_VIEWER_STATE}
                  markers={[]}
                  specialty={clinic.specialty_mode}
                  preferredModel={preferredModel}
                  importedModel={
                    snapshotSource === "imported" ? importedModel : null
                  }
                  onClearImported={() => {
                    // Rosto/Arcada dentro do viewer: volta p/ a fonte
                    // ilustrativa p/ a captura não fingir ser do
                    // modelo importado (e a captura importada sai).
                    if (snapshotRef.current?.source === "imported") {
                      clearSnapshot();
                    }
                    setImportedModel(null);
                    setSnapshotSource("placeholder");
                  }}
                  onCaptureReadinessChange={setViewerCaptureReady}
                />
              </div>
              <button
                type="button"
                onClick={captureSnapshot}
                disabled={modelDownloading || !viewerCaptureReady}
                className="btn-ghost w-full disabled:cursor-not-allowed disabled:opacity-45"
              >
                {snapshotSource === "imported"
                  ? "Capturar imagem do modelo importado"
                  : "Capturar imagem 3D"}
              </button>
              <p className="text-sm leading-relaxed text-mist">
                A imagem capturada ilustra o TCLE. Sem captura, o documento
                também é gerado.
                {!viewerCaptureReady
                  ? " Aguarde o modelo carregar e ficar visível no viewer para capturar."
                  : ""}
              </p>
              {snapshotError && (
                <p role="alert" className="alert-error">
                  {snapshotError}
                </p>
              )}
              {snapshot && (
                <div className="flex flex-col gap-3 rounded-[3px] border border-line bg-panel-2/60 p-4">
                  <p className="hud-label flex items-center gap-2.5">
                    <span
                      aria-hidden="true"
                      className="status-dot status-dot--ok"
                    />
                    Imagem capturada
                  </p>
                  <p className="font-mono text-[11px] tracking-[0.08em] text-fog">
                    {snapshot.sourceLabel}
                  </p>
                  {/* Prévia local (data URL em memória): next/image não se aplica. */}
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img
                    src={snapshot.previewUrl}
                    alt="Imagem 3D capturada para o TCLE"
                    className="w-full rounded-[3px] border border-line"
                  />
                  <TextField
                    id="tcle-snapshot-caption"
                    label="Legenda da imagem (opcional)"
                    value={snapshotCaption}
                    onChange={setSnapshotCaption}
                    maxLength={220}
                  />
                  <button
                    type="button"
                    onClick={clearSnapshot}
                    className="link-quiet self-start"
                  >
                    Remover imagem capturada
                  </button>
                </div>
              )}
            </div>
          </div>

          {tcleError && (
            <p role="alert" className="alert-error">
              {tcleError}
            </p>
          )}
          {generatedTcle && (
            <div className="alert-info flex flex-wrap items-center justify-between gap-3">
              <span>
                TCLE gerado para {generatedTclePatientName}.
              </span>
              <button
                type="button"
                onClick={() => void downloadPdf("tcle", generatedTcle.id)}
                disabled={downloadingKey === `tcle:${generatedTcle.id}`}
                className="btn-primary"
              >
                {downloadingKey === `tcle:${generatedTcle.id}`
                  ? "Baixando…"
                  : "Baixar PDF do TCLE"}
              </button>
            </div>
          )}
          <button
            type="button"
            onClick={() => void generateTcle()}
            disabled={
              readOnly ||
              isAssistant ||
              tcleGenerating ||
              knownPatients.length === 0
            }
            className="btn-primary self-start"
          >
            {tcleGenerating ? "Gerando TCLE…" : "Gerar TCLE em PDF"}
          </button>
        </section>
      )}

      {tab === "budget" && (
        <section
          id="documents-panel-budget"
          role="tabpanel"
          aria-labelledby="documents-tab-budget"
          className="panel corners flex flex-col gap-5 p-5 sm:p-6"
        >
          <div className="flex items-center justify-between gap-3">
            <h2 className="text-base font-semibold tracking-tight">
              Orçamento de tratamento
            </h2>
            <span className="hud-label">PDF</span>
          </div>

          <PatientSessionSelect
            idPrefix="budget"
            patients={knownPatients}
            onSearchPatients={searchPatients}
            sessions={sessions}
            patientId={budgetPatientId}
            sessionId={budgetSessionId}
            onPatientChange={(value) => {
              setBudgetPatientId(value);
              setBudgetSessionId("");
            }}
            onSessionChange={setBudgetSessionId}
          />

          <div className="flex flex-col gap-3">
            <p className="hud-label">Itens do orçamento *</p>
            {items.map((item, index) => {
              const quantityInvalid =
                item.quantity.trim() !== "" &&
                parseQuantity(item.quantity) === null;
              const parsedPrice = parseMoneyPtBr(item.unitPrice);
              const priceInvalid =
                item.unitPrice.trim() !== "" &&
                (parsedPrice === null || parsedPrice > UNIT_PRICE_MAX);
              const lineCents = preview.lines[index];
              return (
                <div
                  key={item.key}
                  className="flex flex-col gap-2 rounded-[3px] border border-line bg-panel-2/40 p-4"
                >
                  <div className="grid items-start gap-3 md:grid-cols-[minmax(0,1fr)_7rem_11rem_auto]">
                    <label
                      htmlFor={`budget-item-description-${item.key}`}
                      className="flex flex-col gap-2 text-sm"
                    >
                      <span className="hud-label">Descrição</span>
                      <input
                        id={`budget-item-description-${item.key}`}
                        type="text"
                        value={item.description}
                        onChange={(event) =>
                          updateItem(item.key, {
                            description: event.target.value,
                          })
                        }
                        maxLength={200}
                        placeholder="Ex.: Coroa de porcelana"
                        className="field"
                      />
                    </label>
                    <label
                      htmlFor={`budget-item-quantity-${item.key}`}
                      className="flex flex-col gap-2 text-sm"
                    >
                      <span className="hud-label">Quantidade</span>
                      <input
                        id={`budget-item-quantity-${item.key}`}
                        type="text"
                        inputMode="numeric"
                        value={item.quantity}
                        onChange={(event) =>
                          updateItem(item.key, {
                            quantity: event.target.value,
                          })
                        }
                        aria-invalid={quantityInvalid}
                        aria-describedby={
                          quantityInvalid
                            ? `budget-item-error-${item.key}`
                            : undefined
                        }
                        className={`field ${quantityInvalid ? "border-danger" : ""}`}
                      />
                    </label>
                    <label
                      htmlFor={`budget-item-price-${item.key}`}
                      className="flex flex-col gap-2 text-sm"
                    >
                      <span className="hud-label">Valor unitário (R$)</span>
                      <input
                        id={`budget-item-price-${item.key}`}
                        type="text"
                        inputMode="decimal"
                        value={item.unitPrice}
                        onChange={(event) =>
                          updateItem(item.key, {
                            unitPrice: event.target.value,
                          })
                        }
                        placeholder="1.234,56"
                        aria-invalid={priceInvalid}
                        aria-describedby={
                          priceInvalid
                            ? `budget-item-error-${item.key}`
                            : undefined
                        }
                        className={`field ${priceInvalid ? "border-danger" : ""}`}
                      />
                    </label>
                    <button
                      type="button"
                      onClick={() =>
                        setItems((prev) =>
                          prev.filter((entry) => entry.key !== item.key),
                        )
                      }
                      disabled={items.length === 1}
                      className={`${SMALL_BUTTON_CLASS} md:mt-7`}
                    >
                      Remover item
                    </button>
                  </div>
                  {(quantityInvalid || priceInvalid) && (
                    <p
                      id={`budget-item-error-${item.key}`}
                      className="text-sm text-danger"
                    >
                      {quantityInvalid
                        ? "Quantidade deve ser um número inteiro a partir de 1."
                        : "Valor unitário inválido. Use o formato 1.234,56."}
                    </p>
                  )}
                  {lineCents !== null && (
                    <p className="font-mono text-[11px] tracking-[0.08em] text-fog">
                      Total do item (prévia):{" "}
                      {formatMoneyPtBr(lineCents / 100)}
                    </p>
                  )}
                </div>
              );
            })}
            <button
              type="button"
              disabled={items.length >= BUDGET_ITEMS_MAX}
              onClick={() => {
                const key = nextItemKeyRef.current;
                nextItemKeyRef.current += 1;
                setItems((prev) => [
                  ...prev,
                  { key, description: "", quantity: "1", unitPrice: "" },
                ]);
              }}
              className="btn-ghost self-start"
            >
              Adicionar item
            </button>
            {items.length >= BUDGET_ITEMS_MAX && (
              <p className="text-sm text-mist">
                Limite de {BUDGET_ITEMS_MAX} itens por orçamento atingido.
              </p>
            )}
          </div>

          <div className="grid gap-4 sm:grid-cols-3">
            <label
              htmlFor="budget-discount-type"
              className="flex flex-col gap-2 text-sm"
            >
              <span className="hud-label">Desconto</span>
              <select
                id="budget-discount-type"
                value={discountType}
                onChange={(event) =>
                  setDiscountType(
                    event.target.value as "none" | "percent" | "amount",
                  )
                }
                className="field"
              >
                <option value="none">Sem desconto</option>
                <option value="percent">Percentual (%)</option>
                <option value="amount">Valor (R$)</option>
              </select>
            </label>
            <label
              htmlFor="budget-discount-value"
              className="flex flex-col gap-2 text-sm"
            >
              <span className="hud-label">
                {discountType === "percent"
                  ? "Percentual de desconto"
                  : "Valor do desconto (R$)"}
              </span>
              <input
                id="budget-discount-value"
                type="text"
                inputMode="decimal"
                value={discountValue}
                onChange={(event) => setDiscountValue(event.target.value)}
                disabled={discountType === "none"}
                placeholder={discountType === "percent" ? "10" : "100,00"}
                aria-invalid={
                  discountType !== "none" &&
                  discountValue.trim() !== "" &&
                  preview.discountInvalid
                }
                className={`field ${
                  discountType !== "none" &&
                  discountValue.trim() !== "" &&
                  preview.discountInvalid
                    ? "border-danger"
                    : ""
                }`}
              />
            </label>
            <label
              htmlFor="budget-validity"
              className="flex flex-col gap-2 text-sm"
            >
              <span className="hud-label">Validade (dias) *</span>
              <input
                id="budget-validity"
                type="text"
                inputMode="numeric"
                value={validityDays}
                onChange={(event) => setValidityDays(event.target.value)}
                aria-invalid={
                  validityDays.trim() !== "" &&
                  (parseQuantity(validityDays) === null ||
                    (parseQuantity(validityDays) ?? 0) > 365)
                }
                className={`field ${
                  validityDays.trim() !== "" &&
                  (parseQuantity(validityDays) === null ||
                    (parseQuantity(validityDays) ?? 0) > 365)
                    ? "border-danger"
                    : ""
                }`}
              />
            </label>
          </div>
          {discountType !== "none" &&
            discountValue.trim() !== "" &&
            preview.discountInvalid && (
              <p className="text-sm text-danger">
                {discountType === "percent"
                  ? "Percentual de desconto inválido. Use um valor entre 0 e 100."
                  : "Valor de desconto inválido ou maior que o subtotal."}
              </p>
            )}

          <TextAreaField
            id="budget-notes"
            label="Observações (opcional)"
            value={budgetNotes}
            onChange={setBudgetNotes}
            rows={3}
            maxLength={2000}
          />

          <div className="rounded-[3px] border border-line bg-panel-2/60 p-4">
            <p className="hud-label">Prévia do orçamento</p>
            <dl className="mt-3 flex flex-col gap-1.5 font-mono text-sm text-mist">
              <div className="flex items-center justify-between gap-4">
                <dt>Subtotal (prévia)</dt>
                <dd>{formatMoneyPtBr(preview.subtotalCents / 100)}</dd>
              </div>
              <div className="flex items-center justify-between gap-4">
                <dt>Desconto (prévia)</dt>
                <dd>- {formatMoneyPtBr(preview.discountCents / 100)}</dd>
              </div>
              <div className="flex items-center justify-between gap-4 border-t border-line pt-2 text-base font-semibold text-ink">
                <dt>Total (prévia)</dt>
                <dd className="text-pulse">
                  {formatMoneyPtBr(preview.totalCents / 100)}
                </dd>
              </div>
            </dl>
            <p className="mt-3 text-sm leading-relaxed text-mist">
              Isto é uma prévia — o total oficial é calculado no servidor.
              {preview.hasInvalidItem
                ? " Itens incompletos ou inválidos não entram nesta prévia."
                : ""}
            </p>
          </div>

          {budgetError && (
            <p role="alert" className="alert-error">
              {budgetError}
            </p>
          )}
          {generatedBudget && (
            <div className="alert-info flex flex-col gap-3">
              <p>
                Orçamento gerado para {generatedBudgetPatientName}
                . Total oficial:{" "}
                <strong className="font-mono">
                  {formatMoneyPtBr(generatedBudget.total)}
                </strong>
                {generatedBudget.valid_until
                  ? ` · válido até ${formatDatePtBr(generatedBudget.valid_until)}`
                  : ""}
                .
              </p>
              <dl className="flex flex-col gap-1 font-mono text-sm">
                <div className="flex items-center justify-between gap-4">
                  <dt>Subtotal</dt>
                  <dd>{formatMoneyPtBr(generatedBudget.subtotal)}</dd>
                </div>
                <div className="flex items-center justify-between gap-4">
                  <dt>Desconto</dt>
                  <dd>- {formatMoneyPtBr(generatedBudget.discount_amount)}</dd>
                </div>
                <div className="flex items-center justify-between gap-4">
                  <dt>Total</dt>
                  <dd>{formatMoneyPtBr(generatedBudget.total)}</dd>
                </div>
              </dl>
              <button
                type="button"
                onClick={() => void downloadPdf("budget", generatedBudget.id)}
                disabled={downloadingKey === `budget:${generatedBudget.id}`}
                className="btn-primary self-start"
              >
                {downloadingKey === `budget:${generatedBudget.id}`
                  ? "Baixando…"
                  : "Baixar PDF do orçamento"}
              </button>
            </div>
          )}
          <button
            type="button"
            onClick={() => void generateBudget()}
            disabled={
              readOnly ||
              isAssistant ||
              budgetGenerating ||
              knownPatients.length === 0
            }
            className="btn-primary self-start"
          >
            {budgetGenerating ? "Gerando orçamento…" : "Gerar orçamento em PDF"}
          </button>
        </section>
      )}

      {tab === "logo" && canManageLogo && (
        <section
          id="documents-panel-logo"
          role="tabpanel"
          aria-labelledby="documents-tab-logo"
          className="panel corners flex flex-col gap-5 p-5 sm:p-6"
        >
          <div className="flex items-center justify-between gap-3">
            <h2 className="text-base font-semibold tracking-tight">
              Logo da clínica
            </h2>
            <span className="hud-label">Owner / Admin</span>
          </div>
          <p className="max-w-xl text-sm leading-relaxed text-mist">
            A logo aparece nos PDFs de TCLE e orçamento gerados a partir de
            agora. Envie uma imagem PNG ou JPEG de até 2 MiB.
          </p>

          <div className="grid items-start gap-6 lg:grid-cols-2">
            <div className="flex flex-col gap-3">
              <p className="hud-label">Logo atual</p>
              <div className="flex min-h-44 items-center justify-center rounded-[3px] border border-line bg-panel-2/60 p-4">
                {logoState === "loading" || logoState === "idle" ? (
                  <span className="flex items-center gap-3 font-mono text-xs tracking-[0.2em] text-fog uppercase">
                    <span
                      aria-hidden="true"
                      className="status-dot status-dot--pulse blink-soft"
                    />
                    Carregando logo…
                  </span>
                ) : logoUrl ? (
                  // Blob autenticado em memória: next/image não se aplica.
                  // eslint-disable-next-line @next/next/no-img-element
                  <img
                    src={logoUrl}
                    alt="Logo atual da clínica"
                    className="max-h-40 max-w-full object-contain"
                  />
                ) : (
                  <span className="text-sm text-mist">
                    Nenhuma logo cadastrada para esta clínica.
                  </span>
                )}
              </div>
              <div className="flex flex-wrap gap-3">
                <button
                  type="button"
                  onClick={() => void loadLogo()}
                  disabled={logoBusy || logoState === "loading"}
                  className={SMALL_BUTTON_CLASS}
                >
                  Atualizar prévia
                </button>
                <button
                  type="button"
                  onClick={() => void removeLogo()}
                  disabled={logoBusy || logoState !== "present"}
                  className="btn-danger"
                >
                  Remover logo
                </button>
              </div>
            </div>

            <div className="flex flex-col gap-4">
              <label
                htmlFor="clinic-logo-file"
                className="flex flex-col gap-2 text-sm"
              >
                <span className="hud-label">Nova logo (PNG ou JPEG)</span>
                <input
                  ref={logoFileInputRef}
                  id="clinic-logo-file"
                  type="file"
                  accept="image/png,image/jpeg"
                  onChange={(event) =>
                    handleLogoFile(event.target.files?.[0] ?? null)
                  }
                  className="field file:mr-3 file:rounded-[3px] file:border file:border-line-strong file:bg-panel-2 file:px-3 file:py-1 file:text-sm file:text-mist"
                />
              </label>
              {selectedLogo && selectedLogoUrl && (
                <div className="flex flex-col gap-3 rounded-[3px] border border-line bg-panel-2/60 p-4">
                  <p className="hud-label">Pré-visualização</p>
                  {/* Arquivo local escolhido: next/image não se aplica. */}
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img
                    src={selectedLogoUrl}
                    alt="Pré-visualização da logo selecionada"
                    className="max-h-40 max-w-full self-start object-contain"
                  />
                  <p className="font-mono text-[11px] tracking-[0.08em] text-fog">
                    {selectedLogo.name} ·{" "}
                    {Math.max(1, Math.round(selectedLogo.size / 1024))} KiB
                  </p>
                </div>
              )}
              <button
                type="button"
                onClick={() => void uploadLogo()}
                disabled={!selectedLogo || logoBusy}
                className="btn-primary self-start"
              >
                {logoBusy ? "Enviando logo…" : "Enviar logo"}
              </button>
            </div>
          </div>

          {logoNotice && (
            <p role="status" className="alert-info">
              {logoNotice}
            </p>
          )}
          {logoError && (
            <p role="alert" className="alert-error">
              {logoError}
            </p>
          )}
        </section>
      )}

      <section
        aria-label="Documentos recentes"
        className="panel corners flex flex-col gap-5 p-5 sm:p-6"
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-base font-semibold tracking-tight">
            Documentos recentes
          </h2>
          <button
            type="button"
            onClick={() => void refreshLists()}
            disabled={listsLoading}
            className={SMALL_BUTTON_CLASS}
          >
            {listsLoading ? "Atualizando…" : "Atualizar lista"}
          </button>
        </div>

        {listsError && (
          <p role="alert" className="alert-error">
            {listsError}
          </p>
        )}
        {(documents.length >= 50 || budgets.length >= 50) && (
          <p className="text-sm text-mist">
            Mostrando os 50 documentos mais recentes de cada tipo.
          </p>
        )}

        <div className="grid items-start gap-6 lg:grid-cols-2">
          <div className="flex flex-col gap-3">
            <p className="hud-label">TCLEs recentes</p>
            {listsLoading && documents.length === 0 ? (
              <p className="text-sm text-mist">Carregando TCLEs…</p>
            ) : documents.length === 0 ? (
              <p className="text-sm text-mist">
                {listsError
                  ? "Não foi possível carregar os TCLEs."
                  : "Nenhum TCLE gerado ainda."}
              </p>
            ) : (
              <ul className="flex flex-col gap-2">
                {documents.map((document) => (
                  <li
                    key={document.id}
                    className="flex flex-wrap items-center justify-between gap-3 rounded-[3px] border border-line bg-panel-2/40 px-4 py-3"
                  >
                    <div className="min-w-0">
                      <p className="truncate text-sm font-medium text-ink">
                        {patientName(document.patient_id)}
                      </p>
                      <p className="mt-0.5 font-mono text-[11px] tracking-[0.08em] text-fog">
                        {document.created_at
                          ? formatDateTimePtBr(document.created_at)
                          : "Data não informada"}
                      </p>
                    </div>
                    <button
                      type="button"
                      onClick={() => void downloadPdf("tcle", document.id)}
                      disabled={downloadingKey === `tcle:${document.id}`}
                      className={SMALL_BUTTON_CLASS}
                    >
                      {downloadingKey === `tcle:${document.id}`
                        ? "Baixando…"
                        : "Baixar PDF"}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="flex flex-col gap-3">
            <p className="hud-label">Orçamentos recentes</p>
            {listsLoading && budgets.length === 0 ? (
              <p className="text-sm text-mist">Carregando orçamentos…</p>
            ) : budgets.length === 0 ? (
              <p className="text-sm text-mist">
                {listsError
                  ? "Não foi possível carregar os orçamentos."
                  : "Nenhum orçamento gerado ainda."}
              </p>
            ) : (
              <ul className="flex flex-col gap-2">
                {budgets.map((budget) => (
                  <li
                    key={budget.id}
                    className="flex flex-wrap items-center justify-between gap-3 rounded-[3px] border border-line bg-panel-2/40 px-4 py-3"
                  >
                    <div className="min-w-0">
                      <p className="truncate text-sm font-medium text-ink">
                        {patientName(budget.patient_id)}
                        {" · "}
                        <span className="font-mono text-pulse">
                          {formatMoneyPtBr(budget.total)}
                        </span>
                      </p>
                      <p className="mt-0.5 font-mono text-[11px] tracking-[0.08em] text-fog">
                        {budget.created_at
                          ? formatDateTimePtBr(budget.created_at)
                          : "Data não informada"}
                        {budget.valid_until
                          ? ` · válido até ${formatDatePtBr(budget.valid_until)}`
                          : ""}
                      </p>
                    </div>
                    <button
                      type="button"
                      onClick={() => void downloadPdf("budget", budget.id)}
                      disabled={downloadingKey === `budget:${budget.id}`}
                      className={SMALL_BUTTON_CLASS}
                    >
                      {downloadingKey === `budget:${budget.id}`
                        ? "Baixando…"
                        : "Baixar PDF"}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      </section>
    </div>
  );
}
