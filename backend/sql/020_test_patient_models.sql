-- ============================================================================
-- DermaVoice 3D/4D — Testes do delta 019 (modelos 3D reais)
-- Arquivo: backend/sql/020_test_patient_models.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Pré-requisito: 001–019 aplicados (ordem: 001 → 003 → embed_seed.py
--   → 002 → 004 → 005 → 006 → 007 → 008 → 009 → 010 → 011 → 012
--   → 013 → 014 → 015 → 016 → 017 → 018 → 019 → 020). O arquivo
--   roda numa transação que termina em ROLLBACK: nada do teste
--   permanece no banco.
-- Idempotente: os fixtures usam ON CONFLICT DO NOTHING e UUIDs fixos
--   com prefixo f0000007- (o 016 usa f0000004-, o 018 f0000006-;
--   não há colisão).
--
-- Usuários de teste (os mesmos do 002/008/010/012/014/016/018 —
-- UUIDs reais do Auth):
--   USER_A (owner da clínica A; professional da clínica B — dual)
--                                    .... 52b75888-a9b8-4ea0-97cf-65d3226487d5
--   USER_B (owner da clínica B) .... cbe8b122-dede-4fa4-81fc-4e6b9e940c7d
--   USER_C (professional da clínica A) 32c31296-b927-4ffb-b894-eabeef0ae726
--   USER_ASSISTANT (assistant da clínica A) 690931a8-3e17-4b61-83be-d78f2941c5ac
--
-- Cobertura:
--   1  isolamento RLS: membro vê o modelo da própria clínica,
--      outra clínica vê 0
--   2  assistant lê mas NÃO insere (42501); professional insere
--   3  created_by forjado no INSERT barrado (42501) e imutável no
--      UPDATE
--   4  coerência cruzada via service_role: paciente de outra
--      clínica, sessão de outra clínica e sessão de outro paciente
--   5  paciente anonimizado barrado no INSERT (com patient_id e só
--      com session_id), sem travar UPDATE de modelo já existente
--   6  clinic_id imutável p/ authenticated (membro dual não move
--      A→B nem trocando patient/session junto)
--   7  DELETE só owner/admin: assistant e professional apagam 0
--      linhas, owner apaga
--   8  bucket patient-models privado, 30 MiB, 4 mimes, 4 políticas
--   9  CHECKs de kind/format/size_bytes/display_name + índices
-- ============================================================================

begin;

-- ----------------------------------------------------------------------------
-- Fixtures (rodam como postgres/SQL Editor: RLS não se aplica a
-- postgres; os triggers de coerência valem p/ qualquer papel).
-- ----------------------------------------------------------------------------
insert into public.clinics (id, name, specialty_mode)
values
  ('f0000007-0000-4000-8000-0000000000a0', 'Clínica A (teste 020)', 'both'),
  ('f0000007-0000-4000-8000-0000000000b0', 'Clínica B (teste 020)', 'both')
on conflict (id) do nothing;

insert into public.clinic_members (id, clinic_id, user_id, role)
values
  ('f0000007-0000-4000-8000-0000000000a1', 'f0000007-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'owner'),
  ('f0000007-0000-4000-8000-0000000000a2', 'f0000007-0000-4000-8000-0000000000a0', '32c31296-b927-4ffb-b894-eabeef0ae726', 'professional'),
  ('f0000007-0000-4000-8000-0000000000a3', 'f0000007-0000-4000-8000-0000000000a0', '690931a8-3e17-4b61-83be-d78f2941c5ac', 'assistant'),
  ('f0000007-0000-4000-8000-0000000000b1', 'f0000007-0000-4000-8000-0000000000b0', 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d', 'owner'),
  ('f0000007-0000-4000-8000-0000000000b2', 'f0000007-0000-4000-8000-0000000000b0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'professional')
on conflict (clinic_id, user_id) do nothing;

insert into public.patients (id, clinic_id, full_name, cpf_hash, birth_date, lgpd_consent_at, deleted_at)
values
  ('f0000007-0000-4000-8000-0000000000a5', 'f0000007-0000-4000-8000-0000000000a0', 'Paciente 1 (020)', 'hash-a20', '1990-01-01', now(), null),
  ('f0000007-0000-4000-8000-0000000000a6', 'f0000007-0000-4000-8000-0000000000a0', 'Paciente 2 (020)', 'hash-b20', '1991-02-02', now(), null),
  ('f0000007-0000-4000-8000-0000000000a7', 'f0000007-0000-4000-8000-0000000000a0', 'ANONIMIZADO', null, null, null, now()),
  ('f0000007-0000-4000-8000-0000000000b5', 'f0000007-0000-4000-8000-0000000000b0', 'Paciente B (020)', 'hash-c20', '1992-03-03', now(), null)
on conflict (id) do nothing;

insert into public.clinical_sessions (id, clinic_id, patient_id, professional_id, mode)
values
  ('f0000007-0000-4000-8000-0000000000ac', 'f0000007-0000-4000-8000-0000000000a0', 'f0000007-0000-4000-8000-0000000000a5', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'odonto'),
  ('f0000007-0000-4000-8000-0000000000ae', 'f0000007-0000-4000-8000-0000000000a0', 'f0000007-0000-4000-8000-0000000000a6', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'odonto'),
  ('f0000007-0000-4000-8000-0000000000bc', 'f0000007-0000-4000-8000-0000000000b0', 'f0000007-0000-4000-8000-0000000000b5', 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d', 'odonto')
on conflict (id) do nothing;

insert into public.patient_models (
  id, clinic_id, patient_id, session_id, kind, format,
  display_name, size_bytes, storage_path, created_by
)
values (
  'f0000007-0000-4000-8000-0000000000ad',
  'f0000007-0000-4000-8000-0000000000a0',
  'f0000007-0000-4000-8000-0000000000a5',
  'f0000007-0000-4000-8000-0000000000ac',
  'dental_arch', 'stl', 'arcada.stl', 134,
  'f0000007-0000-4000-8000-0000000000a0/f0000007-0000-4000-8000-0000000000ac/f0000007-0000-4000-8000-0000000000ad.stl',
  '52b75888-a9b8-4ea0-97cf-65d3226487d5'
)
on conflict (id) do nothing;

-- ============================================================================
-- TESTE 1: isolamento RLS — membro da clínica A vê o modelo dela;
-- owner da clínica B vê 0 modelos da A.
-- ============================================================================
set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  select count(*) into v_count from public.patient_models
   where clinic_id = 'f0000007-0000-4000-8000-0000000000a0';
  if v_count <> 1 then
    raise exception 'TESTE 1 FAIL: membro da clínica A vê % modelos dela, esperado 1', v_count;
  end if;
  raise notice 'TESTE 1 PASS (1/2): membro vê o modelo da própria clínica';
end $$;

set local request.jwt.claims to '{"sub":"cbe8b122-dede-4fa4-81fc-4e6b9e940c7d","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  select count(*) into v_count from public.patient_models
   where clinic_id = 'f0000007-0000-4000-8000-0000000000a0';
  if v_count <> 0 then
    raise exception 'TESTE 1 FAIL: clínica B vê % modelos da clínica A, esperado 0', v_count;
  end if;
  raise notice 'TESTE 1 PASS (2/2): outra clínica vê 0 modelos';
end $$;

-- ============================================================================
-- TESTE 2: assistant lê (membro) mas NÃO insere modelo (42501);
-- professional insere com o próprio created_by.
-- ============================================================================
set local request.jwt.claims to '{"sub":"690931a8-3e17-4b61-83be-d78f2941c5ac","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  select count(*) into v_count from public.patient_models
   where clinic_id = 'f0000007-0000-4000-8000-0000000000a0';
  if v_count <> 1 then
    raise exception 'TESTE 2 FAIL: assistant vê % modelos da clínica, esperado 1 (leitura de membro)', v_count;
  end if;

  begin
    insert into public.patient_models (
      id, clinic_id, patient_id, kind, format, display_name,
      size_bytes, storage_path
    ) values (
      'f0000007-0000-4000-8000-0000000000a8',
      'f0000007-0000-4000-8000-0000000000a0',
      'f0000007-0000-4000-8000-0000000000a5',
      'dental_arch', 'stl', 'arcada.stl', 134,
      'f0000007-0000-4000-8000-0000000000a0/sem-sessao/f0000007-0000-4000-8000-0000000000a8.stl'
    );
    raise exception 'TESTE 2 FAIL: assistant inseriu modelo sem erro';
  exception when insufficient_privilege then
    null; -- esperado: política RLS nega com 42501
  end;

  raise notice 'TESTE 2 PASS (1/2): assistant lê mas não insere modelo';
end $$;

set local request.jwt.claims to '{"sub":"32c31296-b927-4ffb-b894-eabeef0ae726","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  insert into public.patient_models (
    id, clinic_id, patient_id, kind, format, display_name,
    size_bytes, storage_path, created_by
  ) values (
    'f0000007-0000-4000-8000-0000000000af',
    'f0000007-0000-4000-8000-0000000000a0',
    'f0000007-0000-4000-8000-0000000000a5',
    'face', 'glb', 'face.glb', 1024,
    'f0000007-0000-4000-8000-0000000000a0/sem-sessao/f0000007-0000-4000-8000-0000000000af.glb',
    '32c31296-b927-4ffb-b894-eabeef0ae726'
  );
  select count(*) into v_count from public.patient_models
   where id = 'f0000007-0000-4000-8000-0000000000af';
  if v_count <> 1 then
    raise exception 'TESTE 2 FAIL: professional inseriu mas vê % linhas, esperado 1', v_count;
  end if;
  raise notice 'TESTE 2 PASS (2/2): professional insere modelo';
end $$;

-- ============================================================================
-- TESTE 3: professional não forja created_by no INSERT (42501) nem
-- muda created_by no UPDATE (trigger).
-- ============================================================================
do $$
begin
  begin
    insert into public.patient_models (
      id, clinic_id, patient_id, kind, format, display_name,
      size_bytes, storage_path, created_by
    ) values (
      'f0000007-0000-4000-8000-0000000000a9',
      'f0000007-0000-4000-8000-0000000000a0',
      'f0000007-0000-4000-8000-0000000000a5',
      'other', 'obj', 'modelo.obj', 512,
      'f0000007-0000-4000-8000-0000000000a0/sem-sessao/f0000007-0000-4000-8000-0000000000a9.obj',
      '52b75888-a9b8-4ea0-97cf-65d3226487d5'
    );
    raise exception 'TESTE 3 FAIL: created_by forjado entrou';
  exception when insufficient_privilege then null;
  end;

  begin
    update public.patient_models
       set created_by = '52b75888-a9b8-4ea0-97cf-65d3226487d5'
     where id = 'f0000007-0000-4000-8000-0000000000af';
    raise exception 'TESTE 3 FAIL: created_by mudou no UPDATE';
  exception when raise_exception then
    if sqlerrm not like '%created_by de modelo não pode ser alterado%' then raise; end if;
  end;

  raise notice 'TESTE 3 PASS: created_by não forjável nem mutável p/ authenticated';
end $$;

-- ============================================================================
-- TESTE 4: coerência cruzada via service_role (caminho do backend):
-- paciente de outra clínica, sessão de outra clínica e sessão de
-- outro paciente barrados pelo trigger.
-- ============================================================================
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
begin
  begin
    insert into public.patient_models (
      id, clinic_id, patient_id, kind, format, display_name,
      size_bytes, storage_path
    ) values (
      'f0000007-0000-4000-8000-0000000000aa',
      'f0000007-0000-4000-8000-0000000000a0',
      'f0000007-0000-4000-8000-0000000000b5',
      'dental_arch', 'stl', 'arcada.stl', 134,
      'f0000007-0000-4000-8000-0000000000a0/sem-sessao/f0000007-0000-4000-8000-0000000000aa.stl'
    );
    raise exception 'TESTE 4 FAIL: modelo com paciente de outra clínica entrou';
  exception when raise_exception then
    if sqlerrm not like '%paciente pertence a outra clínica%' then raise; end if;
  end;

  begin
    insert into public.patient_models (
      id, clinic_id, session_id, kind, format, display_name,
      size_bytes, storage_path
    ) values (
      'f0000007-0000-4000-8000-0000000000ab',
      'f0000007-0000-4000-8000-0000000000a0',
      'f0000007-0000-4000-8000-0000000000bc',
      'dental_arch', 'stl', 'arcada.stl', 134,
      'f0000007-0000-4000-8000-0000000000a0/f0000007-0000-4000-8000-0000000000bc/f0000007-0000-4000-8000-0000000000ab.stl'
    );
    raise exception 'TESTE 4 FAIL: modelo com sessão de outra clínica entrou';
  exception when raise_exception then
    if sqlerrm not like '%sessão pertence a outra clínica%' then raise; end if;
  end;

  begin
    insert into public.patient_models (
      id, clinic_id, patient_id, session_id, kind, format,
      display_name, size_bytes, storage_path
    ) values (
      'f0000007-0000-4000-8000-0000000000b6',
      'f0000007-0000-4000-8000-0000000000a0',
      'f0000007-0000-4000-8000-0000000000a6',
      'f0000007-0000-4000-8000-0000000000ac',
      'dental_arch', 'stl', 'arcada.stl', 134,
      'f0000007-0000-4000-8000-0000000000a0/f0000007-0000-4000-8000-0000000000ac/f0000007-0000-4000-8000-0000000000b6.stl'
    );
    raise exception 'TESTE 4 FAIL: modelo com sessão de outro paciente entrou';
  exception when raise_exception then
    if sqlerrm not like '%sessão pertence a outro paciente%' then raise; end if;
  end;

  raise notice 'TESTE 4 PASS: coerência barra paciente/sessão cruzados';
end $$;

-- ============================================================================
-- TESTE 5: modelo novo p/ paciente anonimizado é barrado (com
-- patient_id e só com session_id do paciente anonimizado depois);
-- UPDATE de modelo criado antes da anonimização continua livre.
-- ============================================================================
do $$
begin
  begin
    insert into public.patient_models (
      id, clinic_id, patient_id, kind, format, display_name,
      size_bytes, storage_path
    ) values (
      'f0000007-0000-4000-8000-0000000000b7',
      'f0000007-0000-4000-8000-0000000000a0',
      'f0000007-0000-4000-8000-0000000000a7',
      'dental_arch', 'stl', 'arcada.stl', 134,
      'f0000007-0000-4000-8000-0000000000a0/sem-sessao/f0000007-0000-4000-8000-0000000000b7.stl'
    );
    raise exception 'TESTE 5 FAIL: modelo p/ paciente anonimizado entrou';
  exception when raise_exception then
    if sqlerrm not like '%paciente anonimizado%' then raise; end if;
  end;

  -- Modelo do paciente 2 criado ativo; anonimiza depois (UPDATE em
  -- patients como service_role ignora o RLS e a guarda de identidade
  -- só vale p/ authenticated, como no 018).
  insert into public.patient_models (
    id, clinic_id, patient_id, session_id, kind, format,
    display_name, size_bytes, storage_path
  ) values (
    'f0000007-0000-4000-8000-0000000000b9',
    'f0000007-0000-4000-8000-0000000000a0',
    'f0000007-0000-4000-8000-0000000000a6',
    'f0000007-0000-4000-8000-0000000000ae',
    'dental_arch', 'ply', 'arcada.ply', 2048,
    'f0000007-0000-4000-8000-0000000000a0/f0000007-0000-4000-8000-0000000000ae/f0000007-0000-4000-8000-0000000000b9.ply'
  );
  update public.patients
     set deleted_at = now(), full_name = 'ANONIMIZADO', cpf_hash = null
   where id = 'f0000007-0000-4000-8000-0000000000a6';
  update public.patient_models
     set display_name = 'arcada-revisada.ply'
   where id = 'f0000007-0000-4000-8000-0000000000b9';

  -- Só session_id (sem patient_id) também não vincula modelo novo
  -- ao paciente anonimizado pela sessão dele.
  begin
    insert into public.patient_models (
      id, clinic_id, session_id, kind, format, display_name,
      size_bytes, storage_path
    ) values (
      'f0000007-0000-4000-8000-0000000000b8',
      'f0000007-0000-4000-8000-0000000000a0',
      'f0000007-0000-4000-8000-0000000000ae',
      'dental_arch', 'ply', 'arcada.ply', 2048,
      'f0000007-0000-4000-8000-0000000000a0/f0000007-0000-4000-8000-0000000000ae/f0000007-0000-4000-8000-0000000000b8.ply'
    );
    raise exception 'TESTE 5 FAIL: modelo só com sessão de paciente anonimizado entrou';
  exception when raise_exception then
    if sqlerrm not like '%paciente anonimizado%' then raise; end if;
  end;

  raise notice 'TESTE 5 PASS: anonimizado barrado no INSERT; UPDATE posterior livre';
end $$;

-- ============================================================================
-- TESTE 6: clinic_id imutável p/ authenticated (N2). USER_A é owner
-- da A e professional da B: a política RLS deixaria mover (papel nas
-- duas pontas) e a coerência passaria trocando patient/session
-- junto — quem barra é o trigger de clinic_id imutável.
-- ============================================================================
set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_clinic uuid;
begin
  begin
    update public.patient_models
       set clinic_id = 'f0000007-0000-4000-8000-0000000000b0',
           patient_id = 'f0000007-0000-4000-8000-0000000000b5',
           session_id = 'f0000007-0000-4000-8000-0000000000bc'
     where id = 'f0000007-0000-4000-8000-0000000000ad';
    raise exception 'TESTE 6 FAIL: membro dual moveu o modelo A->B';
  exception when raise_exception then
    if sqlerrm not like '%clinic_id de modelo não pode ser alterado%' then raise; end if;
  end;

  select clinic_id into v_clinic from public.patient_models
   where id = 'f0000007-0000-4000-8000-0000000000ad';
  if v_clinic is distinct from 'f0000007-0000-4000-8000-0000000000a0' then
    raise exception 'TESTE 6 FAIL: modelo saiu da clínica A (%)', v_clinic;
  end if;
  raise notice 'TESTE 6 PASS: clinic_id de modelo imutável p/ authenticated';
end $$;

-- ============================================================================
-- TESTE 7: DELETE só owner/admin — assistant e professional apagam
-- 0 linhas (sem erro, política RLS); owner apaga.
-- ============================================================================
set local request.jwt.claims to '{"sub":"690931a8-3e17-4b61-83be-d78f2941c5ac","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  delete from public.patient_models
   where id = 'f0000007-0000-4000-8000-0000000000af';
  select count(*) into v_count from public.patient_models
   where id = 'f0000007-0000-4000-8000-0000000000af';
  if v_count <> 1 then
    raise exception 'TESTE 7 FAIL: assistant apagou o modelo';
  end if;
  raise notice 'TESTE 7 PASS (1/3): assistant não apaga modelo';
end $$;

set local request.jwt.claims to '{"sub":"32c31296-b927-4ffb-b894-eabeef0ae726","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  delete from public.patient_models
   where id = 'f0000007-0000-4000-8000-0000000000af';
  select count(*) into v_count from public.patient_models
   where id = 'f0000007-0000-4000-8000-0000000000af';
  if v_count <> 1 then
    raise exception 'TESTE 7 FAIL: professional apagou o modelo';
  end if;
  raise notice 'TESTE 7 PASS (2/3): professional não apaga modelo';
end $$;

set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  delete from public.patient_models
   where id = 'f0000007-0000-4000-8000-0000000000af';
  select count(*) into v_count from public.patient_models
   where id = 'f0000007-0000-4000-8000-0000000000af';
  if v_count <> 0 then
    raise exception 'TESTE 7 FAIL: owner não apagou o modelo';
  end if;
  raise notice 'TESTE 7 PASS (3/3): owner apaga modelo';
end $$;

-- ============================================================================
-- TESTE 8: bucket patient-models privado, 30 MiB, 4 mimes de modelo,
-- com as 4 políticas prefixadas. Roda como service_role
-- (authenticated não tem SELECT direto em storage.buckets;
-- pg_policies é legível).
-- ============================================================================
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
declare
  v_public boolean;
  v_limit bigint;
  v_mimes text[];
  v_policies int;
begin
  select public, file_size_limit, allowed_mime_types
    into v_public, v_limit, v_mimes
    from storage.buckets where id = 'patient-models';
  if v_public is distinct from false then
    raise exception 'TESTE 8 FAIL: patient-models public = %, esperado false', v_public;
  end if;
  if v_limit is distinct from 31457280 then
    raise exception 'TESTE 8 FAIL: file_size_limit = %, esperado 31457280', v_limit;
  end if;
  if v_mimes is distinct from array['model/stl', 'model/ply', 'model/gltf-binary', 'model/obj'] then
    raise exception 'TESTE 8 FAIL: allowed_mime_types = %, esperado {model/stl,model/ply,model/gltf-binary,model/obj}', v_mimes;
  end if;

  select count(*) into v_policies
    from pg_policies
   where schemaname = 'storage'
     and tablename = 'objects'
     and policyname in (
       'patient-models select', 'patient-models insert',
       'patient-models update', 'patient-models delete'
     );
  if v_policies <> 4 then
    raise exception 'TESTE 8 FAIL: % políticas patient-models, esperado 4', v_policies;
  end if;

  raise notice 'TESTE 8 PASS: bucket patient-models privado, 30 MiB, 4 mimes, 4 políticas';
end $$;

-- ============================================================================
-- TESTE 9: CHECKs de kind/format/size_bytes/display_name (23514) e
-- os 4 índices novos existem.
-- ============================================================================
do $$
declare
  v_count int;
begin
  begin
    insert into public.patient_models (
      clinic_id, kind, format, display_name, size_bytes, storage_path
    ) values (
      'f0000007-0000-4000-8000-0000000000a0',
      'skull', 'stl', 'modelo.stl', 134,
      'f0000007-0000-4000-8000-0000000000a0/sem-sessao/x.stl'
    );
    raise exception 'TESTE 9 FAIL: kind inválido entrou';
  exception when check_violation then null;
  end;

  begin
    insert into public.patient_models (
      clinic_id, kind, format, display_name, size_bytes, storage_path
    ) values (
      'f0000007-0000-4000-8000-0000000000a0',
      'other', 'fbx', 'modelo.fbx', 134,
      'f0000007-0000-4000-8000-0000000000a0/sem-sessao/x.fbx'
    );
    raise exception 'TESTE 9 FAIL: format inválido entrou';
  exception when check_violation then null;
  end;

  begin
    insert into public.patient_models (
      clinic_id, kind, format, display_name, size_bytes, storage_path
    ) values (
      'f0000007-0000-4000-8000-0000000000a0',
      'other', 'stl', 'modelo.stl', 31457281,
      'f0000007-0000-4000-8000-0000000000a0/sem-sessao/x.stl'
    );
    raise exception 'TESTE 9 FAIL: size_bytes acima de 30 MiB entrou';
  exception when check_violation then null;
  end;

  begin
    insert into public.patient_models (
      clinic_id, kind, format, display_name, size_bytes, storage_path
    ) values (
      'f0000007-0000-4000-8000-0000000000a0',
      'other', 'stl', 'pasta/modelo.stl', 134,
      'f0000007-0000-4000-8000-0000000000a0/sem-sessao/x.stl'
    );
    raise exception 'TESTE 9 FAIL: display_name com path entrou';
  exception when check_violation then null;
  end;

  select count(*) into v_count
    from pg_indexes
   where schemaname = 'public'
     and indexname in (
       'idx_patient_models_clinic_created',
       'idx_patient_models_patient',
       'idx_patient_models_session',
       'idx_patient_models_created_by'
     );
  if v_count <> 4 then
    raise exception 'TESTE 9 FAIL: % índices de patient_models encontrados, esperado 4', v_count;
  end if;

  raise notice 'TESTE 9 PASS: CHECKs barrando e índices presentes';
end $$;

-- ----------------------------------------------------------------------------
-- FIM: desfaz tudo. Se chegou aqui sem exceção, TODOS os testes
-- PASSARAM.
-- ----------------------------------------------------------------------------
rollback;

-- ============================================================================
-- Fim de 020_test_patient_models.sql — 9 testes (1–9), com ROLLBACK.
-- ============================================================================
