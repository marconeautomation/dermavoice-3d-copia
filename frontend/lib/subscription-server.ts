/**
 * Status da assinatura no SERVIDOR (Server Components das telas de
 * clínica) — mesmo padrão de lib/clinics-server.ts.
 *
 * Falha aqui NUNCA quebra a página: qualquer erro (rede, 4xx/5xx,
 * resposta malformada) devolve null, o banner some e readOnly fica
 * false. A proteção real continua no backend, que recusa escrita de
 * clínica suspensa com 402 mesmo sem banner.
 *
 * Só importar de Server Components/Server Actions (usa o
 * access_token da sessão no servidor).
 */

import { backendFetch } from "@/lib/backend";
import {
  parseSubscriptionStatus,
  type SubscriptionStatus,
} from "@/lib/subscription";

export async function fetchSubscriptionStatus(
  clinicId: string,
  accessToken: string,
): Promise<SubscriptionStatus | null> {
  try {
    const res = await backendFetch(
      `/clinics/${encodeURIComponent(clinicId)}/subscription`,
      accessToken,
      { method: "GET", cache: "no-store" },
    );
    if (!res.ok) return null;
    const status = parseSubscriptionStatus(
      await res.json().catch(() => null),
    );
    // Status de outra clínica nunca vira banner/readOnly desta
    // (resposta trocada/cacheada não vaza estado entre clínicas).
    return status?.clinic_id === clinicId ? status : null;
  } catch {
    return null;
  }
}
