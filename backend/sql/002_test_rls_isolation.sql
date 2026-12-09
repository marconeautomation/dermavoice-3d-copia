-- ============================================================================
-- DermaVoice 3D/4D — Parte 1
-- Arquivo: backend/sql/002_test_rls_isolation.sql
-- Prompt: PROMPT-1-MELHORADO.md v1.5 (5ª revisão, 05/12/2026)
--
-- Teste de isolamento RLS + bootstrap + RAG (v1.5). NÃO rodar em produção.
-- Roda tudo dentro de UMA transação com ROLLBACK no fim: nenhum dado
-- de teste fica no banco.
--
-- POR QUE NÃO UM SELECT PURO (v1.3): o SQL Editor do Supabase roda
-- como `postgres`, que tem BYPASSRLS — ele vê todas as linhas e
-- auth.uid() é NULL, então um SELECT puro "passa" mesmo com a
-- política quebrada. Por isso este teste troca o papel para
-- `authenticated` e injeta o JWT com set local request.jwt.claims.
-- Alternativa no Editor: usar o seletor de papel (Role) e escolher
-- "Authenticated" + um usuário real.
--
-- ANTES DE RODAR — substituir os 4 UUIDs abaixo pelos UUIDs REAIS de
-- usuários criados no Supabase Auth (Dashboard > Authentication >
-- Users). NÃO inventar UUIDs: clinic_members.user_id referencia
-- auth.users(id) e o INSERT falha com FK inexistente.
--   USER_A_UUID         = usuário membro da clínica A (professional)
--   USER_B_UUID         = usuário membro da clínica B (professional)
--   USER_ASSISTANT_UUID = usuário membro da clínica A (assistant)
--   USER_C_UUID         = usuário NOVO, sem clínica (para o bootstrap)
-- Os UUIDs das clínicas/paciente/protocolos são fixos e determinísticos
-- só para este teste (tudo é desfeito pelo ROLLBACK).
--
-- Resultado esperado: se nenhum RAISE EXCEPTION disparar, TODOS os
-- testes PASSARAM (ver os NOTICEs). Se algum falhar, a transação
-- aborta com a mensagem do teste.
-- ============================================================================

-- [SUBSTITUIR_PELO_UUID_REAL] — UUIDs reais do Supabase Auth:
--   USER_A_UUID         -> '52b75888-a9b8-4ea0-97cf-65d3226487d5'
--   USER_B_UUID         -> 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d'
--   USER_ASSISTANT_UUID -> '690931a8-3e17-4b61-83be-d78f2941c5ac'
--   USER_C_UUID         -> '32c31296-b927-4ffb-b894-eabeef0ae726'
-- Os valores abaixo são PLACEHOLDERS e DEVEM ser trocados antes de rodar.

begin;

-- ----------------------------------------------------------------------------
-- SETUP (roda como postgres, com BYPASSRLS): 2 clínicas, membros,
-- 1 paciente + 1 sessão na clínica A, 1 protocolo global e
-- 1 protocolo específico da clínica A (para o teste v1.5 do RAG).
-- Embedding sintético: vetor de 768 uns. A similaridade cosseno de um
-- vetor consigo mesmo é 1.0 (>= 0.70) — o teste do RAG não precisa de
-- chamada real à API do Gemini. NÃO usar vetor de zeros: o pgvector
-- retorna NaN na distância cosseno com vetor zero, e no Postgres
-- NaN >= 0.70 é TRUE — os chunks reais do seed passariam no threshold
-- e o LIMIT 5 cortaria o chunk da clínica A (foi o que quebrou o
-- TESTE 7 em 05/12/2026).
-- ----------------------------------------------------------------------------
insert into public.clinics (id, name, specialty_mode)
values
  ('a0000000-0000-4000-8000-00000000000a', 'Clínica A (teste)', 'both'),
  ('b0000000-0000-4000-8000-00000000000b', 'Clínica B (teste)', 'both')
on conflict (id) do nothing;

insert into public.clinic_members (id, clinic_id, user_id, role)
values
  ('a0000000-0000-4000-8000-0000000000a1', 'a0000000-0000-4000-8000-00000000000a', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'professional'),
  ('b0000000-0000-4000-8000-0000000000b1', 'b0000000-0000-4000-8000-00000000000b', 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d', 'professional'),
  ('a0000000-0000-4000-8000-0000000000a2', 'a0000000-0000-4000-8000-00000000000a', '690931a8-3e17-4b61-83be-d78f2941c5ac', 'assistant')
on conflict (clinic_id, user_id) do nothing;

insert into public.patients (id, clinic_id, full_name, birth_date)
values
  ('a0000000-0000-4000-8000-0000000000a3', 'a0000000-0000-4000-8000-00000000000a', 'Paciente Teste A', '1990-01-01')
on conflict (id) do nothing;

insert into public.clinical_sessions (id, clinic_id, patient_id, professional_id, mode)
values
  ('a0000000-0000-4000-8000-0000000000a4', 'a0000000-0000-4000-8000-00000000000a', 'a0000000-0000-4000-8000-0000000000a3', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'odonto')
on conflict (id) do nothing;

-- Protocolo GLOBAL (clinic_id NULL) + 1 chunk com embedding sintético.
insert into public.clinical_protocols (id, clinic_id, title, area, source_ref, content)
values
  ('a0000000-0000-4000-8000-0000000000a5', null, 'Protocolo Global Teste', 'odonto', 'seed-teste', 'Conteúdo global de teste.')
on conflict (id) do nothing;

insert into public.protocol_chunks (id, protocol_id, clinic_id, chunk_index, content, embedding)
values
  ('a0000000-0000-4000-8000-0000000000a6', 'a0000000-0000-4000-8000-0000000000a5', null, 0, 'Chunk global de teste.', (array_fill(1.0, array[768]))::vector(768))
on conflict (protocol_id, chunk_index) do nothing;

-- Protocolo ESPECÍFICO da clínica A + 1 chunk com embedding sintético
-- (usado no teste v1.5 do RAG: busca global NÃO pode retorná-lo).
insert into public.clinical_protocols (id, clinic_id, title, area, source_ref, content)
values
  ('a0000000-0000-4000-8000-0000000000a7', 'a0000000-0000-4000-8000-00000000000a', 'Protocolo Exclusivo Clínica A', 'odonto', 'seed-teste', 'Conteúdo exclusivo da clínica A.')
on conflict (id) do nothing;

insert into public.protocol_chunks (id, protocol_id, clinic_id, chunk_index, content, embedding)
values
  ('a0000000-0000-4000-8000-0000000000a8', 'a0000000-0000-4000-8000-0000000000a7', 'a0000000-0000-4000-8000-00000000000a', 0, 'Chunk exclusivo da clínica A.', (array_fill(1.0, array[768]))::vector(768))
on conflict (protocol_id, chunk_index) do nothing;

-- ----------------------------------------------------------------------------
-- TESTE 1 — usuário A vê 1 paciente (e a sessão e o chunk da clínica A)
-- ----------------------------------------------------------------------------
set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  if (select auth.uid()) <> '52b75888-a9b8-4ea0-97cf-65d3226487d5'::uuid then
    raise exception 'TESTE 1 FAIL: auth.uid() não retornou o UUID de A';
  end if;

  select count(*) into v_count from public.patients;
  if v_count <> 1 then
    raise exception 'TESTE 1 FAIL: usuário A vê % pacientes, esperado 1', v_count;
  end if;

  select count(*) into v_count from public.clinical_sessions;
  if v_count <> 1 then
    raise exception 'TESTE 1 FAIL: usuário A vê % sessões, esperado 1', v_count;
  end if;

  select count(*) into v_count from public.protocol_chunks where clinic_id = 'a0000000-0000-4000-8000-00000000000a';
  if v_count <> 1 then
    raise exception 'TESTE 1 FAIL: usuário A vê % chunks da clínica A, esperado 1', v_count;
  end if;

  raise notice 'TESTE 1 PASS: usuário A vê 1 paciente, 1 sessão e 1 chunk da clínica A';
end $$;

-- ----------------------------------------------------------------------------
-- TESTE 2 — usuário B vê 0 linhas da clínica A (patients, sessions,
-- protocol_chunks da clínica A)
-- ----------------------------------------------------------------------------
set local request.jwt.claims to '{"sub":"cbe8b122-dede-4fa4-81fc-4e6b9e940c7d","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  select count(*) into v_count from public.patients;
  if v_count <> 0 then
    raise exception 'TESTE 2 FAIL: usuário B vê % pacientes, esperado 0', v_count;
  end if;

  select count(*) into v_count from public.clinical_sessions;
  if v_count <> 0 then
    raise exception 'TESTE 2 FAIL: usuário B vê % sessões, esperado 0', v_count;
  end if;

  select count(*) into v_count from public.protocol_chunks where clinic_id = 'a0000000-0000-4000-8000-00000000000a';
  if v_count <> 0 then
    raise exception 'TESTE 2 FAIL: usuário B vê % chunks da clínica A, esperado 0', v_count;
  end if;

  raise notice 'TESTE 2 PASS: usuário B vê 0 linhas da clínica A';
end $$;

-- ----------------------------------------------------------------------------
-- TESTE 3 — anon vê 0 (patients)
-- ----------------------------------------------------------------------------
set local role anon;
set local request.jwt.claims to '{"role":"anon"}';

do $$
declare
  v_count int;
begin
  select count(*) into v_count from public.patients;
  if v_count <> 0 then
    raise exception 'TESTE 3 FAIL: anon vê % pacientes, esperado 0', v_count;
  end if;

  raise notice 'TESTE 3 PASS: anon vê 0 pacientes';
end $$;

-- ----------------------------------------------------------------------------
-- TESTE 4 — assistant tentando DELETE em patients FALHA
-- (RLS: DELETE em patients só owner/admin. DELETE com USING falso não
-- gera erro — simplesmente não apaga nada. O teste verifica que
-- 0 linhas foram apagadas E que o paciente continua existindo.)
-- ----------------------------------------------------------------------------
set local role authenticated;
set local request.jwt.claims to '{"sub":"690931a8-3e17-4b61-83be-d78f2941c5ac","role":"authenticated"}';

do $$
declare
  v_deleted int;
  v_count int;
begin
  delete from public.patients
  where id = 'a0000000-0000-4000-8000-0000000000a3';
  get diagnostics v_deleted = row_count;

  if v_deleted <> 0 then
    raise exception 'TESTE 4 FAIL: assistant conseguiu apagar % paciente(s), esperado 0', v_deleted;
  end if;

  -- Volta a checar como o próprio assistant: o paciente continua visível.
  select count(*) into v_count from public.patients
  where id = 'a0000000-0000-4000-8000-0000000000a3';
  if v_count <> 1 then
    raise exception 'TESTE 4 FAIL: paciente sumiu após DELETE do assistant';
  end if;

  raise notice 'TESTE 4 PASS: assistant não consegue apagar paciente (0 linhas apagadas)';
end $$;

-- ----------------------------------------------------------------------------
-- TESTE 5 — protocolo global (clinic_id IS NULL) é visível para A e B
-- ----------------------------------------------------------------------------
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  select count(*) into v_count from public.clinical_protocols where clinic_id is null;
  if v_count < 1 then
    raise exception 'TESTE 5 FAIL: usuário A não vê o protocolo global';
  end if;
  raise notice 'TESTE 5 PASS (A): protocolo global visível para A';
end $$;

set local request.jwt.claims to '{"sub":"cbe8b122-dede-4fa4-81fc-4e6b9e940c7d","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  select count(*) into v_count from public.clinical_protocols where clinic_id is null;
  if v_count < 1 then
    raise exception 'TESTE 5 FAIL: usuário B não vê o protocolo global';
  end if;
  raise notice 'TESTE 5 PASS (B): protocolo global visível para B';
end $$;

-- ----------------------------------------------------------------------------
-- TESTE 6 — bootstrap: usuário C (sem clínica) cria uma clínica e
-- vira owner dela (v1.3). Sem esse fluxo, o primeiro login trava.
-- ----------------------------------------------------------------------------
set local request.jwt.claims to '{"sub":"32c31296-b927-4ffb-b894-eabeef0ae726","role":"authenticated"}';

do $$
declare
  v_clinic_id uuid := 'c0000000-0000-4000-8000-00000000000c';
  v_role text;
begin
  insert into public.clinics (id, name, specialty_mode)
  values (v_clinic_id, 'Clínica C (bootstrap teste)', 'both');

  insert into public.clinic_members (clinic_id, user_id, role)
  values (v_clinic_id, '32c31296-b927-4ffb-b894-eabeef0ae726', 'owner');

  v_role := public.clinic_role(v_clinic_id);
  if v_role <> 'owner' then
    raise exception 'TESTE 6 FAIL: clinic_role() retornou %, esperado owner', v_role;
  end if;

  -- Owner pode apagar a própria clínica (DELETE em clinics só owner).
  delete from public.clinics where id = v_clinic_id;
  if not found then
    raise exception 'TESTE 6 FAIL: owner não conseguiu apagar a própria clínica';
  end if;

  raise notice 'TESTE 6 PASS: bootstrap funciona (criar clínica + virar owner + DELETE só owner)';
end $$;

-- ----------------------------------------------------------------------------
-- TESTE 7 — RAG v1.5: com protocolo específico da clínica A semeado,
-- a chamada com p_clinic_id = NULL retorna 0 linhas específicas,
-- e a chamada com o UUID da clínica A retorna as linhas dela.
-- (O embedding sintético de uns dá similaridade 1.0, então o
-- filtro de clínica é o único motivo de uma linha sumir.)
-- ----------------------------------------------------------------------------
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_count int;
  v_test vector(768) := (array_fill(1.0, array[768]))::vector(768);
begin
  -- Busca GLOBAL: nenhuma linha do protocolo exclusivo da clínica A.
  select count(*) into v_count
  from public.match_clinical_protocols(null, v_test)
  where protocol_id = 'a0000000-0000-4000-8000-0000000000a7';
  if v_count <> 0 then
    raise exception 'TESTE 7 FAIL (v1.5): busca global retornou % linha(s) do protocolo específico da clínica A, esperado 0 — VAZAMENTO', v_count;
  end if;

  -- Busca global AINDA retorna o protocolo global.
  select count(*) into v_count
  from public.match_clinical_protocols(null, v_test)
  where protocol_id = 'a0000000-0000-4000-8000-0000000000a5';
  if v_count < 1 then
    raise exception 'TESTE 7 FAIL: busca global não retornou o protocolo global';
  end if;

  -- Busca da clínica A: retorna o protocolo específico dela.
  select count(*) into v_count
  from public.match_clinical_protocols('a0000000-0000-4000-8000-00000000000a', v_test)
  where protocol_id = 'a0000000-0000-4000-8000-0000000000a7';
  if v_count < 1 then
    raise exception 'TESTE 7 FAIL: busca da clínica A não retornou o protocolo específico dela';
  end if;

  raise notice 'TESTE 7 PASS (v1.5): NULL retorna 0 linhas específicas; UUID da clínica retorna as linhas dela';
end $$;

-- ----------------------------------------------------------------------------
-- TESTE 8 — v1.6: usuário B NÃO consegue se inserir como owner da
-- clínica A (escalonamento bloqueado). Antes da v1.6, a política de
-- bootstrap permitia a qualquer usuário se inserir owner de qualquer
-- clínica. O INSERT deve falhar com insufficient_privilege (42501).
-- ----------------------------------------------------------------------------
set local request.jwt.claims to '{"sub":"cbe8b122-dede-4fa4-81fc-4e6b9e940c7d","role":"authenticated"}';

do $$
begin
  insert into public.clinic_members (clinic_id, user_id, role)
  values ('a0000000-0000-4000-8000-00000000000a', 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d', 'owner');
  raise exception 'TESTE 8 FAIL (v1.6): usuário B conseguiu se inserir owner da clínica A — ESCALONAMENTO';
exception when insufficient_privilege then
  raise notice 'TESTE 8 PASS (v1.6): usuário B não consegue se inserir owner da clínica A';
end $$;

-- ----------------------------------------------------------------------------
-- TESTE 9 — v1.6: usuário B NÃO consegue editar protocolo GLOBAL.
-- Antes da v1.6, INSERT/UPDATE com clinic_id IS NULL passavam no
-- WITH CHECK para qualquer authenticated. UPDATE com USING falso não
-- gera erro — simplesmente não altera nada: verificar 0 linhas e o
-- título intacto.
-- ----------------------------------------------------------------------------
do $$
declare
  v_updated int;
  v_title text;
begin
  update public.clinical_protocols
  set title = 'Protocolo Global HACKEADO'
  where id = 'a0000000-0000-4000-8000-0000000000a5';
  get diagnostics v_updated = row_count;
  if v_updated <> 0 then
    raise exception 'TESTE 9 FAIL (v1.6): usuário B editou % protocolo(s) global(is), esperado 0', v_updated;
  end if;

  select title into v_title from public.clinical_protocols
  where id = 'a0000000-0000-4000-8000-0000000000a5';
  if v_title <> 'Protocolo Global Teste' then
    raise exception 'TESTE 9 FAIL (v1.6): título do protocolo global foi alterado';
  end if;

  raise notice 'TESTE 9 PASS (v1.6): usuário B não edita protocolo global';
end $$;

-- ----------------------------------------------------------------------------
-- FIM: desfaz tudo. Se chegou aqui sem exceção, TODOS os testes
-- PASSARAM.
-- ----------------------------------------------------------------------------
rollback;

-- Mensagem final (só aparece se o ROLLBACK não abortar a saída):
-- "Todos os testes de isolamento RLS + bootstrap + RAG v1.5 PASSARAM."
