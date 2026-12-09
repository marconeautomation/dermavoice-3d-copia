import type { Metadata, Viewport } from "next";
import "./globals.css";

// CSP com nonce (05/12/2026): o nonce é gerado por requisição no
// middleware, então as páginas precisam ser renderizadas por
// requisição — página estática (pré-renderizada no build) não recebe
// o nonce nos scripts inline e o CSP bloquearia a hidratação. Vale
// para todas as rotas, por herança deste layout raiz.
export const dynamic = "force-dynamic";

export const viewport: Viewport = {
  themeColor: "#05090d",
};

export const metadata: Metadata = {
  title: "DermaVoice 3D/4D",
  description:
    "Copiloto clínico por voz com visualização anatômica 3D/4D para Odontologia e Harmonização Orofacial.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="pt-BR">
      <body className="min-h-screen">{children}</body>
    </html>
  );
}
