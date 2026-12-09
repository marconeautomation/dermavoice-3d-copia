"use client";

/**
 * Painel "Modelos" — importação de modelos 3D reais da clínica
 * (STL/PLY/GLB/OBJ, envio até 30 MiB) e exibição no viewer. STL
 * acima de 30 MiB (até 128 MiB) é reduzido automaticamente neste
 * dispositivo antes do envio (lib/model-decimate.ts), com aviso,
 * progresso e cancelar; PLY/GLB/OBJ acima do teto são recusados
 * com orientação. Modelo de paciente anonimizado
 * (`patient_anonymized`) não exibe (download 409), mas owner/admin
 * continuam podendo remover.
 *
 * Contrato com o backend (ver lib/models.ts): upload com corpo bruto
 * (bytes do arquivo, Content-Type application/octet-stream), lista
 * paginada com X-Total-Count, download autenticado dos bytes para
 * exibir e DELETE para remover.
 *
 * Papéis (backend é a autoridade; a UI só reflete): importar
 * owner/admin/professional, remover owner/admin, assistant só
 * lê/baixa/exibe. Erros exibidos são mensagens fixas pt-BR
 * (backendErrorMessage) ou de validação no cliente — nunca o detalhe
 * cru do servidor. Bytes do modelo vivem só em memória.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { backendErrorMessage, backendFetch } from "@/lib/backend";
import { getAccessToken } from "@/lib/client-session";
import {
  STL_DECIMATE_MAX_BYTES,
  STL_DECIMATE_MAX_TRIANGLES,
  StlDecimateError,
  decimateStl,
} from "@/lib/model-decimate";
import {
  MODEL_ACCEPT,
  MODEL_KIND_LABELS,
  MODEL_TRANSFER_TIMEOUT_MS,
  MODELS_PAGE_SIZE,
  canImportModels,
  canRemoveModels,
  estimateBinaryStlTriangles,
  formatModelDate,
  formatModelSize,
  modelFileError,
  modelFileNeedsReduction,
  modelFormatLabel,
  modelKindLabel,
  parseClinicModel,
  parseClinicModels,
  parseModelTotalCount,
  readModelDownloadBody,
  uploadModelFile,
  type ClinicModel,
  type ImportedModel,
  type ModelKindImport,
} from "@/lib/models";
import type { VoiceClinic, VoicePatient } from "@/lib/voice";

interface ModelsPanelProps {
  clinic: VoiceClinic;
  patients: VoicePatient[];
  /** Sessão selecionada na tela de voz (vínculo opcional no upload). */
  sessionId: string | null;
  /** Paciente da sessão selecionada (valida o vínculo paciente×sessão). */
  sessionPatientId?: string | null;
  importedModel: ImportedModel | null;
  onSelectImported: (model: ImportedModel | null) => void;
  /**
   * Avisa o pai que uma importação está em curso: a sessão
   * selecionada na tela de voz é o vínculo do upload, então ela não
   * pode trocar no meio da redução/upload (o modelo iria p/ a
   * sessão antiga sob a seleção nova).
   */
  onImportingChange?: (importing: boolean) => void;
  /**
   * Clínica suspensa (assinatura): sem importar/remover; exibir no
   * viewer segue liberado. O banner de assinatura explica o motivo.
   */
  readOnly?: boolean;
}

export default function ModelsPanel({
  clinic,
  patients,
  sessionId,
  sessionPatientId = null,
  importedModel,
  onSelectImported,
  onImportingChange,
  readOnly = false,
}: ModelsPanelProps) {
  const canImport = !readOnly && canImportModels(clinic.role);
  const canRemove = !readOnly && canRemoveModels(clinic.role);

  const [models, setModels] = useState<ClinicModel[]>([]);
  const [total, setTotal] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const [file, setFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [dragActive, setDragActive] = useState(false);
  const [kind, setKind] = useState<ModelKindImport>("dental_arch");
  const [patientId, setPatientId] = useState<string>("");
  const [importing, setImporting] = useState(false);
  // Fase da importação: redução local do STL grande, depois upload.
  const [importPhase, setImportPhase] = useState<
    "reducing" | "uploading" | null
  >(null);
  // Fração da fase atual 0–1 (null = total desconhecido).
  const [importProgress, setImportProgress] = useState<number | null>(null);
  const [downloadProgress, setDownloadProgress] = useState<number | null>(
    null,
  );
  // Última carga que falhou foi "carregar mais" (retry repete ela).
  const [failedAppend, setFailedAppend] = useState(false);

  const [displayingId, setDisplayingId] = useState<string | null>(null);
  const [confirmingRemoveId, setConfirmingRemoveId] = useState<string | null>(
    null,
  );
  const [removingId, setRemovingId] = useState<string | null>(null);

  // Guards contra clique duplo (estado sozinho não basta: dois
  // cliques no mesmo tick leem o mesmo valor).
  const loadingRef = useRef(false);
  const importingRef = useRef(false);
  const displayingRef = useRef(false);
  const removingRef = useRef(false);
  const listGenerationRef = useRef(0);
  const fileInputRef = useRef<HTMLInputElement>(null);
  // Async que termina após desmontar/trocar de clínica não pode
  // selecionar modelo da clínica anterior no viewer do pai.
  const mountedRef = useRef(true);
  const importedIdRef = useRef<string | null>(null);
  const uploadAbortRef = useRef<AbortController | null>(null);
  const downloadAbortRef = useRef<AbortController | null>(null);
  // Importados/removidos localmente nesta montagem: uma carga da
  // lista que começou antes do upload/remoção não pode apagar o
  // recém-importado nem ressuscitar o removido ao chegar depois.
  const localAddedRef = useRef(new Map<string, ClinicModel>());
  const localRemovedRef = useRef(new Set<string>());

  useEffect(() => {
    onImportingChange?.(importing);
  }, [importing, onImportingChange]);
  useEffect(
    () => () => {
      onImportingChange?.(false);
    },
    [onImportingChange],
  );

  useEffect(() => {
    importedIdRef.current = importedModel?.id ?? null;
  }, [importedModel]);

  useEffect(() => {
    mountedRef.current = true;
    // Soltar arquivo fora da área de drop não pode navegar o
    // navegador para o arquivo (perdia a tela/sessão de voz).
    const prevent = (event: DragEvent) => event.preventDefault();
    window.addEventListener("dragover", prevent);
    window.addEventListener("drop", prevent);
    return () => {
      mountedRef.current = false;
      window.removeEventListener("dragover", prevent);
      window.removeEventListener("drop", prevent);
      uploadAbortRef.current?.abort();
      downloadAbortRef.current?.abort();
    };
  }, []);

  // append=false: primeira página. append=true ("carregar mais"):
  // offset = quantos já estão na tela — a lista local é sempre um
  // prefixo da do servidor (importar prefixa, remover tira um), e o
  // append deduplica por id. Sem isto, modelos 51–100 (teto da
  // clínica) eram inalcançáveis p/ exibir/remover.
  const loadModels = useCallback(
    async (append = false, currentCount = 0): Promise<boolean> => {
      if (loadingRef.current) return false;
      loadingRef.current = true;
      const generation = ++listGenerationRef.current;
      setLoading(true);
      setListError(null);
      const fail = (status: number) => {
        if (generation === listGenerationRef.current) {
          setListError(backendErrorMessage(status));
          setFailedAppend(append);
        }
        return false;
      };
      try {
        const token = await getAccessToken();
        if (!token) return fail(401);
        const offset = append ? currentCount : 0;
        const res = await backendFetch(
          `/clinics/${encodeURIComponent(clinic.id)}/models` +
            `?limit=${MODELS_PAGE_SIZE}&offset=${offset}`,
          token,
          { method: "GET", cache: "no-store" },
        );
        if (generation !== listGenerationRef.current) return false;
        if (!res.ok) return fail(res.status);
        const items = parseClinicModels(await res.json().catch(() => null));
        const headerTotal = parseModelTotalCount(
          res.headers.get("X-Total-Count"),
        );
        const visibleItems = items.filter(
          (m) => !localRemovedRef.current.has(m.id),
        );
        if (append) {
          setModels((prev) => {
            const seen = new Set(prev.map((model) => model.id));
            return [
              ...prev,
              ...visibleItems.filter((m) => !seen.has(m.id)),
            ];
          });
          if (headerTotal !== null) setTotal(headerTotal);
        } else {
          // Recém-importado que a carga (iniciada antes do upload)
          // ainda não enxerga continua no topo, e o total acompanha.
          const fetchedIds = new Set(visibleItems.map((m) => m.id));
          const localOnly = [...localAddedRef.current.values()].filter(
            (m) => !fetchedIds.has(m.id),
          );
          setModels([...localOnly, ...visibleItems]);
          setTotal(
            headerTotal !== null
              ? headerTotal + localOnly.length
              : localOnly.length + visibleItems.length,
          );
        }
        setFailedAppend(false);
        return true;
      } catch {
        return fail(503);
      } finally {
        loadingRef.current = false;
        if (generation === listGenerationRef.current) setLoading(false);
      }
    },
    [clinic.id],
  );

  useEffect(() => {
    void loadModels();
  }, [loadModels]);

  // Modelo em exibição cujo paciente foi anonimizado (a lista
  // recarregada o marca): sai do viewer na hora — bytes em memória
  // de paciente anonimizado não continuam na tela.
  useEffect(() => {
    if (!importedModel) return;
    const current = models.find((model) => model.id === importedModel.id);
    if (current?.patient_anonymized) {
      onSelectImported(null);
      setNotice(
        "Paciente anonimizado — exibição bloqueada. O modelo foi retirado do viewer.",
      );
    }
  }, [models, importedModel, onSelectImported]);

  function chooseFile(candidate: File | null) {
    setNotice(null);
    setActionError(null);
    if (!candidate) {
      setFile(null);
      setFileError(null);
      return;
    }
    const error = modelFileError(candidate);
    setFile(candidate);
    setFileError(error);
  }

  function handleDrop(event: React.DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragActive(false);
    if (!canImport || importingRef.current) return;
    const files = event.dataTransfer.files;
    chooseFile(files?.[0] ?? null);
    if (files && files.length > 1) {
      setNotice(
        "Vários arquivos soltos: apenas o primeiro foi selecionado. Importe um modelo por vez.",
      );
    }
  }

  function clearFile() {
    setFile(null);
    setFileError(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
  }

  async function handleImport() {
    if (!canImport || importingRef.current) return;
    if (!file) {
      setFileError("Selecione um arquivo STL, PLY, GLB ou OBJ para importar.");
      return;
    }
    const error = modelFileError(file);
    if (error) {
      setFileError(error);
      return;
    }
    // Sessão de outro paciente + paciente escolhido = 422 genérico
    // do backend; avisa antes, com a causa certa.
    if (sessionId && patientId && sessionPatientId && patientId !== sessionPatientId) {
      setActionError(
        "A sessão selecionada pertence a outro paciente. Escolha o paciente da sessão ou desmarque o paciente.",
      );
      return;
    }
    const reduction = modelFileNeedsReduction(file);
    // Fase local (o estado importPhase é só p/ a tela; o catch
    // precisa saber onde cancelou sem depender de render).
    let phase: "reducing" | "uploading" = reduction
      ? "reducing"
      : "uploading";
    let reduced: {
      originalBytes: number;
      originalTriangles: number;
      finalBytes: number;
      finalTriangles: number;
    } | null = null;
    importingRef.current = true;
    setImporting(true);
    setImportPhase(phase);
    setImportProgress(0);
    setFileError(null);
    setActionError(null);
    setNotice(null);
    const abort = new AbortController();
    uploadAbortRef.current = abort;
    const throwIfAborted = () => {
      if (abort.signal.aborted) {
        const err = new Error("importação cancelada");
        err.name = "AbortError";
        throw err;
      }
    };
    try {
      let token = await getAccessToken();
      throwIfAborted();
      if (!token) {
        setActionError(backendErrorMessage(401));
        return;
      }
      let uploadFile: Blob = file;
      if (reduction) {
        // STL grande: reduz NESTE dispositivo antes do envio. O
        // mesmo AbortController cancela redução e upload; a
        // decimação cede ao event loop entre fatias, então o botão
        // cancelar responde durante o processamento.
        let input: ArrayBuffer | null;
        try {
          input = await file.arrayBuffer();
        } catch {
          if (mountedRef.current) {
            setActionError(
              "Não foi possível ler o arquivo selecionado. Selecione o arquivo novamente e tente outra vez.",
            );
          }
          return;
        }
        throwIfAborted();
        let result: Awaited<ReturnType<typeof decimateStl>> | null =
          await decimateStl(input, {
            signal: abort.signal,
            onProgress: (fraction) => {
              if (mountedRef.current) setImportProgress(fraction);
            },
          });
        // Solta a entrada (até 128 MiB) antes do upload: ela não é
        // mais necessária e segurá-la dobrava o pico de memória.
        input = null;
        reduced = {
          originalBytes: file.size,
          originalTriangles: result.originalTriangles,
          finalBytes: result.buffer.byteLength,
          finalTriangles: result.finalTriangles,
        };
        uploadFile = new File([result.buffer], file.name, {
          type: "application/octet-stream",
        });
        result = null;
        if (!mountedRef.current) return;
        phase = "uploading";
        setImportPhase("uploading");
        setImportProgress(0);
        // Token relido após a redução (pode ter levado segundos).
        token = await getAccessToken();
        if (!token) {
          setActionError(backendErrorMessage(401));
          return;
        }
      }
      const params = new URLSearchParams({
        kind,
        filename: file.name,
      });
      if (patientId && patients.some((patient) => patient.id === patientId)) {
        params.set("patient_id", patientId);
      }
      if (sessionId) params.set("session_id", sessionId);
      // Corpo BRUTO via XHR (progresso + cancelar; fetch não
      // reporta progresso de envio).
      const res = await uploadModelFile({
        path:
          `/clinics/${encodeURIComponent(clinic.id)}/models` +
          `?${params.toString()}`,
        accessToken: token,
        file: uploadFile,
        timeoutMs: MODEL_TRANSFER_TIMEOUT_MS,
        onProgress: (fraction) => {
          if (mountedRef.current) setImportProgress(fraction);
        },
        signal: abort.signal,
      });
      if (!mountedRef.current) return;
      if (res.status < 200 || res.status >= 300) {
        setActionError(backendErrorMessage(res.status));
        return;
      }
      const created = parseClinicModel(res.data);
      const importedName = created?.display_name ?? file.name;
      setFile(null);
      if (fileInputRef.current) fileInputRef.current.value = "";
      setNotice(
        reduced
          ? `Modelo ${importedName} importado após redução automática neste dispositivo: de ${formatModelSize(reduced.originalBytes)} (${reduced.originalTriangles.toLocaleString("pt-BR")} triângulos) para ${formatModelSize(reduced.finalBytes)} (${reduced.finalTriangles.toLocaleString("pt-BR")} triângulos). Use "Exibir no viewer" para vê-lo em 3D.`
          : `Modelo ${importedName} importado. Use "Exibir no viewer" para vê-lo em 3D.`,
      );
      if (created) {
        localAddedRef.current.set(created.id, created);
        setModels((prev) => [
          created,
          ...prev.filter((model) => model.id !== created.id),
        ]);
        setTotal((prev) => (prev === null ? null : prev + 1));
        setListError(null);
      } else {
        // Upload aceito mas resposta ilegível: recarrega a lista.
        await loadModels();
      }
    } catch (err) {
      if (!mountedRef.current) return;
      const name = err instanceof Error ? err.name : "";
      if (name === "AbortError") {
        setNotice(
          phase === "reducing"
            ? "Redução cancelada. Nenhum arquivo foi enviado."
            : "Importação cancelada.",
        );
      } else if (err instanceof StlDecimateError) {
        // Mensagem da redução já é pt-BR amigável e tipada.
        setActionError(err.message);
      } else if (name === "TimeoutError") {
        setActionError(
          "A importação passou do tempo limite. Verifique a conexão e tente novamente — o modelo pode ou não ter sido salvo; confira a lista.",
        );
      } else {
        setActionError(backendErrorMessage(503));
      }
    } finally {
      importingRef.current = false;
      uploadAbortRef.current = null;
      if (mountedRef.current) {
        setImporting(false);
        setImportPhase(null);
        setImportProgress(null);
      }
    }
  }

  async function handleDisplay(model: ClinicModel) {
    if (displayingRef.current || removingRef.current) return;
    if (model.patient_anonymized) {
      setActionError(
        "Paciente anonimizado — exibição bloqueada. Este modelo não pode ser exibido no viewer; owner/admin podem removê-lo.",
      );
      return;
    }
    displayingRef.current = true;
    setDisplayingId(model.id);
    setDownloadProgress(null);
    setActionError(null);
    setNotice(null);
    const abort = new AbortController();
    downloadAbortRef.current = abort;
    try {
      const token = await getAccessToken();
      if (!token) {
        setActionError(backendErrorMessage(401));
        return;
      }
      const res = await backendFetch(
        `/clinics/${encodeURIComponent(clinic.id)}/models/` +
          `${encodeURIComponent(model.id)}/download`,
        token,
        { method: "GET", cache: "no-store", signal: abort.signal },
        { timeoutMs: MODEL_TRANSFER_TIMEOUT_MS, retries: 0 },
      );
      if (!mountedRef.current) return;
      if (!res.ok) {
        if (res.status === 409) {
          // Paciente anonimizado depois da listagem: marca o item
          // (botão bloqueia), tira do viewer se estava exibido e
          // explica — 409 genérico não diria a causa.
          setModels((prev) =>
            prev.map((item) =>
              item.id === model.id
                ? { ...item, patient_anonymized: true }
                : item,
            ),
          );
          if (importedIdRef.current === model.id) onSelectImported(null);
          setActionError(
            "Paciente anonimizado — exibição bloqueada. Este modelo não pode ser exibido no viewer; owner/admin podem removê-lo.",
          );
          return;
        }
        setActionError(backendErrorMessage(res.status));
        return;
      }
      const body = await readModelDownloadBody(res, (fraction) => {
        if (mountedRef.current) setDownloadProgress(fraction);
      });
      if (!mountedRef.current) return;
      if (!body.ok) {
        setActionError(
          backendErrorMessage(body.reason === "too_large" ? 413 : 503),
        );
        return;
      }
      const data = body.data;
      onSelectImported({
        id: model.id,
        display_name: model.display_name,
        kind: model.kind,
        format: model.format,
        data,
      });
      setNotice(`Exibindo ${model.display_name} no viewer 3D.`);
    } catch {
      if (mountedRef.current && !abort.signal.aborted) {
        setActionError(backendErrorMessage(503));
      }
    } finally {
      displayingRef.current = false;
      downloadAbortRef.current = null;
      if (mountedRef.current) {
        setDisplayingId(null);
        setDownloadProgress(null);
      }
    }
  }

  async function handleRemove(model: ClinicModel) {
    // Remover enquanto baixa p/ exibir (ou exibir enquanto remove)
    // deixava o viewer com modelo já apagado: ações se excluem.
    if (!canRemove || removingRef.current || displayingRef.current) return;
    removingRef.current = true;
    setRemovingId(model.id);
    setActionError(null);
    setNotice(null);
    try {
      const token = await getAccessToken();
      if (!token) {
        setActionError(backendErrorMessage(401));
        return;
      }
      const res = await backendFetch(
        `/clinics/${encodeURIComponent(clinic.id)}/models/` +
          encodeURIComponent(model.id),
        token,
        { method: "DELETE" },
      );
      if (!res.ok) {
        setActionError(backendErrorMessage(res.status));
        return;
      }
      if (!mountedRef.current) return;
      localRemovedRef.current.add(model.id);
      localAddedRef.current.delete(model.id);
      setModels((prev) => prev.filter((item) => item.id !== model.id));
      setTotal((prev) => (prev === null ? null : Math.max(0, prev - 1)));
      setConfirmingRemoveId(null);
      // Ref, não a prop capturada no clique: o exibido pode ter
      // mudado enquanto o DELETE estava em voo.
      if (importedIdRef.current === model.id) onSelectImported(null);
      setNotice(`Modelo ${model.display_name} removido.`);
    } catch {
      setActionError(backendErrorMessage(503));
    } finally {
      removingRef.current = false;
      setRemovingId(null);
    }
  }

  const needsReduction =
    file !== null && fileError === null && modelFileNeedsReduction(file);
  const estimatedTriangles =
    needsReduction && file ? estimateBinaryStlTriangles(file.size) : null;

  const patientName = useCallback(
    (id: string | null) =>
      id
        ? (patients.find((patient) => patient.id === id)?.full_name ??
          "Paciente vinculado")
        : null,
    [patients],
  );

  return (
    <section
      aria-label="Modelos 3D da clínica"
      className="panel corners flex w-full flex-col gap-5 p-5 sm:p-6"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-base font-semibold tracking-tight">Modelos</h2>
        <span className="hud-label">
          {total !== null
            ? `${total} ${total === 1 ? "modelo" : "modelos"}`
            : "Importação 3D"}
        </span>
      </div>

      <p className="text-sm leading-relaxed text-mist">
        Importe um modelo 3D real da clínica (STL, PLY, GLB ou OBJ, até
        30 MiB; STL de até 128 MiB é reduzido automaticamente aqui
        antes do envio) e exiba no viewer para girar, aproximar e
        inspecionar.
      </p>

      {!canImport && !readOnly && (
        <p className="alert-info" role="status">
          Seu papel nesta clínica é somente leitura para modelos: você
          pode exibir os modelos importados no viewer, mas não importar
          nem remover.
        </p>
      )}

      {readOnly && (
        <p className="alert-info">
          Clínica em modo somente leitura (assinatura suspensa): você
          pode exibir os modelos importados no viewer, mas não importar
          nem remover. Veja o aviso de assinatura acima para reativar.
        </p>
      )}

      {notice && (
        <p className="alert-info" role="status">
          {notice}
        </p>
      )}
      {importedModel &&
        sessionPatientId &&
        models.some(
          (model) =>
            model.id === importedModel.id &&
            model.patient_id &&
            model.patient_id !== sessionPatientId,
        ) && (
          <p className="alert-warn" role="alert">
            O modelo em exibição está vinculado a outro paciente,
            diferente do paciente da sessão selecionada. Confira antes
            de registrar marcadores ou gerar orçamento por voz.
          </p>
        )}
      {actionError && (
        <p className="alert-error" role="alert">
          {actionError}
        </p>
      )}

      {canImport && (
        <div className="flex flex-col gap-4">
          <div
            onDragOver={(event) => {
              event.preventDefault();
              if (!importing) setDragActive(true);
            }}
            onDragLeave={() => setDragActive(false)}
            onDrop={handleDrop}
            className={`flex flex-col items-center gap-3 rounded-[4px] border border-dashed px-5 py-7 text-center transition-colors duration-150 ${
              dragActive
                ? "border-pulse bg-pulse/8"
                : "border-line-strong bg-deep/60"
            }`}
          >
            <p className="hud-label">Arquivo do modelo</p>
            <p className="max-w-md text-sm leading-relaxed text-mist">
              Arraste e solte o arquivo aqui ou selecione no dispositivo.
              Formatos aceitos: STL, PLY, GLB e OBJ (até 30 MiB; STL de
              até 128 MiB é reduzido automaticamente antes do envio).
              Evite o nome do paciente no nome do arquivo: ele vira o
              nome de exibição do modelo.
            </p>
            <input
              ref={fileInputRef}
              type="file"
              accept={MODEL_ACCEPT}
              aria-label="Selecionar arquivo do modelo 3D"
              className="sr-only"
              // O botão abaixo é o controle focável; o input oculto
              // na ordem de tabulação era foco invisível.
              tabIndex={-1}
              disabled={importing}
              onChange={(event) =>
                chooseFile(event.target.files?.[0] ?? null)
              }
            />
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              className="btn-ghost min-h-11"
              disabled={importing}
            >
              Selecionar arquivo
            </button>
            {file && (
              <p className="flex flex-wrap items-center justify-center gap-3 font-mono text-[11px] tracking-[0.08em] text-fog">
                <span>
                  {file.name} · {formatModelSize(file.size)}
                </span>
                {!importing && (
                  <button
                    type="button"
                    onClick={clearFile}
                    className="link-quiet min-h-11 px-2 font-sans text-sm"
                  >
                    Limpar seleção
                  </button>
                )}
              </p>
            )}
          </div>

          {fileError && (
            <p className="alert-error" role="alert">
              {fileError}
            </p>
          )}

          {needsReduction && file && (
            <p className="alert-warn" role="status">
              Arquivo STL grande ({formatModelSize(file.size)}
              {estimatedTriangles !== null
                ? `, cerca de ${estimatedTriangles.toLocaleString("pt-BR")} triângulos`
                : ""}
              ): ele será reduzido automaticamente neste dispositivo
              antes do envio, para no máximo cerca de{" "}
              {STL_DECIMATE_MAX_TRIANGLES.toLocaleString("pt-BR")}{" "}
              triângulos (até {formatModelSize(STL_DECIMATE_MAX_BYTES)}),
              preservando forma, escala e orientação. O arquivo
              original não é enviado.
            </p>
          )}

          <div className="grid gap-4 sm:grid-cols-2">
            <label className="flex flex-col gap-2 text-sm">
              <span className="hud-label">Tipo do modelo</span>
              <select
                value={kind}
                onChange={(event) =>
                  setKind(event.target.value as ModelKindImport)
                }
                disabled={importing}
                className="field"
              >
                {(Object.keys(MODEL_KIND_LABELS) as ModelKindImport[]).map(
                  (value) => (
                    <option key={value} value={value}>
                      {MODEL_KIND_LABELS[value]}
                    </option>
                  ),
                )}
              </select>
            </label>
            <label className="flex flex-col gap-2 text-sm">
              <span className="hud-label">Paciente (opcional)</span>
              <select
                value={patientId}
                onChange={(event) => setPatientId(event.target.value)}
                disabled={importing}
                className="field"
              >
                <option value="">Sem paciente</option>
                {patients.map((patient) => (
                  <option key={patient.id} value={patient.id}>
                    {patient.full_name}
                  </option>
                ))}
              </select>
            </label>
          </div>

          {sessionId && (
            <p className="text-sm leading-relaxed text-mist">
              O modelo será vinculado à sessão selecionada na tela de voz.
            </p>
          )}

          <div className="flex flex-wrap items-center gap-3">
            <button
              type="button"
              onClick={() => void handleImport()}
              className="btn-primary min-h-11"
              disabled={importing || !file || fileError !== null}
            >
              {importing
                ? importProgress !== null
                  ? `${importPhase === "reducing" ? "Reduzindo modelo" : "Importando"}… ${Math.round(importProgress * 100)}%`
                  : importPhase === "reducing"
                    ? "Reduzindo modelo…"
                    : "Importando…"
                : needsReduction
                  ? "Reduzir e importar modelo"
                  : "Importar modelo"}
            </button>
            {importing && (
              <button
                type="button"
                onClick={() => uploadAbortRef.current?.abort()}
                className="btn-ghost min-h-11"
              >
                {importPhase === "reducing"
                  ? "Cancelar redução"
                  : "Cancelar importação"}
              </button>
            )}
          </div>
          {importing && (
            <div
              role="progressbar"
              aria-label={
                importPhase === "reducing"
                  ? "Progresso da redução do modelo"
                  : "Progresso da importação do modelo"
              }
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={
                importProgress !== null
                  ? Math.round(importProgress * 100)
                  : undefined
              }
              className="h-1.5 w-full overflow-hidden rounded-[2px] bg-panel-2"
            >
              <div
                className="h-full bg-pulse transition-[width] duration-200"
                style={{
                  width: `${Math.round((importProgress ?? 0) * 100)}%`,
                }}
              />
            </div>
          )}
        </div>
      )}

      <div className="border-t border-line pt-5">
        <p className="hud-label flex items-center gap-2.5">
          <span
            aria-hidden="true"
            className={`status-dot ${loading ? "status-dot--warn blink-soft" : "status-dot--pulse"}`}
          />
          Modelos da clínica
        </p>

        {listError && models.length > 0 && (
          <div className="mt-4 flex flex-wrap items-center gap-3">
            <p className="alert-error flex-1" role="alert">
              {listError}
            </p>
            <button
              type="button"
              onClick={() => void loadModels(failedAppend, models.length)}
              className="btn-ghost min-h-11"
              disabled={loading}
            >
              {loading ? "Tentando…" : "Tentar novamente"}
            </button>
          </div>
        )}
        {listError && models.length === 0 ? (
          <div className="mt-4">
            <p className="alert-error" role="alert">
              {listError}
            </p>
            <button
              type="button"
              onClick={() => void loadModels()}
              className="btn-ghost mt-3 min-h-11"
              disabled={loading}
            >
              {loading ? "Tentando…" : "Tentar novamente"}
            </button>
          </div>
        ) : loading && models.length === 0 ? (
          <p
            className="panel mt-4 px-5 py-8 text-center text-sm text-mist"
            role="status"
          >
            Carregando modelos…
          </p>
        ) : models.length === 0 ? (
          <p className="panel mt-4 px-5 py-8 text-center text-sm text-mist">
            {canImport
              ? "Nenhum modelo importado nesta clínica. Importe o primeiro arquivo STL, PLY, GLB ou OBJ acima."
              : "Nenhum modelo importado nesta clínica."}
          </p>
        ) : (
          <>
            <ul className="mt-4 flex flex-col gap-3" aria-busy={loading}>
              {models.map((model) => {
                const isDisplayed = importedModel?.id === model.id;
                const linkedPatient = patientName(model.patient_id);
                const importedAt = formatModelDate(model.created_at);
                const confirming = confirmingRemoveId === model.id;
                return (
                  <li
                    key={model.id}
                    className={`group relative overflow-hidden rounded-[4px] border px-5 py-4 transition-colors duration-150 ${
                      isDisplayed
                        ? "border-pulse-dim bg-pulse/8"
                        : "border-line bg-panel/85 hover:border-line-strong"
                    }`}
                  >
                    <span
                      aria-hidden="true"
                      className={`absolute inset-y-0 left-0 w-[3px] ${
                        isDisplayed
                          ? "bg-pulse"
                          : "bg-pulse-dim group-hover:bg-pulse"
                      }`}
                    />
                    <div className="flex flex-wrap items-center gap-x-6 gap-y-4">
                      <div className="min-w-0 flex-1">
                        <p className="flex flex-wrap items-center gap-2.5">
                          <span className="truncate text-base font-semibold tracking-tight">
                            {model.display_name}
                          </span>
                          {isDisplayed && (
                            <span className="rounded-[3px] border border-pulse-dim bg-pulse/12 px-2 py-0.5 font-mono text-[10px] tracking-[0.14em] text-pulse uppercase">
                              Em exibição
                            </span>
                          )}
                        </p>
                        <p className="mt-1 font-mono text-[11px] leading-relaxed tracking-[0.12em] text-fog uppercase">
                          {modelKindLabel(model.kind)} ·{" "}
                          {modelFormatLabel(model.format)} ·{" "}
                          {formatModelSize(model.size_bytes)}
                          {importedAt ? ` · ${importedAt}` : ""}
                          {linkedPatient ? ` · ${linkedPatient}` : ""}
                        </p>
                      </div>
                      <div className="flex shrink-0 flex-wrap gap-3">
                        <button
                          type="button"
                          onClick={() => void handleDisplay(model)}
                          className="btn-ghost min-h-11"
                          disabled={
                            model.patient_anonymized ||
                            isDisplayed ||
                            displayingId !== null ||
                            removingId !== null
                          }
                          aria-label={
                            model.patient_anonymized
                              ? `Exibição de ${model.display_name} bloqueada: paciente anonimizado`
                              : `Exibir ${model.display_name} no viewer`
                          }
                        >
                          {displayingId === model.id
                            ? downloadProgress !== null
                              ? `Baixando… ${Math.round(downloadProgress * 100)}%`
                              : "Baixando…"
                            : model.patient_anonymized
                              ? "Exibição bloqueada"
                              : isDisplayed
                                ? "Exibindo"
                                : "Exibir no viewer"}
                        </button>
                        {displayingId === model.id && (
                          <button
                            type="button"
                            onClick={() =>
                              downloadAbortRef.current?.abort()
                            }
                            className="btn-ghost min-h-11"
                            aria-label={`Cancelar download de ${model.display_name}`}
                          >
                            Cancelar download
                          </button>
                        )}
                        {canRemove && !confirming && (
                          <button
                            type="button"
                            onClick={() => {
                              setConfirmingRemoveId(model.id);
                              setActionError(null);
                              setNotice(null);
                            }}
                            className="btn-danger min-h-11"
                            disabled={
                              removingId !== null || displayingId !== null
                            }
                            aria-label={`Remover ${model.display_name}`}
                          >
                            Remover
                          </button>
                        )}
                      </div>
                    </div>
                    {model.patient_anonymized && (
                      <p className="alert-warn mt-4" role="status">
                        Paciente anonimizado — exibição bloqueada
                        {canRemove
                          ? ". O modelo pode ser removido."
                          : "."}
                      </p>
                    )}
                    {confirming && canRemove && (
                      <div
                        className="mt-4 border-t border-line pt-4"
                        role="alertdialog"
                        aria-label={`Confirmar remoção de ${model.display_name}`}
                      >
                        <p className="text-sm leading-relaxed text-mist">
                          Remover{" "}
                          <strong className="text-ink">
                            {model.display_name}
                          </strong>{" "}
                          da clínica? O arquivo importado será apagado e
                          não poderá ser exibido novamente.
                        </p>
                        <div className="mt-3 flex flex-wrap gap-3">
                          <button
                            type="button"
                            onClick={() => void handleRemove(model)}
                            className="btn-danger min-h-11"
                            disabled={removingId !== null}
                          >
                            {removingId === model.id
                              ? "Removendo…"
                              : "Confirmar remoção"}
                          </button>
                          <button
                            type="button"
                            // Foco vai p/ a ação segura: o botão
                            // "Remover" que tinha o foco desmonta.
                            autoFocus
                            onClick={() => setConfirmingRemoveId(null)}
                            className="btn-ghost min-h-11"
                            disabled={removingId !== null}
                          >
                            Cancelar
                          </button>
                        </div>
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
            {total !== null && total > models.length && (
              <div className="mt-4 flex flex-wrap items-center gap-3">
                <button
                  type="button"
                  onClick={() => void loadModels(true, models.length)}
                  className="btn-ghost min-h-11"
                  disabled={loading}
                >
                  {loading ? "Carregando…" : "Carregar mais modelos"}
                </button>
                <p className="text-xs leading-relaxed text-fog">
                  Mostrando {models.length} de {total} modelos.
                </p>
              </div>
            )}
          </>
        )}
      </div>
    </section>
  );
}
