import { createServerClient } from "@supabase/ssr";
import { NextResponse, type NextRequest } from "next/server";

/**
 * Atualiza a sessão Supabase a cada requisição (middleware) — Parte 2.
 *
 * Padrão oficial do @supabase/ssr: revalida o token e regrava os cookies
 * quando ele é renovado, para que Server Components nunca vejam uma
 * sessão expirada.
 *
 * Se as variáveis públicas do Supabase não estiverem configuradas
 * (ex.: ambiente sem .env.local), o middleware apenas deixa a requisição
 * passar sem tocar na sessão — as páginas tratam a falta de configuração
 * com mensagem em pt-BR, em vez de derrubar todas as rotas.
 */
/**
 * Devolve a resposta "next" levando o nonce CSP ao render do Next.js.
 *
 * O Next.js 15 só aplica o nonce aos scripts inline quando o header
 * `x-nonce` chega ao render via `NextResponse.next({ request:
 * { headers } })` — mutar `request.headers` direto NÃO propaga
 * (comprovado em teste: o HTML saía sem nonce). Os headers são
 * remontados a cada chamada para incluir também os cookies que o
 * `request.cookies.set` (setAll abaixo) tenha renovado.
 */
function nextWithNonce(request: NextRequest, nonce?: string) {
  if (!nonce) {
    return NextResponse.next({ request });
  }
  const headers = new Headers(request.headers);
  headers.set("x-nonce", nonce);
  return NextResponse.next({ request: { headers } });
}

/**
 * Lê o `exp` do access_token guardado no cookie de sessão, SEM chamar
 * a API do Supabase Auth.
 *
 * Gargalo (auditoria de gargalos, 05/12/2026): `updateSession` chamava
 * `supabase.auth.getUser()` em TODA requisição — um round-trip ao Auth
 * (~80–150 ms do Brasil; ~140–730 ms medido desta VM, mesmo em rotas
 * públicas como /login que não precisam de auth). Medido ao vivo em
 * 05/12/2026 com `next start` + cookie de sessão: /login com sessão
 * pagava 143–176 ms de TTFB só pelo getUser do middleware; sem sessão
 * (short-circuit local) ficava em ~11 ms.
 *
 * Em rotas públicas o middleware só precisa saber se a sessão precisa
 * de RENOVAÇÃO: com o token ainda válido (> 60 s de margem) não há
 * nada a validar nem renovar, e o getUser é pulado. Token expirado ou
 * perto de expirar (ou cookie ilegível) cai no caminho antigo
 * (getUser, que renova via refresh_token e regrava os cookies
 * HttpOnly). Em /clinics* a validação remota continua OBRIGATÓRIA em
 * toda requisição — é a primeira camada do portão de auth.
 *
 * Fail-closed: qualquer falha de parse (cookie em chunks
 * `sb-<ref>-auth-token.0`, formato inesperado, JWT sem `exp`)
 * devolve null e o chamador trata como "precisa validar".
 */
function getSessionTokenExpiry(request: NextRequest): number | null {
  try {
    const url = process.env.NEXT_PUBLIC_SUPABASE_URL;
    if (!url) return null;
    const ref = new URL(url).hostname.split(".")[0];
    if (!ref) return null;
    // Sessão em chunks (cookie grande demais): não tenta remontar,
    // deixa o getUser resolver.
    if (request.cookies.get(`sb-${ref}-auth-token.0`)) return null;
    const raw = request.cookies.get(`sb-${ref}-auth-token`)?.value;
    if (!raw) return null;
    const json = raw.startsWith("base64-")
      ? Buffer.from(raw.slice("base64-".length), "base64").toString("utf-8")
      : raw;
    const session: unknown = JSON.parse(json);
    const token =
      typeof session === "object" && session !== null
        ? (session as { access_token?: unknown }).access_token
        : undefined;
    if (typeof token !== "string") return null;
    const payload = token.split(".")[1];
    if (!payload) return null;
    const decoded: unknown = JSON.parse(
      Buffer.from(payload, "base64url").toString("utf-8"),
    );
    const exp =
      typeof decoded === "object" && decoded !== null
        ? (decoded as { exp?: unknown }).exp
        : undefined;
    return typeof exp === "number" ? exp : null;
  } catch {
    return null;
  }
}

/** Há cookie de sessão (qualquer formato) nesta requisição? */
function hasSessionCookie(request: NextRequest): boolean {
  try {
    const url = process.env.NEXT_PUBLIC_SUPABASE_URL;
    if (!url) return false;
    const ref = new URL(url).hostname.split(".")[0];
    if (!ref) return false;
    return (
      request.cookies.has(`sb-${ref}-auth-token`) ||
      request.cookies.has(`sb-${ref}-auth-token.0`)
    );
  } catch {
    return false;
  }
}

export async function updateSession(request: NextRequest, nonce?: string) {
  const url = process.env.NEXT_PUBLIC_SUPABASE_URL;
  const anonKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;

  if (!url || !anonKey) {
    return nextWithNonce(request, nonce);
  }

  // Segmento exato: "/clinicsfoo" não é área clínica (antes o
  // startsWith tratava qualquer prefixo como rota protegida).
  // /admin entra no mesmo portão (administração da plataforma; quem
  // não é admin recebe 404 do backend e a página vira notFound()).
  const pathname = request.nextUrl.pathname;
  const isProtectedRoute =
    pathname === "/clinics" ||
    pathname.startsWith("/clinics/") ||
    pathname === "/admin" ||
    pathname.startsWith("/admin/");

  // Gargalo (auditoria de gargalos, 05/12/2026): o getUser() remoto
  // custava um round-trip ao Auth por navegação, inclusive em rotas
  // públicas. Em rota pública, só valida quando há sessão E o token
  // está expirado (ou a < 60 s de expirar, ou ilegível) — é quando a
  // renovação via refresh_token pode ser necessária. Token válido:
  // passa direto, sem rede. Sem cookie de sessão: idem (o getUser
  // faria short-circuit local de qualquer forma). Em /clinics* a
  // validação remota é obrigatória — é o portão de auth.
  if (!isProtectedRoute) {
    const expiry = getSessionTokenExpiry(request);
    const needsValidation =
      hasSessionCookie(request) &&
      (expiry === null || expiry * 1000 < Date.now() + 60_000);
    if (!needsValidation) {
      return nextWithNonce(request, nonce);
    }
  }

  let supabaseResponse = nextWithNonce(request, nonce);

  const supabase = createServerClient(url, anonKey, {
    // Auditoria de segurança (05/12/2026): o cookie de sessão renovado
    // aqui é regravado HttpOnly — JavaScript no navegador não o lê.
    cookieOptions: {
      httpOnly: true,
      secure: process.env.NODE_ENV === "production",
      sameSite: "lax",
      path: "/",
    },
    cookies: {
      getAll() {
        return request.cookies.getAll();
      },
      setAll(cookiesToSet) {
        cookiesToSet.forEach(({ name, value }) =>
          request.cookies.set(name, value),
        );
        supabaseResponse = nextWithNonce(request, nonce);
        cookiesToSet.forEach(({ name, value, options }) =>
          supabaseResponse.cookies.set(name, value, options),
        );
      },
    },
  });

  // Revalida a sessão. Auditoria de segurança (05/12/2026): o
  // middleware é a PRIMEIRA camada de proteção de /clinics e /admin —
  // sem usuário autenticado, redireciona para /login aqui. As páginas
  // mantêm a própria checagem getUser() como segunda camada. Rotas
  // públicas (/login, /signup, /, /auth/callback) e assets estáticos
  // não passam por este redirecionamento.
  const {
    data: { user },
  } = await supabase.auth.getUser();

  if (!user && isProtectedRoute) {
    const loginUrl = request.nextUrl.clone();
    loginUrl.pathname = "/login";
    loginUrl.search = "";
    const redirectResponse = NextResponse.redirect(loginUrl);
    // Preserva os cookies de sessão renovados pelo setAll acima COM
    // as opções (httpOnly/secure/sameSite/path/maxAge): copiar só
    // name/value regravava o cookie legível por JS e sem expiração
    // (auditoria frontend 06/12/2026).
    supabaseResponse.cookies.getAll().forEach((cookie) => {
      redirectResponse.cookies.set(cookie);
    });
    return redirectResponse;
  }

  return supabaseResponse;
}
