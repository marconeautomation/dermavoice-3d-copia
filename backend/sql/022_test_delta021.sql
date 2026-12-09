-- ============================================================================
-- DermaVoice 3D/4D — Testes do delta 021 (endurecimento de modelos)
-- Arquivo: backend/sql/022_test_delta021.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar > Run.
--   Pré-requisito: 001–021 aplicados. Roda numa transação que
--   termina em ROLLBACK: nada do teste permanece no banco.
--   Fixtures com UUIDs fixos prefixo f0000008- (o 020 usa
--   f0000007-; sem colisão), ON CONFLICT DO NOTHING.
--
-- Usuários de teste (os mesmos do 002/008/.../020):
--   USER_A (owner da clínica A) ......... 52b75888-a9b8-4ea0-97cf-65d3226487d5
--   USER_C (professional da clínica A) .. 32c31296-b927-4ffb-b894-eabeef0ae726
--
-- Cobertura:
--   1  quota no banco: 100 modelos entram, o 101º é barrado
--   2  CHECK de storage_path: path de outra sessão/clínica e
--      extensão divergente barrados (23514); padrão exato entra
--   3  imutabilidade p/ authenticated: professional não reatribui
--      paciente nem muda display_name/size_bytes; service_role pode
--   4  FK patient_id NO ACTION: DELETE direto de paciente com
--      modelo barrado (23503); DELETE da clínica em cascata passa
--   5  CHECK content_sha256: hash malformado barrado; válido e
--      NULL (legado) entram
-- ============================================================================

begin;

-- ----------------------------------------------------------------------------
-- Fixtures (postgres/SQL Editor: RLS não se aplica; triggers valem).
-- Clínica A: uso geral. Clínica Q: só quota (contagem limpa).
-- Clínica D: só cascata do TESTE 4 (será apagada dentro do teste).
-- ----------------------------------------------------------------------------
insert into public.clinics (id, name, specialty_mode)
values
  ('f0000008-0000-4000-8000-0000000000a0', 'Clínica A (teste 022)', 'both'),
  ('f0000008-0000-4000-8000-0000000000c0', 'Clínica Q (teste 022)', 'both'),
  ('f0000008-0000-4000-8000-0000000000d0', 'Clínica D (teste 022)', 'both')
on conflict (id) do nothing;

insert into public.clinic_members (id, clinic_id, user_id, role)
values
  ('f0000008-0000-4000-8000-0000000000a1', 'f0000008-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'owner'),
  ('f0000008-0000-4000-8000-0000000000a2', 'f0000008-0000-4000-8000-0000000000a0', '32c31296-b927-4ffb-b894-eabeef0ae726', 'professional')
on conflict (clinic_id, user_id) do nothing;

insert into public.patients (id, clinic_id, full_name, cpf_hash, birth_date, lgpd_consent_at, deleted_at)
values
  ('f0000008-0000-4000-8000-0000000000a5', 'f0000008-0000-4000-8000-0000000000a0', 'Paciente 1 (022)', 'hash-a22', '1990-01-01', now(), null),
  ('f0000008-0000-4000-8000-0000000000a6', 'f0000008-0000-4000-8000-0000000000a0', 'Paciente 2 (022)', 'hash-b22', '1991-02-02', now(), null),
  ('f0000008-0000-4000-8000-0000000000d5', 'f0000008-0000-4000-8000-0000000000d0', 'Paciente D (022)', 'hash-d22', '1992-03-03', now(), null)
on conflict (id) do nothing;

insert into public.clinical_sessions (id, clinic_id, patient_id, professional_id, mode)
values
  ('f0000008-0000-4000-8000-0000000000ac', 'f0000008-0000-4000-8000-0000000000a0', 'f0000008-0000-4000-8000-0000000000a5', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'odonto')
on conflict (id) do nothing;

insert into public.patient_models (
  id, clinic_id, patient_id, session_id, kind, format,
  display_name, size_bytes, storage_path, created_by
)
values (
  'f0000008-0000-4000-8000-0000000000ad',
  'f0000008-0000-4000-8000-0000000000a0',
  'f0000008-0000-4000-8000-0000000000a5',
  'f0000008-0000-4000-8000-0000000000ac',
  'dental_arch', 'stl', 'arcada.stl', 134,
  'f0000008-0000-4000-8000-0000000000a0/f0000008-0000-4000-8000-0000000000ac/f0000008-0000-4000-8000-0000000000ad.stl',
  '52b75888-a9b8-4ea0-97cf-65d3226487d5'
)
on conflict (id) do nothing;

-- ============================================================================
-- TESTE 1: quota no banco — 100 modelos na clínica Q entram (ids e
-- paths determinísticos), o 101º é barrado pelo trigger.
-- ============================================================================
do $$
declare
  v_count int;
begin
  insert into public.patient_models (
    id, clinic_id, kind, format, display_name, size_bytes, storage_path
  )
  select
    ('f0000008-0000-4000-8000-' || lpad(to_hex(i), 12, '0'))::uuid,
    'f0000008-0000-4000-8000-0000000000c0',
    'other', 'stl', 'modelo.stl', 134,
    'f0000008-0000-4000-8000-0000000000c0/sem-sessao/f0000008-0000-4000-8000-'
      || lpad(to_hex(i), 12, '0') || '.stl'
  from generate_series(1, 100) as i;

  select count(*) into v_count from public.patient_models
   where clinic_id = 'f0000008-0000-4000-8000-0000000000c0';
  if v_count <> 100 then
    raise exception 'TESTE 1 FAIL: clínica Q tem % modelos, esperado 100', v_count;
  end if;

  begin
    insert into public.patient_models (
      id, clinic_id, kind, format, display_name, size_bytes, storage_path
    ) values (
      'f0000008-0000-4000-8000-0000000000c1',
      'f0000008-0000-4000-8000-0000000000c0',
      'other', 'stl', 'modelo.stl', 134,
      'f0000008-0000-4000-8000-0000000000c0/sem-sessao/f0000008-0000-4000-8000-0000000000c1.stl'
    );
    raise exception 'TESTE 1 FAIL: 101º modelo entrou sem erro';
  exception when raise_exception then
    if sqlerrm not like '%limite de modelos por clínica atingido%' then raise; end if;
  end;

  raise notice 'TESTE 1 PASS: quota de 100 modelos/clínica imposta no banco';
end $$;

-- ============================================================================
-- TESTE 2: CHECK de storage_path (service_role, caminho do backend
-- e de INSERT direto): sessão errada no path, clínica errada no
-- path e extensão divergente do format são barrados (23514).
-- ============================================================================
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
begin
  begin
    insert into public.patient_models (
      id, clinic_id, patient_id, session_id, kind, format,
      display_name, size_bytes, storage_path
    ) values (
      'f0000008-0000-4000-8000-0000000000b1',
      'f0000008-0000-4000-8000-0000000000a0',
      'f0000008-0000-4000-8000-0000000000a5',
      'f0000008-0000-4000-8000-0000000000ac',
      'dental_arch', 'stl', 'arcada.stl', 134,
      'f0000008-0000-4000-8000-0000000000a0/sem-sessao/f0000008-0000-4000-8000-0000000000b1.stl'
    );
    raise exception 'TESTE 2 FAIL: path sem a sessão da linha entrou';
  exception when check_violation then null;
  end;

  begin
    insert into public.patient_models (
      id, clinic_id, kind, format, display_name, size_bytes, storage_path
    ) values (
      'f0000008-0000-4000-8000-0000000000b2',
      'f0000008-0000-4000-8000-0000000000a0',
      'other', 'stl', 'modelo.stl', 134,
      'f0000008-0000-4000-8000-0000000000c0/sem-sessao/f0000008-0000-4000-8000-0000000000b2.stl'
    );
    raise exception 'TESTE 2 FAIL: path de outra clínica entrou';
  exception when check_violation then null;
  end;

  begin
    insert into public.patient_models (
      id, clinic_id, kind, format, display_name, size_bytes, storage_path
    ) values (
      'f0000008-0000-4000-8000-0000000000b3',
      'f0000008-0000-4000-8000-0000000000a0',
      'other', 'ply', 'modelo.ply', 134,
      'f0000008-0000-4000-8000-0000000000a0/sem-sessao/f0000008-0000-4000-8000-0000000000b3.stl'
    );
    raise exception 'TESTE 2 FAIL: extensão divergente do format entrou';
  exception when check_violation then null;
  end;

  raise notice 'TESTE 2 PASS: storage_path fora do padrão barrado por CHECK';
end $$;

-- ============================================================================
-- TESTE 3: imutabilidade p/ authenticated — professional não
-- reatribui o modelo a outro paciente nem muda display_name/
-- size_bytes via PostgREST direto. service_role (backend) pode.
-- ============================================================================
set local role authenticated;
set local request.jwt.claims to '{"sub":"32c31296-b927-4ffb-b894-eabeef0ae726","role":"authenticated"}';

do $$
begin
  begin
    -- session_id junto: sem isso quem barraria é a coerência
    -- (sessão do paciente 1), não a imutabilidade sob teste.
    update public.patient_models
       set patient_id = 'f0000008-0000-4000-8000-0000000000a6',
           session_id = null
     where id = 'f0000008-0000-4000-8000-0000000000ad';
    raise exception 'TESTE 3 FAIL: professional reatribuiu o modelo';
  exception when raise_exception then
    if sqlerrm not like '%campos do modelo não podem ser alterados%' then raise; end if;
  end;

  begin
    update public.patient_models
       set display_name = 'outro-nome.stl', size_bytes = 999
     where id = 'f0000008-0000-4000-8000-0000000000ad';
    raise exception 'TESTE 3 FAIL: professional mudou display_name/size_bytes';
  exception when raise_exception then
    if sqlerrm not like '%campos do modelo não podem ser alterados%' then raise; end if;
  end;

  raise notice 'TESTE 3 PASS (1/2): campos substantivos imutáveis p/ authenticated';
end $$;

set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
declare
  v_name text;
begin
  update public.patient_models
     set display_name = 'arcada-revisada.stl'
   where id = 'f0000008-0000-4000-8000-0000000000ad';
  select display_name into v_name from public.patient_models
   where id = 'f0000008-0000-4000-8000-0000000000ad';
  if v_name <> 'arcada-revisada.stl' then
    raise exception 'TESTE 3 FAIL: service_role não conseguiu atualizar (%)', v_name;
  end if;
  raise notice 'TESTE 3 PASS (2/2): service_role continua podendo atualizar';
end $$;

-- ============================================================================
-- TESTE 4: FK patient_id NO ACTION — DELETE físico direto de
-- paciente com modelo é barrado (23503, A1); DELETE da clínica D
-- em cascata (paciente + modelo na mesma instrução) passa (N7).
-- ============================================================================
do $$
declare
  v_count int;
begin
  -- Modelo do paciente D, sem sessão (isola a FK do paciente).
  insert into public.patient_models (
    id, clinic_id, patient_id, kind, format, display_name,
    size_bytes, storage_path
  ) values (
    'f0000008-0000-4000-8000-0000000000dd',
    'f0000008-0000-4000-8000-0000000000d0',
    'f0000008-0000-4000-8000-0000000000d5',
    'face', 'glb', 'face.glb', 1024,
    'f0000008-0000-4000-8000-0000000000d0/sem-sessao/f0000008-0000-4000-8000-0000000000dd.glb'
  );

  begin
    delete from public.patients
     where id = 'f0000008-0000-4000-8000-0000000000d5';
    raise exception 'TESTE 4 FAIL: DELETE direto de paciente com modelo passou';
  exception when foreign_key_violation then null;
  end;

  delete from public.clinics
   where id = 'f0000008-0000-4000-8000-0000000000d0';
  select count(*) into v_count from public.patient_models
   where clinic_id = 'f0000008-0000-4000-8000-0000000000d0';
  if v_count <> 0 then
    raise exception 'TESTE 4 FAIL: cascata da clínica deixou % modelos', v_count;
  end if;
  select count(*) into v_count from public.patients
   where clinic_id = 'f0000008-0000-4000-8000-0000000000d0';
  if v_count <> 0 then
    raise exception 'TESTE 4 FAIL: cascata da clínica deixou % pacientes', v_count;
  end if;

  raise notice 'TESTE 4 PASS: paciente protegido do DELETE direto; cascata da clínica íntegra';
end $$;

-- ============================================================================
-- TESTE 5: CHECK content_sha256 — malformado barrado (23514);
-- hash válido e NULL (linha legada pré-021) entram.
-- ============================================================================
do $$
begin
  begin
    insert into public.patient_models (
      id, clinic_id, kind, format, display_name, size_bytes,
      storage_path, content_sha256
    ) values (
      'f0000008-0000-4000-8000-0000000000b4',
      'f0000008-0000-4000-8000-0000000000a0',
      'other', 'obj', 'modelo.obj', 512,
      'f0000008-0000-4000-8000-0000000000a0/sem-sessao/f0000008-0000-4000-8000-0000000000b4.obj',
      'nao-e-um-hash'
    );
    raise exception 'TESTE 5 FAIL: content_sha256 malformado entrou';
  exception when check_violation then null;
  end;

  insert into public.patient_models (
    id, clinic_id, kind, format, display_name, size_bytes,
    storage_path, content_sha256
  ) values (
    'f0000008-0000-4000-8000-0000000000b5',
    'f0000008-0000-4000-8000-0000000000a0',
    'other', 'obj', 'modelo.obj', 512,
    'f0000008-0000-4000-8000-0000000000a0/sem-sessao/f0000008-0000-4000-8000-0000000000b5.obj',
    repeat('a', 64)
  );

  raise notice 'TESTE 5 PASS: content_sha256 validado por CHECK';
end $$;

-- ----------------------------------------------------------------------------
-- FIM: desfaz tudo. Se chegou aqui sem exceção, TODOS os testes
-- PASSARAM.
-- ----------------------------------------------------------------------------
rollback;

-- ============================================================================
-- Fim de 022_test_delta021.sql — 5 testes (1–5), com ROLLBACK.
-- ============================================================================
