"use client";

import { Suspense, useEffect, useState, type FormEvent } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { createSupabaseBrowserClient } from "@/lib/supabase/client";
import { hasActiveSession } from "@/lib/client-session";
import AuthShell from "@/components/AuthShell";

/**
 * Login — Parte 2.
 *
 * Fluxo escolhido: email + senha direto via signInWithPassword (sem
 * magic link). O callback em app/auth/callback/route.ts existe para o
 * fluxo de confirmação de e-mail do cadastro (e para OAuth futuro).
 *
 * Erros em pt-BR, sem expor detalhes internos do Supabase.
 */
function LoginForm() {
  const router = useRouter();
  // Gargalo de UX (auditoria de gargalos, 05/12/2026): o callback
  // redirecionava para cá com `?error=callback` quando a troca do
  // code falhava, mas a página nunca lia o parâmetro — o usuário
  // caía no formulário sem nenhuma explicação. useSearchParams exige
  // Suspense (ver o default export abaixo).
  const searchParams = useSearchParams();
  const callbackFailed = searchParams.get("error") === "callback";
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [checkingSession, setCheckingSession] = useState(true);

  // Se já estiver logado, vai direto para as clínicas.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        // hasActiveSession enxerga o cookie HttpOnly (confirmação de
        // e-mail), que o browser client sozinho não vê.
        if (!cancelled && (await hasActiveSession())) {
          router.replace("/clinics");
          return;
        }
      } catch {
        // Sem configuração do Supabase: mostra o formulário mesmo assim;
        // o erro de configuração aparece ao tentar entrar.
      } finally {
        if (!cancelled) setCheckingSession(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [router]);

  const [resendInfo, setResendInfo] = useState<string | null>(null);
  const [resending, setResending] = useState(false);

  // O aviso de callback falho mandava "solicitar um novo link", mas
  // não havia como: reenvia a confirmação para o e-mail digitado.
  async function handleResend() {
    if (resending) return;
    if (!email.trim()) {
      setError("Informe seu e-mail acima para reenviar o link de confirmação.");
      return;
    }
    setResending(true);
    setError(null);
    setResendInfo(null);
    try {
      const supabase = createSupabaseBrowserClient();
      const { error: resendError } = await supabase.auth.resend({
        type: "signup",
        email: email.trim(),
        options: {
          emailRedirectTo: `${window.location.origin}/auth/callback`,
        },
      });
      if (resendError) {
        setError(
          "Não foi possível reenviar o link agora. Aguarde um pouco e tente novamente.",
        );
        return;
      }
      setResendInfo(
        "Se houver uma conta pendente de confirmação para este e-mail, um novo link foi enviado.",
      );
    } catch {
      setError(
        "Não foi possível reenviar o link agora. Verifique a configuração do Supabase (.env.local) e tente novamente.",
      );
    } finally {
      setResending(false);
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (loading) return;
    setError(null);
    setLoading(true);
    try {
      const supabase = createSupabaseBrowserClient();
      const { error: signInError } = await supabase.auth.signInWithPassword({
        email: email.trim(),
        password,
      });
      if (signInError) {
        // Não expor o detalhe interno; credencial inválida e e-mail não
        // confirmado recebem a mesma mensagem genérica.
        setError("E-mail ou senha inválidos. Verifique os dados e tente novamente.");
        return;
      }
      router.replace("/clinics");
      router.refresh();
    } catch {
      setError(
        "Não foi possível entrar agora. Verifique a configuração do Supabase (.env.local) e tente novamente.",
      );
    } finally {
      setLoading(false);
    }
  }

  if (checkingSession) {
    return (
      <main className="flex min-h-screen flex-col items-center justify-center gap-4 p-8">
        <p className="flex items-center gap-2.5 font-mono text-xs tracking-[0.2em] text-fog uppercase">
          <span aria-hidden="true" className="status-dot status-dot--pulse blink-soft" />
          Verificando sessão...
        </p>
        {/* O erro do callback aparece já aqui (SSR), sem esperar a
            checagem de sessão no cliente: quem veio de um link de
            confirmação falho não está logado mesmo. */}
        {callbackFailed && (
          <p role="alert" className="alert-error max-w-sm text-center">
            Não foi possível confirmar seu e-mail. Tente entrar ou solicite
            um novo link de confirmação.
          </p>
        )}
      </main>
    );
  }

  return (
    <AuthShell eyebrow="Autenticação" title="Entrar no DermaVoice">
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
          <span className="hud-label">Senha</span>
          <input
            type="password"
            required
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="field"
            placeholder="Sua senha"
          />
        </label>

        {callbackFailed && !error && !resendInfo && (
          <div role="alert" className="alert-error flex flex-col gap-3">
            <p>
              Não foi possível confirmar seu e-mail. Tente entrar ou
              solicite um novo link de confirmação.
            </p>
            <button
              type="button"
              onClick={() => void handleResend()}
              disabled={resending}
              className="btn-ghost self-start"
            >
              {resending ? "Reenviando..." : "Reenviar link de confirmação"}
            </button>
          </div>
        )}

        {resendInfo && (
          <p role="status" className="alert-info">
            {resendInfo}
          </p>
        )}

        {error && (
          <p role="alert" className="alert-error">
            {error}
          </p>
        )}

        <button
          type="submit"
          disabled={loading}
          className="btn-primary w-full"
        >
          {loading ? "Entrando..." : "Entrar"}
        </button>

        <p className="text-center text-sm text-fog">
          Ainda não tem conta?{" "}
          <Link href="/signup" className="link-quiet">
            Criar conta
          </Link>
        </p>
      </form>
    </AuthShell>
  );
}

export default function LoginPage() {
  return (
    <Suspense
      fallback={
        <main className="flex min-h-screen items-center justify-center p-8">
          <p className="flex items-center gap-2.5 font-mono text-xs tracking-[0.2em] text-fog uppercase">
            <span aria-hidden="true" className="status-dot status-dot--pulse blink-soft" />
            Verificando sessão...
          </p>
        </main>
      }
    >
      <LoginForm />
    </Suspense>
  );
}
