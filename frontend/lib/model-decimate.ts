/**
 * Redução automática de STL no cliente (decimação por agrupamento
 * de vértices em grade — "vertex clustering").
 *
 * Módulo PURO de propósito: sem React, sem three, sem APIs só de
 * navegador. Compila e roda em Node (teste contra arquivo real) e no
 * navegador com o mesmo código. Só usa typed arrays / Map / DataView
 * / TextDecoder, disponíveis nos dois.
 *
 * Por quê: scanners intraorais exportam STL binário de ~90 MiB /
 * ~1,9 milhão de triângulos, acima do teto de importação de 30 MiB.
 * Em vez de recusar, a UI reduz aqui antes do upload: vértices que
 * caem na mesma célula de uma grade cúbica viram um só (centróide
 * dos pontos da célula), triângulos degenerados (dois vértices na
 * mesma célula, área zero) e duplicados são descartados. Forma,
 * escala e orientação são preservadas — coordenadas nunca são
 * recentradas nem rotacionadas; só a resolução da malha cai.
 *
 * Alvo padrão: no máximo 450 mil triângulos E no máximo 24 MiB de
 * STL binário (84 + 50n bytes) — folga sob o teto de 30 MiB do
 * servidor. Entrada aceita até 128 MiB (a UI valida antes; aqui é a
 * segunda camada). Se o modelo já couber no alvo, nada é reduzido:
 * a saída é só a re-codificação em STL binário válido (útil p/ STL
 * ASCII grande em bytes mas pequeno em triângulos).
 *
 * Memória: nada de array de objetos por triângulo. O binário é lido
 * direto do ArrayBuffer via DataView (sem copiar os vértices); o
 * ASCII vira um Float32Array (além do texto decodificado). Índices
 * de célula por triângulo num Uint32Array, centróides em
 * Float64Array, deduplicação com tabela hash de um Uint32 por slot.
 * Pico ≈ entrada + índices/tabela (~35 MiB na malha de referência
 * de 1,9 milhão de triângulos) + saída.
 *
 * Ponto isolado distante (triângulo perdido longe do modelo, comum
 * em scanner) não pode ditar a grade: a caixa envolvente é
 * conferida contra percentis amostrados dos vértices e, se um
 * outlier dominar a extensão, a grade usa a caixa robusta e as
 * coordenadas fora dela são grampeadas na borda ao acumular o
 * centróide — sem isso o modelo inteiro colapsava em meia dúzia de
 * triângulos e a importação "funcionava" com lixo.
 *
 * Não trava a aba: o trabalho é fatiado e cede ao event loop entre
 * fatias (progresso e botão cancelar continuam vivos). Progresso é
 * fração 0–1 monotônica; cancelamento via AbortSignal lança erro
 * com name "AbortError" (mesmo padrão do upload XHR).
 */

/** Teto de triângulos da saída reduzida. */
export const STL_DECIMATE_MAX_TRIANGLES = 450_000;

/** Teto de bytes da saída reduzida (24 MiB, folga sob os 30 MiB). */
export const STL_DECIMATE_MAX_BYTES = 24 * 1024 * 1024;

/** Teto de bytes da entrada aceita para redução (128 MiB). */
export const STL_DECIMATE_MAX_INPUT_BYTES = 128 * 1024 * 1024;

export type StlDecimateErrorCode =
  | "invalid_stl"
  | "empty_stl"
  | "input_too_large"
  | "no_valid_triangles";

/**
 * Erro tipado da redução. A mensagem já é pt-BR amigável e pode ir
 * direto para a tela (nunca contém detalhe cru do arquivo).
 */
export class StlDecimateError extends Error {
  readonly code: StlDecimateErrorCode;

  constructor(code: StlDecimateErrorCode, message: string) {
    super(message);
    this.name = "StlDecimateError";
    this.code = code;
  }
}

export interface StlDecimateResult {
  /** STL binário válido: 84 + 50 × finalTriangles bytes. */
  buffer: ArrayBuffer;
  /** Triângulos declarados/parseados na entrada. */
  originalTriangles: number;
  /** Triângulos na saída (≤ alvo, sem degenerados/duplicados). */
  finalTriangles: number;
}

export interface StlDecimateOptions {
  maxTriangles?: number;
  maxBytes?: number;
  /** Fração concluída 0–1, monotônica. */
  onProgress?: (fraction: number) => void;
  signal?: AbortSignal;
}

const HEADER_BYTES = 84;
const TRIANGLE_BYTES = 50;
const CHUNK_TRIANGLES = 32_768;
/** Base da chave de célula (índice por eixo < base; chave < 2^42). */
const CELL_KEY_BASE = 16_384;
const MAX_RESOLUTION = 8_192;

function invalidStl(): StlDecimateError {
  return new StlDecimateError(
    "invalid_stl",
    "O arquivo STL está inválido ou corrompido e não pôde ser reduzido. Exporte o modelo novamente e tente outra vez.",
  );
}

function abortError(): Error {
  const err = new Error("redução cancelada");
  err.name = "AbortError";
  return err;
}

/** Fonte de vértices: binário lido via DataView ou ASCII em array. */
interface StlSource {
  triangles: number;
  view: DataView | null;
  positions: Float32Array | null;
}

/** Lê os 9 componentes do triângulo `index` para `out`. */
function readTriangle(source: StlSource, index: number, out: Float64Array) {
  if (source.positions) {
    const base = index * 9;
    for (let k = 0; k < 9; k += 1) out[k] = source.positions[base + k];
    return;
  }
  const view = source.view as DataView;
  // Registro binário: normal (12 B) + 3 vértices (36 B) + atributo.
  const base = HEADER_BYTES + index * TRIANGLE_BYTES + 12;
  for (let k = 0; k < 9; k += 1) {
    out[k] = view.getFloat32(base + k * 4, true);
  }
}

interface ProgressReporter {
  report: (fraction: number) => void;
  /** Cede ao event loop se a fatia atual já passou de ~24 ms. */
  maybeYield: () => Promise<void>;
  checkAborted: () => void;
}

function makeProgress(options: StlDecimateOptions): ProgressReporter {
  let lastReported = -1;
  let lastYield = Date.now();
  const checkAborted = () => {
    if (options.signal?.aborted) throw abortError();
  };
  return {
    checkAborted,
    report(fraction: number) {
      const clamped = Math.min(1, Math.max(0, fraction));
      // Monotônico e sem inundar a UI: só reporta avanço visível.
      if (clamped > lastReported && clamped - lastReported >= 0.005) {
        lastReported = clamped;
        options.onProgress?.(clamped);
      } else if (clamped === 1 && lastReported < 1) {
        lastReported = 1;
        options.onProgress?.(1);
      }
    },
    async maybeYield() {
      checkAborted();
      const now = Date.now();
      if (now - lastYield >= 24) {
        lastYield = now;
        await new Promise<void>((resolve) => {
          globalThis.setTimeout(() => resolve(), 0);
        });
        checkAborted();
      }
    },
  };
}

// ---------------------------------------------------------------------------
// Parse da entrada (binário exato ou ASCII)
// ---------------------------------------------------------------------------

const NUMBER_TOKEN =
  /[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|[+-]?(?:nan|inf(?:inity)?)/iy;

function parseNumberToken(token: string): number {
  const lower = token.toLowerCase();
  if (lower.includes("nan")) return Number.NaN;
  if (lower.includes("inf")) {
    return lower.startsWith("-") ? Number.NEGATIVE_INFINITY : Number.POSITIVE_INFINITY;
  }
  return Number(token);
}

async function parseAsciiStl(
  input: ArrayBuffer,
  progress: ProgressReporter,
): Promise<StlSource> {
  const text = new TextDecoder("utf-8").decode(input);
  const head = text.slice(0, 1024).replace(/^\uFEFF/, "").trimStart();
  if (!/^solid(\s|$)/i.test(head) || !/endsolid/i.test(text.slice(-4096))) {
    throw invalidStl();
  }
  if (!/facet/i.test(text)) throw invalidStl();

  // Começa depois da 1ª linha ("solid <nome>"): o nome não é vértice.
  let pos = text.indexOf("\n");
  pos = pos === -1 ? text.length : pos + 1;

  // Componentes (floats): pré-aloca pela estimativa do tamanho do
  // texto (ASCII típico ≈ 150 bytes/triângulo ⇒ ~bytes/16 floats)
  // p/ não pagar cópias de crescimento dobrando; cresce se faltar.
  let capacity = Math.min(
    Math.max(1 << 20, Math.floor(input.byteLength / 16)),
    1 << 25,
  );
  let positions = new Float32Array(capacity);
  let components = 0;
  let vertices = 0;

  // Backend aceita solid/facet/vertex em qualquer caixa: idem aqui.
  const vertexToken = /vertex/gi;
  for (;;) {
    vertexToken.lastIndex = pos;
    const found = vertexToken.exec(text);
    if (!found) break;
    const at = found.index;
    const before = at > 0 ? text[at - 1] : " ";
    const after = text[at + 6] ?? " ";
    pos = at + 6;
    // "vertex" dentro de outra palavra não é vértice.
    if (!/\s/.test(before) || !/\s/.test(after)) continue;
    for (let axis = 0; axis < 3; axis += 1) {
      while (pos < text.length && /\s/.test(text[pos])) pos += 1;
      NUMBER_TOKEN.lastIndex = pos;
      const match = NUMBER_TOKEN.exec(text);
      if (!match) throw invalidStl();
      pos = NUMBER_TOKEN.lastIndex;
      if (components === capacity) {
        capacity *= 2;
        const grown = new Float32Array(capacity);
        grown.set(positions);
        positions = grown;
      }
      positions[components] = parseNumberToken(match[0]);
      components += 1;
    }
    vertices += 1;
    // Teto de vértices do ASCII: formatação mínima patológica
    // (" vertex 0 0 0" repetido) caberia ~9,5 milhões de vértices
    // em 128 MiB e estouraria a memória da aba entre texto +
    // posições. Binário de 128 MiB tem no máximo ~2,7 milhões de
    // triângulos; acima de 4 milhões aqui é arquivo fora do uso
    // real de scanner — recusa clara em vez de travar a aba.
    if (vertices > 12_000_000) {
      throw new StlDecimateError(
        "input_too_large",
        "Arquivo STL com triângulos demais para redução automática. Exporte o modelo com menos detalhes e tente novamente.",
      );
    }
    if (vertices % (CHUNK_TRIANGLES * 3) === 0) {
      progress.report(0.04 * Math.min(1, pos / text.length));
      await progress.maybeYield();
    }
  }

  if (vertices === 0) {
    throw new StlDecimateError(
      "empty_stl",
      "O arquivo STL não contém triângulos. Exporte o modelo novamente e tente outra vez.",
    );
  }
  if (vertices % 3 !== 0) throw invalidStl();
  return {
    triangles: vertices / 3,
    view: null,
    // subarray, não slice: slice copiava o array inteiro (pico de
    // memória dobrado) só p/ aparar a capacidade excedente.
    positions: positions.subarray(0, components),
  };
}

async function parseStl(
  input: ArrayBuffer,
  progress: ProgressReporter,
): Promise<StlSource> {
  if (input.byteLength === 0) {
    throw new StlDecimateError(
      "empty_stl",
      "O arquivo STL está vazio. Escolha outro arquivo.",
    );
  }
  if (input.byteLength >= HEADER_BYTES) {
    const view = new DataView(input);
    const declared = view.getUint32(80, true);
    // Binário válido tem tamanho EXATO 84 + 50n. O cabeçalho pode
    // começar com "solid" (exportadores fazem isso) — o tamanho
    // exato decide, não o cabeçalho.
    if (declared > 0 && HEADER_BYTES + TRIANGLE_BYTES * declared === input.byteLength) {
      return { triangles: declared, view, positions: null };
    }
    if (declared === 0 && input.byteLength === HEADER_BYTES) {
      throw new StlDecimateError(
        "empty_stl",
        "O arquivo STL não contém triângulos. Exporte o modelo novamente e tente outra vez.",
      );
    }
  }
  return parseAsciiStl(input, progress);
}

// ---------------------------------------------------------------------------
// Varredura: validade, caixa envolvente (robusta), aresta típica
// ---------------------------------------------------------------------------

interface ScanResult {
  /** 1 = triângulo finito e com área > 0. */
  usable: Uint8Array;
  usableTriangles: number;
  /**
   * Canto mínimo da grade e lado do cubo da grade. Normalmente a
   * caixa envolvente real; com outlier distante dominando a
   * extensão, a caixa robusta por percentis (ver scanSource).
   */
  min: [number, number, number];
  maxDim: number;
  /** Aresta típica amostrada (média aparada) (estimativa da resolução inicial). */
  typicalEdge: number;
}

async function scanSource(
  source: StlSource,
  progress: ProgressReporter,
  progressFrom: number,
  progressTo: number,
): Promise<ScanResult> {
  const usable = new Uint8Array(source.triangles);
  const min: [number, number, number] = [Infinity, Infinity, Infinity];
  const max: [number, number, number] = [-Infinity, -Infinity, -Infinity];
  const tri = new Float64Array(9);
  let usableTriangles = 0;
  // Amostra ~20 mil triângulos (não todos): aresta típica e
  // percentis dos vértices p/ a caixa robusta anti-outlier.
  const stride = Math.max(1, Math.floor(source.triangles / 20_000));
  const sampleCapacity = Math.ceil(source.triangles / stride) + 1;
  const sampledEdges = new Float64Array(sampleCapacity * 3);
  let sampledEdgeCount = 0;
  const sampledVertices = new Float64Array(sampleCapacity * 9);
  let sampledVertexCount = 0;

  for (let start = 0; start < source.triangles; start += CHUNK_TRIANGLES) {
    const end = Math.min(source.triangles, start + CHUNK_TRIANGLES);
    for (let i = start; i < end; i += 1) {
      readTriangle(source, i, tri);
      let finite = true;
      for (let k = 0; k < 9; k += 1) {
        if (!Number.isFinite(tri[k])) {
          finite = false;
          break;
        }
      }
      // Vértice não-finito (NaN/Infinity): triângulo descartado com
      // segurança, nunca entra na caixa nem na grade.
      if (!finite) continue;
      // Área zero (colinear/coincidente): degenerado, fora.
      const ux = tri[3] - tri[0];
      const uy = tri[4] - tri[1];
      const uz = tri[5] - tri[2];
      const vx = tri[6] - tri[0];
      const vy = tri[7] - tri[1];
      const vz = tri[8] - tri[2];
      const cx = uy * vz - uz * vy;
      const cy = uz * vx - ux * vz;
      const cz = ux * vy - uy * vx;
      if (cx === 0 && cy === 0 && cz === 0) continue;

      usable[i] = 1;
      usableTriangles += 1;
      for (let v = 0; v < 3; v += 1) {
        for (let axis = 0; axis < 3; axis += 1) {
          const value = tri[v * 3 + axis];
          if (value < min[axis]) min[axis] = value;
          if (value > max[axis]) max[axis] = value;
        }
      }
      if (i % stride === 0) {
        for (let e = 0; e < 3; e += 1) {
          const a = e * 3;
          const b = ((e + 1) % 3) * 3;
          sampledEdges[sampledEdgeCount] = Math.hypot(
            tri[a] - tri[b],
            tri[a + 1] - tri[b + 1],
            tri[a + 2] - tri[b + 2],
          );
          sampledEdgeCount += 1;
        }
        sampledVertices.set(tri, sampledVertexCount * 3);
        sampledVertexCount += 3;
      }
    }
    progress.report(
      progressFrom +
        (progressTo - progressFrom) * (end / source.triangles),
    );
    await progress.maybeYield();
  }

  if (usableTriangles === 0) {
    throw new StlDecimateError(
      "no_valid_triangles",
      "O arquivo STL não contém triângulos válidos para importar. Exporte o modelo novamente e tente outra vez.",
    );
  }
  let maxDim = Math.max(max[0] - min[0], max[1] - min[1], max[2] - min[2]);
  if (!Number.isFinite(maxDim) || maxDim <= 0) {
    throw new StlDecimateError(
      "no_valid_triangles",
      "O arquivo STL não contém geometria aproveitável. Exporte o modelo novamente e tente outra vez.",
    );
  }

  // Aresta típica: média aparada da amostra (fora o 1% maior). A
  // média crua era arrastada por arestas gigantes de triângulos
  // isolados; a mediana pura subestimava a célula e custava
  // tentativas extras na malha real (medido: 1,5 s → 4 s).
  let typicalEdge = 0;
  if (sampledEdgeCount > 0) {
    const sorted = sampledEdges.slice(0, sampledEdgeCount).sort();
    const keptEdges = Math.max(1, Math.floor(sampledEdgeCount * 0.99));
    let edgeSum = 0;
    for (let e = 0; e < keptEdges; e += 1) edgeSum += sorted[e];
    typicalEdge = edgeSum / keptEdges;
  }

  // Caixa robusta: percentis 0,1/99,9 dos vértices amostrados. Se
  // a extensão real for >10× a robusta, um ponto isolado distante
  // está ditando a grade (célula gigante ⇒ modelo colapsa em meia
  // dúzia de triângulos). Nesse caso a grade cobre a caixa robusta
  // com 10% de margem de cada lado; vértice fora dela é grampeado
  // na borda no agrupamento. Modelo legítimo (mesmo longo/fino ou
  // com partes separadas) não chega perto do fator 10.
  if (sampledVertexCount >= 300) {
    const robustMin: [number, number, number] = [0, 0, 0];
    const robustMax: [number, number, number] = [0, 0, 0];
    for (let axis = 0; axis < 3; axis += 1) {
      const axisValues = new Float64Array(sampledVertexCount);
      for (let v = 0; v < sampledVertexCount; v += 1) {
        axisValues[v] = sampledVertices[v * 3 + axis];
      }
      axisValues.sort();
      robustMin[axis] =
        axisValues[Math.floor(sampledVertexCount * 0.001)];
      robustMax[axis] =
        axisValues[Math.min(
          sampledVertexCount - 1,
          Math.ceil(sampledVertexCount * 0.999),
        )];
    }
    const robustDim = Math.max(
      robustMax[0] - robustMin[0],
      robustMax[1] - robustMin[1],
      robustMax[2] - robustMin[2],
    );
    if (robustDim > 0 && maxDim > robustDim * 10) {
      const margin = robustDim * 0.1;
      min[0] = robustMin[0] - margin;
      min[1] = robustMin[1] - margin;
      min[2] = robustMin[2] - margin;
      maxDim = robustDim + margin * 2;
    }
  }

  return { usable, usableTriangles, min, maxDim, typicalEdge };
}

// ---------------------------------------------------------------------------
// Agrupamento em grade (uma tentativa de resolução)
// ---------------------------------------------------------------------------

interface ClusterResult {
  /** Triples de índices de célula, compactados (finalTriangles × 3). */
  ids: Uint32Array;
  /** Centróide por célula (cellCount × 3). */
  centroids: Float64Array;
  finalTriangles: number;
}

async function clusterAtResolution(
  source: StlSource,
  scan: ScanResult,
  resolution: number,
  progress: ProgressReporter,
  progressFrom: number,
  progressTo: number,
): Promise<ClusterResult> {
  const cellSize = scan.maxDim / resolution;
  const [minX, minY, minZ] = scan.min;
  // Teto do cubo da grade: coordenada fora da caixa (outlier que a
  // caixa robusta excluiu) é grampeada aqui ao acumular o
  // centróide — sem o grampo, um vértice a 1e6 arrastava o
  // centróide da célula de borda para longe do modelo.
  const maxX = minX + scan.maxDim;
  const maxY = minY + scan.maxDim;
  const maxZ = minZ + scan.maxDim;
  const cellIndex = new Map<number, number>();
  let cellCapacity = 1 << 18;
  let sums = new Float64Array(cellCapacity * 3);
  let counts = new Uint32Array(cellCapacity);
  let cellCount = 0;
  const ids = new Uint32Array(source.triangles * 3);
  let kept = 0;
  const tri = new Float64Array(9);
  const triIds = new Uint32Array(3);

  const clusterEnd = progressFrom + (progressTo - progressFrom) * 0.85;
  for (let start = 0; start < source.triangles; start += CHUNK_TRIANGLES) {
    const end = Math.min(source.triangles, start + CHUNK_TRIANGLES);
    for (let i = start; i < end; i += 1) {
      if (!scan.usable[i]) continue;
      readTriangle(source, i, tri);
      for (let v = 0; v < 3; v += 1) {
        const x = Math.min(maxX, Math.max(minX, tri[v * 3]));
        const y = Math.min(maxY, Math.max(minY, tri[v * 3 + 1]));
        const z = Math.min(maxZ, Math.max(minZ, tri[v * 3 + 2]));
        const ix = Math.min(
          resolution,
          Math.max(0, Math.floor((x - minX) / cellSize)),
        );
        const iy = Math.min(
          resolution,
          Math.max(0, Math.floor((y - minY) / cellSize)),
        );
        const iz = Math.min(
          resolution,
          Math.max(0, Math.floor((z - minZ) / cellSize)),
        );
        const key = (ix * CELL_KEY_BASE + iy) * CELL_KEY_BASE + iz;
        let id = cellIndex.get(key);
        if (id === undefined) {
          if (cellCount === cellCapacity) {
            cellCapacity *= 2;
            const grownSums = new Float64Array(cellCapacity * 3);
            grownSums.set(sums);
            sums = grownSums;
            const grownCounts = new Uint32Array(cellCapacity);
            grownCounts.set(counts);
            counts = grownCounts;
          }
          id = cellCount;
          cellCount += 1;
          cellIndex.set(key, id);
        }
        sums[id * 3] += x;
        sums[id * 3 + 1] += y;
        sums[id * 3 + 2] += z;
        counts[id] += 1;
        triIds[v] = id;
      }
      // Degenerado na grade: dois vértices na mesma célula.
      if (
        triIds[0] !== triIds[1] &&
        triIds[1] !== triIds[2] &&
        triIds[0] !== triIds[2]
      ) {
        ids[kept * 3] = triIds[0];
        ids[kept * 3 + 1] = triIds[1];
        ids[kept * 3 + 2] = triIds[2];
        kept += 1;
      }
    }
    progress.report(
      progressFrom + (clusterEnd - progressFrom) * (end / source.triangles),
    );
    await progress.maybeYield();
  }

  // Centróide por célula (no lugar, sobre as somas).
  for (let id = 0; id < cellCount; id += 1) {
    const count = counts[id];
    sums[id * 3] /= count;
    sums[id * 3 + 1] /= count;
    sums[id * 3 + 2] /= count;
  }

  // Deduplicação + área zero dos centróides, com tabela hash própria
  // em typed array (sem Set de strings por triângulo). Chave é o
  // triple ordenado de células: mesmo conjunto = mesmo triângulo,
  // qualquer que seja a ordem/orientação original. A tabela guarda
  // só o índice (+1) do triângulo já compactado em `ids` — um
  // Uint32 por slot em vez do triple (a tabela era o maior bloco
  // transitório: ~50 MiB na malha de referência, agora ~17 MiB).
  // A compactação escreve atrás do ponteiro de leitura
  // (finalTriangles ≤ i), então o triple guardado nunca é
  // sobrescrito antes da comparação.
  let tableCapacity = 1;
  while (tableCapacity < kept * 2) tableCapacity *= 2;
  const table = new Uint32Array(tableCapacity);
  const mask = tableCapacity - 1;
  let finalTriangles = 0;

  for (let start = 0; start < kept; start += CHUNK_TRIANGLES) {
    const end = Math.min(kept, start + CHUNK_TRIANGLES);
    for (let i = start; i < end; i += 1) {
      const a = ids[i * 3];
      const b = ids[i * 3 + 1];
      const c = ids[i * 3 + 2];
      // Área zero entre centróides (células distintas, pontos
      // colineares/coincidentes na fronteira): degenerado, fora.
      const ax = sums[a * 3];
      const ay = sums[a * 3 + 1];
      const az = sums[a * 3 + 2];
      const ux = sums[b * 3] - ax;
      const uy = sums[b * 3 + 1] - ay;
      const uz = sums[b * 3 + 2] - az;
      const vx = sums[c * 3] - ax;
      const vy = sums[c * 3 + 1] - ay;
      const vz = sums[c * 3 + 2] - az;
      if (
        uy * vz - uz * vy === 0 &&
        uz * vx - ux * vz === 0 &&
        ux * vy - uy * vx === 0
      ) {
        continue;
      }
      // Ordena o triple (3 valores, rede de comparações).
      let s0 = a;
      let s1 = b;
      let s2 = c;
      if (s0 > s1) [s0, s1] = [s1, s0];
      if (s1 > s2) [s1, s2] = [s2, s1];
      if (s0 > s1) [s0, s1] = [s1, s0];
      let slot =
        (Math.imul(s0 + 1, 0x9e3779b1) ^
          Math.imul(s1 + 1, 0x85ebca6b) ^
          Math.imul(s2 + 1, 0xc2b2ae35)) &
        mask;
      for (;;) {
        const stored = table[slot];
        if (stored === 0) {
          table[slot] = finalTriangles + 1;
          ids[finalTriangles * 3] = a;
          ids[finalTriangles * 3 + 1] = b;
          ids[finalTriangles * 3 + 2] = c;
          finalTriangles += 1;
          break;
        }
        // Triple guardado (ordem original): ordena p/ comparar.
        const base = (stored - 1) * 3;
        let t0 = ids[base];
        let t1 = ids[base + 1];
        let t2 = ids[base + 2];
        if (t0 > t1) [t0, t1] = [t1, t0];
        if (t1 > t2) [t1, t2] = [t2, t1];
        if (t0 > t1) [t0, t1] = [t1, t0];
        if (t0 === s0 && t1 === s1 && t2 === s2) {
          break; // duplicado
        }
        slot = (slot + 1) & mask;
      }
    }
    progress.report(
      clusterEnd + (progressTo - clusterEnd) * (kept === 0 ? 1 : end / kept),
    );
    await progress.maybeYield();
  }

  // Aparado: o resultado pode ficar retido (bestUnder) enquanto a
  // próxima tentativa aloca os próprios arrays — reter `ids` no
  // tamanho da malha de entrada dobrava o pico entre tentativas.
  return {
    ids: ids.slice(0, finalTriangles * 3),
    centroids: sums.slice(0, cellCount * 3),
    finalTriangles,
  };
}

// ---------------------------------------------------------------------------
// Escrita do STL binário de saída
// ---------------------------------------------------------------------------

function writeHeader(view: DataView, triangles: number) {
  // Cabeçalho zerado de propósito: nada de "solid" (parsers antigos
  // confundem binário com ASCII pelo cabeçalho).
  view.setUint32(80, triangles, true);
}

function writeTriangle(
  view: DataView,
  index: number,
  tri: Float64Array,
) {
  const ux = tri[3] - tri[0];
  const uy = tri[4] - tri[1];
  const uz = tri[5] - tri[2];
  const vx = tri[6] - tri[0];
  const vy = tri[7] - tri[1];
  const vz = tri[8] - tri[2];
  let nx = uy * vz - uz * vy;
  let ny = uz * vx - ux * vz;
  let nz = ux * vy - uy * vx;
  const length = Math.hypot(nx, ny, nz);
  if (length > 0 && Number.isFinite(length)) {
    nx /= length;
    ny /= length;
    nz /= length;
  } else {
    nx = 0;
    ny = 0;
    nz = 0;
  }
  const base = HEADER_BYTES + index * TRIANGLE_BYTES;
  view.setFloat32(base, nx, true);
  view.setFloat32(base + 4, ny, true);
  view.setFloat32(base + 8, nz, true);
  for (let k = 0; k < 9; k += 1) {
    view.setFloat32(base + 12 + k * 4, tri[k], true);
  }
  view.setUint16(base + 48, 0, true);
}

async function writeClustered(
  cluster: ClusterResult,
  progress: ProgressReporter,
): Promise<ArrayBuffer> {
  const buffer = new ArrayBuffer(
    HEADER_BYTES + TRIANGLE_BYTES * cluster.finalTriangles,
  );
  const view = new DataView(buffer);
  writeHeader(view, cluster.finalTriangles);
  const tri = new Float64Array(9);
  for (
    let start = 0;
    start < cluster.finalTriangles;
    start += CHUNK_TRIANGLES
  ) {
    const end = Math.min(cluster.finalTriangles, start + CHUNK_TRIANGLES);
    for (let i = start; i < end; i += 1) {
      for (let v = 0; v < 3; v += 1) {
        const id = cluster.ids[i * 3 + v];
        tri[v * 3] = cluster.centroids[id * 3];
        tri[v * 3 + 1] = cluster.centroids[id * 3 + 1];
        tri[v * 3 + 2] = cluster.centroids[id * 3 + 2];
      }
      writeTriangle(view, i, tri);
    }
    progress.report(0.88 + 0.12 * (end / cluster.finalTriangles));
    await progress.maybeYield();
  }
  return buffer;
}

/** Re-codifica sem reduzir (já cabe no alvo), descartando inválidos. */
async function writeUnreduced(
  source: StlSource,
  scan: ScanResult,
  progress: ProgressReporter,
): Promise<ArrayBuffer> {
  const buffer = new ArrayBuffer(
    HEADER_BYTES + TRIANGLE_BYTES * scan.usableTriangles,
  );
  const view = new DataView(buffer);
  writeHeader(view, scan.usableTriangles);
  const tri = new Float64Array(9);
  let written = 0;
  for (let start = 0; start < source.triangles; start += CHUNK_TRIANGLES) {
    const end = Math.min(source.triangles, start + CHUNK_TRIANGLES);
    for (let i = start; i < end; i += 1) {
      if (!scan.usable[i]) continue;
      readTriangle(source, i, tri);
      writeTriangle(view, written, tri);
      written += 1;
    }
    progress.report(0.2 + 0.8 * (end / source.triangles));
    await progress.maybeYield();
  }
  return buffer;
}

// ---------------------------------------------------------------------------
// Entrada pública
// ---------------------------------------------------------------------------

/**
 * Reduz um STL (binário ou ASCII) para caber no alvo, ou só
 * re-codifica em binário se já couber. Lança StlDecimateError
 * (pt-BR) p/ arquivo inválido/vazio/grande demais e erro
 * "AbortError" se o signal cancelar.
 */
export async function decimateStl(
  input: ArrayBuffer,
  options: StlDecimateOptions = {},
): Promise<StlDecimateResult> {
  const maxTriangles = options.maxTriangles ?? STL_DECIMATE_MAX_TRIANGLES;
  const maxBytes = options.maxBytes ?? STL_DECIMATE_MAX_BYTES;
  if (
    !Number.isInteger(maxTriangles) ||
    maxTriangles < 1 ||
    !Number.isInteger(maxBytes) ||
    maxBytes < HEADER_BYTES + TRIANGLE_BYTES
  ) {
    throw new RangeError("alvo de redução inválido");
  }
  const target = Math.min(
    maxTriangles,
    Math.floor((maxBytes - HEADER_BYTES) / TRIANGLE_BYTES),
  );
  if (input.byteLength > STL_DECIMATE_MAX_INPUT_BYTES) {
    throw new StlDecimateError(
      "input_too_large",
      "Arquivo STL grande demais para redução automática: o limite é 128 MiB. Exporte o modelo com menos detalhes e tente novamente.",
    );
  }

  const progress = makeProgress(options);
  progress.checkAborted();
  progress.report(0.01);
  const source = await parseStl(input, progress);
  const originalTriangles = source.triangles;
  const scan = await scanSource(source, progress, 0.04, 0.1);

  // Já cabe: não reduz (quem decide chamar é a UI, pelo tamanho do
  // arquivo; ASCII pode passar de 30 MiB com poucos triângulos).
  if (scan.usableTriangles <= target) {
    const buffer = await writeUnreduced(source, scan, progress);
    progress.report(1);
    return {
      buffer,
      originalTriangles,
      finalTriangles: scan.usableTriangles,
    };
  }

  // Resolução inicial estimada pela aresta típica: célula ≈ aresta
  // × √(original/alvo) (superfície: triângulos ∝ 1/célula²), com
  // folga de 6% p/ cair abaixo do alvo já na 1ª tentativa. Sem
  // aresta típica utilizável, √(alvo) × 0,55 (calibrado em malha
  // dentária real). As tentativas seguintes corrigem pelo medido.
  let resolution: number;
  if (scan.typicalEdge > 0 && Number.isFinite(scan.typicalEdge)) {
    resolution = Math.round(
      (scan.maxDim /
        (scan.typicalEdge *
          Math.sqrt(scan.usableTriangles / target))) *
        0.94,
    );
  } else {
    resolution = Math.round(Math.sqrt(target) * 0.55);
  }
  resolution = Math.min(MAX_RESOLUTION, Math.max(8, resolution));

  // Faixas de progresso por tentativa (a 1ª costuma bastar; se
  // refinar/engrossar, o progresso continua de onde parou).
  const attemptRanges: [number, number][] = [
    [0.1, 0.62],
    [0.62, 0.85],
    [0.85, 0.87],
    [0.87, 0.88],
  ];

  let bestUnder: ClusterResult | null = null;
  let accepted: ClusterResult | null = null;
  // Refinar (resolução maior) só nas primeiras tentativas; engrossar
  // até caber é obrigatório e pode repetir mais.
  for (let attempt = 0; attempt < 10 && !accepted; attempt += 1) {
    const [from, to] =
      attemptRanges[Math.min(attempt, attemptRanges.length - 1)];
    const cluster = await clusterAtResolution(
      source,
      scan,
      resolution,
      progress,
      from,
      to,
    );
    if (cluster.finalTriangles <= target) {
      if (!bestUnder || cluster.finalTriangles > bestUnder.finalTriangles) {
        bestUnder = cluster;
      }
      // Perto do alvo (≥72%) aceita: detalhe preservado sem outra
      // passagem pela malha inteira. Longe, refina uma vez ou duas.
      // Zero triângulos (grade grossa demais p/ a malha) sempre
      // refina, nunca aceita.
      if (
        cluster.finalTriangles > 0 &&
        (cluster.finalTriangles >= target * 0.72 || attempt >= 2)
      ) {
        accepted = cluster;
        break;
      }
      const refined =
        cluster.finalTriangles === 0
          ? resolution * 4
          : Math.floor(
              resolution * Math.sqrt(target / cluster.finalTriangles) * 0.98,
            );
      if (refined <= resolution || resolution >= MAX_RESOLUTION) {
        accepted = cluster;
        break;
      }
      resolution = Math.min(MAX_RESOLUTION, refined);
    } else {
      // Acima do alvo: engrossa proporcional ao excesso medido.
      let coarser = Math.floor(
        resolution * Math.sqrt(target / cluster.finalTriangles) * 0.96,
      );
      if (coarser >= resolution) coarser = resolution - 1;
      if (coarser < 1) {
        // Grade mínima ainda acima do alvo é impossível na prática
        // (resolução 1 ⇒ ≤8 células); se acontecer, usa o melhor
        // resultado abaixo do alvo já medido, se houver.
        accepted = bestUnder;
        break;
      }
      resolution = coarser;
    }
  }

  // Grade não é monotônica ao triângulo: fica o melhor resultado
  // abaixo do alvo já medido, não necessariamente o último.
  const chosen =
    accepted && bestUnder
      ? accepted.finalTriangles >= bestUnder.finalTriangles
        ? accepted
        : bestUnder
      : (accepted ?? bestUnder);
  if (!chosen || chosen.finalTriangles === 0) {
    throw new StlDecimateError(
      "no_valid_triangles",
      "Não foi possível reduzir este STL para importação. Exporte o modelo com menos detalhes e tente novamente.",
    );
  }
  const buffer = await writeClustered(chosen, progress);
  progress.report(1);
  return {
    buffer,
    originalTriangles,
    finalTriangles: chosen.finalTriangles,
  };
}
