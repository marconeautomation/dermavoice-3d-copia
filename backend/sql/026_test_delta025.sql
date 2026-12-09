-- ============================================================================
-- DermaVoice 3D/4D — Testes do delta 025 (bypass de acesso direto)
-- Arquivo: backend/sql/026_test_delta025.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar > Run.
--   Pré-requisito: 001–025 aplicados. Roda numa transação que
--   termina em ROLLBACK: nada do teste permanece no banco.
--   Fixtures com UUIDs fixos prefixo f0000010- (o 024 usa
--   f0000009-; sem colisão), ON CONFLICT DO NOTHING.
--
-- Usuários de teste (os mesmos do 002/008/.../024):
--   USER_A (owner da clínica A) ......... 52b75888-a9b8-4ea0-97cf-65d3226487d5
--   USER_C (professional da clínica A) .. 32c31296-b927-4ffb-b894-eabeef0ae726
--
-- Cobertura:
--   1  storage.objects sem nenhuma das 12 políticas dos buckets
--      clinical-docs/clinic-assets/patient-models; buckets
--      existem e continuam privados
--   2  cpf_hash/cpf_hash_version ilegíveis p/ authenticated e
--      anon (privilégio de coluna + SELECT real negado), legíveis
--      p/ service_role; colunas seguras legíveis p/ authenticated
--   3  INSERT direto como authenticated: sem cpf_hash funciona;
--      com cpf_hash, cpf_hash_version <> 1 ou deleted_at é
--      barrado (42501); service_role grava cpf_hash normalmente
-- ============================================================================

begin;

-- ----------------------------------------------------------------------------
-- Fixtures (postgres/SQL Editor: RLS não se aplica; triggers valem).
-- ----------------------------------------------------------------------------
insert into public.clinics (id, name, specialty_mode)
values
  ('f0000010-0000-4000-8000-0000000000a0', 'Clínica A (teste 026)', 'both')
on conflict (id) do nothing;

insert into public.clinic_members (id, clinic_id, user_id, role)
values
  ('f0000010-0000-4000-8000-0000000000a1', 'f0000010-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'owner'),
  ('f0000010-0000-4000-8000-0000000000a2', 'f0000010-0000-4000-8000-0000000000a0', '32c31296-b927-4ffb-b894-eabeef0ae726', 'professional')
on conflict (clinic_id, user_id) do nothing;

insert into public.patients (id, clinic_id, full_name, cpf_hash, birth_date, lgpd_consent_at)
values
  ('f0000010-0000-4000-8000-0000000000a5', 'f0000010-0000-4000-8000-0000000000a0', 'João Teste', 'hash-a26', '1990-01-01', now())
on conflict (id) do nothing;

-- ============================================================================
-- TESTE 1: nenhuma política de Storage nos 3 buckets + privados.
-- ============================================================================
do $$
declare
  v_policies int;
  v_buckets int;
  v_public int;
begin
  select count(*) into v_policies
    from pg_policies
   where schemaname = 'storage'
     and tablename = 'objects'
     and policyname in (
       'clinical-docs select', 'clinical-docs insert',
       'clinical-docs update', 'clinical-docs delete',
       'clinic-assets select', 'clinic-assets insert',
       'clinic-assets update', 'clinic-assets delete',
       'patient-models select', 'patient-models insert',
       'patient-models update', 'patient-models delete'
     );
  if v_policies <> 0 then
    raise exception 'TESTE 1 FAIL: % políticas de Storage restantes, esperado 0', v_policies;
  end if;

  select count(*), count(*) filter (where public)
    into v_buckets, v_public
    from storage.buckets
   where id in ('clinical-docs', 'clinic-assets', 'patient-models');
  if v_buckets <> 3 or v_public <> 0 then
    raise exception 'TESTE 1 FAIL: buckets=% públicos=%, esperado 3/0', v_buckets, v_public;
  end if;

  raise notice 'TESTE 1 PASS: Storage sem políticas p/ authenticated, buckets privados';
end $$;

-- ============================================================================
-- TESTE 2: cpf_hash ilegível p/ authenticated/anon; service_role lê.
-- ============================================================================
do $$
begin
  if has_column_privilege('authenticated', 'public.patients', 'cpf_hash', 'select')
     or has_column_privilege('authenticated', 'public.patients', 'cpf_hash_version', 'select')
     or has_column_privilege('anon', 'public.patients', 'cpf_hash', 'select')
     or has_column_privilege('anon', 'public.patients', 'full_name', 'select') then
    raise exception 'TESTE 2 FAIL: privilégio de SELECT indevido em patients';
  end if;
  if not has_column_privilege('authenticated', 'public.patients', 'full_name', 'select')
     or not has_column_privilege('service_role', 'public.patients', 'cpf_hash', 'select') then
    raise exception 'TESTE 2 FAIL: SELECT legítimo (full_name/service_role) quebrado';
  end if;
  raise notice 'TESTE 2 PASS (privilégios): cpf_hash só p/ service_role';
end $$;

set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_name text;
  v_denied boolean := false;
begin
  select full_name into v_name
    from public.patients
   where id = 'f0000010-0000-4000-8000-0000000000a5';
  if v_name <> 'João Teste' then
    raise exception 'TESTE 2 FAIL: owner não leu full_name (%)', v_name;
  end if;

  begin
    perform cpf_hash from public.patients
     where id = 'f0000010-0000-4000-8000-0000000000a5';
  exception when insufficient_privilege then
    v_denied := true;
  end;
  if not v_denied then
    raise exception 'TESTE 2 FAIL: authenticated leu cpf_hash direto';
  end if;

  raise notice 'TESTE 2 PASS: SELECT direto de cpf_hash negado (42501)';
end $$;

-- ============================================================================
-- TESTE 3: INSERT direto (professional) sem forjar identidade.
-- ============================================================================
set local role authenticated;
set local request.jwt.claims to '{"sub":"32c31296-b927-4ffb-b894-eabeef0ae726","role":"authenticated"}';

do $$
declare
  v_denied int := 0;
begin
  -- Legítimo: sem cpf_hash/deleted_at (hash é do backend).
  insert into public.patients (id, clinic_id, full_name, birth_date, lgpd_consent_at)
  values ('f0000010-0000-4000-8000-0000000000a6',
          'f0000010-0000-4000-8000-0000000000a0',
          'Maria Teste', '1991-02-02', now());

  begin
    insert into public.patients (id, clinic_id, full_name, cpf_hash)
    values ('f0000010-0000-4000-8000-0000000000a7',
            'f0000010-0000-4000-8000-0000000000a0',
            'Forjado Hash', 'hash-forjado');
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  begin
    insert into public.patients (id, clinic_id, full_name, cpf_hash_version)
    values ('f0000010-0000-4000-8000-0000000000a8',
            'f0000010-0000-4000-8000-0000000000a0',
            'Forjado Versão', 2);
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  begin
    insert into public.patients (id, clinic_id, full_name, deleted_at)
    values ('f0000010-0000-4000-8000-0000000000a9',
            'f0000010-0000-4000-8000-0000000000a0',
            'Nasce Anonimizado', now());
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  if v_denied <> 3 then
    raise exception 'TESTE 3 FAIL: %/3 INSERTs forjados barrados', v_denied;
  end if;
  raise notice 'TESTE 3 PASS: INSERT direto não forja cpf_hash/versão/deleted_at';
end $$;

-- service_role (backend) continua gravando cpf_hash normalmente.
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
declare
  v_hash text;
begin
  insert into public.patients (id, clinic_id, full_name, cpf_hash, birth_date, lgpd_consent_at)
  values ('f0000010-0000-4000-8000-0000000000aa',
          'f0000010-0000-4000-8000-0000000000a0',
          'Backend Teste', 'hash-backend', '1992-03-03', now());
  select cpf_hash into v_hash
    from public.patients
   where id = 'f0000010-0000-4000-8000-0000000000aa';
  if v_hash <> 'hash-backend' then
    raise exception 'TESTE 3 FAIL: service_role não gravou/leu cpf_hash (%)', v_hash;
  end if;
  raise notice 'TESTE 3 PASS: service_role grava e lê cpf_hash';
end $$;

-- ----------------------------------------------------------------------------
-- FIM: desfaz tudo. Se chegou aqui sem exceção, TODOS os testes
-- PASSARAM.
-- ----------------------------------------------------------------------------
rollback;

-- ============================================================================
-- Fim de 026_test_delta025.sql — 3 testes (1–3), com ROLLBACK.
-- ============================================================================
