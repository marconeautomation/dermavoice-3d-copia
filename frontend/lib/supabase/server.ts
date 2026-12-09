import { createServerClient } from "@supabase/ssr";
import { cookies } from "next/headers";
import type { SupabaseClient } from "@supabase/supabase-js";

/**
 * Cliente Supabase para Server Components / Server Actions / Route Handlers
 * — Parte 2.
 *
 * Lê e escreve a sessão nos cookies (next/headers), por isso reflete o
 * login feito no navegador. Usa só a anon key pública
 * (NEXT_PUBLIC_SUPABASE_ANON_KEY); NUNCA service_role no frontend.
 *
 * O erro de variável ausente é lançado em RUNTIME (na chamada), nunca em
 * tempo de build: o build não pode depender de .env.local. Quem chama
 * deve tratar a exceção e mostrar uma mensagem amigável em pt-BR.
 */
export async function createSupabaseServerClient(): Promise<SupabaseClient> {
  const url = process.env.NEXT_PUBLIC_SUPABASE_URL;
  const anonKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;

  if (!url || !anonKey) {
    throw new Error(
      "Variáveis NEXT_PUBLIC_SUPABASE_URL e NEXT_PUBLIC_SUPABASE_ANON_KEY são obrigatórias. " +
        "Copie .env.local.example para .env.local e preencha os valores do projeto Supabase.",
    );
  }

  const cookieStore = await cookies();

  return createServerClient(url, anonKey, {
    // Auditoria de segurança (05/12/2026): o cookie de sessão gravado
    // por este client é HttpOnly — JavaScript no navegador não o lê.
    // Limitação conhecida: o browser client (lib/supabase/client.ts)
    // grava cookies via `document.cookie` por construção, então o cookie
    // continua legível por JS até o primeiro refresh feito pelo
    // middleware, que regrava com estas opções.
    cookieOptions: {
      httpOnly: true,
      secure: process.env.NODE_ENV === "production",
      sameSite: "lax",
      path: "/",
    },
    cookies: {
      getAll() {
        return cookieStore.getAll();
      },
      setAll(cookiesToSet) {
        try {
          cookiesToSet.forEach(({ name, value, options }) =>
            cookieStore.set(name, value, options),
          );
        } catch {
          // setAll chamado a partir de um Server Component não pode gravar
          // cookies — o middleware (lib/supabase/middleware.ts) é quem
          // atualiza a sessão nesse caso.
        }
      },
    },
  });
}
