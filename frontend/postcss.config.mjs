// Tailwind CSS v4: sem este arquivo o PostCSS não processa o
// `@import "tailwindcss"` do globals.css e NENHUMA utilidade é
// gerada — build/lint passam, mas a UI renderiza sem estilo
// (bug real encontrado em 06/12/2026). Não remover.
const postcssConfig = {
  plugins: {
    "@tailwindcss/postcss": {},
  },
};

export default postcssConfig;
