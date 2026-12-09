/**
 * Banner de assinatura das telas de clínica (Server Component).
 *
 * Recebe o status já buscado no servidor (ou null = não renderiza:
 * falha ao buscar nunca quebra a página). Quando mostrar e o texto
 * são lógica pura de lib/subscription.ts (subscriptionBanner):
 * teste/ativa só nos últimos 7 dias (aviso âmbar), carência sempre
 * (aviso forte), suspensa sempre (somente leitura + como reativar,
 * com o contato de suporte quando presente).
 */

import {
  subscriptionBanner,
  type SubscriptionStatus,
} from "@/lib/subscription";

export default function SubscriptionBanner({
  status,
}: {
  status: SubscriptionStatus | null;
}) {
  const banner = subscriptionBanner(status);
  if (!banner) return null;

  return (
    <div
      role={banner.tone === "error" ? "alert" : "status"}
      className={banner.tone === "error" ? "alert-error" : "alert-warn"}
    >
      {/* h2: leitor de tela navegando por títulos encontra o aviso
          (a classe mantém o visual HUD de antes). */}
      <h2 className="hud-label flex items-center gap-2.5">
        <span
          aria-hidden="true"
          className={`status-dot ${
            banner.tone === "error" ? "status-dot--danger" : "status-dot--warn"
          }`}
        />
        {banner.label}
      </h2>
      <p className="mt-2 leading-relaxed">{banner.message}</p>
    </div>
  );
}
