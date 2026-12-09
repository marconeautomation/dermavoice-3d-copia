"use client";

import Link from "next/link";
import { Brand } from "@/components/Brand";

/**
 * Boundary de erro das rotas (App Router).
 *
 * Sem este arquivo, qualquer erro de renderização — ex.: WebGL
 * indisponível no ModelPlaceholder, falha de hidratação — derrubava a
 * rota com a tela de erro padrão do Next.js, sem ação de retry em
 * pt-BR. `reset()` tenta renderizar a rota de novo; a mensagem é fixa
 * (o detalhe do erro nunca vai à tela).
 */
export default function Error({
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  return (
    <main className="mx-auto flex min-h-screen w-full max-w-3xl flex-col items-center justify-center gap-6 px-5 py-10 text-center">
      <Brand compact />
      <p className="hud-label">Falha de carregamento</p>
      <h1 className="text-4xl font-semibold tracking-tight">Algo deu errado</h1>
      <p className="max-w-xl text-center text-sm leading-relaxed text-mist">
        Não foi possível carregar esta página. Tente novamente.
      </p>
      <button
        type="button"
        onClick={() => reset()}
        className="btn-primary"
      >
        Tentar novamente
      </button>
      <Link href="/" className="link-quiet">
        Voltar para a página inicial
      </Link>
    </main>
  );
}
