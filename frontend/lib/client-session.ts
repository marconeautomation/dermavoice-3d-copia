/**
 * Sessão no cliente — ponto único para obter o access_token e sair.
 *
 * O cookie de sessão gravado pelo servidor/middleware é HttpOnly: o
 * browser client do Supabase não o enxerga e `getSession()` devolve
 * null para quem entrou pelo link de confirmação de e-mail ou após
 * o refresh do middleware (auditoria frontend 06/12/2026 — voz e
 * documentos quebravam com "Sessão expirada" mesmo logado).
 *
 * Estratégia: primeiro o browser client (caminho rápido de quem
 * entrou por e-mail+senha nesta aba); se não houver sessão visível,
 * GET /api/session (rota do Next que lê o cookie HttpOnly no
 * servidor, valida com getUser() e devolve só o access_token).
 * O refresh_token nunca chega ao JavaScript.
 */

import { createSupabaseBrowserClient } from "@/lib/supabase/client";

const CLIENT_HEADERS = { "x-dermavoice-client": "1" } as const;

/** Chamadas concorrentes compartilham a mesma busca de token. */
let tokenInFlight: Promise<string | null> | null = null;

/** Access token da sessão atual, ou null se não houver sessão. */
export function getAccessToken(): Promise<string | null> {
  // Dedupe: documentos/voz pedem o token em paralelo (listas +
  // download + refresh) e cada pedido sem sessão visível custava
  // um GET /api/session + validação no Supabase Auth.
  if (!tokenInFlight) {
    tokenInFlight = fetchAccessToken().finally(() => {
      tokenInFlight = null;
    });
  }
  return tokenInFlight;
}

async function fetchAccessToken(): Promise<string | null> {
  try {
    const supabase = createSupabaseBrowserClient();
    const { data } = await supabase.auth.getSession();
    const session = data.session;
    // Token vencido/prestes a vencer não serve: cai para a rota do
    // servidor, que renova via refresh_token HttpOnly. Antes o
    // token expirado era devolvido e o backend respondia 401
    // ("Sessão expirada") mesmo com refresh válido no cookie.
    if (
      session?.access_token &&
      (session.expires_at === undefined ||
        session.expires_at * 1000 > Date.now() + 30_000)
    ) {
      return session.access_token;
    }
  } catch {
    // Sem configuração do Supabase no cliente: tenta a rota do
    // servidor mesmo assim (ela responde 503 sem .env.local).
  }
  try {
    const res = await fetch("/api/session", {
      method: "GET",
      headers: CLIENT_HEADERS,
      cache: "no-store",
      // Sem timeout, um Next travado pendurava voz/documentos
      // para sempre no "Conectando…"/"Gerando…".
      signal: AbortSignal.timeout(10_000),
    });
    if (!res.ok) return null;
    const data: unknown = await res.json();
    if (
      typeof data === "object" &&
      data !== null &&
      typeof (data as { access_token?: unknown }).access_token === "string"
    ) {
      return (data as { access_token: string }).access_token;
    }
    return null;
  } catch {
    return null;
  }
}

/** Há sessão ativa? (home/login/signup decidem links e redirect). */
export async function hasActiveSession(): Promise<boolean> {
  return (await getAccessToken()) !== null;
}

/**
 * Sai de verdade: DELETE /api/session revoga o refresh_token e apaga
 * o cookie HttpOnly no servidor; o signOut do browser client limpa a
 * sessão em memória/cookies legíveis por JS. Retorna false só se a
 * rota do servidor não respondeu (a UI não deve fingir que saiu).
 */
export async function signOutEverywhere(): Promise<boolean> {
  let serverOk = false;
  try {
    const res = await fetch("/api/session", {
      method: "DELETE",
      headers: CLIENT_HEADERS,
      cache: "no-store",
      signal: AbortSignal.timeout(10_000),
    });
    serverOk = res.ok;
  } catch {
    serverOk = false;
  }
  try {
    const supabase = createSupabaseBrowserClient();
    await supabase.auth.signOut();
  } catch {
    // Sem sessão visível ao browser client (cookie HttpOnly): a
    // limpeza que importa já foi feita no servidor acima.
  }
  return serverOk;
}
