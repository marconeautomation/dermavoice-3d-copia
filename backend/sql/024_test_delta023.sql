-- ============================================================================
-- DermaVoice 3D/4D — Testes do delta 023 (busca de pacientes por nome)
-- Arquivo: backend/sql/024_test_delta023.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar > Run.
--   Pré-requisito: 001–023 aplicados. Roda numa transação que
--   termina em ROLLBACK: nada do teste permanece no banco.
--   Fixtures com UUIDs fixos prefixo f0000009- (o 022 usa
--   f0000008-; sem colisão), ON CONFLICT DO NOTHING.
--
-- Usuários de teste (os mesmos do 002/008/.../022):
--   USER_A (owner da clínica A) ......... 52b75888-a9b8-4ea0-97cf-65d3226487d5
--   USER_C (professional da clínica A) .. 32c31296-b927-4ffb-b894-eabeef0ae726
--
-- Cobertura:
--   1  coluna full_name_normalized (text NOT NULL), índice
--      (clinic_id, full_name_normalized), trigger e funções
--      existem; EXECUTE revogado de anon/authenticated/
--      service_role; backfill corrige valor divergente e nenhuma
--      linha fica divergente
--   2  INSERT como authenticated (professional): trigger
--      normaliza acento/caixa, sobrescreve valor forjado na
--      coluna e remove marcas combinantes (nome decomposto)
--   3  UPDATE de full_name como authenticated: normalizada
--      acompanha; UPDATE de outro campo não a corrompe
--   4  anonimização real (anonymize_patient como owner):
--      full_name 'ANONIMIZADO' → normalizada 'anonimizado' e
--      deleted_at preenchido
--   5  semântica da busca: ilike sobre a normalizada acha sem
--      acento/caixa e o filtro deleted_at IS NULL exclui o
--      anonimizado
-- ============================================================================

begin;

-- ----------------------------------------------------------------------------
-- Fixtures (postgres/SQL Editor: RLS não se aplica; triggers valem).
-- ----------------------------------------------------------------------------
insert into public.clinics (id, name, specialty_mode)
values
  ('f0000009-0000-4000-8000-0000000000a0', 'Clínica A (teste 024)', 'both')
on conflict (id) do nothing;

insert into public.clinic_members (id, clinic_id, user_id, role)
values
  ('f0000009-0000-4000-8000-0000000000a1', 'f0000009-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'owner'),
  ('f0000009-0000-4000-8000-0000000000a2', 'f0000009-0000-4000-8000-0000000000a0', '32c31296-b927-4ffb-b894-eabeef0ae726', 'professional')
on conflict (clinic_id, user_id) do nothing;

-- Paciente do TESTE 1 (backfill): nasce normalizado pelo trigger;
-- o teste força um valor divergente direto na coluna (o trigger é
-- UPDATE OF full_name, então não dispara) e roda o backfill do 023.
insert into public.patients (id, clinic_id, full_name, cpf_hash, birth_date, lgpd_consent_at, deleted_at)
values
  ('f0000009-0000-4000-8000-0000000000a5', 'f0000009-0000-4000-8000-0000000000a0', 'João Backfill', 'hash-a24', '1990-01-01', now(), null)
on conflict (id) do nothing;

-- ============================================================================
-- TESTE 1: estrutura do delta + backfill (como postgres, que pode
-- chamar normalize_patient_name; os demais papéis não podem).
-- ============================================================================
do $$
declare
  v_count int;
  v_normalized text;
begin
  if not exists (
    select 1
      from pg_attribute att
      join pg_class cls on cls.oid = att.attrelid
      join pg_namespace nsp on nsp.oid = cls.relnamespace
     where nsp.nspname = 'public'
       and cls.relname = 'patients'
       and att.attname = 'full_name_normalized'
       and att.atttypid = 'text'::regtype
       and att.attnotnull
       and not att.attisdropped
  ) then
    raise exception 'TESTE 1 FAIL: coluna full_name_normalized text NOT NULL não existe';
  end if;

  if not exists (
    select 1 from pg_indexes
     where schemaname = 'public'
       and tablename = 'patients'
       and indexname = 'idx_patients_clinic_full_name_normalized'
       and indexdef like '%(clinic_id, full_name_normalized)%'
  ) then
    raise exception 'TESTE 1 FAIL: índice (clinic_id, full_name_normalized) não existe';
  end if;

  if not exists (
    select 1
      from pg_trigger trg
      join pg_class cls on cls.oid = trg.tgrelid
      join pg_namespace nsp on nsp.oid = cls.relnamespace
     where nsp.nspname = 'public'
       and cls.relname = 'patients'
       and trg.tgname = 'trg_patients_normalize_name'
       and not trg.tgisinternal
  ) then
    raise exception 'TESTE 1 FAIL: trigger trg_patients_normalize_name não existe';
  end if;

  if has_function_privilege('anon', 'public.normalize_patient_name(text)', 'execute')
     or has_function_privilege('authenticated', 'public.normalize_patient_name(text)', 'execute')
     or has_function_privilege('service_role', 'public.normalize_patient_name(text)', 'execute')
     or has_function_privilege('anon', 'public.trg_patients_normalize_name()', 'execute')
     or has_function_privilege('authenticated', 'public.trg_patients_normalize_name()', 'execute')
     or has_function_privilege('service_role', 'public.trg_patients_normalize_name()', 'execute') then
    raise exception 'TESTE 1 FAIL: EXECUTE das funções do 023 não foi revogado';
  end if;

  -- Backfill: força divergência e roda a MESMA instrução do delta.
  update public.patients
     set full_name_normalized = 'valor-errado'
   where id = 'f0000009-0000-4000-8000-0000000000a5';

  update public.patients
     set full_name_normalized = public.normalize_patient_name(full_name)
   where full_name_normalized is distinct from
         public.normalize_patient_name(full_name);

  select full_name_normalized into v_normalized
    from public.patients
   where id = 'f0000009-0000-4000-8000-0000000000a5';
  if v_normalized <> 'joao backfill' then
    raise exception 'TESTE 1 FAIL: backfill deixou % (esperado joao backfill)', v_normalized;
  end if;

  select count(*) into v_count
    from public.patients
   where full_name_normalized is distinct from
         public.normalize_patient_name(full_name);
  if v_count <> 0 then
    raise exception 'TESTE 1 FAIL: % pacientes com normalizada divergente após backfill', v_count;
  end if;

  raise notice 'TESTE 1 PASS: coluna/índice/trigger/REVOKE existem e backfill íntegro';
end $$;

-- ============================================================================
-- TESTE 2: INSERT como authenticated/professional — o trigger
-- normaliza mesmo sem EXECUTE na função (SECURITY DEFINER) e
-- sobrescreve full_name_normalized forjado pelo cliente.
-- ============================================================================
set local role authenticated;
set local request.jwt.claims to '{"sub":"32c31296-b927-4ffb-b894-eabeef0ae726","role":"authenticated"}';

do $$
declare
  v_normalized text;
begin
  -- Sem cpf_hash: desde o delta 025, INSERT direto como
  -- authenticated não grava hash (só o backend service_role).
  insert into public.patients (
    id, clinic_id, full_name, full_name_normalized,
    birth_date, lgpd_consent_at
  ) values (
    'f0000009-0000-4000-8000-0000000000a6',
    'f0000009-0000-4000-8000-0000000000a0',
    'João da Conceição', 'valor-forjado',
    '1991-02-02', now()
  );

  select full_name_normalized into v_normalized
    from public.patients
   where id = 'f0000009-0000-4000-8000-0000000000a6';
  if v_normalized <> 'joao da conceicao' then
    raise exception 'TESTE 2 FAIL: INSERT normalizou p/ % (esperado joao da conceicao)', v_normalized;
  end if;

  -- Nome decomposto (letra + marca combinante): chr(769) é o
  -- acento agudo combinante U+0301 — "José" sem pré-composto.
  insert into public.patients (
    id, clinic_id, full_name, birth_date, lgpd_consent_at
  ) values (
    'f0000009-0000-4000-8000-0000000000a7',
    'f0000009-0000-4000-8000-0000000000a0',
    'Jose' || chr(769) || ' Decomposto',
    '1992-03-03', now()
  );

  select full_name_normalized into v_normalized
    from public.patients
   where id = 'f0000009-0000-4000-8000-0000000000a7';
  if v_normalized <> 'jose decomposto' then
    raise exception 'TESTE 2 FAIL: nome decomposto normalizou p/ % (esperado jose decomposto)', v_normalized;
  end if;

  raise notice 'TESTE 2 PASS: INSERT normaliza acento/caixa/decomposto e ignora valor forjado';
end $$;

-- ============================================================================
-- TESTE 3: UPDATE de full_name (authenticated) — a normalizada
-- acompanha; UPDATE de outro campo não a corrompe.
-- ============================================================================
do $$
declare
  v_normalized text;
begin
  update public.patients
     set full_name = 'MARIA José ÇÃÕ'
   where id = 'f0000009-0000-4000-8000-0000000000a6';

  select full_name_normalized into v_normalized
    from public.patients
   where id = 'f0000009-0000-4000-8000-0000000000a6';
  if v_normalized <> 'maria jose cao' then
    raise exception 'TESTE 3 FAIL: UPDATE de full_name normalizou p/ % (esperado maria jose cao)', v_normalized;
  end if;

  update public.patients
     set birth_date = '1991-02-03'
   where id = 'f0000009-0000-4000-8000-0000000000a6';

  select full_name_normalized into v_normalized
    from public.patients
   where id = 'f0000009-0000-4000-8000-0000000000a6';
  if v_normalized <> 'maria jose cao' then
    raise exception 'TESTE 3 FAIL: UPDATE de birth_date corrompeu a normalizada (%)', v_normalized;
  end if;

  raise notice 'TESTE 3 PASS: UPDATE de full_name mantém a normalizada sincronizada';
end $$;

-- ============================================================================
-- TESTE 4: anonimização real via anonymize_patient() (owner) — o
-- UPDATE interno muda full_name p/ 'ANONIMIZADO' e o trigger
-- acompanha; deleted_at é preenchido.
-- ============================================================================
set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_ok boolean;
  v_name text;
  v_normalized text;
  v_deleted_at timestamptz;
begin
  v_ok := public.anonymize_patient(
    'f0000009-0000-4000-8000-0000000000a6'
  );
  if not v_ok then
    raise exception 'TESTE 4 FAIL: anonymize_patient retornou false';
  end if;

  select full_name, full_name_normalized, deleted_at
    into v_name, v_normalized, v_deleted_at
    from public.patients
   where id = 'f0000009-0000-4000-8000-0000000000a6';
  if v_name <> 'ANONIMIZADO'
     or v_normalized <> 'anonimizado'
     or v_deleted_at is null then
    raise exception 'TESTE 4 FAIL: anonimizado ficou nome=% normalizada=% deleted_at=%',
      v_name, v_normalized, v_deleted_at;
  end if;

  raise notice 'TESTE 4 PASS: anonimização sincroniza a normalizada (anonimizado)';
end $$;

-- ============================================================================
-- TESTE 5: semântica da busca do backend — ilike sobre a
-- normalizada com o termo já normalizado acha sem acento/caixa;
-- deleted_at IS NULL exclui o anonimizado (inclusive buscando
-- 'anonimizado').
-- ============================================================================
do $$
declare
  v_count int;
begin
  insert into public.patients (
    id, clinic_id, full_name, birth_date, lgpd_consent_at
  ) values (
    'f0000009-0000-4000-8000-0000000000a8',
    'f0000009-0000-4000-8000-0000000000a0',
    'João Silva', '1993-04-04', now()
  );

  select count(*) into v_count
    from public.patients
   where clinic_id = 'f0000009-0000-4000-8000-0000000000a0'
     and deleted_at is null
     and full_name_normalized ilike '%joao%';
  -- João Backfill (a5) + João Silva (a8); a6 virou MARIA e foi
  -- anonimizada, a7 é José.
  if v_count <> 2 then
    raise exception 'TESTE 5 FAIL: busca joao achou % (esperado 2)', v_count;
  end if;

  select count(*) into v_count
    from public.patients
   where clinic_id = 'f0000009-0000-4000-8000-0000000000a0'
     and deleted_at is null
     and full_name_normalized ilike '%anonimizado%';
  if v_count <> 0 then
    raise exception 'TESTE 5 FAIL: anonimizado apareceu na busca (%)', v_count;
  end if;

  raise notice 'TESTE 5 PASS: busca accent-insensitive e anonimizado fora';
end $$;

-- ----------------------------------------------------------------------------
-- FIM: desfaz tudo. Se chegou aqui sem exceção, TODOS os testes
-- PASSARAM.
-- ----------------------------------------------------------------------------
rollback;

-- ============================================================================
-- Fim de 024_test_delta023.sql — 5 testes (1–5), com ROLLBACK.
-- ============================================================================
