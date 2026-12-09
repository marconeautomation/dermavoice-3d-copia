"use client";

import { useEffect, useState, type FormEvent } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { createSupabaseBrowserClient } from "@/lib/supabase/client";
import { hasActiveSession } from "@/lib/client-session";
import AuthShell from "@/components/AuthShell";

/**
 * Cadastro — Parte 2 (página de apoio ao link "Criar conta" do /login).
 *
 * Cria a conta com email + senha via signUp do Supabase Auth. Se o
 * projeto exigir confirmação de e-mail, o usuário recebe o link e a
 * sessão só é criada após a confirmação (o callback em
 * app/auth/callback/route.ts troca o code pela sessão). Se a confirmação
 * estiver desligada, o signUp já devolve sessão e o usuário vai direto
 * para /clinics.
 *
 * Erros em pt-BR, sem expor detalhes internos do Supabase.
 */
export default function SignupPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [checkingSession, setCheckingSession] = useState(true);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        if (!cancelled && (await hasActiveSession())) {
          router.replace("/clinics");
          return;
        }
      } catch {
        // Sem configuração do Supabase: mostra o formulário mesmo assim.
      } finally {
        if (!cancelled) setCheckingSession(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [router]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (loading) return;
    setError(null);
    setInfo(null);
    if (password.length < 6) {
      setError("A senha precisa ter pelo menos 6 caracteres.");
      return;
    }
    setLoading(true);
    try {
      const supabase = createSupabaseBrowserClient();
      const { data, error: signUpError } = await supabase.auth.signUp({
        email: email.trim(),
        password,
        // M10 (revisão cirúrgica 05/12/2026): sem emailRedirectTo, o
        // link de confirmação volta para a URL padrão do projeto
        // (Site URL) em vez do callback da app. O domínio precisa
        // estar liberado em Supabase > Authentication > URL
        // Configuration > Redirect URLs (ver README).
        options: {
          emailRedirectTo: `${window.location.origin}/auth/callback`,
        },
      });
      if (signUpError) {
        setError(
          "Não foi possível criar a conta. Verifique o e-mail informado e tente novamente.",
        );
        return;
      }
      if (data.session) {
        router.replace("/clinics");
        router.refresh();
        return;
      }
      // Texto sem afirmar criação: para e-mail já cadastrado o
      // Supabase responde igual (proteção contra enumeração) e
      // nenhum link novo é enviado.
      setInfo(
        "Se este e-mail puder ser cadastrado, você receberá um link de confirmação. Clique nele para entrar.",
      );
    } catch {
      setError(
        "Não foi possível criar a conta agora. Verifique a configuração do Supabase (.env.local) e tente novamente.",
      );
    } finally {
      setLoading(false);
    }
  }

  if (checkingSession) {
    return (
      <main className="flex min-h-screen items-center justify-center p-8">
        <p className="flex items-center gap-2.5 font-mono text-xs tracking-[0.2em] text-fog uppercase">
          <span aria-hidden="true" className="status-dot status-dot--pulse blink-soft" />
          Verificando sessão...
        </p>
      </main>
    );
  }

  return (
    <AuthShell eyebrow="Novo acesso" title="Criar conta no DermaVoice">
      <form onSubmit={handleSubmit} className="flex flex-col gap-5">
        <label className="flex flex-col gap-2 text-sm">
          <span className="hud-label">E-mail</span>
          <input
            type="email"
            required
            autoComplete="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            className="field"
            placeholder="voce@clinica.com"
          />
        </label>

        <label className="flex flex-col gap-2 text-sm">
          <span className="hud-label">Senha (mínimo 6 caracteres)</span>
          <input
            type="password"
            required
            autoComplete="new-password"
            minLength={6}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="field"
            placeholder="Crie uma senha"
          />
        </label>

        {error && (
          <p role="alert" className="alert-error">
            {error}
          </p>
        )}
        {info && (
          <p role="status" className="alert-info">
            {info}
          </p>
        )}

        <button
          type="submit"
          disabled={loading}
          className="btn-primary w-full"
        >
          {loading ? "Criando conta..." : "Criar conta"}
        </button>

        <p className="text-center text-sm text-fog">
          Já tem conta?{" "}
          <Link href="/login" className="link-quiet">
            Entrar
          </Link>
        </p>
      </form>
    </AuthShell>
  );
}
