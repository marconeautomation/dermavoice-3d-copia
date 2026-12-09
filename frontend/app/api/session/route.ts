import { NextResponse, type NextRequest } from "next/server";
import { createSupabaseServerClient } from "@/lib/supabase/server";

/**
 * Ponte de sessão para o cliente (auditoria frontend 06/12/2026).
 *
 * O cookie de sessão gravado pelo servidor/middleware é HttpOnly
 * (auditoria de segurança 05/12/2026): o JavaScript do navegador NÃO
 * o lê, então `supabase.auth.getSession()` no browser client devolve
 * null para quem entrou pelo link de confirmação de e-mail
 * (/auth/callback) ou após o primeiro refresh do middleware. Sem
 * access_token no cliente, a voz ao vivo e os documentos quebravam
 * ("Sessão expirada") mesmo com o usuário logado, a home mostrava
 * "Entrar" e o logout pelo navegador não apagava o cookie HttpOnly.
 *
 * GET devolve SÓ o access_token (curto, ~1 h) da sessão já validada
 * com getUser() — o refresh_token continua exclusivamente no cookie
 * HttpOnly, nunca exposto ao JS. É o mesmo token que voz/documentos
 * já enviavam ao backend; nada novo é exposto além dele.
 *
 * DELETE faz signOut no servidor: revoga o refresh_token no Supabase
 * e apaga o cookie HttpOnly (o browser client não consegue).
 *
 * Ambos exigem o header `x-dermavoice-client: 1` (só o nosso JS o
 * manda): navegação direta/link clicado para /api/session não recebe
 * o token, e um POST/DELETE cross-site simples não dispara o logout.
 * Respostas sempre `Cache-Control: no-store`.
 */

const CLIENT_HEADER = "x-dermavoice-client";

function jsonNoStore(body: unknown, status: number) {
  return NextResponse.json(body, {
    status,
    headers: { "Cache-Control": "no-store" },
  });
}

function hasClientHeader(request: NextRequest): boolean {
  return request.headers.get(CLIENT_HEADER) === "1";
}

export async function GET(request: NextRequest) {
  if (!hasClientHeader(request)) {
    return jsonNoStore({ error: "forbidden" }, 403);
  }
  let supabase;
  try {
    supabase = await createSupabaseServerClient();
  } catch {
    return jsonNoStore({ error: "not_configured" }, 503);
  }
  // getUser() valida o token no Supabase Auth (e renova a sessão via
  // refresh_token se preciso, regravando o cookie HttpOnly).
  const {
    data: { user },
  } = await supabase.auth.getUser();
  if (!user) {
    return jsonNoStore({ error: "unauthorized" }, 401);
  }
  const {
    data: { session },
  } = await supabase.auth.getSession();
  if (!session?.access_token) {
    return jsonNoStore({ error: "unauthorized" }, 401);
  }
  return jsonNoStore(
    {
      access_token: session.access_token,
      expires_at: session.expires_at ?? null,
    },
    200,
  );
}

export async function DELETE(request: NextRequest) {
  if (!hasClientHeader(request)) {
    return jsonNoStore({ error: "forbidden" }, 403);
  }
  let supabase;
  try {
    supabase = await createSupabaseServerClient();
  } catch {
    return jsonNoStore({ error: "not_configured" }, 503);
  }
  // signOut revoga o refresh_token e limpa os cookies de sessão via
  // setAll (com as opções HttpOnly do server client). Se o Supabase
  // estiver inacessível, a limpeza local dos cookies ainda acontece —
  // o usuário sai neste navegador de qualquer forma.
  await supabase.auth.signOut().catch(() => undefined);
  return new NextResponse(null, {
    status: 204,
    headers: { "Cache-Control": "no-store" },
  });
}
