"use client";

/**
 * Viewer 3D da voz ao vivo (Parte 3) — @react-three/fiber + three,
 * SEM drei (removido do projeto em 06/12/2026).
 *
 * Modelos: tenta /models/face_anatomy.glb e /models/dental_arch.glb
 * (HEAD + GLTFLoader com onError). Arquivo ausente/ilegível NÃO quebra
 * a tela: cai para um placeholder anatômico próprio (rosto/arcada com
 * formas simples). Com os dois .glb presentes, há seletor rosto/arcada.
 *
 * Comandos de voz aplicados via `state` (lib/voice.ts):
 * - rotate_model: azimuth/elevation/zoom com interpolação suave.
 * - highlight_structure: no .glb, destaca por emissive os nós/materiais
 *   cujo nome contém o structure_id/label; sem correspondência (ou no
 *   fallback), anel colorido + legenda. clear_highlight desfaz.
 * - set_expression: morph targets por nomes prováveis (smile, frown,
 *   open_mouth/jawOpen, closed_eyes/eyeBlink, speaking...) com reset
 *   dos demais; no fallback, muda boca/olhos/sobrancelhas; sem morph
 *   correspondente, fica a legenda.
 * - set_timeline_day: legenda sempre; no .glb, morph
 *   timeline/healing/progress (influência dia/30, teto 1) ou, sem esse
 *   morph, scrub simples da 1ª animação na mesma proporção.
 * - Marcadores da sessão: esferas nas posições salvas (coordenadas do
 *   modelo) + legenda com os rótulos.
 *
 * Modelo importado da clínica (STL/PLY/GLB/OBJ já baixado, bytes em
 * memória): parse com os loaders de three/addons, centralização/
 * escala automáticas e material clínico quando o arquivo não traz
 * material/textura. STL/PLY/OBJ sem normais suaves ganham sombra
 * suave (fusão de vértices duplicados + computeVertexNormals;
 * cores de vértice preservadas) — sem isso a malha decimada de
 * scanner renderizava granulada, triângulo a triângulo. GLB nunca
 * é fundido/recalculado (materiais/morph targets intactos). A
 * alternância Rosto/Arcada/modelo importado fica sempre visível;
 * clicar em Rosto/Arcada limpa o importado.
 *
 * Manipulação: OrbitControls manual (sem drei) — arrastar gira,
 * roda/pinça aproxima, toque funciona — coexistindo com os comandos
 * de voz (o Stage continua aplicando azimuth/elevation/zoom do
 * estado sobre o modelo; a câmera é do usuário). Barra de vistas
 * (Frente/Lateral/Superior/Inferior/Recentrar + zoom −/+) ajusta a
 * câmera; Recentrar também limpa o destaque via onRecenter (quem usa
 * decide — na voz, limpa só o highlight, sem mexer no resto do
 * estado). WebXR: botão "Entrar em VR/AR" só aparece quando
 * navigator.xr suporta immersive-ar (preferido) ou immersive-vr;
 * é visualização imersiva, sem promessa de navegação cirúrgica.
 *
 * Carregado com dynamic ssr:false por quem usa (Canvas é browser-only).
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Canvas, invalidate, useFrame, useThree } from "@react-three/fiber";
import {
  AnimationMixer,
  Box3,
  BufferAttribute,
  BufferGeometry,
  Color,
  Group,
  MathUtils,
  Mesh,
  MeshStandardMaterial,
  Vector3,
  type Material,
  type Object3D,
  type WebGLRenderer,
} from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { GLTFLoader, type GLTF } from "three/addons/loaders/GLTFLoader.js";
import { OBJLoader } from "three/addons/loaders/OBJLoader.js";
import { PLYLoader } from "three/addons/loaders/PLYLoader.js";
import { STLLoader } from "three/addons/loaders/STLLoader.js";
import { mergeVertices } from "three/addons/utils/BufferGeometryUtils.js";
import {
  expressionLabel,
  safeColor,
  type ViewerState,
} from "@/lib/voice";
import {
  modelFormatLabel,
  modelKindLabel,
  type ImportedModel,
} from "@/lib/models";
import { isWebGlAvailable } from "@/lib/webgl";
import type {
  ExpressionState,
  Marker3D,
  SpecialtyMode,
} from "@/types/dermavoice";

export type ModelKind = "face" | "dental";

const MODEL_URLS: Record<ModelKind, string> = {
  face: "/models/face_anatomy.glb",
  dental: "/models/dental_arch.glb",
};

const MODEL_LABELS: Record<ModelKind, string> = {
  face: "Rosto",
  dental: "Arcada dentária",
};

/** Normaliza nome p/ comparação: minúsculas, sem acento nem separadores. */
function normalizeName(value: string): string {
  return value
    .normalize("NFD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]/g, "");
}

function disposeObject(root: Object3D) {
  root.traverse((node) => {
    const mesh = node as Mesh;
    if (mesh.geometry) mesh.geometry.dispose();
    const material = mesh.material as Material | Material[] | undefined;
    const materials = Array.isArray(material)
      ? material
      : material
        ? [material]
        : [];
    materials.forEach((m) => {
      // Texturas do .glb também ocupam GPU: sem dispose, trocar de
      // modelo vazava as texturas do anterior.
      Object.values(m).forEach((value) => {
        if (
          typeof value === "object" &&
          value !== null &&
          "isTexture" in value &&
          (value as { isTexture?: unknown }).isTexture === true
        ) {
          (value as { dispose: () => void }).dispose();
        }
      });
      m.dispose();
    });
  });
}

/** Anel de destaque pulsante (overlay quando não há nó p/ emissive). */
function HighlightRing({
  position,
  radius,
  color,
}: {
  position: [number, number, number];
  radius: number;
  color: string;
}) {
  const ref = useRef<Mesh>(null);
  const pulseTimerRef = useRef<number | null>(null);
  const [reducedMotion] = useState(
    () =>
      typeof window !== "undefined" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches,
  );
  useEffect(
    () => () => {
      if (pulseTimerRef.current !== null) {
        window.clearTimeout(pulseTimerRef.current);
      }
    },
    [],
  );
  useFrame(({ clock }) => {
    if (!ref.current || reducedMotion) return;
    const pulse = 1 + Math.sin(clock.elapsedTime * 3) * 0.05;
    ref.current.scale.setScalar(pulse);
    // Frameloop on-demand: o pulso pede o próximo frame enquanto o
    // anel estiver visível (sem anel, o viewer fica parado) — mas
    // a ~12 fps, não 60: renderizar a malha densa de scanner a
    // 60 fps só p/ pulsar o anel queimava GPU/bateria à toa. Com
    // prefers-reduced-motion o anel fica estático e nada invalida.
    if (pulseTimerRef.current === null) {
      pulseTimerRef.current = window.setTimeout(() => {
        pulseTimerRef.current = null;
        invalidate();
      }, 80);
    }
  });
  return (
    <mesh ref={ref} position={position}>
      <torusGeometry args={[radius, Math.max(0.015, radius * 0.06), 12, 48]} />
      <meshBasicMaterial color={color} transparent opacity={0.95} />
    </mesh>
  );
}

function Markers({
  markers,
  radius,
}: {
  markers: Marker3D[];
  radius: number;
}) {
  return (
    <>
      {markers.slice(0, 200).map((marker) => (
        <mesh key={marker.id} position={marker.position}>
          <sphereGeometry args={[radius, 16, 16]} />
          <meshStandardMaterial
            color={safeColor(marker.color, "#2ee6c8")}
            emissive={safeColor(marker.color, "#0ea5e9")}
            emissiveIntensity={0.35}
          />
        </mesh>
      ))}
    </>
  );
}

/** Grupo que aplica rotação/zoom do estado com interpolação suave. */
function Stage({
  state,
  children,
}: {
  state: ViewerState;
  children: React.ReactNode;
}) {
  const ref = useRef<Group>(null);
  // Comando de voz novo (ou troca de modelo) acorda o frameloop
  // on-demand; o useFrame abaixo mantém os frames até assentar.
  useEffect(() => {
    invalidate();
  }, [state.azimuthDeg, state.elevationDeg, state.zoom]);
  useFrame((_, delta) => {
    const group = ref.current;
    if (!group) return;
    group.rotation.order = "YXZ";
    // Delta grampeado: voltar de aba oculta/frameloop parado com
    // delta de segundos fazia o damp saltar direto ao alvo.
    const step = Math.min(delta, 0.05);
    const targetY = MathUtils.degToRad(state.azimuthDeg);
    const targetX = MathUtils.degToRad(state.elevationDeg);
    group.rotation.y = MathUtils.damp(group.rotation.y, targetY, 8, step);
    group.rotation.x = MathUtils.damp(group.rotation.x, targetX, 8, step);
    const scale = MathUtils.damp(group.scale.x, state.zoom, 8, step);
    group.scale.setScalar(scale);
    // Ainda interpolando: pede o próximo frame. Assentado, para —
    // mesh densa de scanner não renderiza 60 fps à toa em repouso.
    if (
      Math.abs(group.rotation.y - targetY) > 0.0005 ||
      Math.abs(group.rotation.x - targetX) > 0.0005 ||
      Math.abs(scale - state.zoom) > 0.0005
    ) {
      invalidate();
    }
  });
  return <group ref={ref}>{children}</group>;
}

// ---------------------------------------------------------------------------
// Modelo .glb
// ---------------------------------------------------------------------------

const EXPRESSION_MORPHS: Record<ExpressionState, readonly string[]> = {
  neutral: ["neutral"],
  smile: ["smile", "happy", "mouthsmile"],
  frown: ["frown", "sad", "mouthfrown", "browdown"],
  open_mouth: ["openmouth", "mouthopen", "jawopen", "open"],
  closed_eyes: ["closedeyes", "eyesclosed", "eyeblink", "blink"],
  speaking: ["speaking", "talk", "jawopen", "mouthopen"],
};

const TIMELINE_MORPHS: readonly string[] = [
  "timeline",
  "healing",
  "progress",
  "recovery",
];

interface LoadedScene {
  scene: Group;
  animations: GLTF["animations"];
  /** Deslocamento p/ centrar o modelo na origem. */
  center: Vector3;
  /** Escala p/ caber em ~2,2 unidades. */
  scale: number;
}

/**
 * Prepara uma cena carregada (.glb da clínica ou modelo importado):
 * clona materiais (destaque por emissive não vaza p/ nós que
 * compartilham material) e calcula centro/escala automáticos.
 * Lança se a cena não tem geometria aproveitável.
 */
function prepareScene(
  scene: Group,
  animations: GLTF["animations"],
): LoadedScene {
  scene.traverse((node) => {
    const mesh = node as Mesh;
    if (mesh.isMesh) {
      mesh.material = Array.isArray(mesh.material)
        ? mesh.material.map((m) => m.clone())
        : mesh.material.clone();
    }
  });
  const box = new Box3().setFromObject(scene);
  const size = box.getSize(new Vector3());
  const center = box.getCenter(new Vector3());
  const maxDim = Math.max(size.x, size.y, size.z);
  if (
    box.isEmpty() ||
    !Number.isFinite(maxDim) ||
    maxDim <= 0 ||
    ![center.x, center.y, center.z].every(Number.isFinite)
  ) {
    throw new Error("modelo sem geometria aproveitável");
  }
  return { scene, animations, center, scale: 2.2 / maxDim };
}

/**
 * Cena carregada + comandos de voz: destaque por emissive em
 * nós/materiais com nome correspondente (sem correspondência, quem
 * chama mostra anel + legenda), expressão/timeline por morph targets
 * (ou scrub da 1ª animação) e marcadores da sessão. Quem cria a cena
 * é dono do dispose (GlbModel/ImportedModelView).
 */
function LoadedSceneModel({
  model,
  state,
  markers,
  onHighlightMatch,
  highlightByName = true,
}: {
  model: LoadedScene;
  state: ViewerState;
  markers: Marker3D[];
  onHighlightMatch: (matched: boolean) => void;
  /**
   * false nos formatos sem cena nomeada (STL/PLY/OBJ importados):
   * destaque é anel + legenda, nunca emissive pelo nome do arquivo.
   */
  highlightByName?: boolean;
}) {
  const mixerRef = useRef<AnimationMixer | null>(null);

  useEffect(() => {
    return () => {
      if (mixerRef.current) {
        mixerRef.current.stopAllAction();
        // Solta os bindings do mixer com a cena que vai ser liberada.
        mixerRef.current.uncacheRoot(model.scene);
        mixerRef.current = null;
      }
    };
  }, [model]);

  // Destaque por emissive em nós/materiais com nome correspondente.
  useEffect(() => {
    const highlight = state.highlight;
    const needles = highlightByName
      ? [highlight?.structureId, highlight?.label]
          .filter((v): v is string => Boolean(v))
          .map(normalizeName)
          .filter((v) => v.length >= 2)
      : [];
    let matched = false;
    model.scene.traverse((node) => {
      const mesh = node as Mesh;
      if (!mesh.isMesh) return;
      const materials = (
        Array.isArray(mesh.material) ? mesh.material : [mesh.material]
      ) as MeshStandardMaterial[];
      const nodeName = normalizeName(node.name || "");
      const isMatch =
        needles.length > 0 &&
        needles.some(
          (needle) =>
            (nodeName.length >= 3 &&
              (nodeName.includes(needle) || needle.includes(nodeName))) ||
            materials.some((m) => {
              const materialName = normalizeName(m.name || "");
              return (
                materialName.length >= 3 &&
                (materialName.includes(needle) ||
                  needle.includes(materialName))
              );
            }),
        );
      if (isMatch) matched = true;
      materials.forEach((material) => {
        if (!material.emissive) return;
        // Guarda o emissive original na 1ª passagem p/ restaurar depois.
        if (material.userData.dermavoiceEmissive === undefined) {
          material.userData.dermavoiceEmissive = material.emissive.getHex();
          material.userData.dermavoiceEmissiveIntensity =
            material.emissiveIntensity;
        }
        if (isMatch && highlight) {
          material.emissive = new Color(safeColor(highlight.color));
          material.emissiveIntensity = 0.85;
        } else {
          material.emissive = new Color(
            material.userData.dermavoiceEmissive as number,
          );
          material.emissiveIntensity =
            material.userData.dermavoiceEmissiveIntensity as number;
        }
      });
    });
    onHighlightMatch(matched);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [model, state.highlight, highlightByName]);

  // Expressão (morph targets) + timeline (morph ou scrub de animação).
  useEffect(() => {
    const wanted = EXPRESSION_MORPHS[state.expression];
    const allExpressionNames = new Set(
      Object.values(EXPRESSION_MORPHS).flat(),
    );
    let timelineMorphApplied = false;
    const timelineInfluence = Math.min(state.timelineDay, 30) / 30;

    model.scene.traverse((node) => {
      const mesh = node as Mesh;
      if (!mesh.isMesh || !mesh.morphTargetDictionary) return;
      const influences = mesh.morphTargetInfluences;
      if (!influences) return;
      Object.entries(mesh.morphTargetDictionary).forEach(([name, index]) => {
        const normalized = normalizeName(name);
        if (allExpressionNames.has(normalized)) {
          influences[index] = wanted.includes(normalized) ? 1 : 0;
        }
        if (TIMELINE_MORPHS.includes(normalized)) {
          influences[index] = timelineInfluence;
          timelineMorphApplied = true;
        }
      });
    });

    // Sem morph de timeline: scrub simples da 1ª animação (dia/30).
    if (!timelineMorphApplied && model.animations.length > 0) {
      if (!mixerRef.current) {
        mixerRef.current = new AnimationMixer(model.scene);
      }
      const clip = model.animations[0];
      const action = mixerRef.current.clipAction(clip);
      action.play();
      action.paused = true;
      action.time = clip.duration * timelineInfluence;
      mixerRef.current.update(0);
    }
  }, [model, state.expression, state.timelineDay]);

  return (
    <group scale={model.scale}>
      <group position={[-model.center.x, -model.center.y, -model.center.z]}>
        <primitive object={model.scene} />
        {/* Marcadores nas coordenadas do modelo; raio compensado pela
            escala de normalização p/ não explodir em modelos pequenos. */}
        <Markers markers={markers} radius={0.055 / model.scale} />
      </group>
    </group>
  );
}

function GlbModel({
  url,
  state,
  markers,
  onError,
  onHighlightMatch,
  onLoaded,
}: {
  url: string;
  state: ViewerState;
  markers: Marker3D[];
  onError: () => void;
  onHighlightMatch: (matched: boolean) => void;
  onLoaded: () => void;
}) {
  const [model, setModel] = useState<LoadedScene | null>(null);

  useEffect(() => {
    let cancelled = false;
    const loader = new GLTFLoader();
    loader.load(
      url,
      (gltf) => {
        if (cancelled) {
          disposeObject(gltf.scene);
          return;
        }
        try {
          const prepared = prepareScene(gltf.scene, gltf.animations);
          onLoaded();
          setModel(prepared);
        } catch {
          disposeObject(gltf.scene);
          if (!cancelled) onError();
        }
      },
      undefined,
      () => {
        if (!cancelled) onError();
      },
    );
    return () => {
      cancelled = true;
    };
    // onError é estável via useCallback em quem chama.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [url]);

  // Libera GPU ao trocar de modelo/desmontar.
  useEffect(() => {
    if (!model) return;
    return () => disposeObject(model.scene);
  }, [model]);

  if (!model) return null;
  return (
    <LoadedSceneModel
      model={model}
      state={state}
      markers={markers}
      onHighlightMatch={onHighlightMatch}
    />
  );
}

// ---------------------------------------------------------------------------
// Modelo importado da clínica (STL/PLY/GLB/OBJ)
// ---------------------------------------------------------------------------

/** Cor clínica quando o arquivo não traz material/textura. */
const IMPORTED_MATERIAL_COLORS: Record<ImportedModel["kind"], string> = {
  dental_arch: "#f5efe2",
  face: "#dcbda6",
  other: "#b9ccd6",
};

function clinicalMaterial(
  imported: ImportedModel,
  vertexColors = false,
): MeshStandardMaterial {
  return new MeshStandardMaterial({
    // Com cor por vértice (PLY), o branco não tinge o resultado.
    color: vertexColors ? "#ffffff" : IMPORTED_MATERIAL_COLORS[imported.kind],
    roughness: imported.kind === "dental_arch" ? 0.45 : 0.8,
    metalness: 0,
    vertexColors,
  });
}

/** Normais planas (flat): os 3 cantos de cada triângulo com a
 * mesma normal — assinatura de STL/PLY sem sombra suave. Normal
 * suave autoral difere entre cantos e sai no 1º triângulo. */
function hasFlatNormals(geometry: BufferGeometry): boolean {
  const normal = geometry.getAttribute("normal");
  const position = geometry.getAttribute("position");
  if (!normal || !position || normal.count !== position.count) {
    return false;
  }
  const index = geometry.getIndex();
  const corners = index ? index.count : position.count;
  if (corners < 3) return false;
  // Caminho rápido: acesso direto ao typed array. O getX/getY/getZ
  // por canto custava ~200 ms numa malha plana de 450 mil
  // triângulos (PLY sem sombra suave) só p/ confirmar o óbvio.
  const normalArray = normal.array;
  const indexArray = index?.array;
  if (
    normal.itemSize === 3 &&
    !normal.normalized &&
    (normalArray instanceof Float32Array ||
      normalArray instanceof Float64Array) &&
    (!index ||
      indexArray instanceof Uint16Array ||
      indexArray instanceof Uint32Array)
  ) {
    for (let corner = 0; corner + 2 < corners; corner += 3) {
      const a = (indexArray ? indexArray[corner] : corner) * 3;
      const b = (indexArray ? indexArray[corner + 1] : corner + 1) * 3;
      const c = (indexArray ? indexArray[corner + 2] : corner + 2) * 3;
      if (
        Math.abs(normalArray[a] - normalArray[b]) > 1e-6 ||
        Math.abs(normalArray[a] - normalArray[c]) > 1e-6 ||
        Math.abs(normalArray[a + 1] - normalArray[b + 1]) > 1e-6 ||
        Math.abs(normalArray[a + 1] - normalArray[c + 1]) > 1e-6 ||
        Math.abs(normalArray[a + 2] - normalArray[b + 2]) > 1e-6 ||
        Math.abs(normalArray[a + 2] - normalArray[c + 2]) > 1e-6
      ) {
        return false;
      }
    }
    return true;
  }
  for (let corner = 0; corner + 2 < corners; corner += 3) {
    const a = index ? index.getX(corner) : corner;
    const b = index ? index.getX(corner + 1) : corner + 1;
    const c = index ? index.getX(corner + 2) : corner + 2;
    for (let axis = 0; axis < 3; axis += 1) {
      const get = axis === 0 ? "getX" : axis === 1 ? "getY" : "getZ";
      if (
        Math.abs(normal[get](a) - normal[get](b)) > 1e-6 ||
        Math.abs(normal[get](a) - normal[get](c)) > 1e-6
      ) {
        return false;
      }
    }
  }
  return true;
}

/**
 * Fusão rápida de vértices duplicados EXATOS p/ geometria só com
 * posição (STL sempre; PLY/OBJ sem cor/uv/normal após o descarte).
 * O mergeVertices do three hasheia string por vértice: ~1,2 s
 * travando a aba numa malha de 450 mil triângulos (medido em
 * Node), contra ~0,15 s desta tabela hash em typed arrays.
 * Duplicado de scanner/decimação é cópia exata do mesmo float, e
 * é ele que precisa fundir p/ a normal suave fechar; vértice
 * quase-igual (diferença < tolerância, mas não exata) continua
 * separado aqui — quem tem outros atributos (cor/uv/normal
 * autoral/morph) segue pelo mergeVertices com tolerância.
 * A ordem dos cantos é preservada (grupos continuam válidos).
 */
function mergeExactPositions(geometry: BufferGeometry): BufferGeometry {
  const position = geometry.getAttribute("position");
  const src = position.array as Float32Array;
  const vertexCount = position.count;
  const index = geometry.getIndex();
  const cornerCount = index ? index.count : vertexCount;
  const indexArray = index?.array;

  let capacity = 1;
  while (capacity < vertexCount * 2) capacity *= 2;
  const table = new Uint32Array(capacity);
  const mask = capacity - 1;
  const outPositions = new Float32Array(vertexCount * 3);
  // vertexMap: vértice original → vértice fundido.
  const vertexMap = new Uint32Array(vertexCount);
  const floatBits = new Float32Array(1);
  const intBits = new Uint32Array(floatBits.buffer);
  const hashOf = (x: number, y: number, z: number): number => {
    floatBits[0] = x === 0 ? 0 : x;
    const hx = intBits[0];
    floatBits[0] = y === 0 ? 0 : y;
    const hy = intBits[0];
    floatBits[0] = z === 0 ? 0 : z;
    const hz = intBits[0];
    return (
      (Math.imul(hx ^ (hx >>> 16), 0x9e3779b1) ^
        Math.imul(hy ^ (hy >>> 16), 0x85ebca6b) ^
        Math.imul(hz ^ (hz >>> 16), 0xc2b2ae35)) &
      mask
    );
  };

  let unique = 0;
  for (let i = 0; i < vertexCount; i += 1) {
    const x = src[i * 3];
    const y = src[i * 3 + 1];
    const z = src[i * 3 + 2];
    let slot = hashOf(x, y, z);
    for (;;) {
      const stored = table[slot];
      if (stored === 0) {
        table[slot] = unique + 1;
        outPositions[unique * 3] = x;
        outPositions[unique * 3 + 1] = y;
        outPositions[unique * 3 + 2] = z;
        vertexMap[i] = unique;
        unique += 1;
        break;
      }
      const j = stored - 1;
      if (
        outPositions[j * 3] === x &&
        outPositions[j * 3 + 1] === y &&
        outPositions[j * 3 + 2] === z
      ) {
        vertexMap[i] = j;
        break;
      }
      slot = (slot + 1) & mask;
    }
  }

  const outIndex = new Uint32Array(cornerCount);
  for (let corner = 0; corner < cornerCount; corner += 1) {
    const original = indexArray ? indexArray[corner] : corner;
    outIndex[corner] = vertexMap[original];
  }

  const merged = new BufferGeometry();
  merged.name = geometry.name;
  merged.setAttribute(
    "position",
    new BufferAttribute(outPositions.slice(0, unique * 3), 3),
  );
  merged.setIndex(new BufferAttribute(outIndex, 1));
  geometry.groups.forEach((group) => {
    merged.addGroup(group.start, group.count, group.materialIndex);
  });
  return merged;
}

/**
 * Sombra suave p/ STL/PLY/OBJ importados: funde vértices duplicados
 * (mergeVertices) e recalcula normais quando as do arquivo são
 * planas/ausentes. Sem fundir, computeVertexNormals numa geometria
 * não-indexada só devolve a normal de cada face (granulado).
 *
 * - GLB nunca passa aqui (materiais/morph targets intactos).
 * - Normal suave autoral é preservada: a fusão hasheia TODOS os
 *   atributos, então duplicado com mesma posição+normal+cor+uv
 *   funde e canto vivo (normal diferente) continua separado.
 * - Cor de vértice (PLY) é preservada pelo mesmo motivo.
 * - uv só é descartado quando nenhum material o usa (sem textura o
 *   uv de costura impediria a fusão e deixaria a costura plana).
 * - Tolerância relativa ao tamanho do modelo: duplicado exato
 *   funde sempre; 1e-6 da maior dimensão não deforma a malha em
 *   nenhuma unidade (mm, m...).
 * Devolve a geometria a usar; a original é descartada (dispose)
 * quando fundida — a fundida é descartada no disposeObject usual.
 */
function smoothImportedGeometry(
  geometry: BufferGeometry,
  {
    forceStripNormals = false,
    stripUv = false,
  }: { forceStripNormals?: boolean; stripUv?: boolean } = {},
): BufferGeometry {
  const position = geometry.getAttribute("position");
  if (!position || position.count === 0) return geometry;
  const stripNormals =
    forceStripNormals ||
    !geometry.getAttribute("normal") ||
    hasFlatNormals(geometry);
  // Já indexada com normais suaves autorais (PLY de scanner):
  // vértices compartilhados, nada a fundir nem recalcular.
  if (geometry.getIndex() && !stripNormals) return geometry;

  geometry.computeBoundingBox();
  const size = geometry.boundingBox?.getSize(new Vector3());
  const maxDim = size ? Math.max(size.x, size.y, size.z) : 0;
  const tolerance =
    Number.isFinite(maxDim) && maxDim > 0 ? maxDim * 1e-6 : 1e-4;

  if (stripNormals) geometry.deleteAttribute("normal");
  if (stripUv) geometry.deleteAttribute("uv");

  let merged: BufferGeometry;
  try {
    // Só posição (STL; PLY/OBJ sem cor/uv): fusão exata rápida.
    // Com outros atributos ou morphs, mergeVertices com tolerância
    // (preserva cor/canto vivo/costura e remapeia morphs).
    const attributeNames = Object.keys(geometry.attributes);
    const positionOnly =
      attributeNames.length === 1 &&
      attributeNames[0] === "position" &&
      Object.keys(geometry.morphAttributes).length === 0 &&
      position.itemSize === 3 &&
      position.array instanceof Float32Array;
    merged = positionOnly
      ? mergeExactPositions(geometry)
      : mergeVertices(geometry, tolerance);
  } catch {
    // Fusão inviável (memória): mantém a original, com normais.
    if (!geometry.getAttribute("normal")) {
      geometry.computeVertexNormals();
    }
    return geometry;
  }
  geometry.dispose();
  if (!merged.getAttribute("normal")) merged.computeVertexNormals();
  return merged;
}

function meshFromGeometry(
  imported: ImportedModel,
  inputGeometry: BufferGeometry,
): Group {
  const position = inputGeometry.getAttribute("position");
  if (!position || position.count === 0) {
    inputGeometry.dispose();
    throw new Error("modelo sem vértices");
  }
  // STL: normais do arquivo são de face (ou zero) — sempre fora.
  // PLY: normal suave autoral preservada, plana/ausente recalculada.
  // Material clínico não usa uv: descartar p/ a fusão fechar.
  const geometry = smoothImportedGeometry(inputGeometry, {
    forceStripNormals: imported.format === "stl",
    stripUv: true,
  });
  const hasVertexColors = Boolean(geometry.getAttribute("color"));
  const mesh = new Mesh(
    geometry,
    clinicalMaterial(imported, hasVertexColors),
  );
  mesh.name = imported.display_name;
  const group = new Group();
  group.add(mesh);
  return group;
}

/**
 * Parse dos bytes importados com os loaders de three/addons.
 * STL/PLY: parse(ArrayBuffer); OBJ: parse(texto); GLB:
 * parse(data, "") via parseAsync. Lança em arquivo ilegível/sem
 * geometria — quem chama mostra a mensagem fixa e mantém a
 * alternância para voltar ao rosto/arcada.
 */
async function parseImportedModel(
  imported: ImportedModel,
): Promise<LoadedScene> {
  // Sem cópia dos bytes: os loaders só leem o buffer (DataView/
  // TextDecoder), nunca o consomem — copiar custava até 30 MiB de
  // pico a cada exibição/reparse num tablet já com a malha densa.
  const data = imported.data;
  // Cede um tick antes do parse síncrono (mesh densa trava a thread
  // principal por segundos): o overlay "Carregando" pinta antes.
  await new Promise((resolve) => setTimeout(resolve, 0));
  switch (imported.format) {
    case "stl": {
      const geometry = new STLLoader().parse(data);
      const group = meshFromGeometry(imported, geometry);
      try {
        return prepareScene(group, []);
      } catch (err) {
        disposeObject(group);
        throw err;
      }
    }
    case "ply": {
      const geometry = new PLYLoader().parse(data);
      const group = meshFromGeometry(imported, geometry);
      try {
        return prepareScene(group, []);
      } catch (err) {
        disposeObject(group);
        throw err;
      }
    }
    case "obj": {
      const text = new TextDecoder().decode(data);
      const group = new OBJLoader().parse(text);
      let hasGeometry = false;
      group.traverse((node) => {
        const mesh = node as Mesh;
        if (!mesh.isMesh) return;
        const position = mesh.geometry?.getAttribute("position");
        if (position && position.count > 0) hasGeometry = true;
        // Sem .mtl/textura o OBJ chega com material padrão do loader:
        // troca pelo material clínico do tipo. Com textura, mantém.
        const materials = Array.isArray(mesh.material)
          ? mesh.material
          : [mesh.material];
        const hasTexture = materials.some(
          (material) =>
            "map" in material &&
            (material as MeshStandardMaterial).map !== null &&
            (material as MeshStandardMaterial).map !== undefined,
        );
        if (!hasTexture) {
          materials.forEach((material) => material.dispose());
          mesh.material = clinicalMaterial(
            imported,
            Boolean(mesh.geometry.getAttribute("color")),
          );
        }
        // Sombra suave: funde duplicados e recalcula normais
        // planas/ausentes. Com textura, uv fica (costura preservada);
        // sem textura, uv fora p/ a fusão fechar a malha.
        mesh.geometry = smoothImportedGeometry(mesh.geometry, {
          stripUv: !hasTexture,
        });
      });
      if (!hasGeometry) {
        disposeObject(group);
        throw new Error("modelo sem vértices");
      }
      try {
        return prepareScene(group, []);
      } catch (err) {
        disposeObject(group);
        throw err;
      }
    }
    case "glb": {
      const gltf = await new GLTFLoader().parseAsync(data, "");
      try {
        return prepareScene(gltf.scene, gltf.animations);
      } catch (err) {
        disposeObject(gltf.scene);
        throw err;
      }
    }
  }
}

function ImportedModelView({
  imported,
  state,
  markers,
  onHighlightMatch,
  onStatusChange,
}: {
  imported: ImportedModel;
  state: ViewerState;
  markers: Marker3D[];
  onHighlightMatch: (matched: boolean) => void;
  onStatusChange: (
    modelId: string,
    status: "loading" | "ready" | "error",
  ) => void;
}) {
  const [model, setModel] = useState<LoadedScene | null>(null);

  useEffect(() => {
    let cancelled = false;
    setModel(null);
    onStatusChange(imported.id, "loading");
    // Sem morph/highlight por nome nos formatos sem cena nomeada:
    // o anel de destaque + legenda assumem (GLB pode casar por nome).
    if (imported.format !== "glb") onHighlightMatch(false);
    parseImportedModel(imported)
      .then((prepared) => {
        if (cancelled) {
          disposeObject(prepared.scene);
          return;
        }
        setModel(prepared);
        onStatusChange(imported.id, "ready");
      })
      .catch(() => {
        if (!cancelled) onStatusChange(imported.id, "error");
      });
    return () => {
      cancelled = true;
    };
    // onStatusChange/onHighlightMatch são estáveis via useCallback.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [imported]);

  // Libera geometria/materiais/texturas ao trocar de modelo/desmontar.
  useEffect(() => {
    if (!model) return;
    return () => disposeObject(model.scene);
  }, [model]);

  if (!model) return null;
  return (
    <LoadedSceneModel
      model={model}
      state={state}
      markers={markers}
      onHighlightMatch={onHighlightMatch}
      highlightByName={imported.format === "glb"}
    />
  );
}

// ---------------------------------------------------------------------------
// Fallback anatômico (sem .glb)
// ---------------------------------------------------------------------------

function faceHighlightRegion(
  highlight: ViewerState["highlight"],
): { position: [number, number, number]; radius: number } {
  const text = normalizeName(
    `${highlight?.structureId ?? ""} ${highlight?.label ?? ""}`,
  );
  if (/olho|eye|palpebra|orbicular/.test(text))
    return { position: [0.3, 0.18, 0.85], radius: 0.24 };
  if (/sobrancelha|brow|glabela/.test(text))
    return { position: [0.3, 0.42, 0.8], radius: 0.26 };
  if (/boca|labio|mouth|lip|perioral/.test(text))
    return { position: [0, -0.4, 0.85], radius: 0.34 };
  if (/nariz|nose|nasal/.test(text))
    return { position: [0, -0.05, 0.95], radius: 0.26 };
  if (/bochecha|cheek|masseter|zigomatico|malar/.test(text))
    return { position: [0.52, -0.2, 0.72], radius: 0.34 };
  if (/testa|forehead|frontal/.test(text))
    return { position: [0, 0.68, 0.68], radius: 0.4 };
  if (/queixo|chin|mento|mandibula|jaw/.test(text))
    return { position: [0, -0.78, 0.58], radius: 0.36 };
  if (/tempora|temporal/.test(text))
    return { position: [0.66, 0.45, 0.45], radius: 0.3 };
  return { position: [0, 0, 0.95], radius: 0.55 };
}

function FallbackFace({ state }: { state: ViewerState }) {
  const { expression, highlight } = state;
  const eyesClosed = expression === "closed_eyes";
  const mouthOpen = expression === "open_mouth" || expression === "speaking";
  const region = highlight ? faceHighlightRegion(highlight) : null;
  return (
    <group>
      {/* Cabeça + pescoço (manquim clínico simples) */}
      <mesh scale={[0.82, 1.05, 0.9]}>
        <sphereGeometry args={[1, 48, 48]} />
        <meshStandardMaterial color="#dcbda6" roughness={0.85} />
      </mesh>
      <mesh position={[0, -1.25, 0]}>
        <cylinderGeometry args={[0.32, 0.42, 0.7, 24]} />
        <meshStandardMaterial color="#dcbda6" roughness={0.85} />
      </mesh>
      {/* Orelhas */}
      {[-0.82, 0.82].map((x) => (
        <mesh key={x} position={[x, 0, 0]} scale={[0.35, 0.6, 0.5]}>
          <sphereGeometry args={[0.28, 24, 24]} />
          <meshStandardMaterial color="#d4ae94" roughness={0.85} />
        </mesh>
      ))}
      {/* Olhos e sobrancelhas */}
      {[-0.3, 0.3].map((x) => (
        <group key={x}>
          <mesh
            position={[x, 0.18, 0.8]}
            scale={[1, eyesClosed ? 0.15 : 1, 0.6]}
          >
            <sphereGeometry args={[0.075, 20, 20]} />
            <meshStandardMaterial color="#27272a" roughness={0.4} />
          </mesh>
          <mesh
            position={[x, expression === "frown" ? 0.36 : 0.42, 0.78]}
            rotation={[0, 0, expression === "frown" ? (x < 0 ? -0.45 : 0.45) : 0]}
          >
            <boxGeometry args={[0.28, 0.045, 0.05]} />
            <meshStandardMaterial color="#57534e" roughness={0.9} />
          </mesh>
        </group>
      ))}
      {/* Nariz */}
      <mesh position={[0, -0.08, 0.88]} rotation={[Math.PI / 2.4, 0, 0]}>
        <coneGeometry args={[0.13, 0.38, 20]} />
        <meshStandardMaterial color="#d4ae94" roughness={0.85} />
      </mesh>
      {/* Bochechas */}
      {[-0.46, 0.46].map((x) => (
        <mesh key={x} position={[x, -0.22, 0.66]} scale={[1, 0.8, 0.4]}>
          <sphereGeometry args={[0.2, 24, 24]} />
          <meshStandardMaterial
            color="#e5a58f"
            roughness={0.9}
            transparent
            opacity={0.45}
          />
        </mesh>
      ))}
      {/* Boca conforme a expressão */}
      {mouthOpen ? (
        <mesh position={[0, -0.42, 0.8]} scale={[0.75, 1.1, 0.35]}>
          <sphereGeometry args={[0.17, 24, 24]} />
          <meshStandardMaterial color="#7f2d3a" roughness={0.7} />
        </mesh>
      ) : (
        <mesh
          position={[0, expression === "frown" ? -0.5 : -0.38, 0.8]}
          rotation={[0, 0, expression === "frown" ? 0 : Math.PI]}
          scale={[
            expression === "smile" ? 1.2 : 1,
            expression === "neutral" ? 0.35 : 1,
            1,
          ]}
        >
          <torusGeometry args={[0.22, 0.035, 10, 32, Math.PI]} />
          <meshStandardMaterial color="#b0563f" roughness={0.7} />
        </mesh>
      )}
      {region && highlight && (
        <HighlightRing
          position={region.position}
          radius={region.radius}
          color={safeColor(highlight.color)}
        />
      )}
    </group>
  );
}

/** Posição aproximada de um dente FDI (11–48) no fallback da arcada. */
function toothPosition(
  fdi: number,
): { position: [number, number, number]; radius: number } | null {
  const quadrant = Math.floor(fdi / 10);
  const index = fdi % 10;
  if (quadrant < 1 || quadrant > 4 || index < 1 || index > 8) return null;
  const upper = quadrant === 1 || quadrant === 2;
  // Quadrantes 1/4 à direita do paciente (esquerda de quem olha).
  const side = quadrant === 1 || quadrant === 4 ? -1 : 1;
  const t = (index - 0.5) / 8; // 0 = linha média, 1 = molar
  const angle = Math.PI / 2 - side * t * (Math.PI / 2);
  const radius = upper ? 0.85 : 0.7;
  const yBase = upper ? 0.18 : -0.32;
  const y = yBase + (upper ? 1 : -1) * Math.sin(angle) * radius * 0.72;
  return {
    position: [Math.cos(angle) * radius, y, 0.15],
    radius: 0.2,
  };
}

function FallbackDental({ state }: { state: ViewerState }) {
  const { highlight } = state;
  const teeth = useMemo(() => {
    const list: {
      key: string;
      position: [number, number, number];
      rotationZ: number;
    }[] = [];
    // Arcada superior (∩) e inferior (∪), 14 dentes cada.
    for (let i = 0; i < 14; i += 1) {
      const angle = (i / 13) * Math.PI;
      list.push({
        key: `upper-${i}`,
        position: [Math.cos(angle) * 0.85, 0.18 + Math.sin(angle) * 0.61, 0],
        rotationZ: angle - Math.PI / 2,
      });
      list.push({
        key: `lower-${i}`,
        position: [Math.cos(angle) * 0.7, -0.32 - Math.sin(angle) * 0.5, 0],
        rotationZ: angle + Math.PI / 2,
      });
    }
    return list;
  }, []);

  const region = useMemo(() => {
    if (!highlight) return null;
    const text = `${highlight.structureId ?? ""} ${highlight.label ?? ""}`;
    const fdiMatch = text.match(/\b([1-4][1-8])\b/);
    if (fdiMatch) {
      const pos = toothPosition(Number(fdiMatch[1]));
      if (pos) return pos;
    }
    return { position: [0, 0.1, 0.2] as [number, number, number], radius: 0.6 };
  }, [highlight]);

  return (
    <group>
      {/* Gengivas */}
      <mesh position={[0, 0.18, -0.05]} scale={[1, 0.72, 1]}>
        <torusGeometry args={[0.85, 0.17, 14, 48, Math.PI]} />
        <meshStandardMaterial color="#d98a94" roughness={0.8} />
      </mesh>
      <mesh
        position={[0, -0.32, -0.05]}
        rotation={[0, 0, Math.PI]}
        scale={[1, 0.72, 1]}
      >
        <torusGeometry args={[0.7, 0.15, 14, 48, Math.PI]} />
        <meshStandardMaterial color="#d98a94" roughness={0.8} />
      </mesh>
      {/* Dentes */}
      {teeth.map((tooth) => (
        <mesh
          key={tooth.key}
          position={tooth.position}
          rotation={[0, 0, tooth.rotationZ]}
        >
          <boxGeometry args={[0.15, 0.3, 0.2]} />
          <meshStandardMaterial color="#f5efe2" roughness={0.35} />
        </mesh>
      ))}
      {region && highlight && (
        <HighlightRing
          position={region.position}
          radius={region.radius}
          color={safeColor(highlight.color)}
        />
      )}
    </group>
  );
}

// ---------------------------------------------------------------------------
// Câmera manipulável (OrbitControls manual, sem drei) + vistas
// ---------------------------------------------------------------------------

type ViewAction =
  | "front"
  | "side"
  | "top"
  | "bottom"
  | "recenter"
  | "zoom-in"
  | "zoom-out";

interface ViewCommand {
  action: ViewAction;
  nonce: number;
}

const CAMERA_DISTANCE = 5;
const CAMERA_MIN_DISTANCE = 2;
const CAMERA_MAX_DISTANCE = 12;

/**
 * OrbitControls integrado à mão: arrastar gira, roda/pinça aproxima,
 * toque funciona (gestos padrão do three), com damping e limites de
 * distância. Coexiste com a voz: os comandos mexem no Stage (modelo),
 * o usuário mexe na câmera. Durante a apresentação XR os controles
 * ficam desativados (a câmera é do headset). Comandos da barra de
 * vistas chegam por `viewCommand` (nonce novo a cada clique).
 */
function CameraRig({
  viewCommand,
  presenting,
}: {
  viewCommand: ViewCommand | null;
  presenting: boolean;
}) {
  const camera = useThree((root) => root.camera);
  const gl = useThree((root) => root.gl);
  const controlsRef = useRef<OrbitControls | null>(null);
  const appliedNonceRef = useRef(0);

  useEffect(() => {
    const controls = new OrbitControls(camera, gl.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    controls.minDistance = CAMERA_MIN_DISTANCE;
    controls.maxDistance = CAMERA_MAX_DISTANCE;
    controls.target.set(0, 0, 0);
    controls.update();
    controlsRef.current = controls;
    // Frameloop on-demand: arrastar/zoom/damping disparam "change",
    // que pede o frame seguinte; em repouso nada renderiza.
    const onChange = () => invalidate();
    controls.addEventListener("change", onChange);
    return () => {
      controls.removeEventListener("change", onChange);
      controls.dispose();
      controlsRef.current = null;
    };
  }, [camera, gl]);

  useEffect(() => {
    if (controlsRef.current) controlsRef.current.enabled = !presenting;
  }, [presenting]);

  useEffect(() => {
    const controls = controlsRef.current;
    if (!controls || !viewCommand || presenting) return;
    if (viewCommand.nonce === appliedNonceRef.current) return;
    appliedNonceRef.current = viewCommand.nonce;
    // Superior/Inferior com leve inclinação: câmera exatamente no
    // polo (0, ±5, 0) degenera a orientação do OrbitControls.
    const positions: Partial<Record<ViewAction, [number, number, number]>> = {
      front: [0, 0, CAMERA_DISTANCE],
      side: [CAMERA_DISTANCE, 0, 0],
      top: [0, CAMERA_DISTANCE * 0.98, CAMERA_DISTANCE * 0.2],
      bottom: [0, -CAMERA_DISTANCE * 0.98, CAMERA_DISTANCE * 0.2],
      recenter: [0, 0, CAMERA_DISTANCE],
    };
    const position = positions[viewCommand.action];
    if (position) {
      controls.target.set(0, 0, 0);
      camera.position.set(...position);
    } else {
      // Zoom −/+: aproxima/afasta ao longo da direção atual.
      const factor = viewCommand.action === "zoom-in" ? 0.8 : 1.25;
      const offset = camera.position.clone().sub(controls.target);
      const distance = MathUtils.clamp(
        offset.length() * factor,
        CAMERA_MIN_DISTANCE,
        CAMERA_MAX_DISTANCE,
      );
      offset.setLength(distance);
      camera.position.copy(controls.target).add(offset);
    }
    camera.lookAt(controls.target);
    controls.update();
    invalidate();
  }, [viewCommand, presenting, camera]);

  useFrame(() => {
    if (!presenting) controlsRef.current?.update();
  });

  return null;
}

// ---------------------------------------------------------------------------
// Viewer
// ---------------------------------------------------------------------------

export default function ModelViewer({
  state,
  markers,
  // specialty continua na API por compatibilidade; a alternância
  // Rosto/Arcada/importado é sempre visível, sem depender do modo.
  preferredModel,
  importedModel = null,
  onClearImported,
  onRecenter,
  onResetOrientation,
  recenterSignal = 0,
  onCaptureReadinessChange,
}: {
  state: ViewerState;
  markers: Marker3D[];
  specialty: SpecialtyMode;
  preferredModel: ModelKind;
  /** Modelo importado em exibição (null = rosto/arcada). */
  importedModel?: ImportedModel | null;
  /** Limpa o importado (clique em Rosto/Arcada). */
  onClearImported?: () => void;
  /**
   * Chamado pelo botão Recentrar além de recentrar a câmera — na voz,
   * limpa o destaque.
   */
  onRecenter?: () => void;
  /**
   * Zera azimuth/elevation/zoom do estado (comandos de voz) quando o
   * usuário clica numa vista (Frente/Lateral/…/Recentrar) ou troca o
   * modelo importado: sem isso, "Frente" mostrava as costas se a voz
   * tinha girado o modelo — a câmera recentrava, o Stage não.
   * Deve ser estável (useCallback) em quem chama.
   */
  onResetOrientation?: () => void;
  /** Incrementar recentra a câmera (botão externo de recentrar). */
  recenterSignal?: number;
  /**
   * Prontidão do canvas p/ captura (snapshot do TCLE): true só com
   * o modelo atual de fato renderizado e visível. Sem isto, capturar
   * durante o parse do importado (segundos numa mesh densa) ou com
   * o .glb carregando gerava imagem vazia/placeholder rotulada como
   * o modelo escolhido.
   */
  onCaptureReadinessChange?: (ready: boolean) => void;
}) {
  const [chosen, setChosen] = useState<ModelKind>(preferredModel);
  // null = ainda sondando (HEAD); true/false = .glb presente/ausente.
  const [available, setAvailable] = useState<Record<ModelKind, boolean | null>>(
    { face: null, dental: null },
  );
  const [glbMatched, setGlbMatched] = useState(false);
  // Qual .glb já carregou (não um boolean solto: trocar rosto↔arcada
  // ou limpar o importado não pode herdar o "carregado" do anterior
  // e esconder o overlay enquanto o novo ainda baixa).
  const [glbLoadedKind, setGlbLoadedKind] = useState<ModelKind | null>(null);
  const [contextLost, setContextLost] = useState(false);
  // Toque (tablet/celular da clínica): teto de DPR menor — mesh densa
  // de scanner a DPR 2 + antialias derruba o frame rate e a bateria.
  const [dpr] = useState<[number, number]>(() =>
    typeof window !== "undefined" &&
    window.matchMedia("(pointer: coarse)").matches
      ? [1, 1.5]
      : [1, 2],
  );
  // Status etiquetado pelo id do modelo: trocar o importado não
  // herda o "ready" do anterior nem por um render (captura do TCLE
  // durante o parse pegava o canvas vazio/placeholder).
  const [importedStatus, setImportedStatus] = useState<{
    modelId: string | null;
    status: "loading" | "ready" | "error";
  }>({ modelId: null, status: "loading" });
  const [webGl] = useState(isWebGlAvailable);
  const containerRef = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(true);
  const [viewCommand, setViewCommand] = useState<ViewCommand | null>(null);
  const viewNonceRef = useRef(0);

  // WebXR: modo suportado (AR preferido), apresentação e erro fixo.
  const [xrMode, setXrMode] = useState<"immersive-ar" | "immersive-vr" | null>(
    null,
  );
  const [presenting, setPresenting] = useState(false);
  const [xrError, setXrError] = useState<string | null>(null);
  const [rendererReady, setRendererReady] = useState(false);
  const rendererRef = useRef<WebGLRenderer | null>(null);
  const enteringXrRef = useRef(false);

  const dispatchView = useCallback((action: ViewAction) => {
    viewNonceRef.current += 1;
    setViewCommand({ action, nonce: viewNonceRef.current });
  }, []);

  // Pausa o render fora da viewport (canvas grande a 60 fps rolado
  // para fora da tela é custo de GPU/bateria à toa) — exceto
  // apresentando XR, quando o frameloop precisa ficar sempre ativo.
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

  // Frameloop on-demand: qualquer commit do viewer (voz, expressão,
  // destaque, marcadores, troca de modelo, volta à viewport) pede um
  // frame; Stage/anel/controls pedem os seguintes enquanto houver
  // movimento. Em repouso, zero render.
  useEffect(() => {
    invalidate();
  });

  // Desmontar apresentando XR (navegar p/ outra tela com o headset
  // posto) encerra a sessão: sem isso ela ficava órfã sobre um
  // canvas morto. Idem p/ sessão que termina de abrir após o unmount
  // (mountedRef conferido em enterXr).
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      const session = rendererRef.current?.xr.getSession();
      if (session) void session.end().catch(() => undefined);
    };
  }, []);

  // Acompanha a preferência (modo da sessão selecionada) até o usuário
  // trocar manualmente no seletor.
  const [userChose, setUserChose] = useState(false);
  useEffect(() => {
    if (!userChose) setChosen(preferredModel);
  }, [preferredModel, userChose]);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    (Object.keys(MODEL_URLS) as ModelKind[]).forEach((kind) => {
      fetch(MODEL_URLS[kind], { method: "HEAD", signal: controller.signal })
        .then((res) => {
          const length = Number(res.headers.get("content-length") ?? "1");
          if (!cancelled) {
            setAvailable((prev) => ({
              ...prev,
              [kind]: res.ok && length > 0,
            }));
          }
        })
        .catch(() => {
          if (!cancelled) {
            setAvailable((prev) => ({ ...prev, [kind]: false }));
          }
        });
    });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, []);

  // Suporte WebXR: sem navigator.xr ou sem modo imersivo, o botão
  // simplesmente não aparece e nada quebra.
  useEffect(() => {
    let cancelled = false;
    const xr = typeof navigator !== "undefined" ? navigator.xr : undefined;
    if (!xr) return;
    void (async () => {
      try {
        if (await xr.isSessionSupported("immersive-ar")) {
          if (!cancelled) setXrMode("immersive-ar");
          return;
        }
        if (await xr.isSessionSupported("immersive-vr")) {
          if (!cancelled) setXrMode("immersive-vr");
        }
      } catch {
        // Sem suporte consultável: sem botão.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // Modelo importado novo: destaque recomeça e a câmera recentra
  // para o modelo aparecer de frente, inteiro.
  useEffect(() => {
    if (!importedModel) return;
    setGlbMatched(false);
    setImportedStatus({ modelId: importedModel.id, status: "loading" });
    // Modelo novo entra de frente: câmera E orientação do Stage.
    onResetOrientation?.();
    dispatchView("recenter");
  }, [importedModel, dispatchView, onResetOrientation]);

  // Botão externo de recentrar (VoicePanel) também recentra a câmera.
  const firstRecenterSignalRef = useRef(true);
  useEffect(() => {
    if (firstRecenterSignalRef.current) {
      firstRecenterSignalRef.current = false;
      return;
    }
    dispatchView("recenter");
  }, [recenterSignal, dispatchView]);

  const handleImportedStatus = useCallback(
    (modelId: string, status: "loading" | "ready" | "error") =>
      setImportedStatus({ modelId, status }),
    [],
  );

  const handleGlbError = useCallback((kind: ModelKind) => {
    setAvailable((prev) => ({ ...prev, [kind]: false }));
  }, []);

  async function enterXr() {
    const renderer = rendererRef.current;
    const xr = typeof navigator !== "undefined" ? navigator.xr : undefined;
    if (!renderer || !xr || !xrMode || enteringXrRef.current || presenting) {
      return;
    }
    enteringXrRef.current = true;
    setXrError(null);
    let session: XRSession | null = null;
    try {
      session = await xr.requestSession(xrMode, {
        optionalFeatures: ["local-floor", "bounded-floor"],
      });
      if (!mountedRef.current) {
        // Desmontou enquanto a sessão abria: encerra, não apresenta
        // sobre canvas morto.
        await session.end().catch(() => undefined);
        return;
      }
      session.addEventListener("end", () => {
        if (mountedRef.current) setPresenting(false);
      });
      await renderer.xr.setSession(session);
      if (!mountedRef.current) {
        await session.end().catch(() => undefined);
        return;
      }
      setPresenting(true);
    } catch {
      // Sessão aberta mas setSession falhou: encerra p/ não deixar
      // apresentação órfã no headset sem UI p/ sair dela.
      if (session) void session.end().catch(() => undefined);
      if (!mountedRef.current) return;
      setPresenting(false);
      setXrError(
        "Não foi possível entrar na visualização imersiva (VR/AR). Verifique o dispositivo e tente novamente.",
      );
    } finally {
      enteringXrRef.current = false;
    }
  }

  const probing = available.face === null || available.dental === null;
  // Modelo efetivo: o escolhido se existir; senão o outro, se existir.
  const effectiveKind: ModelKind =
    available[chosen] === true
      ? chosen
      : available[chosen === "face" ? "dental" : "face"] === true
        ? chosen === "face"
          ? "dental"
          : "face"
        : chosen;
  const useGlb = !importedModel && available[effectiveKind] === true;
  // Trocar de .glb (ou voltar do importado p/ ele) recarrega o
  // arquivo: o "carregado"/"destaque casou" do anterior não pode
  // esconder o overlay nem o anel enquanto o novo ainda baixa.
  useEffect(() => {
    setGlbLoadedKind(null);
    setGlbMatched(false);
  }, [effectiveKind, useGlb]);
  const importedStatusValue =
    importedModel !== null && importedStatus.modelId === importedModel.id
      ? importedStatus.status
      : "loading";
  const importedReady =
    importedModel !== null && importedStatusValue === "ready";
  const showCanvas = webGl && (importedModel !== null || !probing);
  const showLoadingOverlay =
    webGl &&
    ((useGlb && glbLoadedKind !== effectiveKind && !probing) ||
      (importedModel !== null && importedStatusValue === "loading"));
  // Prontidão p/ captura (snapshot do TCLE): o canvas precisa estar
  // exibindo DE FATO o modelo atual — parse do importado em curso,
  // .glb carregando, sondagem inicial, contexto perdido, XR ou
  // viewer fora da viewport (frameloop parado: o buffer pode ter o
  // frame do modelo anterior) NÃO são capturáveis.
  const captureReady =
    webGl &&
    !contextLost &&
    !presenting &&
    visible &&
    (importedModel !== null
      ? importedStatusValue === "ready"
      : !probing && (!useGlb || glbLoadedKind === effectiveKind));
  const captureReadyCallbackRef = useRef(onCaptureReadinessChange);
  captureReadyCallbackRef.current = onCaptureReadinessChange;
  useEffect(() => {
    captureReadyCallbackRef.current?.(captureReady);
  }, [captureReady]);
  useEffect(() => {
    return () => captureReadyCallbackRef.current?.(false);
  }, []);

  const highlightLabel = state.highlight?.label ?? state.highlight?.structureId;

  function chooseKind(kind: ModelKind) {
    setChosen(kind);
    setUserChose(true);
    setGlbMatched(false);
    // Rosto/Arcada limpa o modelo importado em exibição.
    if (importedModel) onClearImported?.();
  }

  const viewButtons: { action: ViewAction; label: string }[] = [
    { action: "front", label: "Frente" },
    { action: "side", label: "Lateral" },
    { action: "top", label: "Superior" },
    { action: "bottom", label: "Inferior" },
  ];

  return (
    <div className="panel corners flex w-full flex-col overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 pt-3.5 sm:px-5">
        <p className="hud-label flex min-w-0 items-center gap-2.5">
          <span aria-hidden="true" className="status-dot status-dot--pulse" />
          <span className="truncate">
            {importedModel
              ? importedModel.display_name
              : MODEL_LABELS[effectiveKind]}
          </span>
        </p>
        <p className="font-mono text-[11px] tracking-[0.18em] text-fog uppercase">
          Expressão {expressionLabel(state.expression)} · Dia{" "}
          {state.timelineDay}
        </p>
      </div>

      {/* Alternância sempre visível: Rosto / Arcada / importado. */}
      <div
        className="flex flex-wrap gap-1.5 px-4 pt-3 sm:px-5"
        role="group"
        aria-label="Modelo 3D em exibição"
      >
        {(Object.keys(MODEL_URLS) as ModelKind[]).map((kind) => {
          const active = !importedModel && effectiveKind === kind;
          const suffix =
            available[kind] === true
              ? " (.glb)"
              : available[kind] === false
                ? " (ilustrativo)"
                : "";
          return (
            <button
              key={kind}
              type="button"
              onClick={() => chooseKind(kind)}
              aria-pressed={active}
              aria-label={`Exibir ${MODEL_LABELS[kind].toLowerCase()}${suffix}`}
              className={`min-h-11 rounded-[3px] border px-3.5 py-2 font-mono text-[11px] tracking-[0.14em] uppercase transition-colors duration-150 ${
                active
                  ? "border-pulse-dim bg-pulse/12 text-pulse"
                  : "border-line bg-panel-2/60 text-fog hover:border-line-strong hover:text-mist"
              }`}
            >
              {MODEL_LABELS[kind]}
              {suffix}
            </button>
          );
        })}
        {importedModel && (
          <span
            aria-current="true"
            className="inline-flex min-h-11 max-w-full items-center gap-2 rounded-[3px] border border-pulse-dim bg-pulse/12 px-3.5 py-2 font-mono text-[11px] tracking-[0.14em] text-pulse uppercase"
          >
            <span className="truncate">{importedModel.display_name}</span>
            <span className="shrink-0 text-fog">
              {modelFormatLabel(importedModel.format)}
            </span>
          </span>
        )}
      </div>

      {/* aria-hidden só no canvas (abaixo): as mensagens de
          carregando/erro deste contêiner precisam chegar ao leitor
          de tela. */}
      <div
        ref={containerRef}
        className="relative h-[26rem] w-full touch-none lg:h-[34rem]"
      >
        {!webGl ? (
          <div className="flex h-full items-center justify-center px-6 text-center font-mono text-xs tracking-[0.14em] text-fog uppercase">
            WebGL indisponível neste navegador — o modelo 3D não pode ser
            exibido
          </div>
        ) : !showCanvas ? (
          <div className="flex h-full items-center justify-center gap-3 font-mono text-xs tracking-[0.2em] text-fog uppercase">
            <span aria-hidden="true" className="status-dot status-dot--pulse blink-soft" />
            Carregando modelo 3D…
          </div>
        ) : (
          // preserveDrawingBuffer: mantém o último frame legível para
          // o snapshot do TCLE (Parte 4, canvas.toDataURL). Custo: o
          // buffer de desenho não é descartado entre frames — pequeno
          // custo extra de memória/GPU, aceito para a captura.
          // xr.enabled + referência "local": na sessão imersiva o
          // modelo fica à frente do usuário (offset no grupo abaixo).
          // Frameloop: "always" só apresentando XR (head tracking);
          // visível = on-demand (invalidate em interação/voz/damping);
          // fora da viewport = parado. Mesh densa em repouso não
          // queima GPU/bateria a 60 fps.
          <div aria-hidden="true" className="h-full w-full">
          <Canvas
            camera={{ position: [0, 0, CAMERA_DISTANCE], fov: 45 }}
            dpr={dpr}
            frameloop={presenting ? "always" : visible ? "demand" : "never"}
            gl={{ preserveDrawingBuffer: true }}
            onCreated={({ gl }) => {
              gl.xr.enabled = true;
              gl.xr.setReferenceSpaceType("local");
              rendererRef.current = gl;
              setRendererReady(true);
              gl.xr.addEventListener("sessionstart", () =>
                setPresenting(true),
              );
              gl.xr.addEventListener("sessionend", () =>
                setPresenting(false),
              );
              // GPU sem memória (mesh de scanner gigante) perde o
              // contexto: sem isto o canvas congelava em silêncio.
              gl.domElement.addEventListener("webglcontextlost", (event) => {
                event.preventDefault();
                if (mountedRef.current) setContextLost(true);
              });
              // O preventDefault acima permite a restauração: se o
              // navegador restaurar o contexto (o three reinicializa
              // e re-sobe os recursos), o overlay de erro não pode
              // continuar bloqueando um canvas já recuperado.
              gl.domElement.addEventListener(
                "webglcontextrestored",
                () => {
                  if (mountedRef.current) {
                    setContextLost(false);
                    invalidate();
                  }
                },
              );
            }}
          >
            <color attach="background" args={["#070e14"]} />
            <ambientLight intensity={0.75} />
            <directionalLight position={[5, 5, 5]} intensity={1.1} />
            <directionalLight position={[-5, -2, 3]} intensity={0.35} />
            <CameraRig viewCommand={viewCommand} presenting={presenting} />
            {/* Em XR: modelo à frente do usuário, menor; fora, normal. */}
            <group
              position={presenting ? [0, -0.05, -1.6] : [0, 0, 0]}
              scale={presenting ? 0.55 : 1}
            >
              <Stage state={state}>
                {importedModel ? (
                  <>
                    <ImportedModelView
                      key={importedModel.id}
                      imported={importedModel}
                      state={state}
                      markers={markers}
                      onHighlightMatch={setGlbMatched}
                      onStatusChange={handleImportedStatus}
                    />
                    {/* Sem nó correspondente (ou formato sem cena
                        nomeada): anel + legenda. */}
                    {state.highlight && importedReady && !glbMatched && (
                      <HighlightRing
                        position={[0, 0, 1.15]}
                        radius={0.6}
                        color={safeColor(state.highlight.color)}
                      />
                    )}
                  </>
                ) : useGlb ? (
                  <>
                    <GlbModel
                      key={effectiveKind}
                      url={MODEL_URLS[effectiveKind]}
                      state={state}
                      markers={markers}
                      onError={() => handleGlbError(effectiveKind)}
                      onHighlightMatch={setGlbMatched}
                      onLoaded={() => setGlbLoadedKind(effectiveKind)}
                    />
                    {/* Sem nó correspondente no .glb: anel + legenda. */}
                    {state.highlight && !glbMatched && (
                      <HighlightRing
                        position={[0, 0, 1.15]}
                        radius={0.6}
                        color={safeColor(state.highlight.color)}
                      />
                    )}
                  </>
                ) : effectiveKind === "face" ? (
                  <>
                    <FallbackFace state={state} />
                    <Markers markers={markers} radius={0.055} />
                  </>
                ) : (
                  <>
                    <FallbackDental state={state} />
                    <Markers markers={markers} radius={0.055} />
                  </>
                )}
              </Stage>
            </group>
          </Canvas>
          </div>
        )}
        {showLoadingOverlay && (
          <div className="pointer-events-none absolute inset-0 flex items-center justify-center gap-3 font-mono text-xs tracking-[0.2em] text-fog uppercase">
            <span
              aria-hidden="true"
              className="status-dot status-dot--pulse blink-soft"
            />
            Carregando modelo 3D…
          </div>
        )}
        {webGl && importedModel && importedStatusValue === "error" && (
          <div
            role="alert"
            className="absolute inset-x-4 bottom-4 rounded-[3px] border border-danger/40 bg-danger/10 px-3.5 py-3 text-sm text-[#ffb4b4] sm:inset-x-5"
          >
            Não foi possível exibir este modelo importado. O arquivo pode
            estar corrompido ou em formato não suportado — volte para
            Rosto ou Arcada dentária acima.
          </div>
        )}
        {contextLost && (
          <div
            role="alert"
            className="absolute inset-0 flex flex-col items-center justify-center gap-4 bg-deep/90 px-6 text-center"
          >
            <p className="max-w-md text-sm leading-relaxed text-mist">
              O contexto gráfico (WebGL) foi perdido — o modelo pode ser
              pesado demais para este dispositivo. Recarregue a página
              ou exiba um modelo com menos detalhes.
            </p>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="btn-ghost min-h-11"
            >
              Recarregar página
            </button>
          </div>
        )}
      </div>

      {/* Barra de vistas + zoom + WebXR (alvos grandes p/ toque). */}
      <div className="flex flex-wrap items-center gap-1.5 border-t border-line px-4 py-3 sm:px-5">
        <div
          className="flex flex-wrap gap-1.5"
          role="group"
          aria-label="Vistas do modelo"
        >
          {viewButtons.map(({ action, label }) => (
            <button
              key={action}
              type="button"
              onClick={() => {
                // Vista pedida pelo usuário vence a rotação da voz:
                // zera o Stage p/ "Frente" ser a frente de verdade.
                onResetOrientation?.();
                dispatchView(action);
              }}
              disabled={!webGl || presenting}
              aria-label={`Vista ${label.toLowerCase()} do modelo`}
              className="min-h-11 rounded-[3px] border border-line bg-panel-2/60 px-4 py-2 font-mono text-[11px] tracking-[0.14em] text-mist uppercase transition-colors duration-150 hover:border-pulse-dim hover:text-ink disabled:cursor-not-allowed disabled:opacity-45"
            >
              {label}
            </button>
          ))}
          <button
            type="button"
            onClick={() => {
              onResetOrientation?.();
              dispatchView("recenter");
              onRecenter?.();
            }}
            disabled={!webGl || presenting}
            aria-label="Recentrar modelo e limpar destaque"
            className="min-h-11 rounded-[3px] border border-line bg-panel-2/60 px-4 py-2 font-mono text-[11px] tracking-[0.14em] text-mist uppercase transition-colors duration-150 hover:border-pulse-dim hover:text-ink disabled:cursor-not-allowed disabled:opacity-45"
          >
            Recentrar
          </button>
        </div>
        <div
          className="ml-auto flex flex-wrap items-center gap-1.5"
          role="group"
          aria-label="Zoom do modelo"
        >
          <button
            type="button"
            onClick={() => dispatchView("zoom-out")}
            disabled={!webGl || presenting}
            aria-label="Diminuir zoom do modelo"
            className="min-h-11 min-w-11 rounded-[3px] border border-line bg-panel-2/60 px-3 py-2 font-mono text-base text-mist transition-colors duration-150 hover:border-pulse-dim hover:text-ink disabled:cursor-not-allowed disabled:opacity-45"
          >
            −
          </button>
          <button
            type="button"
            onClick={() => dispatchView("zoom-in")}
            disabled={!webGl || presenting}
            aria-label="Aumentar zoom do modelo"
            className="min-h-11 min-w-11 rounded-[3px] border border-line bg-panel-2/60 px-3 py-2 font-mono text-base text-mist transition-colors duration-150 hover:border-pulse-dim hover:text-ink disabled:cursor-not-allowed disabled:opacity-45"
          >
            +
          </button>
          {webGl && xrMode && (
            <button
              type="button"
              onClick={() => void enterXr()}
              disabled={!rendererReady || presenting}
              aria-label="Entrar em VR/AR (visualização imersiva)"
              className="min-h-11 rounded-[3px] border border-pulse-dim bg-pulse/12 px-4 py-2 font-mono text-[11px] tracking-[0.14em] text-pulse uppercase transition-colors duration-150 hover:bg-pulse/20 disabled:cursor-not-allowed disabled:opacity-45"
            >
              {presenting ? "Em VR/AR…" : "Entrar em VR/AR"}
            </button>
          )}
        </div>
        <p className="w-full pt-1 font-mono text-[11px] tracking-[0.08em] text-fog">
          Arraste para girar · roda ou pinça para zoom
          {xrMode
            ? " · VR/AR é visualização imersiva do modelo"
            : ""}
        </p>
        {xrError && (
          <p className="alert-error w-full" role="alert">
            {xrError}
          </p>
        )}
      </div>

      <div className="flex flex-col gap-1.5 border-t border-line px-4 py-3.5 font-mono text-[11px] leading-relaxed tracking-[0.06em] text-fog sm:px-5">
        <p>
          {importedModel
            ? `Modelo importado: ${importedModel.display_name} · ${modelFormatLabel(importedModel.format)} · ${modelKindLabel(importedModel.kind)}`
            : useGlb
              ? `Modelo: ${MODEL_LABELS[effectiveKind].toLowerCase()} (.glb)`
              : `Modelo ilustrativo de ${MODEL_LABELS[effectiveKind].toLowerCase()} — arquivo .glb ausente em public/models.`}
          {" · "}Expressão: {expressionLabel(state.expression)}
          {" · "}Linha do tempo: dia {state.timelineDay}
        </p>
        {highlightLabel && (
          <p>
            Destaque:{" "}
            <span className="font-medium text-amber">{highlightLabel}</span>
          </p>
        )}
        {markers.length > 0 && (
          <ul className="flex max-h-20 flex-col gap-0.5 overflow-y-auto">
            {markers.slice(0, 200).map((marker) => (
              <li key={marker.id} className="flex items-center gap-2">
                <span
                  aria-hidden="true"
                  className="inline-block h-2 w-2 rounded-full"
                  style={{
                    backgroundColor: safeColor(marker.color, "#2ee6c8"),
                  }}
                />
                <span>{marker.label}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
