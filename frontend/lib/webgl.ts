/**
 * Suporte a WebGL (auditoria frontend 06/12/2026): sem WebGL o
 * Canvas do react-three-fiber lançava na criação do renderer e o
 * error boundary derrubava a página inteira (home/voz/documentos).
 * Quem usa o Canvas confere antes e mostra um fallback textual —
 * a voz e os documentos continuam utilizáveis sem o 3D.
 */

let cached: boolean | null = null;

export function isWebGlAvailable(): boolean {
  if (cached !== null) return cached;
  try {
    const canvas = document.createElement("canvas");
    const context =
      canvas.getContext("webgl2") ?? canvas.getContext("webgl");
    cached = context !== null;
    // Libera o contexto de teste (limite de contextos por página).
    context
      ?.getExtension("WEBGL_lose_context")
      ?.loseContext();
  } catch {
    cached = false;
  }
  return cached;
}
