import { createBrowserClient } from "@supabase/ssr";
import type { SupabaseClient } from "@supabase/supabase-js";

/**
 * Cliente Supabase do FRONTEND (navegador) — Parte 2.
 *
 * Usa @supabase/ssr para que a sessão seja persistida em cookies, os
 * mesmos que o Server Component (lib/supabase/server.ts) e o middleware
 * leem. É o mesmo par de chaves públicas de antes: só a anon key
 * (NEXT_PUBLIC_SUPABASE_ANON_KEY). NUNCA usar a service_role key no
 * frontend — ela ignora o RLS e, se vazar no bundle, qualquer pessoa
 * teria acesso total ao banco. A service_role só existe no backend.
 *
 * O erro de variável ausente é lançado em RUNTIME (na chamada), nunca em
 * tempo de build: o build não pode depender de .env.local.
 *
 * Singleton: o cliente é criado UMA vez por carregamento da página.
 * Cada `createBrowserClient` cria um GoTrueClient novo sob a mesma
 * storage key, e o @supabase/auth-js avisa no console ("Multiple
 * GoTrueClient instances detected in the same browser context... may
 * produce undefined behavior when used concurrently") — cada instância
 * roda seu próprio ticker de auto-refresh e seus próprios listeners
 * de onAuthStateChange, com refreshes duplicados/concorrentes. Antes,
 * /login, /signup e a home criavam 2 instâncias cada (useEffect +
 * submit/logout). O módulo é avaliado uma vez no navegador, então o
 * cache aqui é seguro; a criação continua lazy (só na primeira chamada,
 * nunca no import — o SSR não chama esta função).
 */
let browserClient: SupabaseClient | null = null;

export function createSupabaseBrowserClient(): SupabaseClient {
  if (browserClient) return browserClient;

  const url = process.env.NEXT_PUBLIC_SUPABASE_URL;
  const anonKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;

  if (!url || !anonKey) {
    throw new Error(
      "Variáveis NEXT_PUBLIC_SUPABASE_URL e NEXT_PUBLIC_SUPABASE_ANON_KEY são obrigatórias. " +
        "Copie .env.local.example para .env.local e preencha os valores do projeto Supabase.",
    );
  }

  browserClient = createBrowserClient(url, anonKey);
  return browserClient;
}
