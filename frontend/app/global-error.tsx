"use client";

/**
 * Boundary de erro do layout raiz (erros que o app/error.tsx não
 * alcança, ex.: falha no próprio RootLayout).
 *
 * Substitui o layout inteiro, por isso precisa do próprio <html> e
 * <body> — e usa estilos inline, pois o globals.css do layout pode
 * não ter carregado. Mensagem fixa; o detalhe do erro nunca vai à tela.
 */
export default function GlobalError({
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  return (
    <html lang="pt-BR">
      <body
        style={{
          margin: 0,
          fontFamily: "'Segoe UI', system-ui, sans-serif",
          background: "#05090d",
          color: "#e9f2f5",
        }}
      >
        <main
          style={{
            minHeight: "100vh",
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            justifyContent: "center",
            gap: "1.5rem",
            padding: "2rem",
            textAlign: "center",
          }}
        >
          <h1 style={{ fontSize: "1.875rem", margin: 0 }}>Algo deu errado</h1>
          <p style={{ maxWidth: "36rem", color: "#8ba3b1" }}>
            Não foi possível carregar o DermaVoice. Tente novamente.
          </p>
          <button
            type="button"
            onClick={() => reset()}
            style={{
              borderRadius: "3px",
              background: "#2ee6c8",
              color: "#03211b",
              fontWeight: 600,
              padding: "0.5rem 1rem",
              fontSize: "0.875rem",
              border: "none",
              cursor: "pointer",
            }}
          >
            Tentar novamente
          </button>
        </main>
      </body>
    </html>
  );
}
