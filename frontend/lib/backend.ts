/**
 * Chamadas ao backend FastAPI a partir do frontend — Parte 2.
 *
 * O frontend obtém o access_token da sessão Supabase (server client ou
 * browser client) e chama o backend com `Authorization: Bearer <token>`.
 * O backend valida o token com o Supabase Auth (get_current_user) e
 * aplica o RLS com a service_role. O frontend NUNCA usa service_role.
 */

export function backendBaseUrl(): string {
  // `||` (não `??`): env var definida como string vazia também cai no
  // default — com `??`, "" + path virava URL relativa e o fetch no
  // servidor lançava "Failed to parse URL".
  // Aparada e sem barra final: "http://localhost:8000/" + "/health"
  // virava "//health" (auditoria frontend 06/12/2026).
  const configured = process.env.NEXT_PUBLIC_BACKEND_URL?.trim();
  return (configured || "http://localhost:8000").replace(/\/+$/, "");
}

/**
 * Extrai o `detail` de uma resposta de erro do FastAPI (string ou
 * objeto com `msg`). Uso EXCLUSIVO para log no servidor (console):
 * o detalhe cru do backend NUNCA é exibido ao usuário (auditoria de
 * segurança, 05/12/2026) — na tela só aparece a mensagem fixa de
 * `backendErrorMessage`.
 */
export async function readErrorDetail(res: Response): Promise<string | null> {
  try {
    const data: unknown = await res.json();
    if (typeof data === "object" && data !== null && "detail" in data) {
      const detail = (data as { detail: unknown }).detail;
      if (typeof detail === "string") return detail;
      if (Array.isArray(detail)) {
        const first = detail[0] as { msg?: unknown } | undefined;
        if (first && typeof first.msg === "string") return first.msg;
      }
    }
  } catch {
    // Corpo não-JSON: sem detalhe aproveitável.
  }
  return null;
}

/**
 * Mensagem fixa em pt-BR para cada status de erro do backend — é a
 * única coisa que chega à tela. O detalhe cru do FastAPI pode vazar
 * informação interna e varia com a versão da API, por isso nunca é
 * renderizado (auditoria de segurança, 05/12/2026).
 */
export function backendErrorMessage(status: number): string {
  switch (status) {
    case 400:
      return "Dados inválidos. Confira os campos.";
    case 401:
      return "Sessão expirada. Faça login novamente.";
    case 402:
      // Clínica suspensa (assinatura vencida após a carência ou
      // suspensão manual): escrita recusada, leitura continua.
      return "Assinatura suspensa: a clínica está em modo somente leitura. Reative a assinatura para voltar a criar ou alterar registros.";
    case 403:
      return "Você não tem permissão para esta ação.";
    case 404:
      return "Não encontrado.";
    case 409:
      // Genérica de propósito: 409 tem várias causas (CNPJ duplicado,
      // quota de clínicas, paciente anonimizado). Quem conhece o
      // contexto (Server Action de clínica, documentos) mapeia a
      // mensagem específica — esta não pode afirmar uma causa errada.
      return "Conflito com um registro existente. Confira os dados e tente novamente.";
    case 413:
      return "Arquivo ou conteúdo grande demais para enviar.";
    case 429:
      return "Muitas tentativas em pouco tempo. Aguarde um pouco e tente novamente.";
    case 422:
      return "Dados inválidos. Confira os campos.";
    case 503:
      return "Serviço temporariamente indisponível. Tente novamente.";
    default:
      return "Não foi possível concluir a operação. Tente novamente mais tarde.";
  }
}

export interface BackendFetchOptions {
  /**
   * Timeout por tentativa, em ms (padrão 10_000). Sem ele, um backend
   * travado pendurava a renderização da página indefinidamente: o
   * `fetch` do servidor não tem timeout padrão.
   */
  timeoutMs?: number;
  /**
   * Retentativas em GET/HEAD após erro de rede ou 5xx/429 (padrão 2,
   * backoff 300 ms → 800 ms, honrando Retry-After até 3 s). Só métodos
   * idempotentes retentam: POST /clinics NÃO é idempotente (retentar
   * criaria clínica duplicada), então escritas nunca retentam.
   */
  retries?: number;
}

const DEFAULT_TIMEOUT_MS = 10_000;
const DEFAULT_RETRIES = 2;
const RETRY_DELAYS_MS = [300, 800];

/** Atraso antes da próxima tentativa; 429 honra Retry-After (teto 3 s). */
function retryDelayMs(res: Response | null, attempt: number): number {
  if (res?.status === 429) {
    const retryAfter = Number(res.headers.get("Retry-After"));
    if (Number.isFinite(retryAfter) && retryAfter > 0) {
      return Math.min(retryAfter * 1000, 3000);
    }
  }
  return RETRY_DELAYS_MS[Math.min(attempt, RETRY_DELAYS_MS.length - 1)];
}

function isIdempotent(method: string): boolean {
  return method === "GET" || method === "HEAD";
}

/**
 * Espera entre tentativas, abortável pelo signal do chamador: sem
 * isso, cancelar durante o backoff (até 3 s com Retry-After) só
 * surtia efeito na tentativa seguinte.
 */
function sleep(ms: number, signal?: AbortSignal | null): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new Error("aborted"));
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(new Error("aborted"));
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

export async function backendFetch(
  path: string,
  accessToken: string,
  init: RequestInit = {},
  opts: BackendFetchOptions = {},
): Promise<Response> {
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${accessToken}`);
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const method = (init.method ?? "GET").toUpperCase();
  const timeoutMs = opts.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const maxRetries = isIdempotent(method)
    ? (opts.retries ?? DEFAULT_RETRIES)
    : 0;

  let attempt = 0;
  for (;;) {
    // Timeout por tentativa. Se o chamador já passou um signal,
    // combina os dois (AbortSignal.any); sem ele, usa só o timeout.
    const timeoutSignal = AbortSignal.timeout(timeoutMs);
    const signal = init.signal
      ? AbortSignal.any([init.signal, timeoutSignal])
      : timeoutSignal;
    let res: Response | null = null;
    try {
      res = await fetch(`${backendBaseUrl()}${path}`, {
        ...init,
        headers,
        signal,
      });
    } catch (err) {
      // Erro de rede / timeout / backend fora do ar: retenta GET.
      // Abort pelo signal do chamador NÃO retenta (foi pedido).
      if (init.signal?.aborted || attempt >= maxRetries) throw err;
      await sleep(retryDelayMs(null, attempt), init.signal);
      attempt += 1;
      continue;
    }
    if (
      (res.status >= 500 || res.status === 429) &&
      attempt < maxRetries
    ) {
      // Descarta o corpo da tentativa falha antes de retentar (não
      // segura a conexão até o GC).
      await res.body?.cancel().catch(() => undefined);
      await sleep(retryDelayMs(res, attempt), init.signal);
      attempt += 1;
      continue;
    }
    return res;
  }
}
