-- ============================================================================
-- DermaVoice 3D/4D — Auditoria SQL da Parte 4 (06/12/2026): delta 017
-- Arquivo: backend/sql/017_part4_integrity_fixes.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Ordem de execução: 001 → 003 → embed_seed.py → 002 → 004 → 005 → 006
--   → 007 → 008 → 009 → 010 → 011 → 012 → 013 → 014 → 015 → 016 → 017
--   → 018. Pré-requisito: 001–016 já aplicados (o banco ao vivo está
--   nesse estado desde 06/12/2026 04:13 -03). NÃO aplicar sem o teste
--   018 em seguida.
-- Idempotente: CREATE OR REPLACE + DROP POLICY/TRIGGER IF EXISTS +
--   CREATE INDEX IF NOT EXISTS + DROP INDEX IF EXISTS + constraints
--   via DO block (só adiciona se não existir) + REVOKE repetível;
--   pode ser rodado mais de uma vez sem erro. ATENÇÃO (lição do 007):
--   o REVOKE de uma função NOVA vem DEPOIS da criação dela — revogar
--   antes dá ERROR 42883 e aborta o script no SQL Editor.
-- ATENÇÃO 2 — NÃO re-rodar 005, 007, 009, 011 ou 015 depois deste
--   delta: o 005 recria purge_audit_logs() com bug, o 007 regride
--   F7/F8/S3/S4, o 009 recria a purga sem lotes e a coerência de
--   consent_documents SEM patient_id, o 011 recria match/purge/RPC
--   pré-013 e a coerência de consent_documents SEM patient_id, e o
--   015 recria a coerência SEM o cruzamento sessão×paciente (§1/§2
--   abaixo), a política de DELETE de orçamento com professional
--   (§3) e a de INSERT sem a trava de created_by (§3). O 017 é a
--   versão CANÔNICA de trg_consent_documents_coherence() e
--   trg_treatment_budgets_coherence() a partir daqui.
-- ATENÇÃO 3 — as CHECKs do §4 validam as linhas EXISTENTES de
--   treatment_budgets. O backend sempre grava valores consistentes,
--   então nada legítimo é barrado; se a aplicação falhar com 23514,
--   existe linha gravada fora do backend (INSERT direto) com total/
--   desconto/items inconsistentes — investigar a linha, não forçar
--   a constraint.
--
-- POR QUE EXISTE: auditoria da frente SQL/schema sobre 001–016 com
-- foco nos deltas 015/016 e nas queries reais dos routers de voz e
-- documentos (06/12/2026). Achados NOVOS, reproduzidos localmente
-- (Postgres 16 + pgvector, instalação limpa 001→015, probes com
-- ROLLBACK — todos os INSERTs abaixo ENTRARAM antes deste delta):
--
--   P1 (MÉDIA, coerência) — a coerência do 015 confere patient_id e
--        session_id contra a CLÍNICA, mas não cruza os dois: TCLE/
--        orçamento com patient_id de um paciente e session_id de
--        sessão de OUTRO paciente da mesma clínica entrava (o backend
--        barra com 422 em _validate_patient_session, mas INSERT
--        direto via PostgREST/service_role não). Documento legal/
--        financeiro vinculado à sessão errada. Correção §1/§2.
--   P2 (MÉDIA-BAIXA, LGPD) — documento novo para paciente
--        ANONIMIZADO entrava via INSERT direto (o backend barra com
--        409; a sessão já era barrada no banco pelo trigger M3, o
--        documento não). Correção §1/§2: INSERT (ou UPDATE que troca
--        o patient_id) exige paciente ativo; documento criado ANTES
--        da anonimização continua válido e editável (retenção
--        documental do 015 §2 não muda).
--   P3 (BAIXA, matriz de papéis) — treatment_budgets_delete incluía
--        professional, divergindo de consent_documents/protocols/
--        sessions (DELETE só owner/admin) apesar do comentário do
--        015 dizer "espelha consent_documents". Professional apagava
--        orçamento via PostgREST direto, sem auditoria. Correção §3.
--   P4 (BAIXA, autoria) — created_by de orçamento era forjável no
--        INSERT direto (professional atribuía o orçamento a outro
--        usuário) e mutável no UPDATE — mesma classe do M4
--        (professional_id da sessão) e do S3/F6 (created_by da
--        clínica), que o 015 não cobriu. Correção §3: INSERT exige
--        created_by NULL ou o próprio usuário; UPDATE por
--        authenticated não muda created_by.
--   P5 (BAIXA, integridade financeira) — só o pareamento
--        discount_type/discount_value tinha CHECK: total ≠ subtotal
--        − desconto, desconto percentual > 100, discount_amount
--        divergente da fórmula e items fora do formato (objeto em
--        vez de array, vazio, > 50) entravam via INSERT direto — e a
--        listagem devolve os totais gravados. Correção §4 (mesmas
--        regras do _calculate_budget/schemas da API).
--   P6 (BAIXA, gargalo) — as listagens novas da Parte 4
--        (GET documents/budgets: eq clinic_id + order created_at
--        desc + range + count exact) só tinham índice de clinic_id
--        sozinho; o padrão B7 do 011 é o composto (clinic_id,
--        created_at desc). E treatment_budgets.created_by era a
--        única FK sem índice. Correção §5 (compostos novos, simples
--        redundantes removidos como no 011 §2).
--
-- O QUE NÃO MUDA: C2 fail-closed do RAG intacto; protocolos globais
-- só service_role/SQL; paciente só via anonymize_patient(); buckets
-- privados; auditoria sobrevive ao DELETE da clínica (SET NULL);
-- clinic_id imutável (N2/015); retenção de TCLE/orçamento após
-- anonimização (patient_id RESTRICT). Nenhuma tabela/coluna nova.
-- ============================================================================

-- ----------------------------------------------------------------------------
-- §1 — trg_consent_documents_coherence() estendida (P1 + P2).
--   Além da clínica (015): (a) session_id e patient_id, quando os
--   dois presentes, têm que ser do MESMO paciente; (b) INSERT ou
--   troca de patient_id exige paciente NÃO anonimizado (deleted_at
--   IS NULL) — UPDATE que não troca o vínculo (ex.: signed_at)
--   continua livre mesmo após a anonimização, como na sessão (F7).
--   SELECT ... FOR SHARE trava a linha do paciente/sessão até o fim
--   da transação: fecha a corrida com anonymize_patient() (o UPDATE
--   dele espera, ou este INSERT espera e enxerga o deleted_at novo
--   e barra). Paciente/sessão inexistentes: as variáveis ficam NULL
--   e a FK barra depois, como no trigger de sessão.
--   Vale para qualquer papel (inclusive service_role): o backend já
--   valida os dois casos (422/409), então nada legítimo é barrado —
--   só o erro muda de HTTP para exceção de banco no caminho direto.
-- ----------------------------------------------------------------------------
create or replace function public.trg_consent_documents_coherence()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_clinic_id uuid;
  v_deleted_at timestamptz;
  v_session_clinic_id uuid;
  v_session_patient_id uuid;
  v_check_patient_active boolean;
begin
  -- P2: a checagem de paciente ativo só vale quando o vínculo é
  -- criado ou muda (INSERT, ou UPDATE trocando patient_id).
  if tg_op = 'INSERT' then
    v_check_patient_active := true;
  else
    v_check_patient_active :=
      new.patient_id is distinct from old.patient_id;
  end if;

  if new.patient_id is not null then
    select clinic_id, deleted_at into v_clinic_id, v_deleted_at
      from public.patients
     where id = new.patient_id
       for share;

    if v_clinic_id is distinct from new.clinic_id then
      raise exception 'paciente pertence a outra clínica';
    end if;

    if v_check_patient_active and v_deleted_at is not null then
      raise exception 'paciente anonimizado: não é possível criar documento';
    end if;
  end if;

  if new.session_id is not null then
    select clinic_id, patient_id
      into v_session_clinic_id, v_session_patient_id
      from public.clinical_sessions
     where id = new.session_id
       for share;

    if v_session_clinic_id is distinct from new.clinic_id then
      raise exception 'sessão pertence a outra clínica';
    end if;

    -- P1: a sessão tem que ser do paciente do documento.
    if new.patient_id is not null
       and v_session_patient_id is distinct from new.patient_id then
      raise exception 'sessão pertence a outro paciente';
    end if;
  end if;
  return new;
end;
$$;

drop trigger if exists trg_consent_documents_coherence on public.consent_documents;
create trigger trg_consent_documents_coherence
  before insert or update on public.consent_documents
  for each row execute function public.trg_consent_documents_coherence();

revoke execute on function public.trg_consent_documents_coherence() from anon, authenticated, service_role, public;

-- ----------------------------------------------------------------------------
-- §2 — trg_treatment_budgets_coherence() estendida (P1 + P2).
--   Idem §1; patient_id é NOT NULL no orçamento, então o cruzamento
--   sessão×paciente vale sempre que há session_id.
-- ----------------------------------------------------------------------------
create or replace function public.trg_treatment_budgets_coherence()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_clinic_id uuid;
  v_deleted_at timestamptz;
  v_session_clinic_id uuid;
  v_session_patient_id uuid;
  v_check_patient_active boolean;
begin
  if tg_op = 'INSERT' then
    v_check_patient_active := true;
  else
    v_check_patient_active :=
      new.patient_id is distinct from old.patient_id;
  end if;

  select clinic_id, deleted_at into v_clinic_id, v_deleted_at
    from public.patients
   where id = new.patient_id
     for share;

  if v_clinic_id is distinct from new.clinic_id then
    raise exception 'paciente pertence a outra clínica';
  end if;

  if v_check_patient_active and v_deleted_at is not null then
    raise exception 'paciente anonimizado: não é possível criar documento';
  end if;

  if new.session_id is not null then
    select clinic_id, patient_id
      into v_session_clinic_id, v_session_patient_id
      from public.clinical_sessions
     where id = new.session_id
       for share;

    if v_session_clinic_id is distinct from new.clinic_id then
      raise exception 'sessão pertence a outra clínica';
    end if;

    if v_session_patient_id is distinct from new.patient_id then
      raise exception 'sessão pertence a outro paciente';
    end if;
  end if;
  return new;
end;
$$;

drop trigger if exists trg_treatment_budgets_coherence on public.treatment_budgets;
create trigger trg_treatment_budgets_coherence
  before insert or update on public.treatment_budgets
  for each row execute function public.trg_treatment_budgets_coherence();

revoke execute on function public.trg_treatment_budgets_coherence() from anon, authenticated, service_role, public;

-- ----------------------------------------------------------------------------
-- §3 — Papéis/autoria de treatment_budgets (P3 + P4).
--   DELETE volta a ser só owner/admin (como consent_documents).
--   INSERT direto exige created_by NULL ou o próprio usuário (o
--   backend service_role grava o user_id verificado e ignora o RLS).
--   UPDATE por authenticated não muda created_by (trigger, padrão
--   N2/F6; service_role continua podendo).
-- ----------------------------------------------------------------------------
drop policy if exists treatment_budgets_delete on public.treatment_budgets;
create policy treatment_budgets_delete on public.treatment_budgets
  for delete to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin'));

drop policy if exists treatment_budgets_insert on public.treatment_budgets;
create policy treatment_budgets_insert on public.treatment_budgets
  for insert to authenticated
  with check (
    public.clinic_role(clinic_id) in ('owner', 'admin', 'professional')
    and (created_by is null or created_by = (select auth.uid()))
  );

create or replace function public.trg_treatment_budgets_no_created_by_change()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
  if tg_op = 'UPDATE' and auth.role() = 'authenticated'
     and new.created_by is distinct from old.created_by then
    raise exception 'created_by de orçamento não pode ser alterado';
  end if;
  return new;
end;
$$;

drop trigger if exists trg_treatment_budgets_no_created_by_change on public.treatment_budgets;
create trigger trg_treatment_budgets_no_created_by_change
  before update on public.treatment_budgets
  for each row execute function public.trg_treatment_budgets_no_created_by_change();

revoke execute on function public.trg_treatment_budgets_no_created_by_change() from anon, authenticated, service_role, public;

-- ----------------------------------------------------------------------------
-- §4 — CHECKs de integridade do orçamento (P5).
--   Mesmas regras do backend (_calculate_budget + BudgetCreate):
--   items é array de 1–50; total = subtotal − discount_amount;
--   percentual ≤ 100 e discount_amount é exatamente a fórmula
--   (percent: round(subtotal × valor/100, 2) — round de numeric é
--   half-up p/ positivos, igual ao Decimal ROUND_HALF_UP do
--   backend; amount: discount_amount = discount_value; sem
--   desconto: discount_amount = 0). O CASE no items garante a ordem
--   (jsonb_array_length daria erro em não-array; AND não garante).
-- ----------------------------------------------------------------------------
do $$
begin
  if not exists (
    select 1 from pg_constraint
     where conname = 'treatment_budgets_items_shape'
       and conrelid = 'public.treatment_budgets'::regclass
  ) then
    alter table public.treatment_budgets
      add constraint treatment_budgets_items_shape check (
        case when jsonb_typeof(items) = 'array'
             then jsonb_array_length(items) between 1 and 50
             else false
        end
      );
  end if;

  if not exists (
    select 1 from pg_constraint
     where conname = 'treatment_budgets_total_consistency'
       and conrelid = 'public.treatment_budgets'::regclass
  ) then
    alter table public.treatment_budgets
      add constraint treatment_budgets_total_consistency
      check (total = subtotal - discount_amount);
  end if;

  if not exists (
    select 1 from pg_constraint
     where conname = 'treatment_budgets_discount_consistency'
       and conrelid = 'public.treatment_budgets'::regclass
  ) then
    alter table public.treatment_budgets
      add constraint treatment_budgets_discount_consistency check (
        (discount_type is null and discount_amount = 0)
        or (discount_type = 'percent'
            and discount_value <= 100
            and discount_amount = round(subtotal * discount_value / 100, 2))
        or (discount_type = 'amount'
            and discount_amount = discount_value)
      );
  end if;
end $$;

-- ----------------------------------------------------------------------------
-- §5 — Índices das listagens da Parte 4 + FK created_by (P6).
--   GET /clinics/{id}/documents e /budgets: eq clinic_id + order
--   created_at desc + range + count exact (padrão B7 do 011). Os
--   índices simples de clinic_id viram prefixo redundante do
--   composto e saem (padrão 011 §2; CASCADE da clínica e igualdade
--   em clinic_id usam o composto da mesma forma).
-- ----------------------------------------------------------------------------
create index if not exists idx_consent_documents_clinic_created
  on public.consent_documents (clinic_id, created_at desc);
create index if not exists idx_treatment_budgets_clinic_created
  on public.treatment_budgets (clinic_id, created_at desc);
create index if not exists idx_treatment_budgets_created_by
  on public.treatment_budgets (created_by);

drop index if exists public.idx_consent_documents_clinic;
drop index if exists public.idx_treatment_budgets_clinic;

-- ============================================================================
-- Verificação (depois de rodar este delta):
--   1. Rodar backend/sql/018_test_delta017.sql (ROLLBACK no fim):
--      sessão de outro paciente barrada (budget e consent),
--      paciente anonimizado barrado no INSERT sem travar UPDATE
--      posterior, CHECKs de totais/items, DELETE só owner/admin,
--      created_by não forjável/imutável e índices novos.
--   2. Re-rodar 002 (9/9), 008 (13/13), 010 (19/19), 012 (8/8),
--      014 (7/7) e 016 (8/8) como regressão.
-- Fim de 017_part4_integrity_fixes.sql
-- ============================================================================
