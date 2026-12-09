-- ============================================================================
-- DermaVoice 3D/4D — Parte 2 (revisão cirúrgica, 05/12/2026)
-- Arquivo: backend/sql/008_test_part2_functions.sql
--
-- Teste das funções da Parte 2 + correções do 007. NÃO rodar em
-- produção. Roda tudo dentro de UMA transação com ROLLBACK no fim:
-- nenhum dado de teste fica no banco.
--
-- PRÉ-REQUISITO: o delta 007_security_fixes.sql já aplicado. Se rodar
-- antes do 007, os testes 1 (service_role), 6 (outra clínica),
-- 7 (anon), 9 (quota), 10 (patients_delete), 11 (M4) e 12 (M3)
-- FALHAM — é o comportamento esperado: o teste prova a correção.
--
-- Mesma técnica do 002 (v1.3): o SQL Editor roda como `postgres`
-- (BYPASSRLS, auth.uid() NULL), então o teste troca o papel para
-- `authenticated`/`anon`/`service_role` e injeta o JWT com
-- set local request.jwt.claims.
--
-- Usuários de teste (UUIDs REAIS do Supabase Auth, criados em
-- 05/12/2026 — os mesmos do 002):
--   USER_A (owner da clínica A)      = '52b75888-a9b8-4ea0-97cf-65d3226487d5'
--   USER_B (professional da clínica B, NÃO é membro da A)
--                                    = 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d'
--   USER_ASSISTANT (assistant da clínica A)
--                                    = '690931a8-3e17-4b61-83be-d78f2941c5ac'
--   USER_C (professional da clínica A, sem clínica criada)
--                                    = '32c31296-b927-4ffb-b894-eabeef0ae726'
-- Os UUIDs das clínicas/pacientes/protocolos são fixos e
-- determinísticos só para este teste (tudo é desfeito pelo ROLLBACK).
--
-- Resultado esperado: se nenhum RAISE EXCEPTION disparar, TODOS os
-- testes PASSARAM (ver os NOTICEs). Se algum falhar, a transação
-- aborta com a mensagem do teste.
-- ============================================================================

begin;

-- ----------------------------------------------------------------------------
-- SETUP (roda como postgres, com BYPASSRLS): 2 clínicas, membros com
-- papéis distintos, 3 pacientes na clínica A, 1 protocolo global +
-- 1 protocolo específico da clínica A (com chunks de embedding
-- sintético de uns — similaridade 1.0, como no 002).
-- ----------------------------------------------------------------------------
insert into public.clinics (id, name, specialty_mode)
values
  ('f0000000-0000-4000-8000-0000000000a0', 'Clínica A (teste 008)', 'both'),
  ('f0000000-0000-4000-8000-0000000000b0', 'Clínica B (teste 008)', 'both')
on conflict (id) do nothing;

insert into public.clinic_members (id, clinic_id, user_id, role)
values
  ('f0000000-0000-4000-8000-0000000000a1', 'f0000000-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'owner'),
  ('f0000000-0000-4000-8000-0000000000b1', 'f0000000-0000-4000-8000-0000000000b0', 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d', 'professional'),
  ('f0000000-0000-4000-8000-0000000000a2', 'f0000000-0000-4000-8000-0000000000a0', '690931a8-3e17-4b61-83be-d78f2941c5ac', 'assistant'),
  ('f0000000-0000-4000-8000-0000000000a3', 'f0000000-0000-4000-8000-0000000000a0', '32c31296-b927-4ffb-b894-eabeef0ae726', 'professional')
on conflict (clinic_id, user_id) do nothing;

insert into public.patients (id, clinic_id, full_name, cpf_hash, birth_date, lgpd_consent_at)
values
  ('f0000000-0000-4000-8000-0000000000a4', 'f0000000-0000-4000-8000-0000000000a0', 'Paciente P1', 'hash-p1', '1990-01-01', now()),
  ('f0000000-0000-4000-8000-0000000000a5', 'f0000000-0000-4000-8000-0000000000a0', 'Paciente P2', 'hash-p2', '1991-02-02', now()),
  ('f0000000-0000-4000-8000-0000000000a6', 'f0000000-0000-4000-8000-0000000000a0', 'Paciente P3', 'hash-p3', '1992-03-03', now())
on conflict (id) do nothing;

insert into public.clinical_protocols (id, clinic_id, title, area, source_ref, content)
values
  ('f0000000-0000-4000-8000-0000000000a7', null, 'Protocolo Global Teste 008', 'odonto', 'seed-teste-008', 'Conteúdo global de teste.'),
  ('f0000000-0000-4000-8000-0000000000a9', 'f0000000-0000-4000-8000-0000000000a0', 'Protocolo Exclusivo Clínica A 008', 'odonto', 'seed-teste-008', 'Conteúdo exclusivo da clínica A.')
on conflict (id) do nothing;

insert into public.protocol_chunks (id, protocol_id, clinic_id, chunk_index, content, embedding)
values
  ('f0000000-0000-4000-8000-0000000000a8', 'f0000000-0000-4000-8000-0000000000a7', null, 0, 'Chunk global de teste 008.', (array_fill(1.0, array[768]))::vector(768)),
  ('f0000000-0000-4000-8000-0000000000aa', 'f0000000-0000-4000-8000-0000000000a9', 'f0000000-0000-4000-8000-0000000000a0', 0, 'Chunk exclusivo da clínica A 008.', (array_fill(1.0, array[768]))::vector(768))
on conflict (protocol_id, chunk_index) do nothing;

-- ----------------------------------------------------------------------------
-- TESTE 1 — anonymize_patient como owner (USER_A): true, e false na
-- 2ª chamada (idempotente). Verifica os campos anonimizados.
-- ----------------------------------------------------------------------------
set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_ok boolean;
begin
  v_ok := public.anonymize_patient('f0000000-0000-4000-8000-0000000000a4');
  if v_ok is not true then
    raise exception 'TESTE 1 FAIL: owner anonimizou e a função retornou %, esperado true', v_ok;
  end if;

  v_ok := public.anonymize_patient('f0000000-0000-4000-8000-0000000000a4');
  if v_ok is not false then
    raise exception 'TESTE 1 FAIL: 2ª chamada retornou %, esperado false (idempotência)', v_ok;
  end if;
end $$;

-- Verificação como postgres: desde o delta 025, authenticated não
-- tem SELECT em cpf_hash (varredura nº 4) — ler o hash aqui como
-- owner quebraria o teste depois do 025.
reset role;

do $$
declare
  v_name text;
  v_hash text;
  v_deleted timestamptz;
begin
  select full_name, cpf_hash, deleted_at into v_name, v_hash, v_deleted
    from public.patients where id = 'f0000000-0000-4000-8000-0000000000a4';
  if v_name <> 'ANONIMIZADO' or v_hash is not null or v_deleted is null then
    raise exception 'TESTE 1 FAIL: paciente não foi anonimizado corretamente (nome=%, hash=%, deleted_at=%)', v_name, v_hash, v_deleted;
  end if;

  raise notice 'TESTE 1 PASS: owner anonimiza (true) e 2ª chamada retorna false';
end $$;

set local role authenticated;

-- ----------------------------------------------------------------------------
-- TESTE 2 — anonymize_patient como professional (USER_C): negado.
-- ----------------------------------------------------------------------------
set local request.jwt.claims to '{"sub":"32c31296-b927-4ffb-b894-eabeef0ae726","role":"authenticated"}';

do $$
begin
  perform public.anonymize_patient('f0000000-0000-4000-8000-0000000000a5');
  raise exception 'TESTE 2 FAIL: professional conseguiu anonimizar paciente';
exception when raise_exception then
  if sqlerrm not like '%permissão negada%' then raise; end if;
  raise notice 'TESTE 2 PASS: professional recebe permissão negada';
end $$;

-- ----------------------------------------------------------------------------
-- TESTE 3 — anonymize_patient como assistant: negado.
-- ----------------------------------------------------------------------------
set local request.jwt.claims to '{"sub":"690931a8-3e17-4b61-83be-d78f2941c5ac","role":"authenticated"}';

do $$
begin
  perform public.anonymize_patient('f0000000-0000-4000-8000-0000000000a5');
  raise exception 'TESTE 3 FAIL: assistant conseguiu anonimizar paciente';
exception when raise_exception then
  if sqlerrm not like '%permissão negada%' then raise; end if;
  raise notice 'TESTE 3 PASS: assistant recebe permissão negada';
end $$;

-- ----------------------------------------------------------------------------
-- TESTE 4 — anonymize_patient como usuário de OUTRA clínica (USER_B,
-- professional da clínica B, não-membro da A): negado (genérico).
-- ----------------------------------------------------------------------------
set local request.jwt.claims to '{"sub":"cbe8b122-dede-4fa4-81fc-4e6b9e940c7d","role":"authenticated"}';

do $$
begin
  perform public.anonymize_patient('f0000000-0000-4000-8000-0000000000a5');
  raise exception 'TESTE 4 FAIL: usuário de outra clínica conseguiu anonimizar paciente';
exception when raise_exception then
  if sqlerrm not like '%permissão negada%' then raise; end if;
  raise notice 'TESTE 4 PASS: usuário de outra clínica recebe permissão negada';
end $$;

-- ----------------------------------------------------------------------------
-- TESTE 5 — C1: anonymize_patient como service_role (o backend):
-- true. Antes do 007, esta chamada falhava SEMPRE com 'permissão
-- negada' (auth.uid() NULL) e o DELETE /patients/{id} sempre 503.
-- ----------------------------------------------------------------------------
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
declare
  v_ok boolean;
begin
  v_ok := public.anonymize_patient('f0000000-0000-4000-8000-0000000000a5');
  if v_ok is not true then
    raise exception 'TESTE 5 FAIL (C1): service_role anonimizou e a função retornou %, esperado true', v_ok;
  end if;
  raise notice 'TESTE 5 PASS (C1): service_role anonimiza (bypass do backend)';
end $$;

-- Volta para authenticated (os testes seguintes usam JWT de usuário).
set local role authenticated;

-- ----------------------------------------------------------------------------
-- TESTE 6 — C2: match_clinical_protocols com usuário de outra
-- clínica passando o UUID alheio: 'permissão negada' (fail closed —
-- nenhum chunk privado vaza, nem os globais voltam nessa chamada).
-- E o comportamento legítimo continua: membro da clínica A busca com
-- o UUID da A e recebe o protocolo dela + o global; busca global
-- (NULL) retorna só o global.
-- ----------------------------------------------------------------------------
set local request.jwt.claims to '{"sub":"cbe8b122-dede-4fa4-81fc-4e6b9e940c7d","role":"authenticated"}';

do $$
declare
  v_count int;
  v_test vector(768) := (array_fill(1.0, array[768]))::vector(768);
begin
  begin
    perform public.match_clinical_protocols('f0000000-0000-4000-8000-0000000000a0', v_test);
    raise exception 'TESTE 6 FAIL (C2): usuário de outra clínica buscou com UUID alheio sem erro — VAZAMENTO';
  exception when raise_exception then
    if sqlerrm not like '%permissão negada%' then raise; end if;
  end;

  -- Busca global (NULL) continua funcionando e só retorna o global.
  select count(*) into v_count
  from public.match_clinical_protocols(null, v_test)
  where protocol_id = 'f0000000-0000-4000-8000-0000000000a9';
  if v_count <> 0 then
    raise exception 'TESTE 6 FAIL (C2): busca global retornou % linha(s) do protocolo exclusivo da clínica A', v_count;
  end if;

  raise notice 'TESTE 6 PASS (C2): UUID alheio negado; busca global só retorna o global';
end $$;

set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_count int;
  v_test vector(768) := (array_fill(1.0, array[768]))::vector(768);
begin
  select count(*) into v_count
  from public.match_clinical_protocols('f0000000-0000-4000-8000-0000000000a0', v_test)
  where protocol_id = 'f0000000-0000-4000-8000-0000000000a9';
  if v_count < 1 then
    raise exception 'TESTE 6 FAIL: membro da clínica A não recebeu o protocolo dela';
  end if;
  raise notice 'TESTE 6 PASS (2/2): membro da clínica A recebe o protocolo dela';
end $$;

-- ----------------------------------------------------------------------------
-- TESTE 7 — C2: anon NÃO pode executar match_clinical_protocols
-- (EXECUTE revogado — antes do 007, anon lia chunks privados).
-- ----------------------------------------------------------------------------
set local role anon;
set local request.jwt.claims to '{"role":"anon"}';

do $$
declare
  v_test vector(768) := (array_fill(1.0, array[768]))::vector(768);
begin
  perform public.match_clinical_protocols(null, v_test);
  raise exception 'TESTE 7 FAIL (C2): anon executou match_clinical_protocols — EXECUTE não revogado';
exception when insufficient_privilege then
  raise notice 'TESTE 7 PASS (C2): anon não executa match_clinical_protocols';
end $$;

set local role authenticated;

-- ----------------------------------------------------------------------------
-- TESTE 8 — purge_audit_logs negado para authenticated (só
-- service_role / postgres). Comportamento esperado, não bug.
-- ----------------------------------------------------------------------------
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
begin
  perform public.purge_audit_logs();
  raise exception 'TESTE 8 FAIL: authenticated executou purge_audit_logs';
exception when insufficient_privilege then
  raise notice 'TESTE 8 PASS: authenticated não executa purge_audit_logs';
end $$;

-- ----------------------------------------------------------------------------
-- TESTE 9 — M8: create_clinic_with_owner + quota de 5 clínicas.
-- USER_C (sem clínica criada) cria 5; a 6ª falha com 'limite de
-- clínicas atingido'. Verifica também que a 1ª criou o membro owner.
-- ----------------------------------------------------------------------------
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
declare
  i int;
  v_clinic public.clinics;
  v_count int;
  v_owner int;
begin
  for i in 1..5 loop
    v_clinic := public.create_clinic_with_owner('32c31296-b927-4ffb-b894-eabeef0ae726', 'Clínica Quota ' || i, null, null, 'both');
  end loop;

  select count(*) into v_count from public.clinics
  where created_by = '32c31296-b927-4ffb-b894-eabeef0ae726';
  if v_count <> 5 then
    raise exception 'TESTE 9 FAIL (M8): usuário C tem % clínicas, esperado 5', v_count;
  end if;

  select count(*) into v_owner from public.clinic_members
  where user_id = '32c31296-b927-4ffb-b894-eabeef0ae726' and role = 'owner';
  if v_owner < 5 then
    raise exception 'TESTE 9 FAIL (M8): faltam membros owner (% de 5)', v_owner;
  end if;

  begin
    v_clinic := public.create_clinic_with_owner('32c31296-b927-4ffb-b894-eabeef0ae726', 'Clínica Quota 6', null, null, 'both');
    raise exception 'TESTE 9 FAIL (M8): 6ª clínica criada — quota não aplicada';
  exception when raise_exception then
    if sqlerrm not like '%limite de clínicas atingido%' then raise; end if;
  end;

  raise notice 'TESTE 9 PASS (M8): quota de 5 clínicas aplicada (6ª negada)';
end $$;

set local role authenticated;

-- ----------------------------------------------------------------------------
-- TESTE 10 — A1: DELETE em patients como owner apaga 0 linhas
-- (política removida — DELETE físico proibido; só anonymize_patient).
-- ----------------------------------------------------------------------------
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_deleted int;
  v_count int;
begin
  delete from public.patients
  where id = 'f0000000-0000-4000-8000-0000000000a6';
  get diagnostics v_deleted = row_count;
  if v_deleted <> 0 then
    raise exception 'TESTE 10 FAIL (A1): owner apagou % paciente(s) com DELETE físico, esperado 0', v_deleted;
  end if;

  select count(*) into v_count from public.patients
  where id = 'f0000000-0000-4000-8000-0000000000a6';
  if v_count <> 1 then
    raise exception 'TESTE 10 FAIL (A1): paciente sumiu após DELETE';
  end if;

  raise notice 'TESTE 10 PASS (A1): DELETE físico em patients negado (0 linhas)';
end $$;

-- ----------------------------------------------------------------------------
-- TESTE 11 — M4: INSERT em clinical_sessions com professional_id de
-- OUTRO usuário falha; com o próprio uid, funciona.
-- ----------------------------------------------------------------------------
do $$
declare
  v_id uuid;
begin
  begin
    insert into public.clinical_sessions (clinic_id, patient_id, professional_id, mode)
    values ('f0000000-0000-4000-8000-0000000000a0', 'f0000000-0000-4000-8000-0000000000a6', 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d', 'odonto')
    returning id into v_id;
    raise exception 'TESTE 11 FAIL (M4): sessão criada com professional_id de outro usuário';
  exception when insufficient_privilege then
    raise notice 'TESTE 11 PASS (1/2, M4): professional_id alheio negado';
  end;

  insert into public.clinical_sessions (clinic_id, patient_id, professional_id, mode)
  values ('f0000000-0000-4000-8000-0000000000a0', 'f0000000-0000-4000-8000-0000000000a6', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'odonto')
  returning id into v_id;
  if v_id is null then
    raise exception 'TESTE 11 FAIL (M4): sessão com o próprio professional_id não foi criada';
  end if;

  raise notice 'TESTE 11 PASS (2/2, M4): sessão com o próprio professional_id funciona';
end $$;

-- ----------------------------------------------------------------------------
-- TESTE 12 — M3: sessão para paciente ANONIMIZADO (P1, anonimizado
-- no TESTE 1) falha com 'paciente anonimizado' (trigger).
-- ----------------------------------------------------------------------------
do $$
begin
  insert into public.clinical_sessions (clinic_id, patient_id, professional_id, mode)
  values ('f0000000-0000-4000-8000-0000000000a0', 'f0000000-0000-4000-8000-0000000000a4', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'odonto');
  raise exception 'TESTE 12 FAIL (M3): sessão criada para paciente anonimizado';
exception when raise_exception then
  if sqlerrm not like '%paciente anonimizado%' then raise; end if;
  raise notice 'TESTE 12 PASS (M3): sessão para paciente anonimizado barrada pelo trigger';
end $$;

-- ----------------------------------------------------------------------------
-- TESTE 13 — triggers de updated_at continuam funcionando após o
-- REVOKE de EXECUTE do 007 (funções de trigger sem GRANT a usuário).
-- Se o revoke tivesse quebrado o trigger, este UPDATE falharia.
-- ----------------------------------------------------------------------------
do $$
declare
  v_name text;
begin
  update public.clinics
  set name = 'Clínica A (teste 008) — renomeada'
  where id = 'f0000000-0000-4000-8000-0000000000a0';
  if not found then
    raise exception 'TESTE 13 FAIL: owner não conseguiu atualizar a própria clínica';
  end if;

  select name into v_name from public.clinics
  where id = 'f0000000-0000-4000-8000-0000000000a0';
  if v_name <> 'Clínica A (teste 008) — renomeada' then
    raise exception 'TESTE 13 FAIL: nome da clínica não foi atualizado';
  end if;

  raise notice 'TESTE 13 PASS: UPDATE com trigger set_updated_at funciona após o 007';
end $$;

-- ----------------------------------------------------------------------------
-- FIM: desfaz tudo. Se chegou aqui sem exceção, TODOS os testes
-- PASSARAM.
-- ----------------------------------------------------------------------------
rollback;

-- Mensagem final (só aparece se o ROLLBACK não abortar a saída):
-- "Todos os testes das funções da Parte 2 + correções do 007 PASSARAM."
