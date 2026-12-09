import { type NextRequest } from "next/server";
import { updateSession } from "@/lib/supabase/middleware";

// CSP com nonce (05/12/2026): o Next.js 15 emite scripts inline
// (payload RSC `self.__next_f.push`) — com `script-src 'self'` puro o
// navegador bloqueava esses scripts e a hidratação/navegação
// client-side podia falhar. O nonce é gerado por requisição, vai ao
// Next.js via header `x-nonce` (é assim que o Next.js 15 aplica o
// nonce aos scripts que ele emite) e ao navegador no header CSP da
// resposta. Nunca 'unsafe-inline' no script-src.

/**
 * Origem (`scheme://host[:port]`) de uma URL de env, ou null se
 * ausente/inválida. Só http/https e sem credenciais na URL — qualquer
 * outra coisa não entra no CSP.
 */
function envOrigin(value: string | undefined): string | null {
  if (!value) return null;
  try {
    const parsed = new URL(value);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return null;
    }
    if (parsed.username || parsed.password) return null;
    return parsed.origin;
  } catch {
    return null;
  }
}

/**
 * Origem WebSocket (`ws://`/`wss://`) derivada de uma URL http/https de
 * env, com a mesma validação de `envOrigin` (sem credenciais). Parte 3:
 * o navegador abre o WS /ws/voice direto no backend, então o
 * connect-src precisa da origem ws/wss correspondente.
 */
function envWsOrigin(value: string | undefined): string | null {
  const origin = envOrigin(value);
  if (!origin) return null;
  return origin.startsWith("https://")
    ? `wss://${origin.slice("https://".length)}`
    : `ws://${origin.slice("http://".length)}`;
}

function buildCsp(nonce: string): string {
  // connect-src: além do próprio host e do Supabase hospedado, inclui
  // as origens configuradas em env — o `connect-src` NÃO pode ser fixo
  // em `http://localhost:8000`: a home faz `fetch(backendBaseUrl() +
  // "/health")` NO NAVEGADOR (app/page.tsx), e com
  // NEXT_PUBLIC_BACKEND_URL em outro host (produção) o CSP bloquearia
  // a chamada e a home mostraria "Backend: offline" para sempre (o
  // mesmo valeria para um Supabase self-hosted fora de *.supabase.co).
  // O default localhost:8000 fica como fallback para o dev sem env.
  const connectSources = new Set([
    "'self'",
    "http://localhost:8000",
    // Fallback de dev da voz ao vivo (Parte 3), par do http acima.
    "ws://localhost:8000",
  ]);
  const backendOrigin = envOrigin(process.env.NEXT_PUBLIC_BACKEND_URL);
  if (backendOrigin) connectSources.add(backendOrigin);
  const backendWsOrigin = envWsOrigin(process.env.NEXT_PUBLIC_BACKEND_URL);
  if (backendWsOrigin) connectSources.add(backendWsOrigin);
  const supabaseOrigin = envOrigin(process.env.NEXT_PUBLIC_SUPABASE_URL);
  if (supabaseOrigin) {
    connectSources.add(supabaseOrigin);
  } else {
    // Sem env configurada (dev incompleto): wildcard hospedado como
    // fallback. Com a origem conhecida, liberar *.supabase.co
    // inteiro permitiria exfiltrar p/ qualquer projeto Supabase.
    connectSources.add("https://*.supabase.co");
  }

  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}'`,
    "style-src 'self' 'unsafe-inline'",
    // blob: é obrigatório: a prévia da logo (atual e selecionada) usa
    // URL.createObjectURL — sem blob: o CSP bloqueava as imagens e a
    // aba Logo mostrava imagem quebrada (auditoria frontend
    // 06/12/2026). data: cobre o snapshot 3D do TCLE.
    "img-src 'self' data: blob:",
    "font-src 'self'",
    // Worklet de captura PCM (public/worklets) é same-origin.
    "worker-src 'self'",
    "object-src 'none'",
    `connect-src ${[...connectSources].join(" ")}`,
    "frame-ancestors 'none'",
    "base-uri 'self'",
    "form-action 'self'",
  ].join("; ");
}

export async function middleware(request: NextRequest) {
  const nonce = Buffer.from(crypto.randomUUID()).toString("base64");

  // O nonce vai ao updateSession, que o entrega ao render do Next.js
  // via NextResponse.next({ request: { headers } }) — é assim que o
  // Next.js 15 aplica o nonce aos scripts inline que ele emite.
  const response = await updateSession(request, nonce);
  response.headers.set("Content-Security-Policy", buildCsp(nonce));
  return response;
}

export const config = {
  matcher: [
    /*
     * Todas as rotas, exceto arquivos estáticos e internos do Next:
     * - _next/static (assets do build), _next/image (otimização de imagem)
     * - favicon.ico e arquivos de /public (svg, png, jpg, ...)
     */
    "/((?!_next/static|_next/image|favicon.ico|.*\\.(?:svg|png|jpg|jpeg|gif|webp|ico|css|js|map|txt|xml|glb)$).*)",
  ],
};
