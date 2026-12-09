import Link from "next/link";
import { notFound, redirect } from "next/navigation";
import { createSupabaseServerClient } from "@/lib/supabase/server";
import { backendFetch } from "@/lib/backend";
import {
  findClinicById,
  listAllClinicsViaBackend,
} from "@/lib/clinics-server";
import LogoutButton from "@/components/LogoutButton";
import RetryButton from "@/components/RetryButton";
import { ArrowLeftIcon, Brand, MicIcon } from "@/components/Brand";
import DocumentsPanel from "@/components/documents/DocumentsPanel";
import SubscriptionBanner from "@/components/SubscriptionBanner";
import { fetchSubscriptionStatus } from "@/lib/subscription-server";
import {
  parseDocumentPatients,
  parseDocumentSessions,
  type DocumentPatient,
  type DocumentSession,
  type DocumentsClinic,
} from "@/lib/documents";

/**
 * Documentos da clínica — Parte 4 (TCLE/PDF, orçamento e logo).
 *
 * Mesmo padrão da página de voz: o middleware já protege /clinics* e
 * esta página valida de novo (UUID, getUser e pertinência via
 * GET /clinics do backend — clínica de outro usuário vira 404, sem
 * vazar existência). Pacientes e sessões vêm do backend com o
 * access_token da sessão e parse defensivo; 401 volta ao login e
 * outra falha degrada para listas vazias com aviso. Ao cliente vão
 * só dados mínimos (paciente: id/nome/nascimento; sessão:
 * id/paciente/modo/data; clínica: nome/especialidade/CRO/papel).
 */

const UUID_RE =
  /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;

type ListResult<T> =
  | { ok: true; items: T[] }
  | { ok: false; unauthorized: boolean };

async function listViaBackend<T>(
  path: string,
  accessToken: string,
  parse: (data: unknown) => T[],
): Promise<ListResult<T>> {
  try {
    const res = await backendFetch(path, accessToken, {
      method: "GET",
      cache: "no-store",
    });
    if (res.status === 401) return { ok: false, unauthorized: true };
    if (!res.ok) return { ok: false, unauthorized: false };
    return { ok: true, items: parse(await res.json()) };
  } catch {
    return { ok: false, unauthorized: false };
  }
}

function ConfigError() {
  return (
    <main className="mx-auto flex min-h-screen w-full max-w-3xl flex-col items-center justify-center gap-6 px-5 py-10 text-center">
      <Brand compact />
      <h1 className="text-3xl font-semibold tracking-tight">Documentos</h1>
      <p className="alert-warn max-w-xl">
        O Supabase não está configurado. Copie .env.local.example para
        .env.local e preencha NEXT_PUBLIC_SUPABASE_URL e
        NEXT_PUBLIC_SUPABASE_ANON_KEY.
      </p>
      <Link href="/" className="link-quiet">
        Voltar para a página inicial
      </Link>
    </main>
  );
}

export default async function ClinicDocumentsPage({
  params,
}: {
  params: Promise<{ clinicId: string }>;
}) {
  const { clinicId } = await params;
  if (!UUID_RE.test(clinicId)) {
    notFound();
  }

  let supabase;
  try {
    supabase = await createSupabaseServerClient();
  } catch {
    return <ConfigError />;
  }

  const {
    data: { user },
  } = await supabase.auth.getUser();
  if (!user) {
    redirect("/login");
  }

  const {
    data: { session },
  } = await supabase.auth.getSession();
  if (!session?.access_token) {
    redirect("/login");
  }
  const accessToken = session.access_token;

  const clinicsResult = await listAllClinicsViaBackend(accessToken);
  if (!clinicsResult.ok && clinicsResult.unauthorized) {
    redirect("/login");
  }
  if (!clinicsResult.ok) {
    return (
      <main className="mx-auto flex min-h-screen w-full max-w-3xl flex-col items-center justify-center gap-6 px-5 py-10 text-center">
        <Brand compact />
        <h1 className="text-3xl font-semibold tracking-tight">Documentos</h1>
        <p className="alert-error max-w-xl">
          Não foi possível carregar a clínica. Tente novamente.
        </p>
        <RetryButton />
        <Link href="/clinics" className="link-quiet">
          Voltar para minhas clínicas
        </Link>
      </main>
    );
  }

  // Pertinência: a clínica precisa estar entre as do usuário. Fora
  // disso, 404 — não confirma nem nega a existência para não-membro.
  const clinic = findClinicById(clinicsResult.clinics, clinicId);
  if (!clinic) {
    notFound();
  }

  const encodedClinicId = encodeURIComponent(clinic.id);
  const [patientsResult, sessionsResult, subscription] = await Promise.all([
    listViaBackend<DocumentPatient>(
      `/patients?clinic_id=${encodedClinicId}&limit=200`,
      accessToken,
      parseDocumentPatients,
    ),
    listViaBackend<DocumentSession>(
      `/sessions?clinic_id=${encodedClinicId}&limit=200`,
      accessToken,
      parseDocumentSessions,
    ),
    // Falha vira null (banner ausente, readOnly=false); quem recusa
    // escrita de clínica suspensa é o backend (402).
    fetchSubscriptionStatus(clinic.id, accessToken),
  ]);

  if (
    (!patientsResult.ok && patientsResult.unauthorized) ||
    (!sessionsResult.ok && sessionsResult.unauthorized)
  ) {
    redirect("/login");
  }

  const loadWarning =
    !patientsResult.ok || !sessionsResult.ok
      ? "Não foi possível carregar pacientes e/ou sessões desta clínica. Tente recarregar a página para gerar documentos."
      : patientsResult.items.length >= 200 || sessionsResult.items.length >= 200
        ? "A lista inicial mostra os 200 pacientes/sessões mais recentes; use a busca por nome para encontrar pacientes além disso (sessões, só as 200 mais recentes)."
        : null;

  const documentsClinic: DocumentsClinic = {
    id: clinic.id,
    name: clinic.name,
    specialty_mode: clinic.specialty_mode,
    cro_responsavel: clinic.cro_responsavel ?? null,
    role: clinic.role ?? null,
  };

  return (
    <main className="mx-auto flex min-h-screen w-full max-w-[90rem] flex-col px-5 py-6 sm:px-8">
      <header className="flex items-center justify-between gap-4">
        <Brand compact />
        <span className="flex items-center gap-4">
          <span className="hud-label hidden items-center gap-2.5 sm:flex">
            <span aria-hidden="true" className="status-dot status-dot--pulse" />
            Documentos clínicos
          </span>
          <LogoutButton />
        </span>
      </header>

      <div className="mt-10 flex flex-wrap items-end justify-between gap-4">
        <div>
          <Link
            href="/clinics"
            className="link-quiet inline-flex items-center gap-2"
          >
            <ArrowLeftIcon />
            Minhas clínicas
          </Link>
          <h1 className="mt-4 text-4xl font-semibold tracking-tight">
            Documentos
            <span className="text-fog"> — {clinic.name}</span>
          </h1>
          <p className="mt-2 max-w-xl text-sm leading-relaxed text-mist">
            Gere o termo de consentimento (TCLE) e o orçamento de
            tratamento em PDF, com a imagem 3D marcada quando quiser.
          </p>
        </div>
        <div className="flex flex-col items-start gap-3 sm:items-end">
          <p className="font-mono text-[11px] tracking-[0.2em] text-fog uppercase">
            {clinic.specialty_mode === "odonto"
              ? "Odontologia"
              : clinic.specialty_mode === "hof"
                ? "Harmonização Orofacial"
                : "Odontologia + Harmonização Orofacial"}
          </p>
          <div className="flex flex-wrap gap-3">
            <Link
              href={`/clinics/${clinic.id}/patients`}
              className="btn-ghost"
            >
              Pacientes
            </Link>
            <Link
              href={`/clinics/${clinic.id}/voice`}
              className="btn-ghost"
            >
              <MicIcon />
              Voz ao vivo
            </Link>
          </div>
        </div>
      </div>

      <div className="mt-8 flex w-full flex-col gap-4">
        <SubscriptionBanner status={subscription} />
        <DocumentsPanel
          // Clínica nova = painel novo: sem key, a troca direta de
          // URL reaproveitava o estado (paciente, modelo importado e
          // snapshot capturado da clínica anterior sob a tela da
          // nova — TCLE com imagem de outra clínica).
          key={clinic.id}
          clinic={documentsClinic}
          patients={patientsResult.ok ? patientsResult.items : []}
          sessions={sessionsResult.ok ? sessionsResult.items : []}
          loadWarning={loadWarning}
          readOnly={subscription?.read_only ?? false}
        />
      </div>
    </main>
  );
}
