import { NextResponse, type NextRequest } from "next/server";
import { createSupabaseServerClient } from "@/lib/supabase/server";

/**
 * Callback de auth — Parte 2.
 *
 * DECISÃO DE FLUXO: o login principal é email + senha direto via
 * signInWithPassword (app/login/page.tsx) e NÃO passa por aqui. Este
 * callback existe para o fluxo de confirmação de e-mail do cadastro
 * (app/signup/page.tsx) e para OAuth/magic link, caso venham a ser
 * habilitados: o Supabase redireciona para cá com `?code=...` e trocamos
 * o code pela sessão, gravando os cookies via @supabase/ssr.
 *
 * Após a troca, redireciona para /clinics (ou para o `next` informado
 * na query, restrito a caminhos internos).
 */
export async function GET(request: NextRequest) {
  const requestUrl = new URL(request.url);
  const code = requestUrl.searchParams.get("code");
  // Gargalo de UX (auditoria de gargalos, 05/12/2026): quando o
  // Supabase rejeita a confirmação (link expirado/já usado), ele
  // redireciona para cá com `?error=access_denied&error_description=...`
  // — e a rota ignorava o erro e mandava o usuário para /clinics sem
  // explicação, onde o middleware o devolvia para /login também sem
  // explicação. Agora o erro vira /login?error=callback, que a página
  // de login exibe.
  if (requestUrl.searchParams.get("error")) {
    return NextResponse.redirect(
      new URL("/login?error=callback", request.url),
    );
  }
  const next = requestUrl.searchParams.get("next") ?? "/clinics";
  // Só aceitar redirecionamento interno, validado APÓS a normalização
  // do parser WHATWG de URL: `new URL(next, base)` trata `\` como `/`
  // e remove TAB/LF/CR antes de interpretar, então checar a string crua
  // (ex.: startsWith("/")) aceitava `/\evil.com`, `/%09/evil.com` etc.
  // como se fossem caminhos internos. Só vale o destino se a origem
  // normalizada for a mesma desta requisição; qualquer exceção ou
  // origem diferente cai em /clinics (auditoria de segurança, 05/12/2026).
  let redirectTo = "/clinics";
  try {
    const parsed = new URL(next, requestUrl);
    if (
      parsed.origin === requestUrl.origin &&
      parsed.pathname.startsWith("/") &&
      // Sem loop: next apontando para o próprio callback.
      parsed.pathname !== "/auth/callback"
    ) {
      redirectTo = parsed.pathname + parsed.search + parsed.hash;
    }
  } catch {
    // URL inválida: mantém /clinics.
  }

  if (!code) {
    // Sem code e sem error: link incompleto/expirado. Antes caía em
    // /clinics e o middleware devolvia ao /login sem explicação.
    return NextResponse.redirect(
      new URL("/login?error=callback", request.url),
    );
  }

  if (code) {
    // Sem .env.local, createSupabaseServerClient lança — sem o
    // try/catch a rota virava 500 sem explicação. Cai no mesmo erro
    // de callback do login.
    let supabase;
    try {
      supabase = await createSupabaseServerClient();
    } catch {
      return NextResponse.redirect(
        new URL("/login?error=callback", request.url),
      );
    }
    const { error } = await supabase.auth.exchangeCodeForSession(code);
    if (error) {
      return NextResponse.redirect(
        new URL("/login?error=callback", request.url),
      );
    }
  }

  return NextResponse.redirect(new URL(redirectTo, request.url));
}
