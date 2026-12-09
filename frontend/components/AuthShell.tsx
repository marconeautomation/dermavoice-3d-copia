import type { ReactNode } from "react";
import { Brand, LegalNotice } from "@/components/Brand";

/**
 * Casca das telas de autenticação (redesign 06/12/2026): painel de
 * identidade à esquerda (some no mobile) + formulário à direita.
 * Só apresentação — fluxo e textos vivem nas páginas.
 */
export default function AuthShell({
  eyebrow,
  title,
  children,
}: {
  eyebrow: string;
  title: string;
  children: ReactNode;
}) {
  return (
    <main className="mx-auto flex min-h-screen w-full max-w-6xl flex-col px-5 py-6 sm:px-8">
      <header className="flex items-center justify-between">
        <Brand compact />
        <span className="hud-label hidden sm:block">Acesso clínico</span>
      </header>

      <div className="grid flex-1 items-center gap-10 py-10 lg:grid-cols-[1.1fr_1fr] lg:gap-16">
        <section className="hidden lg:block" aria-hidden="true">
          <p className="hud-label">Copiloto clínico · voz + 3D/4D</p>
          <p className="mt-5 max-w-md text-4xl leading-[1.12] font-semibold tracking-tight text-ink">
            A consulta guiada pela voz, o modelo guiado pela conversa.
          </p>
          <dl className="mt-10 flex max-w-md flex-col divide-y divide-line border-y border-line font-mono text-xs">
            {[
              ["VOZ AO VIVO", "tempo real"],
              ["MODELO 3D / 4D", "anatomia + tempo"],
              ["PROTOCOLOS", "base validada"],
            ].map(([term, detail]) => (
              <div
                key={term}
                className="flex items-center justify-between py-3"
              >
                <dt className="tracking-[0.22em] text-mist">{term}</dt>
                <dd className="flex items-center gap-2 text-fog">
                  <span className="status-dot status-dot--pulse" />
                  {detail}
                </dd>
              </div>
            ))}
          </dl>
        </section>

        <section className="mx-auto w-full max-w-md lg:mx-0">
          <p className="hud-label">{eyebrow}</p>
          <h1 className="mt-3 text-3xl font-semibold tracking-tight text-ink">
            {title}
          </h1>
          <div className="panel corners mt-7 p-6 sm:p-7">{children}</div>
          <LegalNotice className="mt-6 max-w-md" />
        </section>
      </div>
    </main>
  );
}
