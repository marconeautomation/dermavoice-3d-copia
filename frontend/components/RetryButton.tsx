"use client";

import { useRouter } from "next/navigation";

/**
 * Botão "Tentar novamente" para estados de erro de Server Components.
 *
 * `router.refresh()` re-executa o Server Component da rota atual no
 * servidor (a página é `force-dynamic`, então o fetch ao backend é
 * refeito) — um `<Link href="...">` para a mesma URL não garante a
 * nova renderização. Usado na página de clínicas quando o backend
 * falha: antes, o único caminho era recarregar a página manualmente
 * no navegador.
 */
export default function RetryButton({
  label = "Tentar novamente",
}: {
  label?: string;
}) {
  const router = useRouter();

  return (
    <button
      type="button"
      onClick={() => router.refresh()}
      className="btn-primary"
    >
      {label}
    </button>
  );
}
