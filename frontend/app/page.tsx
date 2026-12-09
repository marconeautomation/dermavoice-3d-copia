"use client";

import { useEffect, useState } from "react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { hasActiveSession, signOutEverywhere } from "@/lib/client-session";
import { backendBaseUrl } from "@/lib/backend";
import { Brand, LegalNotice, MicIcon } from "@/components/Brand";

// O Canvas do react-three-fiber só roda no navegador: carregamento dinâmico
// sem SSR para não quebrar o build nem a renderização no servidor.
const ModelPlaceholder = dynamic(
  () => import("@/components/ModelPlaceholder"),
  { ssr: false },
);

type BackendStatus = "checking" | "online" | "offline";

export default function Home() {
  const router = useRouter();
  const [backendStatus, setBackendStatus] =
    useState<BackendStatus>("checking");
  // null = ainda verificando; true/false = logado ou não.
  const [loggedIn, setLoggedIn] = useState<boolean | null>(null);

  // Estado de auth: decide quais links mostrar. hasActiveSession()
  // enxerga também a sessão do cookie HttpOnly (confirmação de
  // e-mail/refresh do middleware), que o browser client sozinho não
  // vê — antes a home mostrava "Entrar" para usuário logado
  // (auditoria frontend 06/12/2026). Sem .env.local, apenas não
  // mostra os links de área logada.
  useEffect(() => {
    let cancelled = false;
    hasActiveSession()
      .then((active) => {
        if (!cancelled) setLoggedIn(active);
      })
      .catch(() => {
        if (!cancelled) setLoggedIn(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const [logoutError, setLogoutError] = useState<string | null>(null);

  async function handleLogout() {
    // signOutEverywhere apaga também o cookie HttpOnly no servidor;
    // se ele não confirmar, a UI NÃO finge que saiu.
    const ok = await signOutEverywhere();
    if (!ok) {
      setLogoutError("Não foi possível sair agora. Tente novamente.");
      return;
    }
    setLogoutError(null);
    setLoggedIn(false);
    router.refresh();
  }

  useEffect(() => {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 5000);

    fetch(`${backendBaseUrl()}/health`, { signal: controller.signal })
      .then((res) => setBackendStatus(res.ok ? "online" : "offline"))
      .catch(() => setBackendStatus("offline"))
      .finally(() => clearTimeout(timeout));

    return () => {
      clearTimeout(timeout);
      controller.abort();
    };
  }, []);

  const statusLabel =
    backendStatus === "checking"
      ? "Backend: verificando..."
      : backendStatus === "online"
        ? "Backend: online"
        : "Backend: offline";

  return (
    <main className="mx-auto flex min-h-screen w-full max-w-7xl flex-col px-5 py-6 sm:px-8">
      <header className="flex items-center justify-between gap-4">
        <Brand />
        <nav className="flex items-center gap-3 text-sm" aria-label="Conta">
          {logoutError && (
            <span role="alert" className="text-danger">
              {logoutError}
            </span>
          )}
          {loggedIn === null ? null : loggedIn ? (
            <>
              <Link href="/clinics" className="btn-primary">
                Minhas clínicas
              </Link>
              <button type="button" onClick={handleLogout} className="btn-ghost">
                Sair
              </button>
            </>
          ) : (
            <Link href="/login" className="btn-primary">
              Entrar
            </Link>
          )}
        </nav>
      </header>

      <div className="grid flex-1 items-center gap-12 py-12 lg:grid-cols-[1fr_1.15fr] lg:gap-16">
        <section>
          <p className="hud-label flex items-center gap-3">
            <span className="inline-block h-px w-10 bg-pulse-dim" aria-hidden="true" />
            Copiloto clínico · voz + 3D/4D
          </p>
          <h1 className="mt-6 text-5xl leading-[1.02] font-semibold tracking-tight text-ink sm:text-6xl">
            DermaVoice
            <span className="mt-1 block font-mono text-3xl font-medium tracking-[0.18em] text-pulse sm:text-4xl">
              3D / 4D
            </span>
          </h1>
          <p className="mt-6 max-w-lg text-base leading-relaxed text-mist">
            Copiloto clínico por voz com visualização anatômica 3D/4D para
            Odontologia e Harmonização Orofacial.
          </p>

          <dl className="mt-10 grid max-w-lg grid-cols-3 divide-x divide-line border-y border-line font-mono">
            {[
              ["VOZ", "ao vivo"],
              ["MODELO", "3D + tempo"],
              ["BASE", "protocolos"],
            ].map(([term, detail]) => (
              <div key={term} className="px-4 py-3.5 first:pl-0">
                <dt className="text-[10px] tracking-[0.28em] text-fog">{term}</dt>
                <dd className="mt-1 text-xs text-mist">{detail}</dd>
              </div>
            ))}
          </dl>

          <p
            className="mt-8 inline-flex items-center gap-2.5 rounded-[3px] border border-line bg-panel/80 px-3.5 py-2 font-mono text-xs text-mist"
            role="status"
          >
            <span
              aria-hidden="true"
              className={`status-dot ${
                backendStatus === "online"
                  ? "status-dot--ok"
                  : backendStatus === "offline"
                    ? "status-dot--danger"
                    : "status-dot--warn blink-soft"
              }`}
            />
            {statusLabel}
          </p>
        </section>

        <section aria-label="Modelo 3D">
          <div className="mb-3 flex items-center justify-between">
            <p className="hud-label flex items-center gap-2">
              <MicIcon className="h-3.5 w-3.5 text-pulse" />
              Visualização anatômica
            </p>
            <p className="font-mono text-[11px] tracking-[0.2em] text-fog">
              FIG. 01
            </p>
          </div>
          <ModelPlaceholder />
        </section>
      </div>

      <footer className="flex flex-wrap items-center justify-between gap-3 border-t border-line pt-5">
        <LegalNotice />
        <p className="font-mono text-[11px] tracking-[0.2em] text-fog">
          ODONTOLOGIA · HARMONIZAÇÃO OROFACIAL
        </p>
      </footer>
    </main>
  );
}
