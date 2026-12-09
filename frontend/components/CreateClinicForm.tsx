"use client";

import { useActionState } from "react";
import { createClinic } from "@/app/clinics/new/actions";

/**
 * Formulário de criação da 1ª clínica — Parte 2.
 *
 * Envia para a Server Action createClinic, que chama POST /clinics do
 * backend com o access_token da sessão. O frontend NUNCA envia CPF
 * (não há campo de CPF aqui nem em nenhuma tela clínica).
 */
export default function CreateClinicForm() {
  const [state, formAction, pending] = useActionState(createClinic, null);

  return (
    <form
      action={formAction}
      className="flex w-full flex-col gap-5"
    >
      <label className="flex flex-col gap-2 text-sm">
        <span className="hud-label">Nome da clínica *</span>
        <input
          type="text"
          name="name"
          required
          maxLength={200}
          className="field"
          placeholder="Clínica Exemplo"
          autoComplete="organization"
        />
      </label>

      <label className="flex flex-col gap-2 text-sm">
        <span className="hud-label">CNPJ (opcional)</span>
        <input
          type="text"
          name="cnpj"
          inputMode="numeric"
          maxLength={18}
          className="field"
          placeholder="00.000.000/0001-00"
        />
      </label>

      <label className="flex flex-col gap-2 text-sm">
        <span className="hud-label">CRO do responsável (opcional)</span>
        <input
          type="text"
          name="cro_responsavel"
          maxLength={100}
          className="field"
          placeholder="CRO-SP 12345"
        />
      </label>

      <label className="flex flex-col gap-2 text-sm">
        <span className="hud-label">Especialidade</span>
        <select
          name="specialty_mode"
          defaultValue="both"
          className="field"
        >
          <option value="odonto">Odontologia</option>
          <option value="hof">Harmonização Orofacial</option>
          <option value="both">Odontologia + Harmonização Orofacial</option>
        </select>
      </label>

      {state?.error && (
        <p role="alert" className="alert-error">
          {state.error}
        </p>
      )}

      <button
        type="submit"
        disabled={pending}
        className="btn-primary w-full"
      >
        {pending ? "Criando clínica..." : "Criar clínica"}
      </button>
    </form>
  );
}
