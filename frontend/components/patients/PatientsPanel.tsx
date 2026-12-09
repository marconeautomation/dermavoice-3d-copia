"use client";

/**
 * Gestão de pacientes da clínica: listar (paginado), buscar por nome
 * no servidor (`q`, todas as páginas), criar, editar e anonimizar.
 *
 * Matriz de papéis (backend é a autoridade; a UI só reflete):
 * - assistant: só lê (sem formulário nem ações de escrita);
 * - owner/admin/professional: criar e editar;
 * - owner/admin: anonimizar (irreversível, com confirmação explícita).
 *
 * LGPD: nenhum campo de CPF nesta tela — o frontend nunca envia CPF.
 * Erros exibidos são mensagens fixas pt-BR (backendErrorMessage),
 * nunca o detalhe cru do servidor.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { backendErrorMessage, backendFetch } from "@/lib/backend";
import { getAccessToken } from "@/lib/client-session";
import { LegalNotice } from "@/components/Brand";
import {
  PATIENTS_PAGE_SIZE,
  PATIENT_NAME_MAX,
  PATIENT_SEARCH_MAX,
  buildPatientsListPath,
  canAnonymizePatients,
  canWritePatients,
  formatBirthDate,
  formatConsentAt,
  parsePatient,
  parsePatients,
  parseTotalCount,
  type PatientListItem,
  type PatientsClinic,
} from "@/lib/patients";

/** Espera após parar de digitar antes de buscar no servidor. */
const SEARCH_DEBOUNCE_MS = 300;

interface PatientsPanelProps {
  clinic: PatientsClinic;
  initialPatients: PatientListItem[];
  initialTotal: number | null;
  initialLoadFailed: boolean;
  /**
   * Clínica suspensa (assinatura): somente leitura p/ todos os
   * papéis — sem criar/editar/anonimizar. O banner de assinatura
   * acima do painel explica o motivo; aqui só some a escrita.
   */
  readOnly?: boolean;
}

interface PatientFormState {
  fullName: string;
  birthDate: string;
  lgpdConsent: boolean;
}

const EMPTY_FORM: PatientFormState = {
  fullName: "",
  birthDate: "",
  lgpdConsent: false,
};

export default function PatientsPanel({
  clinic,
  initialPatients,
  initialTotal,
  initialLoadFailed,
  readOnly = false,
}: PatientsPanelProps) {
  const canWrite = !readOnly && canWritePatients(clinic.role);
  const canAnonymize = !readOnly && canAnonymizePatients(clinic.role);

  const [patients, setPatients] = useState<PatientListItem[]>(initialPatients);
  const [total, setTotal] = useState<number | null>(initialTotal);
  const [page, setPage] = useState(0);
  // `search` é o texto digitado; `appliedQuery` é o termo que a lista
  // exibida realmente reflete (após o debounce). Separar os dois evita
  // rotular resultado antigo com termo novo ainda não buscado.
  const [search, setSearch] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");
  const [loading, setLoading] = useState(false);
  const [listError, setListError] = useState<string | null>(
    initialLoadFailed
      ? "Não foi possível carregar os pacientes desta clínica."
      : null,
  );
  // Requisição cuja carga falhou: "Tentar novamente" repete ELA
  // (página + termo), não a página atual (antes, falhar indo p/ a
  // próxima e tentar de novo recarregava a atual e o usuário nunca
  // avançava).
  const [failedRequest, setFailedRequest] = useState<{
    page: number;
    query: string;
  } | null>(initialLoadFailed ? { page: 0, query: "" } : null);
  const [notice, setNotice] = useState<string | null>(null);

  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<PatientListItem | null>(null);
  const [form, setForm] = useState<PatientFormState>(EMPTY_FORM);
  const [formError, setFormError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const [anonymizing, setAnonymizing] = useState<PatientListItem | null>(null);
  const [anonymizeConfirmed, setAnonymizeConfirmed] = useState(false);
  const [anonymizeError, setAnonymizeError] = useState<string | null>(null);
  const [anonymizeBusy, setAnonymizeBusy] = useState(false);

  // Guards contra clique duplo (estado sozinho não basta: dois
  // cliques no mesmo tick leem o mesmo valor).
  const savingRef = useRef(false);
  const anonymizeRef = useRef(false);
  // Geração da listagem: resposta antiga (busca/página anterior) não
  // sobrescreve a nova, mesmo chegando fora de ordem. A listagem NÃO
  // bloqueia cargas concorrentes: digitar durante uma carga precisa
  // disparar a busca nova, que invalida a antiga pela geração.
  const listGenerationRef = useRef(0);
  // Carga anterior é abortada de verdade (não só ignorada pela
  // geração): busca digitada em sequência não acumula requisições
  // no backend nem consome o rate limit à toa.
  const listAbortRef = useRef<AbortController | null>(null);
  // Termo aplicado em ref: o debounce compara sem depender de estado
  // possivelmente defasado no fechamento do timer.
  const appliedQueryRef = useRef("");

  const totalPages =
    total !== null ? Math.max(1, Math.ceil(total / PATIENTS_PAGE_SIZE)) : null;
  const hasNextPage =
    total !== null
      ? (page + 1) * PATIENTS_PAGE_SIZE < total
      : patients.length === PATIENTS_PAGE_SIZE;

  const loadPage = useCallback(
    async (
      targetPage: number,
      query: string = appliedQueryRef.current,
    ): Promise<boolean> => {
      const generation = ++listGenerationRef.current;
      const isCurrent = () => generation === listGenerationRef.current;
      listAbortRef.current?.abort();
      const abort = new AbortController();
      listAbortRef.current = abort;
      // O termo aplicado muda junto com a carga: total/paginação e o
      // estado vazio passam a falar do filtro novo, e o debounce
      // pendente do mesmo termo vira no-op.
      appliedQueryRef.current = query;
      setAppliedQuery(query);
      setLoading(true);
      setListError(null);
      const fail = (status: number) => {
        if (isCurrent()) {
          setListError(backendErrorMessage(status));
          setFailedRequest({ page: targetPage, query });
        }
        return false;
      };
      try {
        const token = await getAccessToken();
        if (!isCurrent()) return false;
        if (!token) return fail(401);
        // Página além do fim (ex.: último paciente da página foi
        // anonimizado em outra aba) volta p/ a última página válida
        // em vez de mostrar "nenhum paciente" com total > 0.
        let pageToLoad = Math.max(0, targetPage);
        for (;;) {
          const res = await backendFetch(
            buildPatientsListPath(clinic.id, {
              query,
              limit: PATIENTS_PAGE_SIZE,
              offset: pageToLoad * PATIENTS_PAGE_SIZE,
            }),
            token,
            { method: "GET", cache: "no-store", signal: abort.signal },
            // Sem retry automático: busca/página nova substitui a
            // anterior, e retentar 5xx/429 só amplificava a carga
            // (o botão "Tentar novamente" é o retry do usuário).
            { retries: 0 },
          );
          if (!isCurrent()) return false;
          if (!res.ok) return fail(res.status);
          const items = parsePatients(
            await res.json().catch(() => null),
          );
          if (!isCurrent()) return false;
          const headerTotal = parseTotalCount(
            res.headers.get("X-Total-Count"),
          );
          if (items.length === 0 && pageToLoad > 0) {
            const lastPage =
              headerTotal !== null
                ? Math.max(0, Math.ceil(headerTotal / PATIENTS_PAGE_SIZE) - 1)
                : pageToLoad - 1;
            pageToLoad = Math.min(pageToLoad - 1, lastPage);
            continue;
          }
          setPatients(items);
          // Total é o do resultado filtrado (X-Total-Count com `q`).
          if (headerTotal !== null) setTotal(headerTotal);
          setPage(pageToLoad);
          setFailedRequest(null);
          return true;
        }
      } catch {
        return fail(503);
      } finally {
        if (isCurrent()) setLoading(false);
      }
    },
    [clinic.id],
  );

  // Busca no servidor com debounce: digitar volta p/ a primeira
  // página do filtro novo; limpar o texto restaura a lista completa.
  // Termo igual ao já aplicado (ex.: carga explícita pós-cadastro que
  // limpou a busca) não refaz a requisição. `appliedQuery` nas
  // dependências: se outra carga (anonimizar/salvar) superseder a
  // busca em voo e restaurar o termo antigo, o texto digitado volta
  // a ser buscado — sem isso a lista ficava no filtro velho com
  // "Buscando…" eterno sob o termo novo.
  useEffect(() => {
    const query = search.trim().slice(0, PATIENT_SEARCH_MAX);
    if (query === appliedQueryRef.current) return;
    const timer = window.setTimeout(() => {
      if (query !== appliedQueryRef.current) void loadPage(0, query);
    }, SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [search, appliedQuery, loadPage]);

  function clearSearch() {
    setSearch("");
    // Imediato (sem esperar o debounce); o timer pendente do termo
    // vazio encontra o termo já aplicado e não duplica a carga.
    if (appliedQueryRef.current !== "") void loadPage(0, "");
  }

  function openCreateForm() {
    setEditing(null);
    setForm(EMPTY_FORM);
    setFormError(null);
    setNotice(null);
    // Formulário e anonimização nunca abertos juntos (editar o
    // paciente que acabou de ser anonimizado gerava 404 confuso).
    setAnonymizing(null);
    setFormOpen(true);
  }

  function openEditForm(patient: PatientListItem) {
    setEditing(patient);
    setForm({
      fullName: patient.full_name,
      birthDate: patient.birth_date ? patient.birth_date.slice(0, 10) : "",
      lgpdConsent: patient.lgpd_consent_at !== null,
    });
    setFormError(null);
    setNotice(null);
    setAnonymizing(null);
    setFormOpen(true);
  }

  function closeForm() {
    if (savingRef.current) return;
    setFormOpen(false);
    setEditing(null);
    setForm(EMPTY_FORM);
    setFormError(null);
  }

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (readOnly || savingRef.current) return;
    const fullName = form.fullName.trim();
    if (!fullName) {
      setFormError("Informe o nome completo do paciente.");
      return;
    }
    // Hoje no fuso LOCAL (toISOString é UTC: à noite no Brasil ele
    // já é amanhã e deixava passar nascimento "de amanhã").
    const now = new Date();
    const todayLocal = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
    if (form.birthDate && form.birthDate > todayLocal) {
      setFormError("A data de nascimento não pode estar no futuro.");
      return;
    }

    savingRef.current = true;
    setSaving(true);
    setFormError(null);
    try {
      const token = await getAccessToken();
      if (!token) {
        setFormError(backendErrorMessage(401));
        return;
      }

      let res: Response;
      if (editing) {
        // PATCH parcial: só envia o que mudou. Campo limpo vai como
        // null explícito (semântica do backend); consentimento só
        // muda se a caixa foi alternada — editar o nome não renova
        // a data do consentimento.
        const updates: Record<string, string | null> = {};
        if (fullName !== editing.full_name) updates.full_name = fullName;
        const originalBirth = editing.birth_date
          ? editing.birth_date.slice(0, 10)
          : "";
        if (form.birthDate !== originalBirth) {
          updates.birth_date = form.birthDate || null;
        }
        if (form.lgpdConsent !== (editing.lgpd_consent_at !== null)) {
          updates.lgpd_consent_at = form.lgpdConsent
            ? new Date().toISOString()
            : null;
        }
        if (Object.keys(updates).length === 0) {
          setFormError("Nenhuma alteração para salvar.");
          return;
        }
        res = await backendFetch(
          `/patients/${encodeURIComponent(editing.id)}`,
          token,
          { method: "PATCH", body: JSON.stringify(updates) },
        );
      } else {
        res = await backendFetch("/patients", token, {
          method: "POST",
          body: JSON.stringify({
            clinic_id: clinic.id,
            full_name: fullName,
            ...(form.birthDate ? { birth_date: form.birthDate } : {}),
            ...(form.lgpdConsent
              ? { lgpd_consent_at: new Date().toISOString() }
              : {}),
          }),
        });
      }

      if (!res.ok) {
        setFormError(
          res.status === 404
            ? "Paciente não encontrado. Ele pode já ter sido anonimizado — recarregue a lista."
            : backendErrorMessage(res.status),
        );
        return;
      }

      const saved = parsePatient(await res.json().catch(() => null));
      const wasEditing = editing !== null;
      setFormOpen(false);
      setEditing(null);
      setForm(EMPTY_FORM);
      setNotice(
        wasEditing
          ? `Paciente ${saved?.full_name ?? fullName} atualizado.`
          : `Paciente ${saved?.full_name ?? fullName} cadastrado.`,
      );
      // Criado entra no topo (ordem por created_at desc): volta à
      // primeira página e limpa a busca (senão o recém-criado some
      // atrás do filtro e parece que não cadastrou). Editado:
      // recarrega a página atual mantendo o filtro aplicado (se o
      // nome novo não casar com a busca, ele sai da lista — coerente
      // com o filtro, e o aviso acima confirma a edição).
      if (!wasEditing) setSearch("");
      await loadPage(wasEditing ? page : 0, wasEditing ? undefined : "");
    } catch {
      setFormError(backendErrorMessage(503));
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  }

  function openAnonymize(patient: PatientListItem) {
    setAnonymizing(patient);
    setAnonymizeConfirmed(false);
    setAnonymizeError(null);
    setNotice(null);
    setFormOpen(false);
    setEditing(null);
  }

  // Esc fecha formulário/anonimização (sem salvar), como diálogo.
  useEffect(() => {
    if (!formOpen && !anonymizing) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (anonymizing && !anonymizeRef.current) setAnonymizing(null);
      else if (formOpen && !savingRef.current) {
        setFormOpen(false);
        setEditing(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [formOpen, anonymizing]);

  async function handleAnonymize() {
    if (readOnly || !anonymizing || anonymizeRef.current) return;
    anonymizeRef.current = true;
    setAnonymizeBusy(true);
    setAnonymizeError(null);
    try {
      const token = await getAccessToken();
      if (!token) {
        setAnonymizeError(backendErrorMessage(401));
        return;
      }
      const res = await backendFetch(
        `/patients/${encodeURIComponent(anonymizing.id)}`,
        token,
        { method: "DELETE" },
      );
      if (!res.ok) {
        setAnonymizeError(backendErrorMessage(res.status));
        return;
      }
      const name = anonymizing.full_name;
      setAnonymizing(null);
      setAnonymizeConfirmed(false);
      setNotice(`Paciente ${name} anonimizado.`);
      // Se era o único da página (e não é a primeira), volta uma.
      const targetPage =
        patients.length === 1 && page > 0 ? page - 1 : page;
      await loadPage(targetPage);
    } catch {
      setAnonymizeError(backendErrorMessage(503));
    } finally {
      anonymizeRef.current = false;
      setAnonymizeBusy(false);
    }
  }

  return (
    <section aria-label="Pacientes da clínica">
      <div className="panel relative overflow-hidden px-5 py-4">
        <span
          aria-hidden="true"
          className="absolute inset-y-0 left-0 w-[3px] bg-amber"
        />
        <LegalNotice />
      </div>

      {!canWrite && !readOnly && (
        <p className="alert-info mt-4">
          Seu papel nesta clínica é somente leitura: você pode consultar
          os pacientes, mas não cadastrar, editar ou anonimizar.
        </p>
      )}

      {readOnly && (
        <p className="alert-info mt-4">
          Clínica em modo somente leitura (assinatura suspensa): você
          pode consultar os pacientes, mas não cadastrar, editar ou
          anonimizar. Veja o aviso de assinatura acima para reativar.
        </p>
      )}

      {notice && (
        <p className="alert-info mt-4" role="status">
          {notice}
        </p>
      )}

      <div className="mt-6 flex flex-wrap items-end gap-3">
        <label className="min-w-56 flex-1">
          <span className="hud-label">Buscar paciente</span>
          <input
            type="search"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Nome do paciente"
            maxLength={PATIENT_SEARCH_MAX}
            autoComplete="off"
            className="field mt-2"
            aria-describedby="patients-search-hint"
          />
        </label>
        {search !== "" && (
          <button type="button" onClick={clearSearch} className="btn-ghost">
            Limpar busca
          </button>
        )}
        {canWrite && !formOpen && (
          <button type="button" onClick={openCreateForm} className="btn-primary">
            Cadastrar paciente
          </button>
        )}
      </div>
      <p id="patients-search-hint" className="mt-2 text-xs text-fog">
        A busca procura pelo nome em todos os pacientes da clínica, sem
        diferenciar acentos.
        {search.trim() !== appliedQuery ? " Buscando…" : ""}
      </p>

      {formOpen && canWrite && (
        <form
          onSubmit={handleSubmit}
          className="panel corners mt-6 px-5 py-5 sm:px-6"
          aria-label={editing ? "Editar paciente" : "Cadastrar paciente"}
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="text-lg font-semibold tracking-tight">
              {editing ? "Editar paciente" : "Cadastrar paciente"}
            </h2>
            <span className="hud-label">
              {editing ? "Edição" : "Novo registro"}
            </span>
          </div>

          <div className="mt-5 grid gap-4 sm:grid-cols-2">
            <label className="sm:col-span-2">
              <span className="hud-label">Nome completo *</span>
              <input
                type="text"
                value={form.fullName}
                onChange={(event) =>
                  setForm((current) => ({
                    ...current,
                    fullName: event.target.value,
                  }))
                }
                maxLength={PATIENT_NAME_MAX}
                required
                autoFocus
                autoComplete="off"
                placeholder="Nome do paciente"
                className="field mt-2"
                disabled={saving}
              />
            </label>
            <label>
              <span className="hud-label">Data de nascimento</span>
              <input
                type="date"
                value={form.birthDate}
                onChange={(event) =>
                  setForm((current) => ({
                    ...current,
                    birthDate: event.target.value,
                  }))
                }
                className="field mt-2"
                disabled={saving}
              />
            </label>
            <label className="flex items-start gap-3 self-end pb-1">
              <input
                type="checkbox"
                checked={form.lgpdConsent}
                onChange={(event) =>
                  setForm((current) => ({
                    ...current,
                    lgpdConsent: event.target.checked,
                  }))
                }
                className="mt-0.5 h-5 w-5 shrink-0 accent-[#2ee6c8]"
                disabled={saving}
              />
              <span className="text-sm leading-relaxed text-mist">
                Consentimento LGPD registrado
                {editing?.lgpd_consent_at
                  ? ` em ${formatConsentAt(editing.lgpd_consent_at) ?? "data registrada"}`
                  : ""}
                . Desmarcar remove o registro do consentimento.
              </span>
            </label>
          </div>

          {formError && (
            <p className="alert-error mt-4" role="alert">
              {formError}
            </p>
          )}

          <div className="mt-5 flex flex-wrap gap-3">
            <button type="submit" className="btn-primary" disabled={saving}>
              {saving
                ? "Salvando…"
                : editing
                  ? "Salvar alterações"
                  : "Cadastrar paciente"}
            </button>
            <button
              type="button"
              onClick={closeForm}
              className="btn-ghost"
              disabled={saving}
            >
              Cancelar
            </button>
          </div>
        </form>
      )}

      {anonymizing && canAnonymize && (
        <div
          className="panel corners mt-6 border-danger/50 px-5 py-5 sm:px-6"
          role="alertdialog"
          aria-labelledby="anonymize-title"
          aria-describedby="anonymize-description"
        >
          <h2
            id="anonymize-title"
            className="text-lg font-semibold tracking-tight text-danger"
          >
            Anonimizar {anonymizing.full_name}?
          </h2>
          <p
            id="anonymize-description"
            className="mt-2 max-w-2xl text-sm leading-relaxed text-mist"
          >
            Esta ação é <strong className="text-ink">irreversível</strong>:
            nome, nascimento e consentimento são apagados e o paciente
            deixa de aparecer nas listas. Sessões e documentos já gerados
            permanecem no sistema, mas anonimizados, sem vínculo com a
            identidade do paciente. Não há como desfazer.
          </p>
          <label className="mt-4 flex items-start gap-3">
            <input
              type="checkbox"
              checked={anonymizeConfirmed}
              onChange={(event) =>
                setAnonymizeConfirmed(event.target.checked)
              }
              className="mt-0.5 h-5 w-5 shrink-0 accent-[#f26d6d]"
              disabled={anonymizeBusy}
            />
            <span className="text-sm leading-relaxed text-mist">
              Entendo que a anonimização é irreversível.
            </span>
          </label>
          {anonymizeError && (
            <p className="alert-error mt-4" role="alert">
              {anonymizeError}
            </p>
          )}
          <div className="mt-5 flex flex-wrap gap-3">
            <button
              type="button"
              onClick={handleAnonymize}
              className="btn-danger"
              disabled={!anonymizeConfirmed || anonymizeBusy}
            >
              {anonymizeBusy ? "Anonimizando…" : "Anonimizar paciente"}
            </button>
            <button
              type="button"
              // Foco na ação segura ao abrir a confirmação.
              autoFocus
              onClick={() => setAnonymizing(null)}
              className="btn-ghost"
              disabled={anonymizeBusy}
            >
              Cancelar
            </button>
          </div>
        </div>
      )}

      <div className="mt-8 flex flex-wrap items-center justify-between gap-3">
        <p className="hud-label flex items-center gap-2.5">
          <span
            aria-hidden="true"
            className={`status-dot ${loading ? "status-dot--warn" : "status-dot--pulse"}`}
          />
          {total !== null
            ? appliedQuery
              ? `${total} ${total === 1 ? "paciente encontrado" : "pacientes encontrados"}`
              : `${total} ${total === 1 ? "paciente" : "pacientes"}`
            : "Pacientes"}
        </p>
        <p className="font-mono text-[11px] tracking-[0.16em] text-fog uppercase">
          {totalPages !== null
            ? `Página ${page + 1} de ${totalPages}`
            : `Página ${page + 1}`}
        </p>
      </div>

      {listError && patients.length > 0 && (
        <div className="mt-4 flex flex-wrap items-center gap-3">
          <p className="alert-error flex-1" role="alert">
            {listError}
          </p>
          <button
            type="button"
            onClick={() =>
              void loadPage(failedRequest?.page ?? page, failedRequest?.query)
            }
            className="btn-ghost"
            disabled={loading}
          >
            {loading ? "Tentando…" : "Tentar novamente"}
          </button>
        </div>
      )}
      {listError && patients.length === 0 ? (
        <div className="mt-4">
          <p className="alert-error" role="alert">
            {listError}
          </p>
          <button
            type="button"
            onClick={() =>
              void loadPage(failedRequest?.page ?? page, failedRequest?.query)
            }
            className="btn-ghost mt-3"
            disabled={loading}
          >
            {loading ? "Tentando…" : "Tentar novamente"}
          </button>
        </div>
      ) : loading && patients.length === 0 ? (
        <p className="panel mt-4 px-5 py-8 text-center text-sm text-mist" role="status">
          Carregando pacientes…
        </p>
      ) : patients.length === 0 ? (
        <div className="panel mt-4 flex flex-col items-center gap-3 px-5 py-8 text-center text-sm text-mist">
          <p>
            {appliedQuery
              ? `Nenhum paciente encontrado para “${appliedQuery}”. Confira a grafia ou limpe a busca para ver todos os pacientes.`
              : canWrite
                ? "Nenhum paciente cadastrado nesta clínica. Cadastre o primeiro para usar voz e documentos."
                : "Nenhum paciente cadastrado nesta clínica."}
          </p>
          {appliedQuery && (
            <button type="button" onClick={clearSearch} className="btn-ghost">
              Limpar busca
            </button>
          )}
        </div>
      ) : (
        <ul className="mt-4 flex flex-col gap-3" aria-busy={loading}>
          {patients.map((patient) => {
            const consentAt = formatConsentAt(patient.lgpd_consent_at);
            return (
              <li
                key={patient.id}
                className="panel group relative flex flex-wrap items-center gap-x-6 gap-y-4 overflow-hidden px-5 py-4 transition-colors duration-150 hover:border-line-strong sm:px-6"
              >
                <span
                  aria-hidden="true"
                  className="absolute inset-y-0 left-0 w-[3px] bg-pulse-dim transition-colors duration-150 group-hover:bg-pulse"
                />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-base font-semibold tracking-tight">
                    {patient.full_name}
                  </p>
                  <p className="mt-1 font-mono text-[11px] tracking-[0.14em] text-fog uppercase">
                    Nascimento: {formatBirthDate(patient.birth_date)}
                    {" · "}
                    {consentAt
                      ? `Consentimento LGPD: ${consentAt}`
                      : "Consentimento LGPD: não registrado"}
                  </p>
                </div>
                {(canWrite || canAnonymize) && (
                  <div className="flex shrink-0 flex-wrap gap-3">
                    {canWrite && (
                      <button
                        type="button"
                        onClick={() => openEditForm(patient)}
                        aria-label={`Editar ${patient.full_name}`}
                        className="btn-ghost"
                        disabled={saving || anonymizeBusy}
                      >
                        Editar
                      </button>
                    )}
                    {canAnonymize && (
                      <button
                        type="button"
                        onClick={() => openAnonymize(patient)}
                        aria-label={`Anonimizar ${patient.full_name}`}
                        className="btn-danger"
                        disabled={saving || anonymizeBusy}
                      >
                        Anonimizar
                      </button>
                    )}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}

      <div className="mt-6 flex flex-wrap items-center justify-between gap-3">
        <button
          type="button"
          onClick={() => void loadPage(page - 1)}
          className="btn-ghost"
          disabled={loading || page === 0}
        >
          Página anterior
        </button>
        <button
          type="button"
          onClick={() => void loadPage(page + 1)}
          className="btn-ghost"
          disabled={loading || !hasNextPage}
        >
          Próxima página
        </button>
      </div>
    </section>
  );
}
