-- ============================================================================
-- DermaVoice 3D/4D — Testes do delta 017 (integridade da Parte 4)
-- Arquivo: backend/sql/018_test_delta017.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Pré-requisito: 001–017 aplicados (ordem: 001 → 003 → embed_seed.py
--   → 002 → 004 → 005 → 006 → 007 → 008 → 009 → 010 → 011 → 012 → 013
--   → 014 → 015 → 016 → 017 → 018). O arquivo roda numa transação que
--   termina em ROLLBACK: nada do teste permanece no banco.
-- Idempotente: os fixtures usam ON CONFLICT DO NOTHING e UUIDs fixos
--   com prefixo f0000006- (o 016 usa f0000004-; não há colisão).
--
-- Usuários de teste (os mesmos do 002/008/010/012/014/016 — UUIDs
-- reais do Auth):
--   USER_A (owner da clínica A) .... 52b75888-a9b8-4ea0-97cf-65d3226487d5
--   USER_C (professional da clínica A) 32c31296-b927-4ffb-b894-eabeef0ae726
--
-- Cobertura:
--   1  sessão de outro paciente barrada em orçamento e consentimento
--      (P1; controle positivo: sessão do próprio paciente entra)
--   2  paciente anonimizado barrado no INSERT de documento (P2),
--      sem travar UPDATE posterior de documento já existente
--   3  CHECKs de orçamento (P5): total inconsistente, percentual
--      > 100, fórmula do desconto errada, items não-array/vazio
--   4  DELETE de orçamento só owner/admin (P3): professional apaga
--      0 linhas, owner apaga
--   5  created_by não forjável no INSERT nem mutável no UPDATE (P4)
--   6  índices novos existem e os simples redundantes saíram (P6)
-- ============================================================================

begin;

-- ----------------------------------------------------------------------------
-- Fixtures (rodam como postgres/SQL Editor: RLS não se aplica a
-- postgres; os triggers de coerência valem p/ qualquer papel).
-- ----------------------------------------------------------------------------
insert into public.clinics (id, name, specialty_mode)
values ('f0000006-0000-4000-8000-0000000000a0', 'Clínica A (teste 018)', 'both')
on conflict (id) do nothing;

insert into public.clinic_members (id, clinic_id, user_id, role)
values
  ('f0000006-0000-4000-8000-0000000000a1', 'f0000006-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'owner'),
  ('f0000006-0000-4000-8000-0000000000a2', 'f0000006-0000-4000-8000-0000000000a0', '32c31296-b927-4ffb-b894-eabeef0ae726', 'professional')
on conflict (clinic_id, user_id) do nothing;

insert into public.patients (id, clinic_id, full_name, cpf_hash, birth_date, lgpd_consent_at, deleted_at)
values
  ('f0000006-0000-4000-8000-0000000000a5', 'f0000006-0000-4000-8000-0000000000a0', 'Paciente 1 (018)', 'hash-a18', '1990-01-01', now(), null),
  ('f0000006-0000-4000-8000-0000000000a6', 'f0000006-0000-4000-8000-0000000000a0', 'Paciente 2 (018)', 'hash-b18', '1991-02-02', now(), null),
  ('f0000006-0000-4000-8000-0000000000a7', 'f0000006-0000-4000-8000-0000000000a0', 'ANONIMIZADO', null, null, null, now())
on conflict (id) do nothing;

insert into public.clinical_sessions (id, clinic_id, patient_id, professional_id, mode)
values
  ('f0000006-0000-4000-8000-0000000000ac', 'f0000006-0000-4000-8000-0000000000a0', 'f0000006-0000-4000-8000-0000000000a5', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'odonto')
on conflict (id) do nothing;

-- ============================================================================
-- TESTE 1 (P1): sessão do paciente 1 + documento do paciente 2 é
-- barrado (budget e consent, via service_role como o backend);
-- sessão do próprio paciente entra (controle positivo).
-- ============================================================================
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
begin
  begin
    insert into public.treatment_budgets (
      clinic_id, patient_id, session_id, items, subtotal,
      discount_amount, total, validity_days, valid_until, storage_path
    ) values (
      'f0000006-0000-4000-8000-0000000000a0',
      'f0000006-0000-4000-8000-0000000000a6',
      'f0000006-0000-4000-8000-0000000000ac',
      '[{"description":"X","quantity":1,"unit_price":"10.00","line_total":"10.00"}]'::jsonb,
      10.00, 0.00, 10.00, 30, current_date + 30,
      'f0000006-0000-4000-8000-0000000000a0/f0000006-0000-4000-8000-0000000000ac/x.pdf'
    );
    raise exception 'TESTE 1 FAIL: orçamento com sessão de outro paciente entrou';
  exception when raise_exception then
    if sqlerrm not like '%sessão pertence a outro paciente%' then raise; end if;
  end;

  begin
    insert into public.consent_documents (clinic_id, patient_id, session_id, storage_path)
    values (
      'f0000006-0000-4000-8000-0000000000a0',
      'f0000006-0000-4000-8000-0000000000a6',
      'f0000006-0000-4000-8000-0000000000ac',
      'f0000006-0000-4000-8000-0000000000a0/f0000006-0000-4000-8000-0000000000ac/x.pdf'
    );
    raise exception 'TESTE 1 FAIL: consentimento com sessão de outro paciente entrou';
  exception when raise_exception then
    if sqlerrm not like '%sessão pertence a outro paciente%' then raise; end if;
  end;

  insert into public.treatment_budgets (
    id, clinic_id, patient_id, session_id, items, subtotal,
    discount_amount, total, validity_days, valid_until, storage_path,
    created_by
  ) values (
    'f0000006-0000-4000-8000-0000000000ad',
    'f0000006-0000-4000-8000-0000000000a0',
    'f0000006-0000-4000-8000-0000000000a5',
    'f0000006-0000-4000-8000-0000000000ac',
    '[{"description":"Profilaxia","quantity":1,"unit_price":"100.00","line_total":"100.00"}]'::jsonb,
    100.00, 0.00, 100.00, 30, current_date + 30,
    'f0000006-0000-4000-8000-0000000000a0/f0000006-0000-4000-8000-0000000000ac/f0000006-0000-4000-8000-0000000000ad.pdf',
    '52b75888-a9b8-4ea0-97cf-65d3226487d5'
  );

  raise notice 'TESTE 1 PASS: sessão de outro paciente barrada; do próprio paciente entra';
end $$;

-- ============================================================================
-- TESTE 2 (P2): documento novo p/ paciente anonimizado é barrado
-- (budget e consent); UPDATE de documento existente (signed_at)
-- continua livre — a retenção documental não é travada.
-- ============================================================================
do $$
begin
  begin
    insert into public.treatment_budgets (
      clinic_id, patient_id, items, subtotal, discount_amount, total,
      validity_days, valid_until, storage_path
    ) values (
      'f0000006-0000-4000-8000-0000000000a0',
      'f0000006-0000-4000-8000-0000000000a7',
      '[{"description":"X","quantity":1,"unit_price":"10.00","line_total":"10.00"}]'::jsonb,
      10.00, 0.00, 10.00, 30, current_date + 30,
      'f0000006-0000-4000-8000-0000000000a0/sem-sessao/x.pdf'
    );
    raise exception 'TESTE 2 FAIL: orçamento p/ paciente anonimizado entrou';
  exception when raise_exception then
    if sqlerrm not like '%paciente anonimizado%' then raise; end if;
  end;

  begin
    insert into public.consent_documents (clinic_id, patient_id, storage_path)
    values (
      'f0000006-0000-4000-8000-0000000000a0',
      'f0000006-0000-4000-8000-0000000000a7',
      'f0000006-0000-4000-8000-0000000000a0/sem-sessao/x.pdf'
    );
    raise exception 'TESTE 2 FAIL: consentimento p/ paciente anonimizado entrou';
  exception when raise_exception then
    if sqlerrm not like '%paciente anonimizado%' then raise; end if;
  end;

  -- Documento criado com paciente ativo; anonimiza depois (fixture
  -- como postgres via reset de papel não é possível com SET LOCAL
  -- ROLE dentro da transação — o UPDATE em patients como
  -- service_role ignora o RLS e a guarda S4 só vale p/ authenticated).
  insert into public.consent_documents (id, clinic_id, patient_id, storage_path)
  values (
    'f0000006-0000-4000-8000-0000000000ae',
    'f0000006-0000-4000-8000-0000000000a0',
    'f0000006-0000-4000-8000-0000000000a6',
    'f0000006-0000-4000-8000-0000000000a0/sem-sessao/f0000006-0000-4000-8000-0000000000ae.pdf'
  );
  update public.patients
     set deleted_at = now(), full_name = 'ANONIMIZADO', cpf_hash = null
   where id = 'f0000006-0000-4000-8000-0000000000a6';
  update public.consent_documents
     set signed_at = now()
   where id = 'f0000006-0000-4000-8000-0000000000ae';

  raise notice 'TESTE 2 PASS: anonimizado barrado no INSERT; UPDATE posterior livre';
end $$;

-- ============================================================================
-- TESTE 3 (P5): CHECKs de integridade do orçamento (23514).
-- ============================================================================
do $$
begin
  -- total != subtotal - desconto
  begin
    insert into public.treatment_budgets (
      clinic_id, patient_id, items, subtotal, discount_amount, total,
      validity_days, valid_until, storage_path
    ) values (
      'f0000006-0000-4000-8000-0000000000a0',
      'f0000006-0000-4000-8000-0000000000a5',
      '[{"description":"X","quantity":1,"unit_price":"100.00","line_total":"100.00"}]'::jsonb,
      100.00, 10.00, 999.00, 30, current_date + 30,
      'f0000006-0000-4000-8000-0000000000a0/sem-sessao/x.pdf'
    );
    raise exception 'TESTE 3 FAIL: total inconsistente entrou';
  exception when check_violation then null;
  end;

  -- percentual > 100
  begin
    insert into public.treatment_budgets (
      clinic_id, patient_id, items, subtotal, discount_type,
      discount_value, discount_amount, total,
      validity_days, valid_until, storage_path
    ) values (
      'f0000006-0000-4000-8000-0000000000a0',
      'f0000006-0000-4000-8000-0000000000a5',
      '[{"description":"X","quantity":1,"unit_price":"100.00","line_total":"100.00"}]'::jsonb,
      100.00, 'percent', 150.00, 100.00, 0.00, 30, current_date + 30,
      'f0000006-0000-4000-8000-0000000000a0/sem-sessao/x.pdf'
    );
    raise exception 'TESTE 3 FAIL: percentual acima de 100 entrou';
  exception when check_violation then null;
  end;

  -- fórmula do desconto errada (10% de 100 = 10, não 50)
  begin
    insert into public.treatment_budgets (
      clinic_id, patient_id, items, subtotal, discount_type,
      discount_value, discount_amount, total,
      validity_days, valid_until, storage_path
    ) values (
      'f0000006-0000-4000-8000-0000000000a0',
      'f0000006-0000-4000-8000-0000000000a5',
      '[{"description":"X","quantity":1,"unit_price":"100.00","line_total":"100.00"}]'::jsonb,
      100.00, 'percent', 10.00, 50.00, 50.00, 30, current_date + 30,
      'f0000006-0000-4000-8000-0000000000a0/sem-sessao/x.pdf'
    );
    raise exception 'TESTE 3 FAIL: discount_amount fora da fórmula entrou';
  exception when check_violation then null;
  end;

  -- items não-array e items vazio
  begin
    insert into public.treatment_budgets (
      clinic_id, patient_id, items, subtotal, discount_amount, total,
      validity_days, valid_until, storage_path
    ) values (
      'f0000006-0000-4000-8000-0000000000a0',
      'f0000006-0000-4000-8000-0000000000a5',
      '{}'::jsonb,
      10.00, 0.00, 10.00, 30, current_date + 30,
      'f0000006-0000-4000-8000-0000000000a0/sem-sessao/x.pdf'
    );
    raise exception 'TESTE 3 FAIL: items objeto entrou';
  exception when check_violation then null;
  end;

  begin
    insert into public.treatment_budgets (
      clinic_id, patient_id, items, subtotal, discount_amount, total,
      validity_days, valid_until, storage_path
    ) values (
      'f0000006-0000-4000-8000-0000000000a0',
      'f0000006-0000-4000-8000-0000000000a5',
      '[]'::jsonb,
      0.00, 0.00, 0.00, 30, current_date + 30,
      'f0000006-0000-4000-8000-0000000000a0/sem-sessao/x.pdf'
    );
    raise exception 'TESTE 3 FAIL: items vazio entrou';
  exception when check_violation then null;
  end;

  -- Controle positivo: percent e amount consistentes entram.
  insert into public.treatment_budgets (
    clinic_id, patient_id, items, subtotal, discount_type,
    discount_value, discount_amount, total,
    validity_days, valid_until, storage_path
  ) values (
    'f0000006-0000-4000-8000-0000000000a0',
    'f0000006-0000-4000-8000-0000000000a5',
    '[{"description":"X","quantity":1,"unit_price":"100.00","line_total":"100.00"}]'::jsonb,
    100.00, 'percent', 10.00, 10.00, 90.00, 30, current_date + 30,
    'f0000006-0000-4000-8000-0000000000a0/sem-sessao/percent.pdf'
  );
  insert into public.treatment_budgets (
    clinic_id, patient_id, items, subtotal, discount_type,
    discount_value, discount_amount, total,
    validity_days, valid_until, storage_path
  ) values (
    'f0000006-0000-4000-8000-0000000000a0',
    'f0000006-0000-4000-8000-0000000000a5',
    '[{"description":"X","quantity":1,"unit_price":"100.00","line_total":"100.00"}]'::jsonb,
    100.00, 'amount', 5.00, 5.00, 95.00, 30, current_date + 30,
    'f0000006-0000-4000-8000-0000000000a0/sem-sessao/amount.pdf'
  );

  raise notice 'TESTE 3 PASS: CHECKs de totais/desconto/items barrando; válidos entram';
end $$;

-- ============================================================================
-- TESTE 4 (P3): professional NÃO apaga orçamento (0 linhas, sem
-- erro — política RLS); owner apaga.
-- ============================================================================
set local role authenticated;
set local request.jwt.claims to '{"sub":"32c31296-b927-4ffb-b894-eabeef0ae726","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  delete from public.treatment_budgets
   where id = 'f0000006-0000-4000-8000-0000000000ad';
  select count(*) into v_count from public.treatment_budgets
   where id = 'f0000006-0000-4000-8000-0000000000ad';
  if v_count <> 1 then
    raise exception 'TESTE 4 FAIL: professional apagou o orçamento';
  end if;
  raise notice 'TESTE 4 PASS (1/2): professional não apaga orçamento';
end $$;

set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  delete from public.treatment_budgets
   where id = 'f0000006-0000-4000-8000-0000000000ad';
  select count(*) into v_count from public.treatment_budgets
   where id = 'f0000006-0000-4000-8000-0000000000ad';
  if v_count <> 0 then
    raise exception 'TESTE 4 FAIL: owner não apagou o orçamento';
  end if;
  raise notice 'TESTE 4 PASS (2/2): owner apaga orçamento';
end $$;

-- ============================================================================
-- TESTE 5 (P4): professional não forja created_by no INSERT (42501),
-- insere com o próprio, e não muda created_by no UPDATE.
-- ============================================================================
set local request.jwt.claims to '{"sub":"32c31296-b927-4ffb-b894-eabeef0ae726","role":"authenticated"}';

do $$
begin
  begin
    insert into public.treatment_budgets (
      clinic_id, patient_id, items, subtotal, discount_amount, total,
      validity_days, valid_until, storage_path, created_by
    ) values (
      'f0000006-0000-4000-8000-0000000000a0',
      'f0000006-0000-4000-8000-0000000000a5',
      '[{"description":"X","quantity":1,"unit_price":"10.00","line_total":"10.00"}]'::jsonb,
      10.00, 0.00, 10.00, 30, current_date + 30,
      'f0000006-0000-4000-8000-0000000000a0/sem-sessao/forjado.pdf',
      '52b75888-a9b8-4ea0-97cf-65d3226487d5'
    );
    raise exception 'TESTE 5 FAIL: created_by forjado entrou';
  exception when insufficient_privilege then null;
  end;

  insert into public.treatment_budgets (
    id, clinic_id, patient_id, items, subtotal, discount_amount, total,
    validity_days, valid_until, storage_path, created_by
  ) values (
    'f0000006-0000-4000-8000-0000000000af',
    'f0000006-0000-4000-8000-0000000000a0',
    'f0000006-0000-4000-8000-0000000000a5',
    '[{"description":"X","quantity":1,"unit_price":"10.00","line_total":"10.00"}]'::jsonb,
    10.00, 0.00, 10.00, 30, current_date + 30,
    'f0000006-0000-4000-8000-0000000000a0/sem-sessao/proprio.pdf',
    '32c31296-b927-4ffb-b894-eabeef0ae726'
  );

  begin
    update public.treatment_budgets
       set created_by = '52b75888-a9b8-4ea0-97cf-65d3226487d5'
     where id = 'f0000006-0000-4000-8000-0000000000af';
    raise exception 'TESTE 5 FAIL: created_by mudou no UPDATE';
  exception when raise_exception then
    if sqlerrm not like '%created_by de orçamento não pode ser alterado%' then raise; end if;
  end;

  raise notice 'TESTE 5 PASS: created_by não forjável nem mutável p/ authenticated';
end $$;

-- ============================================================================
-- TESTE 6 (P6): índices compostos + created_by existem; os simples
-- de clinic_id (prefixo redundante) não existem mais.
-- ============================================================================
do $$
declare
  v_count int;
begin
  select count(*) into v_count
    from pg_indexes
   where schemaname = 'public'
     and indexname in (
       'idx_consent_documents_clinic_created',
       'idx_treatment_budgets_clinic_created',
       'idx_treatment_budgets_created_by'
     );
  if v_count <> 3 then
    raise exception 'TESTE 6 FAIL: % índices novos encontrados, esperado 3', v_count;
  end if;

  select count(*) into v_count
    from pg_indexes
   where schemaname = 'public'
     and indexname in (
       'idx_consent_documents_clinic',
       'idx_treatment_budgets_clinic'
     );
  if v_count <> 0 then
    raise exception 'TESTE 6 FAIL: % índices simples redundantes restantes, esperado 0', v_count;
  end if;

  raise notice 'TESTE 6 PASS: índices compostos presentes, simples removidos';
end $$;

-- ----------------------------------------------------------------------------
-- FIM: desfaz tudo. Se chegou aqui sem exceção, TODOS os testes
-- PASSARAM.
-- ----------------------------------------------------------------------------
rollback;

-- ============================================================================
-- Fim de 018_test_delta017.sql — 6 testes (1–6), com ROLLBACK.
-- ============================================================================
