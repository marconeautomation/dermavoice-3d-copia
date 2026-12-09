-- ============================================================================
-- DermaVoice 3D/4D — Parte 4 (TCLE/PDF, orçamento e logo): delta 015
-- Arquivo: backend/sql/015_part4_documents.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Ordem de execução: 001 → 003 → embed_seed.py → 002 → 004 → 005 → 006
--   → 007 → 008 → 009 → 010 → 011 → 012 → 013 → 014 → 015 → 016.
--   Pré-requisito: 001–014 já aplicados (o banco ao vivo está nesse
--   estado desde 06/12/2026). NÃO aplicar sem o teste 016 em seguida.
-- Idempotente: ADD COLUMN IF NOT EXISTS + CREATE TABLE/INDEX IF NOT
--   EXISTS + CREATE OR REPLACE + DROP POLICY/TRIGGER IF EXISTS +
--   GRANT/REVOKE repetíveis; pode ser rodado mais de uma vez sem erro.
--   ATENÇÃO (lição do 007): o REVOKE de uma função NOVA vem DEPOIS da
--   criação dela — revogar antes dá ERROR 42883 e aborta o script no
--   SQL Editor. Se o arquivo inteiro falhar, aplique em partes (cada
--   seção é independente) e re-rode as partes restantes.
-- ATENÇÃO 2 — NÃO re-rodar 005, 007, 009 ou 011 depois deste delta:
--   o 005 recria purge_audit_logs() com bug, o 007 regride
--   F7/F8/S3/S4 e o 009/011 recriam a função de coerência de
--   consent_documents SEM patient_id (§2 abaixo; o 011 também
--   recria match/purge/RPC pré-013). O 015 é a versão CANÔNICA de
--   trg_consent_documents_coherence() até o delta 017 — depois dele,
--   NÃO re-rodar nem este 015 (o 017 estende a coerência com o
--   cruzamento sessão×paciente e corrige as políticas de orçamento).
--
-- O QUE FAZ (Parte 4):
--   §1 clinics.logo_storage_path — path da logo no bucket privado
--      clinic-assets ("<clinic_id>/logo.png|logo.jpg"). A coluna
--      legada logo_url NÃO é usada para path (continua como está).
--   §2 consent_documents.patient_id — o TCLE passa a registrar o
--      paciente (FK RESTRICT: anonimizar não apaga o documento; o
--      DELETE físico de paciente continua inexistente, A1) + índice
--      + coerência estendida (patient_id e session_id, quando
--      presentes, da MESMA clínica).
--   §3 treatment_budgets — orçamentos gerados (itens jsonb com
--      dinheiro como string, totais numeric(14,2) calculados no
--      backend com Decimal), RLS espelhando consent_documents,
--      clinic_id imutável p/ authenticated (padrão N2 do 013),
--      coerência patient/session, índices e GRANTs explícitos.
--   §4 bucket privado clinic-assets (2 MiB, só PNG/JPEG) + políticas
--      de storage.objects: SELECT p/ membro, INSERT/UPDATE/DELETE
--      só owner/admin (logo é identidade da clínica).
-- ============================================================================

-- ----------------------------------------------------------------------------
-- §1 — clinics.logo_storage_path
-- ----------------------------------------------------------------------------
alter table public.clinics
  add column if not exists logo_storage_path text;

-- ----------------------------------------------------------------------------
-- §2 — consent_documents.patient_id + coerência estendida
--   patient_id é NULLABLE: documentos antigos (anteriores à Parte 4)
--   não têm paciente registrado e continuam válidos. ON DELETE
--   RESTRICT: paciente com TCLE não pode ser apagado fisicamente
--   (o caminho continua sendo anonymize_patient(), que não apaga a
--   linha — o documento sobrevive à anonimização por desenho LGPD
--   de retenção documental).
-- ----------------------------------------------------------------------------
alter table public.consent_documents
  add column if not exists patient_id uuid
    references public.patients(id) on delete restrict;

create index if not exists idx_consent_documents_patient
  on public.consent_documents (patient_id);

-- Coerência (009 F7) estendida com patient_id. Esta é a versão
-- canônica da função: NÃO re-rodar o 009 depois do 015, senão a
-- checagem de patient_id some. Vale para qualquer papel (inclusive
-- service_role): o backend sempre usa clinic_ids coerentes, então
-- nada legítimo é barrado. NULL em session_id/patient_id não é
-- checado (documento sem sessão / documento antigo).
create or replace function public.trg_consent_documents_coherence()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_clinic_id uuid;
begin
  if new.session_id is not null then
    select clinic_id into v_clinic_id
      from public.clinical_sessions
     where id = new.session_id;

    if v_clinic_id is distinct from new.clinic_id then
      raise exception 'sessão pertence a outra clínica';
    end if;
  end if;

  if new.patient_id is not null then
    select clinic_id into v_clinic_id
      from public.patients
     where id = new.patient_id;

    if v_clinic_id is distinct from new.clinic_id then
      raise exception 'paciente pertence a outra clínica';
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
-- §3 — treatment_budgets (orçamentos da Parte 4)
--   items: jsonb com [{description, quantity, unit_price, line_total}]
--   — dinheiro como STRING com 2 casas (Decimal exato do backend,
--   nunca float). Totais em numeric(14,2) com CHECK >= 0.
--   clinic_id ON DELETE CASCADE (apagar o tenant apaga os dados
--   dele, decisão N7); patient_id RESTRICT (idem consent_documents);
--   session_id CASCADE (como consent_documents: apagar a sessão
--   apaga o documento dela — o objeto no Storage é limpo pelo
--   backend na exclusão da clínica; sessão individual não tem
--   endpoint de limpeza de Storage, débito conhecido).
-- ----------------------------------------------------------------------------
create table if not exists public.treatment_budgets (
  id uuid primary key default gen_random_uuid(),
  clinic_id uuid not null references public.clinics(id) on delete cascade,
  patient_id uuid not null references public.patients(id) on delete restrict,
  session_id uuid references public.clinical_sessions(id) on delete cascade,
  items jsonb not null,
  subtotal numeric(14,2) not null check (subtotal >= 0),
  discount_type text check (discount_type in ('percent', 'amount')),
  discount_value numeric(14,2) check (discount_value >= 0),
  discount_amount numeric(14,2) not null check (discount_amount >= 0),
  total numeric(14,2) not null check (total >= 0),
  validity_days int not null default 30 check (validity_days between 1 and 365),
  valid_until date not null,
  storage_path text not null,
  created_by uuid references auth.users(id),
  created_at timestamptz default now(),
  updated_at timestamptz default now(),
  -- discount_value presente se e somente se discount_type presente
  -- (mesma regra do schema da API — defesa em profundidade).
  constraint treatment_budgets_discount_pairing check (
    (discount_type is null and discount_value is null)
    or (discount_type is not null and discount_value is not null)
  )
);

create index if not exists idx_treatment_budgets_clinic
  on public.treatment_budgets (clinic_id);
create index if not exists idx_treatment_budgets_patient
  on public.treatment_budgets (patient_id);
create index if not exists idx_treatment_budgets_session
  on public.treatment_budgets (session_id);

drop trigger if exists trg_treatment_budgets_updated_at on public.treatment_budgets;
create trigger trg_treatment_budgets_updated_at
  before update on public.treatment_budgets
  for each row execute function public.set_updated_at();

-- RLS: espelha consent_documents (001) — SELECT p/ qualquer membro;
-- INSERT/UPDATE/DELETE só owner/admin/professional (assistant não
-- gera nem apaga orçamento). O backend usa service_role e verifica
-- pertinência/papel antes; o RLS é a segunda camada p/ PostgREST
-- direto com JWT de usuário.
alter table public.treatment_budgets enable row level security;

drop policy if exists treatment_budgets_select on public.treatment_budgets;
create policy treatment_budgets_select on public.treatment_budgets
  for select to authenticated
  using (public.is_clinic_member(clinic_id));

drop policy if exists treatment_budgets_insert on public.treatment_budgets;
create policy treatment_budgets_insert on public.treatment_budgets
  for insert to authenticated
  with check (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'));

drop policy if exists treatment_budgets_update on public.treatment_budgets;
create policy treatment_budgets_update on public.treatment_budgets
  for update to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'))
  with check (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'));

drop policy if exists treatment_budgets_delete on public.treatment_budgets;
create policy treatment_budgets_delete on public.treatment_budgets
  for delete to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'));

-- GRANTs explícitos: a tabela nasce DEPOIS do GRANT genérico da
-- seção 7b do 001 (que só cobre tabelas existentes naquele ponto);
-- sem eles, nem service_role lê a tabela (lição do 009). Nada p/ anon.
grant select, insert, update, delete on public.treatment_budgets
  to authenticated, service_role;
revoke all on public.treatment_budgets from anon;

-- clinic_id imutável p/ authenticated (padrão N2 do 013 §4):
-- membro de duas clínicas não move orçamento entre tenants;
-- service_role (backend/SQL Editor) continua podendo.
create or replace function public.trg_treatment_budgets_no_clinic_change()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
  if tg_op = 'UPDATE' and auth.role() = 'authenticated'
     and new.clinic_id is distinct from old.clinic_id then
    raise exception 'clinic_id de orçamento não pode ser alterado';
  end if;
  return new;
end;
$$;

drop trigger if exists trg_treatment_budgets_no_clinic_change on public.treatment_budgets;
create trigger trg_treatment_budgets_no_clinic_change
  before update on public.treatment_budgets
  for each row execute function public.trg_treatment_budgets_no_clinic_change();

revoke execute on function public.trg_treatment_budgets_no_clinic_change() from anon, authenticated, service_role, public;

-- Coerência: patient_id e session_id (quando presente) da MESMA
-- clínica do orçamento. Vale p/ qualquer papel, como no §2.
create or replace function public.trg_treatment_budgets_coherence()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_clinic_id uuid;
begin
  select clinic_id into v_clinic_id
    from public.patients
   where id = new.patient_id;

  if v_clinic_id is distinct from new.clinic_id then
    raise exception 'paciente pertence a outra clínica';
  end if;

  if new.session_id is not null then
    select clinic_id into v_clinic_id
      from public.clinical_sessions
     where id = new.session_id;

    if v_clinic_id is distinct from new.clinic_id then
      raise exception 'sessão pertence a outra clínica';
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
-- §4 — Bucket privado clinic-assets (logo da clínica)
--   Path obrigatório: <clinic_id>/logo.png|logo.jpg (validado no
--   backend; a política valida o 1º segmento via storage_clinic_id()).
--   Limite 2 MiB e só PNG/JPEG no bucket (defesa em profundidade —
--   o backend já valida magic bytes + PIL antes do upload).
--   SELECT p/ qualquer membro; INSERT/UPDATE/DELETE só owner/admin.
-- ----------------------------------------------------------------------------
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
  'clinic-assets', 'clinic-assets', false,
  2097152, array['image/png', 'image/jpeg']
)
on conflict (id) do update
  set public = false,
      file_size_limit = excluded.file_size_limit,
      allowed_mime_types = excluded.allowed_mime_types;

drop policy if exists "clinic-assets select" on storage.objects;
create policy "clinic-assets select" on storage.objects
  for select to authenticated
  using (
    bucket_id = 'clinic-assets'
    and public.is_clinic_member(public.storage_clinic_id(name))
  );

drop policy if exists "clinic-assets insert" on storage.objects;
create policy "clinic-assets insert" on storage.objects
  for insert to authenticated
  with check (
    bucket_id = 'clinic-assets'
    and public.clinic_role(public.storage_clinic_id(name)) in ('owner', 'admin')
  );

drop policy if exists "clinic-assets update" on storage.objects;
create policy "clinic-assets update" on storage.objects
  for update to authenticated
  using (
    bucket_id = 'clinic-assets'
    and public.clinic_role(public.storage_clinic_id(name)) in ('owner', 'admin')
  )
  with check (
    bucket_id = 'clinic-assets'
    and public.clinic_role(public.storage_clinic_id(name)) in ('owner', 'admin')
  );

drop policy if exists "clinic-assets delete" on storage.objects;
create policy "clinic-assets delete" on storage.objects
  for delete to authenticated
  using (
    bucket_id = 'clinic-assets'
    and public.clinic_role(public.storage_clinic_id(name)) in ('owner', 'admin')
  );

-- ============================================================================
-- Verificação (depois de rodar este delta):
--   1. Rodar backend/sql/016_test_part4_documents.sql (ROLLBACK no
--      fim): RLS de orçamento, clinic_id imutável, coerência
--      patient/session cruzados (budget e consent), bucket
--      clinic-assets (limites/mimes) e coluna logo_storage_path.
--   2. Re-rodar 002 (9/9), 008 (13/13), 010 (19/19), 012 (8/8) e
--      014 (7/7) como regressão.
-- Fim de 015_part4_documents.sql
-- ============================================================================
