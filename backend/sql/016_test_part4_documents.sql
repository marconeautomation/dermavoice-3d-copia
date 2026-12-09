-- ============================================================================
-- DermaVoice 3D/4D — Testes da Parte 4 (delta 015: TCLE/orçamento/logo)
-- Arquivo: backend/sql/016_test_part4_documents.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Pré-requisito: 001–015 aplicados (ordem: 001 → 003 → embed_seed.py
--   → 002 → 004 → 005 → 006 → 007 → 008 → 009 → 010 → 011 → 012 → 013
--   → 014 → 015 → 016). O arquivo roda numa transação que termina em
--   ROLLBACK: nada do teste permanece no banco.
-- Idempotente: os fixtures usam ON CONFLICT DO NOTHING e UUIDs fixos
--   com prefixo f0000004- (o 008 usa f0000000-, o 010, f0000001-, o
--   012, f0000002- e o 014, f0000003-; não há colisão).
--
-- Usuários de teste (os mesmos do 002/008/010/012/014 — UUIDs reais
-- do Auth):
--   USER_A (owner da clínica A; professional da clínica B — dual)
--                                    .... 52b75888-a9b8-4ea0-97cf-65d3226487d5
--   USER_B (owner da clínica B) .... cbe8b122-dede-4fa4-81fc-4e6b9e940c7d
--   USER_C (professional da clínica A) 32c31296-b927-4ffb-b894-eabeef0ae726
--   USER_ASSISTANT (assistant da clínica A) 690931a8-3e17-4b61-83be-d78f2941c5ac
--
-- Cobertura:
--   1  colunas novas existem (clinics.logo_storage_path,
--      consent_documents.patient_id)
--   2  RLS de treatment_budgets: membro vê, outra clínica vê 0
--   3  assistant NÃO insere orçamento; professional insere
--   4  clinic_id imutável em treatment_budgets p/ authenticated
--      (membro dual não move A→B nem trocando patient/session junto)
--   5  coerência de orçamento: patient/session de outra clínica
--      barrados (inclusive via service_role, como o backend)
--   6  coerência de consentimento: patient/session de outra clínica
--      barrados (patient_id é a checagem nova do 015)
--   7  bucket clinic-assets: privado, 2 MiB, só PNG/JPEG, 4 políticas
--   8  CHECK de pareamento do desconto (tipo sem valor / valor sem
--      tipo barrados)
-- ============================================================================

begin;

-- ----------------------------------------------------------------------------
-- Fixtures (rodam como postgres/SQL Editor: RLS não se aplica a
-- postgres; os triggers de coerência valem p/ qualquer papel).
-- ----------------------------------------------------------------------------
insert into public.clinics (id, name, specialty_mode)
values
  ('f0000004-0000-4000-8000-0000000000a0', 'Clínica A (teste 016)', 'both'),
  ('f0000004-0000-4000-8000-0000000000b0', 'Clínica B (teste 016)', 'both')
on conflict (id) do nothing;

insert into public.clinic_members (id, clinic_id, user_id, role)
values
  ('f0000004-0000-4000-8000-0000000000a1', 'f0000004-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'owner'),
  ('f0000004-0000-4000-8000-0000000000a2', 'f0000004-0000-4000-8000-0000000000a0', '32c31296-b927-4ffb-b894-eabeef0ae726', 'professional'),
  ('f0000004-0000-4000-8000-0000000000a3', 'f0000004-0000-4000-8000-0000000000a0', '690931a8-3e17-4b61-83be-d78f2941c5ac', 'assistant'),
  ('f0000004-0000-4000-8000-0000000000b1', 'f0000004-0000-4000-8000-0000000000b0', 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d', 'owner'),
  ('f0000004-0000-4000-8000-0000000000b2', 'f0000004-0000-4000-8000-0000000000b0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'professional')
on conflict (clinic_id, user_id) do nothing;

insert into public.patients (id, clinic_id, full_name, cpf_hash, birth_date, lgpd_consent_at)
values
  ('f0000004-0000-4000-8000-0000000000a5', 'f0000004-0000-4000-8000-0000000000a0', 'Paciente A (016)', 'hash-a16', '1990-01-01', now()),
  ('f0000004-0000-4000-8000-0000000000b5', 'f0000004-0000-4000-8000-0000000000b0', 'Paciente B (016)', 'hash-b16', '1991-02-02', now())
on conflict (id) do nothing;

insert into public.clinical_sessions (id, clinic_id, patient_id, professional_id, mode)
values
  ('f0000004-0000-4000-8000-0000000000ac', 'f0000004-0000-4000-8000-0000000000a0', 'f0000004-0000-4000-8000-0000000000a5', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'odonto'),
  ('f0000004-0000-4000-8000-0000000000bc', 'f0000004-0000-4000-8000-0000000000b0', 'f0000004-0000-4000-8000-0000000000b5', 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d', 'odonto')
on conflict (id) do nothing;

insert into public.treatment_budgets (
  id, clinic_id, patient_id, session_id, items, subtotal,
  discount_type, discount_value, discount_amount, total,
  validity_days, valid_until, storage_path, created_by
)
values (
  'f0000004-0000-4000-8000-0000000000ad',
  'f0000004-0000-4000-8000-0000000000a0',
  'f0000004-0000-4000-8000-0000000000a5',
  'f0000004-0000-4000-8000-0000000000ac',
  '[{"description":"Profilaxia","quantity":1,"unit_price":"100.00","line_total":"100.00"}]'::jsonb,
  100.00, null, null, 0.00, 100.00,
  30, current_date + 30,
  'f0000004-0000-4000-8000-0000000000a0/f0000004-0000-4000-8000-0000000000ac/f0000004-0000-4000-8000-0000000000ad.pdf',
  '52b75888-a9b8-4ea0-97cf-65d3226487d5'
)
on conflict (id) do nothing;

insert into public.consent_documents (id, clinic_id, patient_id, session_id, storage_path)
values (
  'f0000004-0000-4000-8000-0000000000ae',
  'f0000004-0000-4000-8000-0000000000a0',
  'f0000004-0000-4000-8000-0000000000a5',
  'f0000004-0000-4000-8000-0000000000ac',
  'f0000004-0000-4000-8000-0000000000a0/f0000004-0000-4000-8000-0000000000ac/f0000004-0000-4000-8000-0000000000ae.pdf'
)
on conflict (id) do nothing;

-- ============================================================================
-- TESTE 1: colunas novas do 015 existem.
-- ============================================================================
do $$
declare
  v_count int;
begin
  select count(*) into v_count
    from information_schema.columns
   where table_schema = 'public'
     and (
       (table_name = 'clinics' and column_name = 'logo_storage_path')
       or (table_name = 'consent_documents' and column_name = 'patient_id')
     );
  if v_count <> 2 then
    raise exception 'TESTE 1 FAIL: % colunas novas encontradas, esperado 2', v_count;
  end if;
  raise notice 'TESTE 1 PASS: clinics.logo_storage_path e consent_documents.patient_id existem';
end $$;

-- ============================================================================
-- TESTE 2: RLS de treatment_budgets — membro da clínica A vê o
-- orçamento dela; owner da clínica B vê 0 orçamentos da A.
-- ============================================================================
set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  select count(*) into v_count from public.treatment_budgets
   where clinic_id = 'f0000004-0000-4000-8000-0000000000a0';
  if v_count <> 1 then
    raise exception 'TESTE 2 FAIL: membro da clínica A vê % orçamentos dela, esperado 1', v_count;
  end if;
  raise notice 'TESTE 2 PASS (1/2): membro vê o orçamento da própria clínica';
end $$;

set local request.jwt.claims to '{"sub":"cbe8b122-dede-4fa4-81fc-4e6b9e940c7d","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  select count(*) into v_count from public.treatment_budgets
   where clinic_id = 'f0000004-0000-4000-8000-0000000000a0';
  if v_count <> 0 then
    raise exception 'TESTE 2 FAIL: clínica B vê % orçamentos da clínica A, esperado 0', v_count;
  end if;
  raise notice 'TESTE 2 PASS (2/2): outra clínica vê 0 orçamentos';
end $$;

-- ============================================================================
-- TESTE 3: assistant lê (membro) mas NÃO insere orçamento (42501);
-- professional insere.
-- ============================================================================
set local request.jwt.claims to '{"sub":"690931a8-3e17-4b61-83be-d78f2941c5ac","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  select count(*) into v_count from public.treatment_budgets
   where clinic_id = 'f0000004-0000-4000-8000-0000000000a0';
  if v_count <> 1 then
    raise exception 'TESTE 3 FAIL: assistant vê % orçamentos da clínica, esperado 1 (leitura de membro)', v_count;
  end if;

  begin
    insert into public.treatment_budgets (
      id, clinic_id, patient_id, session_id, items, subtotal,
      discount_amount, total, validity_days, valid_until, storage_path
    ) values (
      'f0000004-0000-4000-8000-0000000000a6',
      'f0000004-0000-4000-8000-0000000000a0',
      'f0000004-0000-4000-8000-0000000000a5',
      null,
      '[{"description":"X","quantity":1,"unit_price":"10.00","line_total":"10.00"}]'::jsonb,
      10.00, 0.00, 10.00, 30, current_date + 30,
      'f0000004-0000-4000-8000-0000000000a0/sem-sessao/f0000004-0000-4000-8000-0000000000a6.pdf'
    );
    raise exception 'TESTE 3 FAIL: assistant inseriu orçamento sem erro';
  exception when insufficient_privilege then
    null; -- esperado: política RLS nega com 42501
  end;

  raise notice 'TESTE 3 PASS (1/2): assistant lê mas não insere orçamento';
end $$;

set local request.jwt.claims to '{"sub":"32c31296-b927-4ffb-b894-eabeef0ae726","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  insert into public.treatment_budgets (
    id, clinic_id, patient_id, session_id, items, subtotal,
    discount_amount, total, validity_days, valid_until, storage_path,
    created_by
  ) values (
    'f0000004-0000-4000-8000-0000000000af',
    'f0000004-0000-4000-8000-0000000000a0',
    'f0000004-0000-4000-8000-0000000000a5',
    null,
    '[{"description":"Clareamento","quantity":1,"unit_price":"500.00","line_total":"500.00"}]'::jsonb,
    500.00, 0.00, 500.00, 30, current_date + 30,
    'f0000004-0000-4000-8000-0000000000a0/sem-sessao/f0000004-0000-4000-8000-0000000000af.pdf',
    '32c31296-b927-4ffb-b894-eabeef0ae726'
  );
  select count(*) into v_count from public.treatment_budgets
   where id = 'f0000004-0000-4000-8000-0000000000af';
  if v_count <> 1 then
    raise exception 'TESTE 3 FAIL: professional inseriu mas vê % linhas, esperado 1', v_count;
  end if;
  raise notice 'TESTE 3 PASS (2/2): professional insere orçamento';
end $$;

-- ============================================================================
-- TESTE 4: clinic_id imutável p/ authenticated (N2). USER_A é owner
-- da A e professional da B: a política RLS deixaria mover (papel nas
-- duas pontas) e a coerência passaria trocando patient/session
-- junto — quem barra é o trigger de clinic_id imutável.
-- ============================================================================
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_clinic uuid;
begin
  begin
    update public.treatment_budgets
       set clinic_id = 'f0000004-0000-4000-8000-0000000000b0',
           patient_id = 'f0000004-0000-4000-8000-0000000000b5',
           session_id = 'f0000004-0000-4000-8000-0000000000bc'
     where id = 'f0000004-0000-4000-8000-0000000000ad';
    raise exception 'TESTE 4 FAIL: membro dual moveu o orçamento A->B';
  exception when raise_exception then
    if sqlerrm not like '%clinic_id de orçamento não pode ser alterado%' then raise; end if;
  end;

  select clinic_id into v_clinic from public.treatment_budgets
   where id = 'f0000004-0000-4000-8000-0000000000ad';
  if v_clinic is distinct from 'f0000004-0000-4000-8000-0000000000a0' then
    raise exception 'TESTE 4 FAIL: orçamento saiu da clínica A (%)', v_clinic;
  end if;
  raise notice 'TESTE 4 PASS: clinic_id de orçamento imutável p/ authenticated';
end $$;

-- ============================================================================
-- TESTE 5: coerência de orçamento via service_role (caminho do
-- backend): patient de outra clínica e session de outra clínica
-- barrados pelo trigger.
-- ============================================================================
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
begin
  begin
    insert into public.treatment_budgets (
      id, clinic_id, patient_id, session_id, items, subtotal,
      discount_amount, total, validity_days, valid_until, storage_path
    ) values (
      'f0000004-0000-4000-8000-0000000000a7',
      'f0000004-0000-4000-8000-0000000000a0',
      'f0000004-0000-4000-8000-0000000000b5',
      null,
      '[{"description":"X","quantity":1,"unit_price":"10.00","line_total":"10.00"}]'::jsonb,
      10.00, 0.00, 10.00, 30, current_date + 30,
      'f0000004-0000-4000-8000-0000000000a0/sem-sessao/f0000004-0000-4000-8000-0000000000a7.pdf'
    );
    raise exception 'TESTE 5 FAIL: orçamento com paciente de outra clínica entrou';
  exception when raise_exception then
    if sqlerrm not like '%paciente pertence a outra clínica%' then raise; end if;
  end;

  begin
    insert into public.treatment_budgets (
      id, clinic_id, patient_id, session_id, items, subtotal,
      discount_amount, total, validity_days, valid_until, storage_path
    ) values (
      'f0000004-0000-4000-8000-0000000000a8',
      'f0000004-0000-4000-8000-0000000000a0',
      'f0000004-0000-4000-8000-0000000000a5',
      'f0000004-0000-4000-8000-0000000000bc',
      '[{"description":"X","quantity":1,"unit_price":"10.00","line_total":"10.00"}]'::jsonb,
      10.00, 0.00, 10.00, 30, current_date + 30,
      'f0000004-0000-4000-8000-0000000000a0/f0000004-0000-4000-8000-0000000000bc/f0000004-0000-4000-8000-0000000000a8.pdf'
    );
    raise exception 'TESTE 5 FAIL: orçamento com sessão de outra clínica entrou';
  exception when raise_exception then
    if sqlerrm not like '%sessão pertence a outra clínica%' then raise; end if;
  end;

  raise notice 'TESTE 5 PASS: coerência de orçamento barra patient/session cruzados';
end $$;

-- ============================================================================
-- TESTE 6: coerência de consentimento via service_role: patient de
-- outra clínica (checagem nova do 015) e session de outra clínica
-- barrados.
-- ============================================================================
do $$
begin
  begin
    insert into public.consent_documents (
      id, clinic_id, patient_id, session_id, storage_path
    ) values (
      'f0000004-0000-4000-8000-0000000000a9',
      'f0000004-0000-4000-8000-0000000000a0',
      'f0000004-0000-4000-8000-0000000000b5',
      null,
      'f0000004-0000-4000-8000-0000000000a0/sem-sessao/f0000004-0000-4000-8000-0000000000a9.pdf'
    );
    raise exception 'TESTE 6 FAIL: consentimento com paciente de outra clínica entrou';
  exception when raise_exception then
    if sqlerrm not like '%paciente pertence a outra clínica%' then raise; end if;
  end;

  begin
    insert into public.consent_documents (
      id, clinic_id, patient_id, session_id, storage_path
    ) values (
      'f0000004-0000-4000-8000-0000000000aa',
      'f0000004-0000-4000-8000-0000000000a0',
      'f0000004-0000-4000-8000-0000000000a5',
      'f0000004-0000-4000-8000-0000000000bc',
      'f0000004-0000-4000-8000-0000000000a0/f0000004-0000-4000-8000-0000000000bc/f0000004-0000-4000-8000-0000000000aa.pdf'
    );
    raise exception 'TESTE 6 FAIL: consentimento com sessão de outra clínica entrou';
  exception when raise_exception then
    if sqlerrm not like '%sessão pertence a outra clínica%' then raise; end if;
  end;

  raise notice 'TESTE 6 PASS: coerência de consentimento barra patient/session cruzados';
end $$;

-- ============================================================================
-- TESTE 7: bucket clinic-assets privado, 2 MiB, só PNG/JPEG, com as
-- 4 políticas prefixadas. Roda como service_role (authenticated não
-- tem SELECT direto em storage.buckets; pg_policies é legível).
-- ============================================================================
do $$
declare
  v_public boolean;
  v_limit bigint;
  v_mimes text[];
  v_policies int;
begin
  select public, file_size_limit, allowed_mime_types
    into v_public, v_limit, v_mimes
    from storage.buckets where id = 'clinic-assets';
  if v_public is distinct from false then
    raise exception 'TESTE 7 FAIL: clinic-assets public = %, esperado false', v_public;
  end if;
  if v_limit is distinct from 2097152 then
    raise exception 'TESTE 7 FAIL: file_size_limit = %, esperado 2097152', v_limit;
  end if;
  if v_mimes is distinct from array['image/png', 'image/jpeg'] then
    raise exception 'TESTE 7 FAIL: allowed_mime_types = %, esperado {image/png,image/jpeg}', v_mimes;
  end if;

  select count(*) into v_policies
    from pg_policies
   where schemaname = 'storage'
     and tablename = 'objects'
     and policyname in (
       'clinic-assets select', 'clinic-assets insert',
       'clinic-assets update', 'clinic-assets delete'
     );
  if v_policies <> 4 then
    raise exception 'TESTE 7 FAIL: % políticas clinic-assets, esperado 4', v_policies;
  end if;

  raise notice 'TESTE 7 PASS: bucket clinic-assets privado, 2 MiB, PNG/JPEG, 4 políticas';
end $$;

-- ============================================================================
-- TESTE 8: CHECK de pareamento do desconto — tipo sem valor e valor
-- sem tipo barrados (23514).
-- ============================================================================
do $$
begin
  begin
    insert into public.treatment_budgets (
      id, clinic_id, patient_id, session_id, items, subtotal,
      discount_type, discount_value, discount_amount, total,
      validity_days, valid_until, storage_path
    ) values (
      'f0000004-0000-4000-8000-0000000000ab',
      'f0000004-0000-4000-8000-0000000000a0',
      'f0000004-0000-4000-8000-0000000000a5',
      null,
      '[{"description":"X","quantity":1,"unit_price":"10.00","line_total":"10.00"}]'::jsonb,
      10.00, 'percent', null, 0.00, 10.00,
      30, current_date + 30,
      'f0000004-0000-4000-8000-0000000000a0/sem-sessao/f0000004-0000-4000-8000-0000000000ab.pdf'
    );
    raise exception 'TESTE 8 FAIL: discount_type sem discount_value entrou';
  exception when check_violation then
    null; -- esperado
  end;

  begin
    insert into public.treatment_budgets (
      id, clinic_id, patient_id, session_id, items, subtotal,
      discount_type, discount_value, discount_amount, total,
      validity_days, valid_until, storage_path
    ) values (
      'f0000004-0000-4000-8000-0000000000b6',
      'f0000004-0000-4000-8000-0000000000a0',
      'f0000004-0000-4000-8000-0000000000a5',
      null,
      '[{"description":"X","quantity":1,"unit_price":"10.00","line_total":"10.00"}]'::jsonb,
      10.00, null, 5.00, 0.00, 10.00,
      30, current_date + 30,
      'f0000004-0000-4000-8000-0000000000a0/sem-sessao/f0000004-0000-4000-8000-0000000000b6.pdf'
    );
    raise exception 'TESTE 8 FAIL: discount_value sem discount_type entrou';
  exception when check_violation then
    null; -- esperado
  end;

  raise notice 'TESTE 8 PASS: pareamento discount_type/discount_value barrado pelo CHECK';
end $$;

-- ----------------------------------------------------------------------------
-- FIM: desfaz tudo. Se chegou aqui sem exceção, TODOS os testes
-- PASSARAM.
-- ----------------------------------------------------------------------------
rollback;

-- ============================================================================
-- Fim de 016_test_part4_documents.sql — 8 testes (1–8), com ROLLBACK.
-- ============================================================================
