/**
 * Loading da área clínica (auditoria frontend 06/12/2026): as páginas
 * /clinics* são Server Components que chamam o backend (com retry) —
 * sem este arquivo a navegação ficava na tela anterior, sem nenhum
 * sinal, por segundos. Vale para /clinics e rotas filhas.
 */
export default function ClinicsLoading() {
  return (
    <main className="flex min-h-screen flex-col items-center justify-center gap-4 p-8">
      <p
        role="status"
        className="flex items-center gap-2.5 font-mono text-xs tracking-[0.2em] text-fog uppercase"
      >
        <span
          aria-hidden="true"
          className="status-dot status-dot--pulse blink-soft"
        />
        Carregando área clínica...
      </p>
    </main>
  );
}
