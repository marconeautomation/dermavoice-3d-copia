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
import PatientsPanel from "@/components/patients/PatientsPanel";
import SubscriptionBanner from "@/components/SubscriptionBanner";
import { fetchSubscriptionStatus } from "@/lib/subscription-server";
import {
  PATIENTS_PAGE_SIZE,
  parsePatients,
  parseTotalCount,
  type PatientListItem,
  type PatientsClinic,
} from "@/lib/patients";

/**
 * Pacientes da clínica — gestão (listar, cadastrar, editar,
 * anonimizar). Fecha a lacuna de voz/documentos dependerem de
 * pacientes sem nenhuma tela criá-los.
 *
 * Mesmo padrão de voz/documentos: middleware protege /clinics* e
 * esta página valida de novo (UUID, getUser e pertinência via
 * GET /clinics — clínica de outro usuário vira 404). A primeira
 * página de pacientes vem do backend no servidor (com o total de
 * X-Total-Count); paginação e mutações acontecem no cliente com o
 * access_token da sessão. Papel vai junto para a UI refletir a
 * matriz (backend continua sendo a autoridade).
 */

const UUID_RE =
  /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;

function ConfigError() {
  return (
    <main className="mx-auto flex min-h-screen w-full max-w-3xl flex-col items-center justify-center gap-6 px-5 py-10 text-center">
      <Brand compact />
      <h1 className="text-3xl font-semibold tracking-tight">Pacientes</h1>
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

export default async function ClinicPatientsPage({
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
        <h1 className="text-3xl font-semibold tracking-tight">Pacientes</h1>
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

  let initialPatients: PatientListItem[] = [];
  let initialTotal: number | null = null;
  let initialLoadFailed = false;
  let unauthorized = false;
  // Assinatura em paralelo: falha vira null (banner ausente,
  // readOnly=false) e nunca quebra a página — quem recusa escrita
  // de clínica suspensa é o backend (402).
  const subscriptionPromise = fetchSubscriptionStatus(clinic.id, accessToken);
  try {
    const res = await backendFetch(
      `/patients?clinic_id=${encodeURIComponent(clinic.id)}` +
        `&limit=${PATIENTS_PAGE_SIZE}&offset=0`,
      accessToken,
      { method: "GET", cache: "no-store" },
    );
    if (res.status === 401) {
      unauthorized = true;
    } else if (res.ok) {
      initialPatients = parsePatients(await res.json());
      initialTotal = parseTotalCount(res.headers.get("X-Total-Count"));
    } else {
      initialLoadFailed = true;
    }
  } catch {
    initialLoadFailed = true;
  }
  const subscription = await subscriptionPromise;
  if (unauthorized) {
    redirect("/login");
  }

  const patientsClinic: PatientsClinic = {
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
            Pacientes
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
            Pacientes
            <span className="text-fog"> — {clinic.name}</span>
          </h1>
          <p className="mt-2 max-w-xl text-sm leading-relaxed text-mist">
            Cadastre e gerencie os pacientes desta clínica para usar na
            voz ao vivo e nos documentos.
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
            <Link href={`/clinics/${clinic.id}/documents`} className="btn-ghost">
              Documentos
            </Link>
            <Link href={`/clinics/${clinic.id}/voice`} className="btn-ghost">
              <MicIcon />
              Voz ao vivo
            </Link>
          </div>
        </div>
      </div>

      <div className="mt-8 flex w-full flex-col gap-4">
        <SubscriptionBanner status={subscription} />
        <PatientsPanel
          // Clínica nova = painel novo: sem key, a troca direta de
          // URL reaproveitava o estado e mostrava pacientes da
          // clínica anterior sob o nome da nova.
          key={clinic.id}
          clinic={patientsClinic}
          initialPatients={initialPatients}
          initialTotal={initialTotal}
          initialLoadFailed={initialLoadFailed}
          readOnly={subscription?.read_only ?? false}
        />
      </div>
    </main>
  );
}
