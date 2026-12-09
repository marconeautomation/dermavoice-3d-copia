"use client";

import { useEffect, useRef, useState } from "react";
import { Canvas, useFrame } from "@react-three/fiber";
import type { Group } from "three";
import { isWebGlAvailable } from "@/lib/webgl";

/**
 * Placeholder 3D da Parte 1.
 *
 * Os modelos .glb finais (face_anatomy.glb, dental_arch.glb) ainda não
 * existem. Este componente desenha uma forma simples com @react-three/fiber
 * e NÃO depende de nenhum arquivo .glb, então nunca quebra por arquivo
 * ausente. Carregado com dynamic import + ssr:false na page.tsx.
 */
function RotatingAssembly() {
  const groupRef = useRef<Group>(null);
  const ringRef = useRef<Group>(null);

  useFrame((_, delta) => {
    if (groupRef.current) {
      groupRef.current.rotation.y += delta * 0.35;
      groupRef.current.rotation.x =
        Math.sin(groupRef.current.rotation.y * 0.6) * 0.22;
    }
    if (ringRef.current) {
      ringRef.current.rotation.z += delta * 0.18;
      ringRef.current.rotation.x += delta * 0.07;
    }
  });

  return (
    <group>
      <group ref={groupRef}>
        {/* Núcleo anatômico ilustrativo: malha fina + volume sutil. */}
        <mesh>
          <icosahedronGeometry args={[1.25, 2]} />
          <meshStandardMaterial
            color="#12303a"
            roughness={0.35}
            metalness={0.1}
            flatShading
          />
        </mesh>
        <mesh scale={1.015}>
          <icosahedronGeometry args={[1.25, 2]} />
          <meshBasicMaterial color="#2ee6c8" wireframe transparent opacity={0.28} />
        </mesh>
        <mesh scale={0.55}>
          <icosahedronGeometry args={[1.25, 1]} />
          <meshBasicMaterial color="#2ee6c8" wireframe transparent opacity={0.5} />
        </mesh>
      </group>
      {/* Anéis de instrumento ao redor do modelo. */}
      <group ref={ringRef}>
        <mesh rotation={[Math.PI / 2.4, 0, 0]}>
          <torusGeometry args={[1.95, 0.012, 8, 128]} />
          <meshBasicMaterial color="#14957e" transparent opacity={0.85} />
        </mesh>
        <mesh rotation={[Math.PI / 1.7, 0.5, 0]}>
          <torusGeometry args={[2.15, 0.008, 8, 128]} />
          <meshBasicMaterial color="#e8b34b" transparent opacity={0.45} />
        </mesh>
      </group>
    </group>
  );
}

export default function ModelPlaceholder() {
  // Pausa o loop de renderização fora da viewport: o Canvas com
  // frameloop="always" renderiza a 60 fps para sempre, mesmo com a home
  // rolada para baixo ou o cubo fora da tela (custo de GPU/bateria à
  // toa num placeholder). Com frameloop="never" o loop do fiber para
  // por completo (cancela o requestAnimationFrame quando não há frames
  // pendentes) e volta quando a prop volta a "always" — a troca de prop
  // é reativa no fiber 9 (setFrameloop + subscribe → invalidate).
  // O canvas é decorativo: aria-hidden, o <p> abaixo já o descreve.
  const containerRef = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(true);
  const [webGl] = useState(isWebGlAvailable);
  const [reducedMotion, setReducedMotion] = useState(false);

  useEffect(() => {
    const query = window.matchMedia("(prefers-reduced-motion: reduce)");
    setReducedMotion(query.matches);
    const onChange = (event: MediaQueryListEvent) =>
      setReducedMotion(event.matches);
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, []);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(
      ([entry]) => setVisible(entry.isIntersecting),
      { threshold: 0 },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  return (
    <div
      ref={containerRef}
      className="panel corners flex h-[26rem] w-full flex-col overflow-hidden"
    >
      <div aria-hidden="true" className="min-h-0 flex-1">
        {!webGl ? (
          <div className="flex h-full items-center justify-center px-6 text-center font-mono text-xs tracking-[0.14em] text-fog uppercase">
            WebGL indisponível neste navegador
          </div>
        ) : (
        <Canvas
          camera={{ position: [0, 0, 5.4] }}
          // Gargalo (auditoria de gargalos, 05/12/2026): sem teto, o
          // Canvas renderizava em devicePixelRatio cheio (até 3x em
          // telas hidpi = 9x pixels) para um cubo simples. [1, 2] corta
          // o custo de fill rate sem diferença visível.
          dpr={[1, 2]}
          frameloop={visible && !reducedMotion ? "always" : "demand"}
        >
          <color attach="background" args={["#070e14"]} />
          <ambientLight intensity={0.7} />
          <directionalLight position={[5, 5, 5]} intensity={1.2} />
          <pointLight position={[-4, -2, 3]} intensity={12} color="#2ee6c8" />
          <RotatingAssembly />
        </Canvas>
        )}
      </div>
      <p className="border-t border-line px-4 py-3 text-center font-mono text-[11px] tracking-[0.14em] text-fog">
        MODELO ILUSTRATIVO — ARQUIVOS .GLB EM PUBLIC/MODELS
      </p>
    </div>
  );
}
