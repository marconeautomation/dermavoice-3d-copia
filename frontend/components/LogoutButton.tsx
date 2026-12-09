"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { signOutEverywhere } from "@/lib/client-session";

/**
 * Botão "Sair" da área clínica (auditoria frontend 06/12/2026: só a
 * home tinha logout — e ele não apagava o cookie HttpOnly, então a
 * sessão continuava viva no servidor). Usa signOutEverywhere()
 * (DELETE /api/session + signOut do browser client) e só navega para
 * /login se o servidor confirmou; em falha, mostra o erro em vez de
 * fingir que saiu.
 */
export default function LogoutButton() {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleLogout() {
    if (busy) return;
    setBusy(true);
    setError(null);
    const ok = await signOutEverywhere();
    if (!ok) {
      setBusy(false);
      setError("Não foi possível sair agora. Tente novamente.");
      return;
    }
    router.replace("/login");
    router.refresh();
  }

  return (
    <span className="inline-flex items-center gap-3">
      {error && (
        <span role="alert" className="text-sm text-danger">
          {error}
        </span>
      )}
      <button
        type="button"
        onClick={() => void handleLogout()}
        disabled={busy}
        className="btn-ghost"
      >
        {busy ? "Saindo..." : "Sair"}
      </button>
    </span>
  );
}
