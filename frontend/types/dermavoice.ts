/**
 * Tipos do DermaVoice 3D/4D — Parte 1.
 * Espelham as tabelas criadas em backend/sql/001_init_dermavoice.sql.
 */

export type SpecialtyMode = "odonto" | "hof" | "both";

export type SessionMode = "odonto" | "hof";

export type ExpressionState =
  | "neutral"
  | "smile"
  | "frown"
  | "open_mouth"
  | "closed_eyes"
  | "speaking";

export interface Clinic {
  id: string;
  name: string;
  cnpj: string | null;
  cro_responsavel: string | null;
  /** Caminho da logo no bucket privado clinic-assets (Parte 4); null sem logo. */
  logo_storage_path: string | null;
  specialty_mode: SpecialtyMode;
  /** Papel do usuário logado nesta clínica — devolvido pelo GET /clinics do backend (auditoria de comunicação, 05/12/2026: o tipo não tinha o campo e a página fazia cast perdendo-o). */
  role?: string;
  /** UUID do usuário que criou a clínica (v1.6, bootstrap seguro). NULL só para clínicas criadas via SQL Editor. */
  created_by: string | null;
  created_at: string;
  updated_at: string;
}

export interface Patient {
  id: string;
  clinic_id: string;
  full_name: string;
  // Sem cpf_hash: nenhum endpoint devolve o hash ao frontend (F15,
  // 06/12/2026) e o frontend NUNCA envia CPF.
  birth_date: string | null;
  lgpd_consent_at: string | null;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface Marker3D {
  id: string;
  label: string;
  /** Posição [x, y, z] no espaço do modelo 3D. */
  position: [number, number, number];
  color?: string;
  note?: string;
}

export interface ClinicalSession {
  id: string;
  clinic_id: string;
  patient_id: string;
  professional_id: string;
  mode: SessionMode;
  timeline_day: number;
  expression_state: ExpressionState;
  markers_3d: Marker3D[];
  odontogram_data: Record<string, unknown>;
  notes: string | null;
  created_at: string;
  updated_at: string;
}

export interface ClinicalProtocol {
  id: string;
  /** NULL = protocolo global, visível para todas as clínicas. */
  clinic_id: string | null;
  title: string;
  area: SessionMode;
  source_ref: string | null;
  content: string;
  /** Coluna legada; a busca RAG oficial usa protocol_chunks.embedding. */
  embedding: number[] | null;
  created_at: string;
  updated_at: string;
}

/**
 * Documento de consentimento (TCLE) — Parte 4.
 * Espelha a resposta de GET/POST /clinics/{clinic_id}/documents.
 * O PDF fica no bucket privado clinical-docs; `storage_path` é só o
 * caminho interno (o download passa pelo backend, autenticado).
 */
export interface ConsentDocument {
  id: string;
  clinic_id?: string;
  /** Pode vir null na lista (documento antigo sem paciente vinculado). */
  patient_id: string | null;
  session_id: string | null;
  storage_path: string;
  signed_at: string | null;
  created_at: string;
  /** Presente na resposta de geração (POST .../documents/tcle). */
  download_url?: string;
}

/**
 * Item de orçamento — Parte 4. Dinheiro na resposta do backend é
 * string decimal ("1234.56"), nunca float, para não perder centavos.
 */
export interface BudgetItem {
  description: string;
  quantity: number;
  unit_price: string;
  line_total: string;
}

/**
 * Orçamento de tratamento — Parte 4.
 * Espelha a resposta de GET/POST /clinics/{clinic_id}/budgets.
 * Totais são calculados no servidor e chegam como string decimal.
 */
export interface TreatmentBudget {
  id: string;
  clinic_id?: string;
  patient_id?: string | null;
  session_id?: string | null;
  items: BudgetItem[];
  subtotal: string;
  discount_type?: "percent" | "amount" | null;
  discount_value?: string | number | null;
  discount_amount: string;
  total: string;
  currency: string;
  validity_days: number;
  valid_until: string;
  notes?: string | null;
  storage_path?: string | null;
  created_at?: string;
  /** Presente na resposta de geração (POST .../budgets). */
  download_url?: string;
}

export interface ProtocolChunk {
  id: string;
  protocol_id: string;
  /** NULL = chunk de protocolo global; herda o clinic_id do protocolo. */
  clinic_id: string | null;
  chunk_index: number;
  content: string;
  /** NULL até o embed_seed.py gerar o embedding (Parte 1: seed sem embedding). */
  embedding: number[] | null;
  /** Similaridade cosseno retornada por match_clinical_protocols (0–1). */
  similarity?: number;
  created_at: string;
  updated_at: string;
}
