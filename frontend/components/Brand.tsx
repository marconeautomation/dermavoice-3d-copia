/**
 * Identidade DermaVoice (redesign 06/12/2026): marca em SVG inline —
 * mira de instrumento com barras de voz no centro. Sem emoji, sem
 * gradiente genérico; traço fino no acento ciano-teal.
 */

export function BrandMark({ className = "h-9 w-9" }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 40 40"
      fill="none"
      aria-hidden="true"
      className={className}
    >
      {/* Cantos de mira */}
      <path
        d="M3 12V5a2 2 0 0 1 2-2h7M28 3h7a2 2 0 0 1 2 2v7M37 28v7a2 2 0 0 1-2 2h-7M12 37H5a2 2 0 0 1-2-2v-7"
        stroke="var(--color-pulse-dim)"
        strokeWidth="1.6"
      />
      {/* Barras de voz */}
      <path
        d="M13 16v8M17.5 12.5v15M22 15v10M26.5 17.5v5"
        stroke="var(--color-pulse)"
        strokeWidth="2.4"
        strokeLinecap="round"
      />
    </svg>
  );
}

export function Brand({ compact = false }: { compact?: boolean }) {
  return (
    <span className="inline-flex items-center gap-3">
      <BrandMark className={compact ? "h-8 w-8" : "h-10 w-10"} />
      <span className="flex flex-col leading-none">
        <span className="text-[17px] font-semibold tracking-[0.08em] text-ink">
          DERMA<span className="text-pulse">VOICE</span>
        </span>
        <span className="mt-1 font-mono text-[10px] tracking-[0.3em] text-fog">
          3D / 4D
        </span>
      </span>
    </span>
  );
}

/** Aviso legal obrigatório em toda tela clínica (texto exato, não editar). */
export function LegalNotice({ className = "" }: { className?: string }) {
  return (
    <p className={`text-xs leading-relaxed text-fog ${className}`}>
      Apoio visual/documental. Não substitui a avaliação do profissional
      habilitado.
    </p>
  );
}

export function MicIcon({ className = "h-4 w-4" }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
      className={className}
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <rect x="9" y="3" width="6" height="11" rx="3" />
      <path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3" />
    </svg>
  );
}

export function StopIcon({ className = "h-4 w-4" }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" className={className}>
      <rect x="6" y="6" width="12" height="12" rx="1.5" />
    </svg>
  );
}

export function ArrowLeftIcon({
  className = "h-4 w-4",
}: {
  className?: string;
}) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
      className={className}
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M19 12H5M11 6l-6 6 6 6" />
    </svg>
  );
}
