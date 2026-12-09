import Link from "next/link";
import { redirect } from "next/navigation";
import { createSupabaseServerClient } from "@/lib/supabase/server";
import { listAllClinicsViaBackend } from "@/lib/clinics-server";
import LogoutButton from "@/components/LogoutButton";
import RetryButton from "@/components/RetryButton";
import { Brand, LegalNotice, MicIcon } from "@/components/Brand";

/**
 * Minhas clínicas — Parte 2 (Server Component).
 *
 * A lista vem SÓ do backend (GET /clinics, com o access_token da sessão
 * no header Authorization: Bearer). O frontend nunca lê direto do banco:
 * o fallback via Supabase (anon key + RLS) foi removido na auditoria de
 * segurança (05/12/2026). Se o backend falhar, a página mostra um estado
 * de erro claro em vez de contornar o backend.
 *
 * Sem usuário logado, redireciona para /login. Sem clínica, mostra o
 * CTA para criar a primeira.
 */

export default async function ClinicsPage() {
  let supabase;
  try {
    supabase = await createSupabaseServerClient();
  } catch {
    return (
      <main className="mx-auto flex min-h-screen w-full max-w-3xl flex-col items-center justify-center gap-6 px-5 py-10 text-center">
        <Brand compact />
        <h1 className="text-3xl font-semibold tracking-tight">Minhas clínicas</h1>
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

  const {
    data: { user },
  } = await supabase.auth.getUser();
  if (!user) {
    redirect("/login");
  }

  const {
    data: { session },
  } = await supabase.auth.getSession();

  // Sem access_token aqui, o getUser() acima já garantiu que há usuário
  // — a sessão expirou entre as duas chamadas: volta ao login.
  if (!session?.access_token) {
    redirect("/login");
  }

  const result = await listAllClinicsViaBackend(session.access_token);

  if (!result.ok && result.unauthorized) {
    redirect("/login");
  }

  if (!result.ok) {
    return (
      <main className="mx-auto flex min-h-screen w-full max-w-3xl flex-col items-center justify-center gap-6 px-5 py-10 text-center">
        <Brand compact />
        <h1 className="text-3xl font-semibold tracking-tight">Minhas clínicas</h1>
        <p className="alert-error max-w-xl">
          Não foi possível carregar suas clínicas. Tente novamente.
        </p>
        <RetryButton />
        <Link href="/" className="link-quiet">
          Voltar para a página inicial
        </Link>
      </main>
    );
  }

  const clinics = result.clinics;

  return (
    <main className="mx-auto flex min-h-screen w-full max-w-5xl flex-col px-5 py-6 sm:px-8">
      <header className="flex items-center justify-between gap-4">
        <Brand compact />
        <span className="flex items-center gap-4">
          <span className="hud-label hidden sm:block">Área clínica</span>
          <LogoutButton />
        </span>
      </header>

      <div className="mt-12 flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="hud-label">Unidades vinculadas</p>
          <h1 className="mt-2 text-4xl font-semibold tracking-tight">
            Minhas clínicas
          </h1>
        </div>
        <p className="font-mono text-xs tracking-[0.18em] text-fog">
          {clinics.length} {clinics.length === 1 ? "CLÍNICA" : "CLÍNICAS"}
        </p>
      </div>

      {clinics.length === 0 ? (
        <div className="panel corners mt-10 flex w-full flex-col items-center gap-5 border-dashed px-6 py-14 text-center">
          <p className="hud-label">Nenhuma unidade</p>
          <p className="max-w-md text-sm leading-relaxed text-mist">
            Você ainda não tem nenhuma clínica. Crie a primeira para começar
            a usar o DermaVoice.
          </p>
          <Link
            href="/clinics/new"
            className="btn-primary"
          >
            Criar minha primeira clínica
          </Link>
        </div>
      ) : (
        <ul className="mt-10 flex w-full flex-col gap-3">
          {clinics.map((clinic) => (
            <li
              key={clinic.id}
              className="panel group relative flex flex-wrap items-center gap-x-6 gap-y-4 overflow-hidden px-5 py-5 transition-colors duration-150 hover:border-line-strong sm:px-6"
            >
              <span
                aria-hidden="true"
                className="absolute inset-y-0 left-0 w-[3px] bg-pulse-dim transition-colors duration-150 group-hover:bg-pulse"
              />
              <div className="min-w-0 flex-1">
                <p className="truncate text-lg font-semibold tracking-tight">
                  {clinic.name}
                </p>
                <p className="mt-1 font-mono text-[11px] tracking-[0.16em] text-fog uppercase">
                {clinic.specialty_mode === "odonto"
                  ? "Odontologia"
                  : clinic.specialty_mode === "hof"
                    ? "Harmonização Orofacial"
                    : "Odontologia + Harmonização Orofacial"}
                {clinic.cro_responsavel
                  ? ` · CRO responsável: ${clinic.cro_responsavel}`
                  : ""}
                </p>
              </div>
              <div className="flex shrink-0 flex-wrap gap-3">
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
                <Link
                  href={`/clinics/${clinic.id}/voice`}
                  className="btn-primary"
                >
                  <MicIcon />
                  Voz ao vivo
                </Link>
              </div>
            </li>
          ))}
        </ul>
      )}

      {clinics.length > 0 && (
        <Link href="/clinics/new" className="btn-ghost mt-6 self-start">
          Criar outra clínica
        </Link>
      )}

      <footer className="mt-auto pt-12">
        <div className="border-t border-line pt-5 pb-2">
          <LegalNotice />
        </div>
      </footer>
    </main>
  );
}
