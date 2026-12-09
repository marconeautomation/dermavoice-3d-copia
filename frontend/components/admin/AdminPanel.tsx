"use client";

/**
 * Administração da plataforma — assinaturas de todas as clínicas.
 *
 * A primeira página vem do servidor (app/admin/page.tsx, que já
 * transformou 404 do backend em notFound() p/ cliente comum);
 * ações e paginação acontecem aqui com o access_token da sessão
 * (lib/client-session.ts, mesmo padrão dos painéis de clínica):
 * - ativar/renovar por N dias (POST .../activate {days});
 * - suspender com confirmação inline (POST .../suspend) — a clínica
 *   fica somente leitura;
 * - ajustar o limite mensal de minutos de voz
 *   (PATCH .../voice-limit; campo vazio = limite padrão).
 * Após cada ação a lista é recarregada do backend (a resposta da
 * ação é só o status daquela clínica; a lista é a fonte da tela).
 *
 * Não é tela clínica: sem disclaimer clínico e sem dados de
 * paciente — só nome/estado/uso de voz da clínica. Erros exibidos
 * são mensagens fixas pt-BR (backendErrorMessage).
 */

import { useCallback, useRef, useState } from "react";
import { backendErrorMessage, backendFetch } from "@/lib/backend";
import { getAccessToken } from "@/lib/client-session";
import { parseTotalCount } from "@/lib/patients";
import {
  ADMIN_CLINICS_PAGE_SIZE,
  daysUntilFortaleza,
  formatSubscriptionDate,
  formatVoiceMinutes,
  parseAdminClinics,
  subscriptionStateLabel,
  type AdminClinic,
  type SubscriptionState,
} from "@/lib/subscription";

/**
 * Teto do campo de dias — o MESMO do backend (ActivateBody
 * le=3660); divergir só fazia a UI recusar valor que a API aceita.
 */
const ACTIVATE_DAYS_MAX = 3660;
/**
 * Limite de minutos de voz: 1..100000, igual ao backend
 * (VoiceLimitBody ge=1). Zero NÃO desliga a voz — era aceito aqui
 * e recusado com 422 genérico pela API.
 */
const VOICE_LIMIT_MIN = 1;
const VOICE_LIMIT_MAX = 100_000;

interface ClinicDraft {
  /** Dias p/ ativar/renovar (texto do campo; padrão 30). */
  days: string;
  /** Novo limite de voz (texto; vazio = limite padrão). */
  voiceLimit: string;
  /**
   * O campo de limite só vale após ser tocado: ele nasce vazio
   * (= padrão) e salvar sem tocar resetaria um limite customizado
   * sem o admin perceber.
   */
  voiceLimitTouched: boolean;
  confirmingSuspend: boolean;
}

/**
 * Inteiro decimal estrito na faixa, ou null. Number() aceitaria
 * "1e3", "30.0" e "+30" silenciosamente — campo de dias/limite
 * não é lugar p/ notação científica (mesmo padrão de
 * parseQuantity em DocumentsPanel).
 */
function parseAdminInteger(
  text: string,
  min: number,
  max: number,
): number | null {
  const trimmed = text.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const value = Number(trimmed);
  return value >= min && value <= max ? value : null;
}

const EMPTY_DRAFT: ClinicDraft = {
  days: "30",
  voiceLimit: "",
  voiceLimitTouched: false,
  confirmingSuspend: false,
};

function stateDotClass(state: SubscriptionState): string {
  switch (state) {
    case "active":
      return "status-dot--ok";
    case "trial":
      return "status-dot--pulse";
    case "grace":
      return "status-dot--warn";
    case "suspended":
      return "status-dot--danger";
  }
}

export default function AdminPanel({
  initialClinics,
  initialTotal,
}: {
  initialClinics: AdminClinic[];
  initialTotal: number | null;
}) {
  const [clinics, setClinics] = useState<AdminClinic[]>(initialClinics);
  const [total, setTotal] = useState<number | null>(initialTotal);
  const [page, setPage] = useState(0);
  const [loading, setLoading] = useState(false);
  const [listError, setListError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [drafts, setDrafts] = useState<Record<string, ClinicDraft>>({});
  const [busyClinicId, setBusyClinicId] = useState<string | null>(null);

  // Guards contra clique duplo (estado sozinho não basta: dois
  // cliques no mesmo tick leem o mesmo valor).
  const busyRef = useRef<string | null>(null);
  const loadingRef = useRef(false);
  // Geração da listagem: resposta antiga não sobrescreve a nova.
  const listGenerationRef = useRef(0);

  const draftFor = useCallback(
    (clinicId: string): ClinicDraft => drafts[clinicId] ?? EMPTY_DRAFT,
    [drafts],
  );

  const updateDraft = useCallback(
    (clinicId: string, patch: Partial<ClinicDraft>) => {
      setDrafts((current) => ({
        ...current,
        [clinicId]: { ...(current[clinicId] ?? EMPTY_DRAFT), ...patch },
      }));
    },
    [],
  );

  /**
   * Recarrega a página indicada; false se a carga falhou.
   * `fromAction` é a recarga interna pós-ação (busyRef ainda
   * ocupado): paginar/atualizar DURANTE uma ação é ignorado —
   * antes a carga do usuário ocupava o loadingRef, a recarga
   * pós-ação retornava sem buscar e a lista ficava no estado
   * anterior à ação (ou a ação puxava o admin de volta à página
   * antiga depois de ele paginar).
   */
  const loadPage = useCallback(
    async (targetPage: number, fromAction = false) => {
      if (loadingRef.current) return false;
      if (!fromAction && busyRef.current !== null) return false;
      loadingRef.current = true;
      const generation = listGenerationRef.current + 1;
      listGenerationRef.current = generation;
      setLoading(true);
      try {
        const token = await getAccessToken();
        if (!token) {
          if (listGenerationRef.current === generation) {
            setListError(backendErrorMessage(401));
          }
          return false;
        }
        // Página além do fim (total encolheu, ou total ausente com
        // página cheia exata) volta p/ a última válida em vez de
        // mostrar "nenhuma clínica" numa página inexistente.
        let pageToLoad = Math.max(0, targetPage);
        for (;;) {
          const res = await backendFetch(
            `/admin/clinics?limit=${ADMIN_CLINICS_PAGE_SIZE}` +
              `&offset=${pageToLoad * ADMIN_CLINICS_PAGE_SIZE}`,
            token,
            { method: "GET", cache: "no-store" },
          );
          if (listGenerationRef.current !== generation) return false;
          if (!res.ok) {
            setListError(backendErrorMessage(res.status));
            return false;
          }
          const data: unknown = await res.json().catch(() => null);
          if (listGenerationRef.current !== generation) return false;
          const items = parseAdminClinics(data);
          const headerTotal = parseTotalCount(
            res.headers.get("X-Total-Count"),
          );
          if (items.length === 0 && pageToLoad > 0) {
            const lastPage =
              headerTotal !== null
                ? Math.max(
                    0,
                    Math.ceil(headerTotal / ADMIN_CLINICS_PAGE_SIZE) - 1,
                  )
                : pageToLoad - 1;
            pageToLoad = Math.min(pageToLoad - 1, lastPage);
            continue;
          }
          setClinics(items);
          setTotal(headerTotal);
          setPage(pageToLoad);
          setListError(null);
          // Confirmação de suspensão aberta não sobrevive à
          // recarga/paginação: o estado exibido pode ter mudado
          // (outro admin suspendeu) e confirmar sobre dado velho
          // suspendia de novo sem o admin perceber.
          setDrafts((current) =>
            Object.fromEntries(
              Object.entries(current).map(([id, draft]) => [
                id,
                draft.confirmingSuspend
                  ? { ...draft, confirmingSuspend: false }
                  : draft,
              ]),
            ),
          );
          return true;
        }
      } catch {
        if (listGenerationRef.current === generation) {
          setListError(backendErrorMessage(503));
        }
        return false;
      } finally {
        loadingRef.current = false;
        if (listGenerationRef.current === generation) setLoading(false);
      }
    },
    [],
  );

  /**
   * Executa uma ação numa clínica e recarrega a lista. Uma ação por
   * vez (guard por ref); erro vira mensagem fixa pt-BR.
   */
  const runAction = useCallback(
    async (
      clinic: AdminClinic,
      request: (token: string) => Promise<Response>,
      successMessage: string,
      afterSuccess?: () => void,
    ) => {
      if (busyRef.current !== null) return;
      busyRef.current = clinic.clinic_id;
      setBusyClinicId(clinic.clinic_id);
      setActionError(null);
      setNotice(null);
      try {
        const token = await getAccessToken();
        if (!token) {
          setActionError(backendErrorMessage(401));
          return;
        }
        const res = await request(token);
        if (!res.ok) {
          setActionError(
            `${clinic.name}: ${backendErrorMessage(res.status)}`,
          );
          return;
        }
        afterSuccess?.();
        setNotice(successMessage);
        // Lista recarregada após a ação: estado/dias/uso exibidos
        // são os do backend, não uma suposição do cliente.
        await loadPage(page, true);
      } catch {
        setActionError(`${clinic.name}: ${backendErrorMessage(503)}`);
      } finally {
        busyRef.current = null;
        setBusyClinicId(null);
      }
    },
    [loadPage, page],
  );

  function handleActivate(clinic: AdminClinic) {
    const days = parseAdminInteger(
      draftFor(clinic.clinic_id).days,
      1,
      ACTIVATE_DAYS_MAX,
    );
    if (days === null) {
      // Erro de validação não convive com aviso de sucesso anterior.
      setNotice(null);
      setActionError(
        `${clinic.name}: informe os dias de ativação/renovação (número inteiro de 1 a ${ACTIVATE_DAYS_MAX}).`,
      );
      return;
    }
    void runAction(
      clinic,
      (token) =>
        backendFetch(
          `/admin/clinics/${encodeURIComponent(clinic.clinic_id)}/activate`,
          token,
          { method: "POST", body: JSON.stringify({ days }) },
        ),
      `${clinic.name} ativada/renovada por ${days} ${days === 1 ? "dia" : "dias"}.`,
    );
  }

  function handleSuspend(clinic: AdminClinic) {
    void runAction(
      clinic,
      (token) =>
        backendFetch(
          `/admin/clinics/${encodeURIComponent(clinic.clinic_id)}/suspend`,
          token,
          { method: "POST" },
        ),
      `${clinic.name} suspensa: a clínica ficou somente leitura.`,
      () => updateDraft(clinic.clinic_id, { confirmingSuspend: false }),
    );
  }

  function handleVoiceLimit(clinic: AdminClinic) {
    const draft = draftFor(clinic.clinic_id);
    if (!draft.voiceLimitTouched) return;
    const text = draft.voiceLimit.trim();
    const limit =
      text === ""
        ? null
        : parseAdminInteger(text, VOICE_LIMIT_MIN, VOICE_LIMIT_MAX);
    if (text !== "" && limit === null) {
      setNotice(null);
      setActionError(
        `${clinic.name}: informe o limite de minutos de voz (número inteiro de ${VOICE_LIMIT_MIN} a ${VOICE_LIMIT_MAX}) ou deixe vazio para o limite padrão.`,
      );
      return;
    }
    void runAction(
      clinic,
      (token) =>
        backendFetch(
          `/admin/clinics/${encodeURIComponent(clinic.clinic_id)}/voice-limit`,
          token,
          {
            method: "PATCH",
            body: JSON.stringify({ voice_monthly_minutes_limit: limit }),
          },
        ),
      limit === null
        ? `${clinic.name}: limite de voz voltou ao padrão da plataforma.`
        : `${clinic.name}: limite de voz ajustado para ${limit} min/mês.`,
      () =>
        updateDraft(clinic.clinic_id, {
          voiceLimit: "",
          voiceLimitTouched: false,
        }),
    );
  }

  const totalPages =
    total !== null
      ? Math.max(1, Math.ceil(total / ADMIN_CLINICS_PAGE_SIZE))
      : null;
  const hasNextPage =
    total !== null
      ? (page + 1) * ADMIN_CLINICS_PAGE_SIZE < total
      : clinics.length >= ADMIN_CLINICS_PAGE_SIZE;

  return (
    <section aria-label="Clínicas da plataforma">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="hud-label flex items-center gap-2.5">
          <span
            aria-hidden="true"
            className={`status-dot ${loading ? "status-dot--warn blink-soft" : "status-dot--pulse"}`}
          />
          {total !== null
            ? `${total} ${total === 1 ? "clínica" : "clínicas"}`
            : "Clínicas"}
        </p>
        <button
          type="button"
          onClick={() => void loadPage(page)}
          className="btn-ghost"
          disabled={loading || busyClinicId !== null}
        >
          {loading ? "Atualizando…" : "Atualizar lista"}
        </button>
      </div>

      {notice && (
        <p className="alert-info mt-4" role="status">
          {notice}
        </p>
      )}
      {actionError && (
        <p className="alert-error mt-4" role="alert">
          {actionError}
        </p>
      )}
      {listError && (
        <div className="mt-4 flex flex-wrap items-center gap-3">
          <p className="alert-error flex-1" role="alert">
            {listError}
          </p>
          <button
            type="button"
            onClick={() => void loadPage(page)}
            className="btn-ghost"
            disabled={loading || busyClinicId !== null}
          >
            {loading ? "Tentando…" : "Tentar novamente"}
          </button>
        </div>
      )}

      {clinics.length === 0 && !listError ? (
        <p
          className="panel mt-4 px-5 py-8 text-center text-sm text-mist"
          role="status"
        >
          {loading
            ? "Carregando clínicas…"
            : "Nenhuma clínica cadastrada na plataforma."}
        </p>
      ) : (
        <ul className="mt-4 flex flex-col gap-3" aria-busy={loading}>
          {clinics.map((clinic) => {
            const draft = draftFor(clinic.clinic_id);
            const busy = busyClinicId === clinic.clinic_id;
            const anyBusy = busyClinicId !== null;
            const deadline = formatSubscriptionDate(clinic.deadline_at);
            const graceEnds = formatSubscriptionDate(clinic.grace_ends_at);
            const graceDays = daysUntilFortaleza(clinic.grace_ends_at);
            const createdAt = formatSubscriptionDate(clinic.created_at);
            return (
              <li
                key={clinic.clinic_id}
                className="panel corners relative overflow-hidden px-5 py-5 sm:px-6"
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="truncate text-base font-semibold tracking-tight">
                      {clinic.name}
                    </p>
                    <p className="mt-1 font-mono text-[11px] tracking-[0.14em] text-fog uppercase">
                      {createdAt ? `Criada em ${createdAt} · ` : ""}
                      Plano {clinic.plan === "trial" ? "teste" : "ativo"}
                      {clinic.manually_suspended
                        ? " · suspensa manualmente"
                        : ""}
                    </p>
                  </div>
                  <span className="hud-label flex items-center gap-2.5">
                    <span
                      aria-hidden="true"
                      className={`status-dot ${stateDotClass(clinic.state)}`}
                    />
                    {subscriptionStateLabel(clinic.state)}
                  </span>
                </div>

                <dl className="mt-4 grid gap-3 text-sm sm:grid-cols-2 lg:grid-cols-4">
                  <div>
                    <dt className="hud-label">Vencimento</dt>
                    <dd className="mt-1 font-mono text-mist">
                      {deadline ?? "—"}
                    </dd>
                  </div>
                  <div>
                    <dt className="hud-label">
                      {clinic.state === "grace"
                        ? "Carência até"
                        : "Dias restantes"}
                    </dt>
                    <dd className="mt-1 font-mono text-mist">
                      {clinic.state === "grace" && graceEnds
                        ? // Carência: data + dias civis restantes
                          // dela (days_remaining é até o vencimento,
                          // já passado — sempre 0 aqui).
                          `${graceEnds} (${graceDays ?? 0} ${graceDays === 1 ? "dia" : "dias"})`
                        : clinic.state === "suspended"
                          ? // Suspensa não tem "dias restantes": o
                            // vencimento já passou (0) ou a suspensão
                            // é manual com vencimento futuro — ambos
                            // enganavam nesta coluna.
                            "—"
                          : clinic.days_remaining !== null
                            ? `${clinic.days_remaining} ${clinic.days_remaining === 1 ? "dia" : "dias"}`
                            : "—"}
                    </dd>
                  </div>
                  <div>
                    <dt className="hud-label">Voz no mês</dt>
                    <dd className="mt-1 font-mono text-mist">
                      {formatVoiceMinutes(clinic.voice_minutes_used)} /{" "}
                      {clinic.voice_monthly_minutes_limit} min
                    </dd>
                  </div>
                  <div>
                    <dt className="hud-label">Voz restante</dt>
                    <dd className="mt-1 font-mono text-mist">
                      {formatVoiceMinutes(clinic.voice_minutes_remaining)}{" "}
                      min
                    </dd>
                  </div>
                </dl>

                <div className="mt-5 flex flex-wrap items-end gap-3 border-t border-line pt-5">
                  <label className="flex flex-col gap-2 text-sm">
                    <span className="hud-label">Dias</span>
                    <input
                      type="number"
                      inputMode="numeric"
                      min={1}
                      max={ACTIVATE_DAYS_MAX}
                      step={1}
                      value={draft.days}
                      onChange={(event) =>
                        updateDraft(clinic.clinic_id, {
                          days: event.target.value,
                        })
                      }
                      onKeyDown={(event) => {
                        if (event.key === "Enter") handleActivate(clinic);
                      }}
                      aria-label={`Dias de ativação ou renovação de ${clinic.name}`}
                      className="field w-28"
                      disabled={anyBusy}
                    />
                  </label>
                  <button
                    type="button"
                    onClick={() => handleActivate(clinic)}
                    className="btn-primary"
                    disabled={anyBusy}
                    aria-label={`Ativar ou renovar ${clinic.name}`}
                  >
                    {busy
                      ? "Aplicando…"
                      : clinic.state === "grace" ||
                          clinic.state === "suspended"
                        ? "Ativar"
                        : "Renovar"}
                  </button>

                  <label className="flex flex-col gap-2 text-sm">
                    <span className="hud-label">
                      Limite de voz (min/mês)
                    </span>
                    <input
                      type="number"
                      inputMode="numeric"
                      min={VOICE_LIMIT_MIN}
                      max={VOICE_LIMIT_MAX}
                      step={1}
                      value={draft.voiceLimit}
                      onChange={(event) =>
                        updateDraft(clinic.clinic_id, {
                          voiceLimit: event.target.value,
                          voiceLimitTouched: true,
                        })
                      }
                      onKeyDown={(event) => {
                        if (event.key === "Enter") handleVoiceLimit(clinic);
                      }}
                      placeholder={`Atual: ${clinic.voice_monthly_minutes_limit}`}
                      aria-label={`Limite mensal de minutos de voz de ${clinic.name} (vazio = limite padrão)`}
                      className="field w-44"
                      disabled={anyBusy}
                    />
                  </label>
                  <button
                    type="button"
                    onClick={() => handleVoiceLimit(clinic)}
                    className="btn-ghost"
                    disabled={anyBusy || !draft.voiceLimitTouched}
                    aria-label={`Salvar limite de voz de ${clinic.name}`}
                  >
                    Salvar limite
                  </button>

                  {(!draft.confirmingSuspend ||
                    clinic.state === "suspended") && (
                    <button
                      type="button"
                      onClick={() =>
                        updateDraft(clinic.clinic_id, {
                          confirmingSuspend: true,
                        })
                      }
                      className="btn-danger"
                      disabled={anyBusy || clinic.state === "suspended"}
                      aria-label={`Suspender ${clinic.name}`}
                    >
                      {clinic.state === "suspended"
                        ? "Suspensa"
                        : "Suspender"}
                    </button>
                  )}
                </div>
                <p className="mt-2 text-xs leading-relaxed text-fog">
                  Limite de voz vazio = limite padrão da plataforma.
                </p>

                {draft.confirmingSuspend && clinic.state !== "suspended" && (
                  <div
                    className="mt-4 border-t border-line pt-4"
                    role="alertdialog"
                    aria-label={`Confirmar suspensão de ${clinic.name}`}
                  >
                    <p className="text-sm leading-relaxed text-mist">
                      Suspender{" "}
                      <strong className="text-ink">{clinic.name}</strong>?
                      A clínica fica somente leitura (consulta e download
                      seguem; escrita e voz são recusadas) até ser
                      reativada.
                    </p>
                    <div className="mt-3 flex flex-wrap gap-3">
                      <button
                        type="button"
                        onClick={() => handleSuspend(clinic)}
                        className="btn-danger"
                        disabled={anyBusy}
                        aria-label={`Confirmar suspensão de ${clinic.name}`}
                      >
                        {busy ? "Suspendendo…" : "Confirmar suspensão"}
                      </button>
                      <button
                        type="button"
                        // Foco na ação segura ao abrir a confirmação.
                        autoFocus
                        onClick={() =>
                          updateDraft(clinic.clinic_id, {
                            confirmingSuspend: false,
                          })
                        }
                        className="btn-ghost"
                        disabled={anyBusy}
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
      )}

      <div className="mt-6 flex flex-wrap items-center justify-between gap-3">
        <button
          type="button"
          onClick={() => void loadPage(page - 1)}
          className="btn-ghost"
          disabled={loading || busyClinicId !== null || page === 0}
        >
          Página anterior
        </button>
        <p className="font-mono text-[11px] tracking-[0.16em] text-fog uppercase">
          {totalPages !== null
            ? `Página ${page + 1} de ${totalPages}`
            : `Página ${page + 1}`}
        </p>
        <button
          type="button"
          onClick={() => void loadPage(page + 1)}
          className="btn-ghost"
          disabled={loading || busyClinicId !== null || !hasNextPage}
        >
          Próxima página
        </button>
      </div>
    </section>
  );
}
