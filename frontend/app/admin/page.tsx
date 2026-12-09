import Link from "next/link";
import { notFound, redirect } from "next/navigation";
import { createSupabaseServerClient } from "@/lib/supabase/server";
import { backendFetch } from "@/lib/backend";
import { parseTotalCount } from "@/lib/patients";
import {
  ADMIN_CLINICS_PAGE_SIZE,
  parseAdminClinics,
  type AdminClinic,
} from "@/lib/subscription";
import LogoutButton from "@/components/LogoutButton";
import RetryButton from "@/components/RetryButton";
import { Brand } from "@/components/Brand";
import AdminPanel from "@/components/admin/AdminPanel";

/**
 * Administração da plataforma — assinaturas de todas as clínicas.
 *
 * Protegida como /clinics: o middleware impõe auth em /admin* e
 * esta página valida de novo (getUser). Quem decide se o usuário é
 * admin da plataforma é o backend: GET /admin/clinics responde 404
 * para cliente comum, e aqui isso vira notFound() — a tela não
 * existe para quem não é admin (e nenhum link p/ cá aparece nas
 * telas de clínica; o dono acessa pela URL /admin).
 *
 * Não é tela clínica: sem disclaimer clínico e sem dados de
 * paciente.
 */

function ConfigError() {
  return (
    <main className="mx-auto flex min-h-screen w-full max-w-3xl flex-col items-center justify-center gap-6 px-5 py-10 text-center">
      <Brand compact />
      <h1 className="text-3xl font-semibold tracking-tight">
        Administração da plataforma
      </h1>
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

export default async function AdminPage() {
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

  let initialClinics: AdminClinic[] = [];
  let initialTotal: number | null = null;
  let loadFailed = false;
  let unauthorized = false;
  let notAdmin = false;
  try {
    const res = await backendFetch(
      `/admin/clinics?limit=${ADMIN_CLINICS_PAGE_SIZE}&offset=0`,
      accessToken,
      { method: "GET", cache: "no-store" },
    );
    if (res.status === 401) {
      unauthorized = true;
    } else if (res.status === 404) {
      // Não-admin: o backend responde 404 e a tela não existe.
      notAdmin = true;
    } else if (res.ok) {
      initialClinics = parseAdminClinics(
        await res.json().catch(() => null),
      );
      initialTotal = parseTotalCount(res.headers.get("X-Total-Count"));
    } else {
      loadFailed = true;
    }
  } catch {
    loadFailed = true;
  }
  if (unauthorized) {
    redirect("/login");
  }
  if (notAdmin) {
    notFound();
  }

  if (loadFailed) {
    return (
      <main className="mx-auto flex min-h-screen w-full max-w-3xl flex-col items-center justify-center gap-6 px-5 py-10 text-center">
        <Brand compact />
        <h1 className="text-3xl font-semibold tracking-tight">
          Administração da plataforma
        </h1>
        <p className="alert-error max-w-xl">
          Não foi possível carregar as clínicas da plataforma. Tente
          novamente.
        </p>
        <RetryButton />
        <Link href="/clinics" className="link-quiet">
          Voltar para minhas clínicas
        </Link>
      </main>
    );
  }

  return (
    <main className="mx-auto flex min-h-screen w-full max-w-[90rem] flex-col px-5 py-6 sm:px-8">
      <header className="flex items-center justify-between gap-4">
        <Brand compact />
        <span className="flex items-center gap-4">
          <span className="hud-label hidden items-center gap-2.5 sm:flex">
            <span aria-hidden="true" className="status-dot status-dot--warn" />
            Administração
          </span>
          <LogoutButton />
        </span>
      </header>

      <div className="mt-10 flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-4xl font-semibold tracking-tight">
            Administração da plataforma
          </h1>
          <p className="mt-2 max-w-xl text-sm leading-relaxed text-mist">
            Assinaturas de todas as clínicas: ativar ou renovar por
            dias, suspender (somente leitura) e ajustar o limite
            mensal de minutos de voz.
          </p>
        </div>
        <Link href="/clinics" className="btn-ghost">
          Minhas clínicas
        </Link>
      </div>

      <div className="mt-8 w-full">
        <AdminPanel
          initialClinics={initialClinics}
          initialTotal={initialTotal}
        />
      </div>
    </main>
  );
}
