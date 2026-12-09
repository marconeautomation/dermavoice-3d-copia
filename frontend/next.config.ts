import type { NextConfig } from "next";

// Auditoria de segurança (05/12/2026): headers de segurança em todas
// as rotas. O CSP NÃO vive aqui: ele é gerado por requisição no
// middleware (frontend/middleware.ts) com nonce criptográfico, porque
// o Next.js 15 emite scripts inline (payload RSC) que `script-src
// 'self'` puro faria o navegador bloquear. Manter o CSP num só lugar
// evita dois headers Content-Security-Policy conflitantes (o navegador
// aplicaria o mais restritivo dos dois).
const securityHeaders = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  {
    key: "Referrer-Policy",
    value: "strict-origin-when-cross-origin",
  },
  { key: "X-Frame-Options", value: "DENY" },
  // Auditoria frontend (06/12/2026): microfone só para a própria
  // origem (voz ao vivo); câmera/geolocalização desligadas. COOP
  // isola a janela sem quebrar um futuro popup de OAuth.
  {
    key: "Permissions-Policy",
    value: "camera=(), geolocation=(), microphone=(self)",
  },
  {
    key: "Cross-Origin-Opener-Policy",
    value: "same-origin-allow-popups",
  },
  // HSTS só em produção: em dev (http://localhost) o header é
  // ignorado pelos navegadores, mas num host de dev com HTTPS
  // autoassinado ele fixaria o domínio em HTTPS por 1 ano.
  ...(process.env.NODE_ENV === "production"
    ? [
        {
          key: "Strict-Transport-Security",
          value: "max-age=31536000; includeSubDomains",
        },
      ]
    : []),
];

const nextConfig: NextConfig = {
  poweredByHeader: false,
  async headers() {
    return [
      {
        source: "/:path*",
        headers: securityHeaders,
      },
    ];
  },
};

export default nextConfig;
