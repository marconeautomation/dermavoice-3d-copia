"use server";

import { redirect } from "next/navigation";
import { createSupabaseServerClient } from "@/lib/supabase/server";
import { backendFetch, backendErrorMessage, readErrorDetail } from "@/lib/backend";
import type { SpecialtyMode } from "@/types/dermavoice";

export type CreateClinicState = { error: string | null } | null;

/**
 * Cria uma clínica via POST /clinics do backend — Parte 2.
 *
 * O access_token vem da sessão Supabase no SERVIDOR (cookies) e vai no
 * header `Authorization: Bearer <token>`; o token nunca passa pelo
 * JavaScript do navegador além da sessão que já existe lá. O backend
 * valida o token, cria a clínica e insere o criador como owner
 * (bootstrap seguro, v1.6: clinics.created_by + trigger).
 *
 * Em sucesso, redireciona para /clinics. Em erro, devolve mensagem fixa
 * em pt-BR por status (lib/backend.ts `backendErrorMessage`); o detalhe
 * cru do FastAPI vai só para o log do servidor, nunca para a tela
 * (auditoria de segurança, 05/12/2026).
 *
 * Validação no SERVIDOR (não só `maxLength` no formulário): nome
 * aparado, não vazio, ≤ 200 caracteres; CNPJ ≤ 18; CRO responsável
 * ≤ 100; `specialty_mode` no enum. Violação → mensagem fixa de 400.
 */
export async function createClinic(
  _prevState: CreateClinicState,
  formData: FormData,
): Promise<CreateClinicState> {
  const name = String(formData.get("name") ?? "").trim();
  const cnpj = String(formData.get("cnpj") ?? "").trim();
  const croResponsavel = String(formData.get("cro_responsavel") ?? "").trim();
  const specialtyMode = String(
    formData.get("specialty_mode") ?? "both",
  ) as SpecialtyMode;

  // Validação no servidor (auditoria de segurança, 05/12/2026): o
  // formulário limita com maxLength, mas o limite tem que valer também
  // aqui — o cliente pode ser contornado. Qualquer violação devolve a
  // mensagem fixa de 400, sem expor o motivo exato.
  if (!name || name.length > 200) {
    return { error: backendErrorMessage(400) };
  }
  if (cnpj.length > 18) {
    return { error: backendErrorMessage(400) };
  }
  if (croResponsavel.length > 100) {
    return { error: backendErrorMessage(400) };
  }
  if (!["odonto", "hof", "both"].includes(specialtyMode)) {
    return { error: backendErrorMessage(400) };
  }

  let supabase;
  try {
    supabase = await createSupabaseServerClient();
  } catch {
    return {
      error:
        "O Supabase não está configurado. Copie .env.local.example para .env.local e preencha as chaves.",
    };
  }

  const {
    data: { session },
  } = await supabase.auth.getSession();
  if (!session?.access_token) {
    return {
      error: "Sua sessão expirou. Entre novamente para criar a clínica.",
    };
  }

  let res: Response;
  try {
    res = await backendFetch("/clinics", session.access_token, {
      method: "POST",
      body: JSON.stringify({
        name,
        cnpj: cnpj || undefined,
        cro_responsavel: croResponsavel || undefined,
        specialty_mode: specialtyMode,
      }),
    });
  } catch {
    return {
      error:
        "Não foi possível falar com o backend. Verifique se ele está no ar e tente novamente.",
    };
  }

  if (res.ok) {
    redirect("/clinics");
  }

  // Auditoria de segurança (05/12/2026): o detalhe cru do backend vai
  // só para o log do servidor; na tela aparece apenas a mensagem fixa
  // por status (backendErrorMessage). 409 tem DUAS causas no backend
  // (routers/clinics.py): CNPJ duplicado e quota de 5 clínicas (M8) —
  // e uma mensagem única de 409 estava errada para uma das causas.
  // O detalhe — lido só no servidor — escolhe entre as duas mensagens
  // FIXAS; o texto cru nunca vai à tela. Sem o marcador de quota, o
  // 409 daqui é CNPJ duplicado.
  const detail = await readErrorDetail(res);
  if (detail) {
    console.error(`POST /clinics falhou (${res.status}): ${detail}`);
  }
  if (res.status === 409 && detail?.includes("limite de 5 clínicas")) {
    return {
      error: "Você atingiu o limite de 5 clínicas por usuário.",
    };
  }
  if (res.status === 409) {
    return { error: "Já existe uma clínica com este CNPJ." };
  }
  return { error: backendErrorMessage(res.status) };
}
