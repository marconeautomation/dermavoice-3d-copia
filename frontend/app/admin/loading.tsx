/**
 * Loading de /admin: a página chama o backend no servidor (com
 * retry — backend free dormindo demora a acordar) e sem este
 * arquivo a navegação ficava sem sinal por segundos, como já
 * acontecia em /clinics (app/clinics/loading.tsx).
 *
 * Texto genérico de propósito: quem não é admin recebe 404 logo em
 * seguida, e o loading não anuncia a superfície de administração.
 */
export default function AdminLoading() {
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
        Carregando...
      </p>
    </main>
  );
}
