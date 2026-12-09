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
import { ArrowLeftIcon, Brand } from "@/components/Brand";
import VoicePanel from "@/components/voice/VoicePanel";
import SubscriptionBanner from "@/components/SubscriptionBanner";
import { fetchSubscriptionStatus } from "@/lib/subscription-server";
import {
  parseVoicePatients,
  parseVoiceSessions,
  type VoiceClinic,
  type VoicePatient,
  type VoiceSession,
} from "@/lib/voice";

/**
 * Voz ao vivo da clínica — Parte 3 (Server Component).
 *
 * O middleware já protege /clinics*; esta página valida de novo
 * (getUser + pertinência via GET /clinics do backend — clínica de
 * outro usuário vira 404, sem vazar existência). Pacientes e sessões
 * vêm do backend com o access_token da sessão; 401 volta ao login e
 * outra falha degrada para listas vazias com aviso (a voz sem sessão
 * continua utilizável). Ao cliente vão só dados mínimos.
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
      <h1 className="text-3xl font-semibold tracking-tight">Voz ao vivo</h1>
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

export default async function ClinicVoicePage({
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
        <h1 className="text-3xl font-semibold tracking-tight">Voz ao vivo</h1>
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
    listViaBackend<VoicePatient>(
      `/patients?clinic_id=${encodedClinicId}&limit=200`,
      accessToken,
      parseVoicePatients,
    ),
    listViaBackend<VoiceSession>(
      `/sessions?clinic_id=${encodedClinicId}&limit=200`,
      accessToken,
      parseVoiceSessions,
    ),
    // Falha vira null (banner ausente, readOnly=false); quem recusa
    // a voz de clínica suspensa é o backend.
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
      ? "Não foi possível carregar pacientes e/ou sessões desta clínica. A voz sem sessão continua disponível; tente recarregar a página para selecionar uma sessão."
      : patientsResult.items.length >= 200 || sessionsResult.items.length >= 200
        ? "A lista inicial mostra os 200 pacientes/sessões mais recentes; use a busca por nome ao criar uma sessão para encontrar pacientes além disso (sessões existentes, só as 200 mais recentes)."
        : null;

  const voiceClinic: VoiceClinic = {
    id: clinic.id,
    name: clinic.name,
    specialty_mode: clinic.specialty_mode,
    role: clinic.role ?? null,
  };

  return (
    <main className="mx-auto flex min-h-screen w-full max-w-[90rem] flex-col px-5 py-6 sm:px-8">
      <header className="flex items-center justify-between gap-4">
        <Brand compact />
        <span className="flex items-center gap-4">
          <span className="hud-label hidden items-center gap-2.5 sm:flex">
            <span aria-hidden="true" className="status-dot status-dot--pulse" />
            Sessão de voz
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
            Voz ao vivo
            <span className="text-fog"> — {clinic.name}</span>
          </h1>
          <p className="mt-2 max-w-xl text-sm leading-relaxed text-mist">
            Converse por voz com o copiloto clínico e veja o modelo 3D reagir
            aos comandos.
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
              href={`/clinics/${clinic.id}/documents`}
              className="btn-ghost"
            >
              Documentos
            </Link>
          </div>
        </div>
      </div>

      <div className="mt-8 flex w-full flex-col gap-4">
        <SubscriptionBanner status={subscription} />
        <VoicePanel
          // Clínica nova = painel novo: sem key, a troca direta de
          // URL reaproveitava o estado (sessão/paciente/modelo e até
          // a voz ativa da clínica anterior sob a tela da nova).
          key={clinic.id}
          clinic={voiceClinic}
          patients={patientsResult.ok ? patientsResult.items : []}
          initialSessions={sessionsResult.ok ? sessionsResult.items : []}
          loadWarning={loadWarning}
          readOnly={subscription?.read_only ?? false}
          voiceLimitReached={
            subscription !== null &&
            !subscription.read_only &&
            subscription.voice_minutes_remaining <= 0
          }
        />
      </div>
    </main>
  );
}
