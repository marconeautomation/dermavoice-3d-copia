/**
 * Listagem de clínicas no SERVIDOR (Server Components) — auditoria
 * frontend 06/12/2026.
 *
 * Antes, /clinics buscava só a 1ª página (limit padrão 50) e exibia
 * `clinics.length` como total, e voz/documentos buscavam limit=200
 * assumindo a quota de 5 clínicas — mas a quota é de clínicas
 * CRIADAS; um usuário pode ser membro de mais de 200 clínicas e a
 * procurada caía fora da página, virando 404 falso. Este helper
 * pagina de 200 em 200 até esgotar (teto de segurança de 2.000) e é
 * o único caminho das três páginas.
 *
 * Só importar de Server Components/Server Actions (usa o
 * access_token da sessão no servidor).
 */

import { backendFetch } from "@/lib/backend";
import type { Clinic } from "@/types/dermavoice";

export type ClinicsResult =
  | { ok: true; clinics: Clinic[] }
  | { ok: false; unauthorized: boolean };

const PAGE_SIZE = 200;
const MAX_CLINICS = 2000;

function parseClinicsPage(data: unknown): Clinic[] | null {
  if (Array.isArray(data)) return data as Clinic[];
  if (typeof data === "object" && data !== null && "clinics" in data) {
    const list = (data as { clinics: unknown }).clinics;
    if (Array.isArray(list)) return list as Clinic[];
  }
  return null;
}

export async function listAllClinicsViaBackend(
  accessToken: string,
): Promise<ClinicsResult> {
  const clinics: Clinic[] = [];
  try {
    for (let offset = 0; offset < MAX_CLINICS; offset += PAGE_SIZE) {
      const res = await backendFetch(
        `/clinics?limit=${PAGE_SIZE}&offset=${offset}`,
        accessToken,
        { method: "GET", cache: "no-store" },
      );
      if (res.status === 401) return { ok: false, unauthorized: true };
      if (!res.ok) return { ok: false, unauthorized: false };
      const page = parseClinicsPage(await res.json());
      if (page === null) return { ok: false, unauthorized: false };
      clinics.push(...page);
      if (page.length < PAGE_SIZE) break;
    }
    return { ok: true, clinics };
  } catch {
    return { ok: false, unauthorized: false };
  }
}

/** Busca a clínica pelo id sem depender da caixa do UUID na URL. */
export function findClinicById(
  clinics: Clinic[],
  clinicId: string,
): Clinic | undefined {
  const wanted = clinicId.toLowerCase();
  return clinics.find((clinic) => clinic.id.toLowerCase() === wanted);
}
