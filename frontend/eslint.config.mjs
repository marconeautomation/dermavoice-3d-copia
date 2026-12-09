import { FlatCompat } from "@eslint/eslintrc";
import { dirname } from "path";
import { fileURLToPath } from "url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);

const compat = new FlatCompat({
  baseDirectory: __dirname,
});

// eslint-config-next 15.5.x ainda é um config legado (eslintrc), não um
// flat config — por isso o padrão defineConfig + spread da documentação do
// Next 16 não funciona aqui. O FlatCompat (padrão documentado para o
// Next 15) converte os extends legados "next/core-web-vitals" e
// "next/typescript" para o formato flat do ESLint 9.
const eslintConfig = [
  ...compat.extends("next/core-web-vitals", "next/typescript"),
  {
    ignores: [".next/**", "out/**", "build/**", "next-env.d.ts"],
  },
];

export default eslintConfig;
