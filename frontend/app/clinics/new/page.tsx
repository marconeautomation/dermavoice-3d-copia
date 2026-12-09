import Link from "next/link";
import { redirect } from "next/navigation";
import { createSupabaseServerClient } from "@/lib/supabase/server";
import CreateClinicForm from "@/components/CreateClinicForm";
import { ArrowLeftIcon, Brand, LegalNotice } from "@/components/Brand";

/**
 * Criar clínica — Parte 2 (Server Component).
 *
 * Exige login: sem usuário, redireciona para /login. O formulário é
 * enviado para a Server Action em actions.ts, que chama POST /clinics
 * do backend com o access_token da sessão.
 *
 * Bootstrap: quem cria a clínica vira automaticamente o owner dela
 * (o backend insere o criador em clinic_members com role owner, e o
 * SQL v1.6 garante que só o criador pode fazer isso).
 */
export default async function NewClinicPage() {
  let supabase;
  try {
    supabase = await createSupabaseServerClient();
  } catch {
    redirect("/login");
  }
  const {
    data: { user },
  } = await supabase.auth.getUser();
  if (!user) {
    redirect("/login");
  }

  return (
    <main className="mx-auto flex min-h-screen w-full max-w-5xl flex-col px-5 py-6 sm:px-8">
      <header className="flex items-center justify-between gap-4">
        <Brand compact />
        <span className="hud-label hidden sm:block">Nova unidade</span>
      </header>

      <div className="mx-auto flex w-full max-w-md flex-1 flex-col justify-center py-12">
        <p className="hud-label">Cadastro</p>
        <h1 className="mt-2 text-4xl font-semibold tracking-tight">
          Criar clínica
        </h1>

        <p className="mt-4 text-sm leading-relaxed text-mist">
        Ao criar a clínica, você se torna automaticamente o responsável
        (owner) dela — só você poderá gerenciar seus membros e
        configurações.
        </p>

        <div className="panel corners mt-8 p-6 sm:p-7">
          <CreateClinicForm />
        </div>

        <Link
          href="/clinics"
          className="link-quiet mt-6 inline-flex items-center gap-2 self-start"
        >
          <ArrowLeftIcon />
          Voltar para minhas clínicas
        </Link>

        <LegalNotice className="mt-8" />
      </div>
    </main>
  );
}
