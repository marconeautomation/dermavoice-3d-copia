import Link from "next/link";
import { Brand } from "@/components/Brand";

/**
 * Página 404 — sem este arquivo, rotas inexistentes caíam na página
 * padrão do Next.js, sem navegação de volta em pt-BR.
 */
export default function NotFound() {
  return (
    <main className="mx-auto flex min-h-screen w-full max-w-3xl flex-col items-center justify-center gap-6 px-5 py-10 text-center">
      <Brand compact />
      <p className="hud-label">Rota inexistente</p>
      <h1 className="text-4xl font-semibold tracking-tight">Página não encontrada</h1>
      <p className="max-w-xl text-center text-sm leading-relaxed text-mist">
        O endereço acessado não existe ou foi movido.
      </p>
      <Link
        href="/"
        className="btn-primary"
      >
        Voltar para a página inicial
      </Link>
    </main>
  );
}
