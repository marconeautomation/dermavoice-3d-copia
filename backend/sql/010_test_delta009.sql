-- ============================================================================
-- DermaVoice 3D/4D — Testes do delta 009 (revisão de segurança, 2ª rodada)
-- Arquivo: backend/sql/010_test_delta009.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Pré-requisito: 001–009 aplicados (ordem: 001 → 003 → embed_seed.py
--   → 002 → 004 → 005 → 006 → 007 → 008 → 009 → 010).
--   O arquivo roda numa transação que termina em ROLLBACK: nada do
--   teste permanece no banco.
-- Idempotente: os fixtures usam ON CONFLICT DO NOTHING e UUIDs fixos
--   com prefixo f0000001- (o 008 usa f0000000-; não há colisão).
--
-- Usuários de teste (os mesmos do 002/008 — UUIDs reais do Auth):
--   USER_A (owner da clínica A) ......... 52b75888-a9b8-4ea0-97cf-65d3226487d5
--   USER_B (admin da clínica A; owner de B e C) .. cbe8b122-dede-4fa4-81fc-4e6b9e940c7d
--   USER_C (professional da clínica A) .. 32c31296-b927-4ffb-b894-eabeef0ae726
--   USER_ASSISTANT (assistant da clínica A) .... 690931a8-3e17-4b61-83be-d78f2941c5ac
--
-- Cobertura (TESTE → achado):
--   1  S1 — admin não se promove a owner (UPDATE em clinic_members)
--   2  S1 — admin não cria outro owner (INSERT em clinic_members)
--   3  F11 — owner único não pode ser removido/rebaixado
--   4  S3 — quota de 5 clínicas no INSERT direto (6ª negada)
--   5  S3 — created_by forjado é ignorado (vira auth.uid())
--   6  S4 — professional não muda deleted_at de paciente
--   7  S4 — professional não muda cpf_hash de paciente
--   8  C1 (regressão) — service_role anonimiza (flag do trigger)
--   9  S4 (regressão) — owner anonimiza por RPC direta
--   10 F6 — created_by imutável (admin não reescreve o criador)
--   11 F7 — professional_id/patient_id/clinic_id imutáveis no UPDATE
--        de sessão; UPDATE para paciente anonimizado barrado (via
--        service_role, que pula a trava de imutabilidade); UPDATE de
--        notes continua funcionando (regressão)
--   12 F7 — INSERT de sessão com paciente de outra clínica barrado
--   13 F8 — threshold < 0,70 é elevado para 0,70; vetor zero rejeitado;
--        count > 50 é limitado a 50
--   14 F10 — purge arquiva as linhas e registra a própria purga
--   15 S2 — DELETE de clínica preserva a audit_logs (SET NULL)
--   16 S5 — EXECUTE negado para authenticated em purge/RPC de clínica
--   17 F9 — bucket clinical-docs com limite 50 MB e só PDF
--   18 F7 — coerência: chunk e consentimento não cruzam clínicas
--   19 S1 (regressão) — bootstrap: criador se insere owner da própria
--        clínica recém-criada
-- ============================================================================

begin;

-- ----------------------------------------------------------------------------
-- Fixtures (rodam como postgres/SQL Editor: os triggers de guarda só
-- travam authenticated; RLS não se aplica a postgres).
-- ----------------------------------------------------------------------------
insert into public.clinics (id, name, specialty_mode)
values
  ('f0000001-0000-4000-8000-0000000000a0', 'Clínica A (teste 010)', 'both'),
  ('f0000001-0000-4000-8000-0000000000b0', 'Clínica B (teste 010)', 'both'),
  ('f0000001-0000-4000-8000-0000000000c0', 'Clínica C (teste 010)', 'both')
on conflict (id) do nothing;

insert into public.clinic_members (id, clinic_id, user_id, role)
values
  ('f0000001-0000-4000-8000-0000000000a1', 'f0000001-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'owner'),
  ('f0000001-0000-4000-8000-0000000000a2', 'f0000001-0000-4000-8000-0000000000a0', 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d', 'admin'),
  ('f0000001-0000-4000-8000-0000000000a3', 'f0000001-0000-4000-8000-0000000000a0', '32c31296-b927-4ffb-b894-eabeef0ae726', 'professional'),
  ('f0000001-0000-4000-8000-0000000000a4', 'f0000001-0000-4000-8000-0000000000a0', '690931a8-3e17-4b61-83be-d78f2941c5ac', 'assistant'),
  ('f0000001-0000-4000-8000-0000000000b1', 'f0000001-0000-4000-8000-0000000000b0', 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d', 'owner'),
  ('f0000001-0000-4000-8000-0000000000c1', 'f0000001-0000-4000-8000-0000000000c0', 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d', 'owner')
on conflict (clinic_id, user_id) do nothing;

insert into public.patients (id, clinic_id, full_name, cpf_hash, birth_date, lgpd_consent_at)
values
  ('f0000001-0000-4000-8000-0000000000a5', 'f0000001-0000-4000-8000-0000000000a0', 'Paciente P1', 'hash-p1', '1990-01-01', now()),
  ('f0000001-0000-4000-8000-0000000000a6', 'f0000001-0000-4000-8000-0000000000a0', 'Paciente P2', 'hash-p2', '1991-02-02', now()),
  ('f0000001-0000-4000-8000-0000000000a7', 'f0000001-0000-4000-8000-0000000000b0', 'Paciente P3', 'hash-p3', '1992-03-03', now())
on conflict (id) do nothing;

insert into public.clinical_protocols (id, clinic_id, title, area, source_ref, content)
values
  ('f0000001-0000-4000-8000-0000000000a8', null, 'Protocolo Global Teste 010', 'odonto', 'seed-teste-010', 'Conteúdo global de teste.'),
  ('f0000001-0000-4000-8000-0000000000a9', 'f0000001-0000-4000-8000-0000000000a0', 'Protocolo Clínica A 010', 'odonto', 'seed-teste-010', 'Conteúdo da clínica A.')
on conflict (id) do nothing;

insert into public.protocol_chunks (id, protocol_id, clinic_id, chunk_index, content, embedding)
values
  ('f0000001-0000-4000-8000-0000000000aa', 'f0000001-0000-4000-8000-0000000000a8', null, 0, 'Chunk global de teste 010.', (array_fill(1.0, array[768]))::vector(768)),
  ('f0000001-0000-4000-8000-0000000000ab', 'f0000001-0000-4000-8000-0000000000a9', 'f0000001-0000-4000-8000-0000000000a0', 0, 'Chunk da clínica A 010.', (array_fill(1.0, array[768]))::vector(768))
on conflict (protocol_id, chunk_index) do nothing;

insert into public.clinical_sessions (id, clinic_id, patient_id, professional_id, mode)
values
  ('f0000001-0000-4000-8000-0000000000ac', 'f0000001-0000-4000-8000-0000000000a0', 'f0000001-0000-4000-8000-0000000000a5', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'odonto')
on conflict (id) do nothing;

-- ============================================================================
-- TESTE 19 (S1 regressão — bootstrap): o criador se insere owner da
-- clínica que acabou de criar (INSERT direto). Roda primeiro, com o
-- USER_ASSISTANT, cuja quota está zerada.
-- ============================================================================
set local role authenticated;
set local request.jwt.claims to '{"sub":"690931a8-3e17-4b61-83be-d78f2941c5ac","role":"authenticated"}';

do $$
declare
  v_members int;
begin
  -- Sem RETURNING (ver TESTE 5): id fixo, depois vira membro e lê.
  insert into public.clinics (id, name, specialty_mode)
  values ('f0000001-0000-4000-8000-0000000000d0', 'Clínica Bootstrap 010', 'both');

  insert into public.clinic_members (clinic_id, user_id, role)
  values ('f0000001-0000-4000-8000-0000000000d0', '690931a8-3e17-4b61-83be-d78f2941c5ac', 'owner');

  select count(*) into v_members from public.clinic_members
   where clinic_id = 'f0000001-0000-4000-8000-0000000000d0' and user_id = '690931a8-3e17-4b61-83be-d78f2941c5ac' and role = 'owner';
  if v_members <> 1 then
    raise exception 'TESTE 19 FAIL (S1): bootstrap não criou o owner (% membros)', v_members;
  end if;

  raise notice 'TESTE 19 PASS (S1): criador se insere owner da própria clínica';
end $$;

-- ============================================================================
-- TESTE 1 (S1): admin NÃO se promove a owner.
-- ============================================================================
set local request.jwt.claims to '{"sub":"cbe8b122-dede-4fa4-81fc-4e6b9e940c7d","role":"authenticated"}';

do $$
begin
  update public.clinic_members
     set role = 'owner'
   where id = 'f0000001-0000-4000-8000-0000000000a2';
  raise exception 'TESTE 1 FAIL (S1): admin se promoveu a owner';
-- O trigger nega com 42501 (mesmo código de uma política RLS).
exception when insufficient_privilege then
  if sqlerrm not like '%só owner pode alterar papel de membro%' then raise; end if;
  raise notice 'TESTE 1 PASS (S1): admin não se promove a owner';
end $$;

-- ============================================================================
-- TESTE 2 (S1): admin NÃO cria outro owner.
-- ============================================================================
do $$
begin
  insert into public.clinic_members (clinic_id, user_id, role)
  values ('f0000001-0000-4000-8000-0000000000a0', '690931a8-3e17-4b61-83be-d78f2941c5ac', 'owner');
  raise exception 'TESTE 2 FAIL (S1): admin criou outro owner';
-- O trigger nega com 42501 (mesmo código de uma política RLS).
exception when insufficient_privilege then
  if sqlerrm not like '%só owner pode criar outro owner%' then raise; end if;
  raise notice 'TESTE 2 PASS (S1): admin não cria outro owner';
end $$;

-- ============================================================================
-- TESTE 3 (F11): o único owner NÃO pode ser removido.
-- ============================================================================
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
begin
  delete from public.clinic_members
   where id = 'f0000001-0000-4000-8000-0000000000a1';
  raise exception 'TESTE 3 FAIL (F11): único owner foi removido';
exception when raise_exception then
  if sqlerrm not like '%precisa manter ao menos 1 owner%' then raise; end if;
  raise notice 'TESTE 3 PASS (F11): único owner não pode ser removido';
end $$;

-- ============================================================================
-- TESTE 5 (S3): created_by forjado é ignorado (vira auth.uid()).
-- Roda antes do TESTE 4 porque conta 1 clínica na quota do USER_A.
-- ============================================================================
do $$
declare
  v_created_by uuid;
begin
  -- Sem RETURNING: INSERT ... RETURNING exige que a política de SELECT
  -- também passe, e o criador ainda não é membro da clínica nova.
  insert into public.clinics (id, name, created_by, specialty_mode)
  values ('f0000001-0000-4000-8000-0000000000d1', 'Clínica Forjada 010', 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d', 'both');

  -- Torna-se membro (bootstrap) para poder ler a clínica:
  insert into public.clinic_members (clinic_id, user_id, role)
  values ('f0000001-0000-4000-8000-0000000000d1', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'owner');

  select created_by into v_created_by from public.clinics where id = 'f0000001-0000-4000-8000-0000000000d1';
  if v_created_by is distinct from '52b75888-a9b8-4ea0-97cf-65d3226487d5' then
    raise exception 'TESTE 5 FAIL (S3): created_by forjado foi aceito (% — esperado USER_A)', v_created_by;
  end if;

  raise notice 'TESTE 5 PASS (S3): created_by forjado ignorado, virou auth.uid()';
end $$;

-- ============================================================================
-- TESTE 4 (S3): quota de 5 clínicas no INSERT direto.
-- USER_A já tem 1 clínica (TESTE 5): mais 4 passam, a 5ª é negada.
-- ============================================================================
do $$
declare
  i int;
begin
  for i in 1..4 loop
    insert into public.clinics (name, specialty_mode)
    values ('Clínica Direta 010 ' || i, 'both');
  end loop;

  begin
    insert into public.clinics (name, specialty_mode)
    values ('Clínica Direta 010 5', 'both');
    raise exception 'TESTE 4 FAIL (S3): 6ª clínica criada por INSERT direto';
  exception when raise_exception then
    if sqlerrm not like '%limite de clínicas atingido%' then raise; end if;
  end;

  raise notice 'TESTE 4 PASS (S3): quota de 5 clínicas aplicada no INSERT direto';
end $$;

-- ============================================================================
-- TESTE 6 (S4): professional NÃO muda deleted_at de paciente.
-- ============================================================================
set local request.jwt.claims to '{"sub":"32c31296-b927-4ffb-b894-eabeef0ae726","role":"authenticated"}';

do $$
begin
  update public.patients
     set deleted_at = now()
   where id = 'f0000001-0000-4000-8000-0000000000a5';
  raise exception 'TESTE 6 FAIL (S4): professional marcou deleted_at';
exception when raise_exception then
  if sqlerrm not like '%só via anonimização%' then raise; end if;
  raise notice 'TESTE 6 PASS (S4): professional não muda deleted_at';
end $$;

-- ============================================================================
-- TESTE 7 (S4): professional NÃO muda cpf_hash de paciente.
-- ============================================================================
do $$
begin
  update public.patients
     set cpf_hash = null
   where id = 'f0000001-0000-4000-8000-0000000000a5';
  raise exception 'TESTE 7 FAIL (S4): professional zerou cpf_hash';
exception when raise_exception then
  if sqlerrm not like '%só via anonimização%' then raise; end if;
  raise notice 'TESTE 7 PASS (S4): professional não muda cpf_hash';
end $$;

-- ============================================================================
-- TESTE 8 (C1 regressão): service_role anonimiza (flag do trigger).
-- ============================================================================
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
declare
  v_ok boolean;
begin
  v_ok := public.anonymize_patient('f0000001-0000-4000-8000-0000000000a6');
  if v_ok is not true then
    raise exception 'TESTE 8 FAIL (C1): service_role anonimizar retornou %, esperado true', v_ok;
  end if;
  raise notice 'TESTE 8 PASS (C1): service_role anonimiza (trigger não barra a função)';
end $$;

-- ============================================================================
-- TESTE 9 (S4 regressão): owner anonimiza por RPC direta.
-- ============================================================================
set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_ok boolean;
begin
  v_ok := public.anonymize_patient('f0000001-0000-4000-8000-0000000000a5');
  if v_ok is not true then
    raise exception 'TESTE 9 FAIL (S4): owner anonimizar retornou %, esperado true', v_ok;
  end if;
  raise notice 'TESTE 9 PASS (S4): owner anonimiza por RPC direta';
end $$;

-- ============================================================================
-- TESTE 10 (F6): admin NÃO reescreve created_by da clínica.
-- ============================================================================
set local request.jwt.claims to '{"sub":"cbe8b122-dede-4fa4-81fc-4e6b9e940c7d","role":"authenticated"}';

do $$
begin
  update public.clinics
     set created_by = '32c31296-b927-4ffb-b894-eabeef0ae726'
   where id = 'f0000001-0000-4000-8000-0000000000a0';
  raise exception 'TESTE 10 FAIL (F6): admin reescreveu created_by';
exception when raise_exception then
  if sqlerrm not like '%created_by não pode ser alterado%' then raise; end if;
  raise notice 'TESTE 10 PASS (F6): created_by imutável';
end $$;

-- ============================================================================
-- TESTE 11 (F7): professional_id/patient_id/clinic_id imutáveis no
-- UPDATE de sessão; UPDATE para paciente anonimizado barrado (via
-- service_role); UPDATE de notes continua funcionando.
-- ============================================================================
set local request.jwt.claims to '{"sub":"32c31296-b927-4ffb-b894-eabeef0ae726","role":"authenticated"}';

do $$
begin
  update public.clinical_sessions
     set professional_id = 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d'
   where id = 'f0000001-0000-4000-8000-0000000000ac';
  raise exception 'TESTE 11 FAIL (F7): professional trocou professional_id';
exception when raise_exception then
  if sqlerrm not like '%não podem ser alterados%' then raise; end if;
  raise notice 'TESTE 11 PASS (1/3, F7): professional_id imutável no UPDATE';
end $$;

set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
begin
  update public.clinical_sessions
     set patient_id = 'f0000001-0000-4000-8000-0000000000a6'
   where id = 'f0000001-0000-4000-8000-0000000000ac';
  raise exception 'TESTE 11 FAIL (F7): sessão apontada para paciente anonimizado';
exception when raise_exception then
  if sqlerrm not like '%paciente anonimizado%' then raise; end if;
  raise notice 'TESTE 11 PASS (2/3, F7): sessão para paciente anonimizado barrada no UPDATE';
end $$;

set local role authenticated;
set local request.jwt.claims to '{"sub":"32c31296-b927-4ffb-b894-eabeef0ae726","role":"authenticated"}';

do $$
begin
  update public.clinical_sessions
     set notes = 'nota de teste 010'
   where id = 'f0000001-0000-4000-8000-0000000000ac';
  if not found then
    raise exception 'TESTE 11 FAIL (F7): UPDATE de notes não afetou a sessão';
  end if;
  raise notice 'TESTE 11 PASS (3/3, F7): UPDATE de notes continua funcionando';
end $$;

-- ============================================================================
-- TESTE 12 (F7): INSERT de sessão com paciente de outra clínica barrado.
-- ============================================================================
do $$
begin
  insert into public.clinical_sessions (clinic_id, patient_id, professional_id, mode)
  values ('f0000001-0000-4000-8000-0000000000a0', 'f0000001-0000-4000-8000-0000000000a7', '32c31296-b927-4ffb-b894-eabeef0ae726', 'odonto');
  raise exception 'TESTE 12 FAIL (F7): sessão criada com paciente de outra clínica';
exception when raise_exception then
  if sqlerrm not like '%paciente pertence a outra clínica%' then raise; end if;
  raise notice 'TESTE 12 PASS (F7): sessão com paciente de outra clínica barrada';
end $$;

-- ============================================================================
-- TESTE 13 (F8): threshold < 0,70 é elevado; vetor zero rejeitado;
-- count > 50 é limitado a 50.
-- O embedding de consulta tem 192 dims = 1.0 e o resto 0.0:
-- similaridade com o chunk (só 1.0s) = 192 / (sqrt(768)*sqrt(192))
-- = 0,5 — abaixo de 0,70, acima de 0,30. Se o piso não existisse,
-- threshold 0,30 retornaria o chunk.
-- ============================================================================
do $$
declare
  v_count int;
  v_half vector(768) := (array_cat(array_fill(1.0, array[192]), array_fill(0.0, array[576])))::vector(768);
  v_ones vector(768) := (array_fill(1.0, array[768]))::vector(768);
  v_zero vector(768) := (array_fill(0.0, array[768]))::vector(768);
begin
  select count(*) into v_count
    from public.match_clinical_protocols(null, v_half, null, 0.30, 5);
  if v_count <> 0 then
    raise exception 'TESTE 13 FAIL (F8): threshold 0,30 retornou % linha(s), esperado 0 (piso 0,70)', v_count;
  end if;

  begin
    perform public.match_clinical_protocols(null, v_zero, null, 0.70, 5);
    raise exception 'TESTE 13 FAIL (F8): vetor zero não foi rejeitado';
  exception when raise_exception then
    if sqlerrm not like '%embedding de consulta inválido%' then raise; end if;
  end;

  select count(*) into v_count
    from public.match_clinical_protocols('f0000001-0000-4000-8000-0000000000a0', v_ones, null, 0.70, 10000);
  if v_count > 50 then
    raise exception 'TESTE 13 FAIL (F8): count=10000 retornou % linhas, esperado <= 50', v_count;
  end if;
  if v_count < 1 then
    raise exception 'TESTE 13 FAIL (F8): busca válida retornou 0 linhas';
  end if;

  raise notice 'TESTE 13 PASS (F8): piso 0,70, vetor zero rejeitado, teto 50';
end $$;

-- ============================================================================
-- TESTE 18 (F7): coerência — chunk e consentimento não cruzam clínicas.
-- Roda como service_role (pula o RLS) para testar SÓ o trigger.
-- ============================================================================
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
begin
  insert into public.protocol_chunks (protocol_id, clinic_id, chunk_index, content)
  values ('f0000001-0000-4000-8000-0000000000a9', 'f0000001-0000-4000-8000-0000000000b0', 99, 'Chunk cruzado 010.');
  raise exception 'TESTE 18 FAIL (F7): chunk criado com clinic_id de outra clínica';
exception when raise_exception then
  if sqlerrm not like '%chunk pertence a outra clínica%' then raise; end if;
  raise notice 'TESTE 18 PASS (1/2, F7): chunk com clinic_id divergente barrado';
end $$;

do $$
begin
  insert into public.consent_documents (clinic_id, session_id, storage_path)
  values ('f0000001-0000-4000-8000-0000000000b0', 'f0000001-0000-4000-8000-0000000000ac', 'f0000001-0000-4000-8000-0000000000b0/f0000001-0000-4000-8000-0000000000ac/tcle.pdf');
  raise exception 'TESTE 18 FAIL (F7): consentimento criado com sessão de outra clínica';
exception when raise_exception then
  if sqlerrm not like '%sessão pertence a outra clínica%' then raise; end if;
  raise notice 'TESTE 18 PASS (2/2, F7): consentimento com sessão de outra clínica barrado';
end $$;

-- ============================================================================
-- TESTE 14 (F10): purge arquiva as linhas e registra a própria purga.
-- ============================================================================
do $$
declare
  v_n int;
  v_archived int;
  v_purge_rows int;
begin
  insert into public.audit_logs (clinic_id, user_id, action, resource_type, resource_id, created_at)
  values
    ('f0000001-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'test.purge1', 'patients', 'f0000001-0000-4000-8000-0000000000a5', now() - interval '200 days'),
    ('f0000001-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'test.purge2', 'patients', 'f0000001-0000-4000-8000-0000000000a6', now() - interval '200 days');

  v_n := public.purge_audit_logs(180);
  if v_n <> 2 then
    raise exception 'TESTE 14 FAIL (F10): purge retornou %, esperado 2', v_n;
  end if;

  select count(*) into v_archived from public.audit_logs_archive
   where action in ('test.purge1', 'test.purge2');
  if v_archived <> 2 then
    raise exception 'TESTE 14 FAIL (F10): arquivo tem % linhas, esperado 2', v_archived;
  end if;

  select count(*) into v_purge_rows from public.audit_logs
   where action = 'audit.purge';
  if v_purge_rows <> 1 then
    raise exception 'TESTE 14 FAIL (F10): purge não se registrou (% linhas)', v_purge_rows;
  end if;

  raise notice 'TESTE 14 PASS (F10): purge arquiva 2 linhas e registra a purga';
end $$;

-- ============================================================================
-- TESTE 15 (S2): DELETE de clínica preserva a audit_logs (SET NULL).
-- Usa a clínica C, só para este teste.
-- ============================================================================
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
begin
  insert into public.audit_logs (clinic_id, user_id, action, resource_type, resource_id)
  values ('f0000001-0000-4000-8000-0000000000c0', 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d', 'test.clinic-c', 'clinics', 'f0000001-0000-4000-8000-0000000000c0');
end $$;

set local role authenticated;
set local request.jwt.claims to '{"sub":"cbe8b122-dede-4fa4-81fc-4e6b9e940c7d","role":"authenticated"}';

do $$
begin
  delete from public.clinics
   where id = 'f0000001-0000-4000-8000-0000000000c0';
  if not found then
    raise exception 'TESTE 15 FAIL (S2): owner não conseguiu apagar a clínica C';
  end if;
  raise notice 'TESTE 15 (S2): clínica C apagada pelo owner';
end $$;

set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
declare
  v_kept int;
begin
  select count(*) into v_kept from public.audit_logs
   where action = 'test.clinic-c' and clinic_id is null;
  if v_kept <> 1 then
    raise exception 'TESTE 15 FAIL (S2): audit_logs da clínica apagada sumiu (% linhas)', v_kept;
  end if;

  raise notice 'TESTE 15 PASS (S2): audit_logs sobrevive à clínica (clinic_id NULL)';
end $$;

-- ============================================================================
-- TESTE 16 (S5): EXECUTE negado para authenticated em purge/RPC.
-- ============================================================================
set local role authenticated;

do $$
begin
  if has_function_privilege('authenticated', 'public.purge_audit_logs(int)', 'execute') then
    raise exception 'TESTE 16 FAIL (S5): authenticated executa purge_audit_logs';
  end if;
  if has_function_privilege('authenticated', 'public.create_clinic_with_owner(uuid, text, text, text, text)', 'execute') then
    raise exception 'TESTE 16 FAIL (S5): authenticated executa create_clinic_with_owner';
  end if;
  if not has_function_privilege('authenticated', 'public.match_clinical_protocols(uuid, vector, text, float, int)', 'execute') then
    raise exception 'TESTE 16 FAIL (S5): authenticated NÃO executa match (regressão)';
  end if;
  if not has_function_privilege('authenticated', 'public.anonymize_patient(uuid)', 'execute') then
    raise exception 'TESTE 16 FAIL (S5): authenticated NÃO executa anonymize_patient (regressão)';
  end if;
  if has_function_privilege('anon', 'public.match_clinical_protocols(uuid, vector, text, float, int)', 'execute') then
    raise exception 'TESTE 16 FAIL (S5): anon executa match_clinical_protocols';
  end if;
  raise notice 'TESTE 16 PASS (S5): EXECUTEs conferidos (purge/RPC negados, match/anonymize liberados)';
end $$;

-- ============================================================================
-- TESTE 17 (F9): bucket clinical-docs com limite 50 MB e só PDF.
-- Roda como service_role (como no Supabase real, service_role lê
-- storage.buckets; authenticated não tem SELECT direto na tabela).
-- ============================================================================
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
declare
  v_limit bigint;
  v_mimes text[];
begin
  select file_size_limit, allowed_mime_types into v_limit, v_mimes
    from storage.buckets where id = 'clinical-docs';
  if v_limit is distinct from 52428800 then
    raise exception 'TESTE 17 FAIL (F9): file_size_limit = %, esperado 52428800', v_limit;
  end if;
  if v_mimes is distinct from array['application/pdf'] then
    raise exception 'TESTE 17 FAIL (F9): allowed_mime_types = %, esperado {application/pdf}', v_mimes;
  end if;
  raise notice 'TESTE 17 PASS (F9): bucket com limite 50 MB e só PDF';
end $$;

rollback;

-- ============================================================================
-- Fim de 010_test_delta009.sql — 19 testes (1–19), todos com ROLLBACK.
-- ============================================================================
