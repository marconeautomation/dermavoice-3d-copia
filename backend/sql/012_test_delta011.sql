-- ============================================================================
-- DermaVoice 3D/4D — Testes do delta 011 (auditoria de gargalos do banco)
-- Arquivo: backend/sql/012_test_delta011.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Pré-requisito: 001–011 aplicados (ordem: 001 → 003 → embed_seed.py
--   → 002 → 004 → 005 → 006 → 007 → 008 → 009 → 010 → 011 → 012).
--   O arquivo roda numa transação que termina em ROLLBACK: nada do
--   teste permanece no banco.
-- Idempotente: os fixtures usam ON CONFLICT DO NOTHING e UUIDs fixos
--   com prefixo f0000002- (o 008 usa f0000000- e o 010, f0000001-;
--   não há colisão).
--
-- Usuários de teste (os mesmos do 002/008/010 — UUIDs reais do Auth):
--   USER_A (owner da clínica A) ......... 52b75888-a9b8-4ea0-97cf-65d3226487d5
--   USER_B (professional da clínica B, NÃO é membro da A)
--                                    .... cbe8b122-dede-4fa4-81fc-4e6b9e940c7d
--   USER_C (professional da clínica A) .. 32c31296-b927-4ffb-b894-eabeef0ae726
--   USER_ASSISTANT (assistant da clínica A) .... 690931a8-3e17-4b61-83be-d78f2941c5ac
--
-- Cobertura (TESTE → achado do 011):
--   1  B1/B2/B7 — índices novos existem; redundantes sumiram
--   2  B3 — guardas da purga preservadas (-1 e NULL dão erro sem apagar)
--   3  B3 — purga em lotes: 6.000 linhas vencidas (2 lotes de 5.000)
--        são arquivadas + apagadas; recentes ficam; audit.purge sai 1×
--   4  B4 — coerência: UPDATE de embedding/conteúdo sem mudar o vínculo
--        passa; UPDATE mudando clinic_id/session_id continua barrado
--   5  B5/B8 — match: piso 0,70, vetor zero rejeitado, teto 50,
--        não-membro negado, membro recebe o protocolo da clínica
--   6  B9 — quota compartilhada: 5 clínicas via RPC; 6ª via RPC negada
--        E via INSERT direto negada (mesma contagem/trava)
--   7  Regressão RLS — A vê o paciente, B vê 0
--   8  Regressão C1 — service_role anonimiza (flag do trigger intacta)
-- ============================================================================

begin;

-- ----------------------------------------------------------------------------
-- Fixtures (rodam como postgres/SQL Editor: os triggers de guarda só
-- travam authenticated; RLS não se aplica a postgres).
-- ----------------------------------------------------------------------------
insert into public.clinics (id, name, specialty_mode)
values
  ('f0000002-0000-4000-8000-0000000000a0', 'Clínica A (teste 012)', 'both'),
  ('f0000002-0000-4000-8000-0000000000b0', 'Clínica B (teste 012)', 'both')
on conflict (id) do nothing;

insert into public.clinic_members (id, clinic_id, user_id, role)
values
  ('f0000002-0000-4000-8000-0000000000a1', 'f0000002-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'owner'),
  ('f0000002-0000-4000-8000-0000000000a2', 'f0000002-0000-4000-8000-0000000000a0', '32c31296-b927-4ffb-b894-eabeef0ae726', 'professional'),
  ('f0000002-0000-4000-8000-0000000000a3', 'f0000002-0000-4000-8000-0000000000a0', '690931a8-3e17-4b61-83be-d78f2941c5ac', 'assistant'),
  ('f0000002-0000-4000-8000-0000000000b1', 'f0000002-0000-4000-8000-0000000000b0', 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d', 'owner')
on conflict (clinic_id, user_id) do nothing;

insert into public.patients (id, clinic_id, full_name, cpf_hash, birth_date, lgpd_consent_at)
values
  ('f0000002-0000-4000-8000-0000000000a5', 'f0000002-0000-4000-8000-0000000000a0', 'Paciente P1', 'hash-p1', '1990-01-01', now()),
  ('f0000002-0000-4000-8000-0000000000a6', 'f0000002-0000-4000-8000-0000000000a0', 'Paciente P2', 'hash-p2', '1991-02-02', now())
on conflict (id) do nothing;

insert into public.clinical_protocols (id, clinic_id, title, area, source_ref, content)
values
  ('f0000002-0000-4000-8000-0000000000a8', null, 'Protocolo Global Teste 012', 'odonto', 'seed-teste-012', 'Conteúdo global de teste.'),
  ('f0000002-0000-4000-8000-0000000000a9', 'f0000002-0000-4000-8000-0000000000a0', 'Protocolo Clínica A 012', 'odonto', 'seed-teste-012', 'Conteúdo da clínica A.')
on conflict (id) do nothing;

insert into public.protocol_chunks (id, protocol_id, clinic_id, chunk_index, content, embedding)
values
  ('f0000002-0000-4000-8000-0000000000aa', 'f0000002-0000-4000-8000-0000000000a8', null, 0, 'Chunk global de teste 012.', (array_fill(1.0, array[768]))::vector(768)),
  ('f0000002-0000-4000-8000-0000000000ab', 'f0000002-0000-4000-8000-0000000000a9', 'f0000002-0000-4000-8000-0000000000a0', 0, 'Chunk da clínica A 012.', (array_fill(1.0, array[768]))::vector(768))
on conflict (protocol_id, chunk_index) do nothing;

insert into public.clinical_sessions (id, clinic_id, patient_id, professional_id, mode)
values
  ('f0000002-0000-4000-8000-0000000000ac', 'f0000002-0000-4000-8000-0000000000a0', 'f0000002-0000-4000-8000-0000000000a5', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'odonto')
on conflict (id) do nothing;

insert into public.consent_documents (id, clinic_id, session_id, storage_path)
values
  ('f0000002-0000-4000-8000-0000000000ad', 'f0000002-0000-4000-8000-0000000000a0', 'f0000002-0000-4000-8000-0000000000ac', 'f0000002-0000-4000-8000-0000000000a0/f0000002-0000-4000-8000-0000000000ac/tcle.pdf')
on conflict (id) do nothing;

-- ============================================================================
-- TESTE 1 (B1/B2/B7): índices novos existem; redundantes sumiram.
-- Nota: com tabelas pequenas o planner pode preferir Seq Scan (é o
-- correto) — o teste prova a EXISTÊNCIA dos índices; o ganho de plano
-- foi medido na auditoria com 2.000 clínicas / 40k logs.
-- ============================================================================
do $$
begin
  if not exists (select 1 from pg_indexes where indexname = 'idx_clinics_created_by') then
    raise exception 'TESTE 1 FAIL (B1): idx_clinics_created_by não existe';
  end if;
  if not exists (select 1 from pg_indexes where indexname = 'idx_audit_logs_created_at') then
    raise exception 'TESTE 1 FAIL (B2): idx_audit_logs_created_at não existe';
  end if;
  if not exists (select 1 from pg_indexes where indexname = 'idx_audit_logs_archive_created_at') then
    raise exception 'TESTE 1 FAIL (B2): idx_audit_logs_archive_created_at não existe';
  end if;
  if not exists (select 1 from pg_indexes where indexname = 'idx_patients_clinic_created_active') then
    raise exception 'TESTE 1 FAIL (B7): idx_patients_clinic_created_active não existe';
  end if;
  if not exists (select 1 from pg_indexes where indexname = 'idx_clinical_sessions_clinic_created') then
    raise exception 'TESTE 1 FAIL (B7): idx_clinical_sessions_clinic_created não existe';
  end if;
  if not exists (select 1 from pg_indexes where indexname = 'idx_clinical_protocols_clinic_created') then
    raise exception 'TESTE 1 FAIL (B7): idx_clinical_protocols_clinic_created não existe';
  end if;
  if exists (select 1 from pg_indexes where indexname = 'idx_audit_logs_clinic') then
    raise exception 'TESTE 1 FAIL (B6): idx_audit_logs_clinic (redundante) ainda existe';
  end if;
  if exists (select 1 from pg_indexes where indexname = 'idx_patients_clinic') then
    raise exception 'TESTE 1 FAIL (B6): idx_patients_clinic (redundante) ainda existe';
  end if;
  -- Os índices que servem no lugar dos removidos continuam lá:
  if not exists (select 1 from pg_indexes where indexname = 'idx_audit_logs_clinic_created') then
    raise exception 'TESTE 1 FAIL (B6): idx_audit_logs_clinic_created sumiu — a FK SET NULL ficou sem índice';
  end if;
  if not exists (select 1 from pg_indexes where indexname = 'idx_patients_cpf_hash') then
    raise exception 'TESTE 1 FAIL (B6): idx_patients_cpf_hash sumiu — o CASCADE clinics→patients ficou sem índice';
  end if;
  raise notice 'TESTE 1 PASS (B1/B2/B6/B7): 6 índices novos existem; 2 redundantes removidos; substitutos presentes';
end $$;

-- ============================================================================
-- TESTE 2 (B3): guardas da purga preservadas — -1 e NULL dão erro
-- SEM apagar nada. Roda como service_role (só ele executa a purga).
-- ============================================================================
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
declare
  v_old int;
begin
  insert into public.audit_logs (clinic_id, user_id, action, resource_type, resource_id, created_at)
  select 'f0000002-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'test.guard', 'patients', 'f0000002-0000-4000-8000-0000000000a5', now() - interval '200 days'
  from generate_series(1, 10);

  begin
    perform public.purge_audit_logs(-1);
    raise exception 'TESTE 2 FAIL (B3): purge(-1) não deu erro';
  exception when raise_exception then
    if sqlerrm not like '%maior ou igual a 0%' then raise; end if;
  end;

  begin
    perform public.purge_audit_logs(null);
    raise exception 'TESTE 2 FAIL (B3): purge(null) não deu erro';
  exception when raise_exception then
    if sqlerrm not like '%não pode ser nulo%' then raise; end if;
  end;

  select count(*) into v_old from public.audit_logs where action = 'test.guard';
  if v_old <> 10 then
    raise exception 'TESTE 2 FAIL (B3): as chamadas inválidas apagaram % linhas, esperado 10 intactas', v_old;
  end if;

  raise notice 'TESTE 2 PASS (B3): guardas da purga intactas (-1/NULL dão erro, nada apagado)';
end $$;

-- ============================================================================
-- TESTE 3 (B3): purga em lotes — 6.000 linhas vencidas (lote interno
-- de 5.000 ⇒ 2 lotes) são arquivadas + apagadas; as recentes ficam;
-- audit.purge é registrado 1×. As 10 linhas do TESTE 2 entram na
-- conta (6.000 + 10 = 6.010 apagadas).
-- ============================================================================
do $$
declare
  v_n int;
  v_archived int;
  v_recent int;
  v_purge_rows int;
begin
  insert into public.audit_logs (clinic_id, user_id, action, resource_type, resource_id, created_at)
  select 'f0000002-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'test.batch', 'patients', 'f0000002-0000-4000-8000-0000000000a5', now() - interval '200 days'
  from generate_series(1, 6000);

  insert into public.audit_logs (clinic_id, user_id, action, resource_type, resource_id, created_at)
  values ('f0000002-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'test.recent', 'patients', 'f0000002-0000-4000-8000-0000000000a5', now());

  v_n := public.purge_audit_logs(180);
  if v_n <> 6010 then
    raise exception 'TESTE 3 FAIL (B3): purge retornou %, esperado 6010 (6000 + 10 do TESTE 2)', v_n;
  end if;

  select count(*) into v_archived from public.audit_logs_archive
   where action in ('test.batch', 'test.guard');
  if v_archived <> 6010 then
    raise exception 'TESTE 3 FAIL (B3): arquivo tem % linhas, esperado 6010', v_archived;
  end if;

  select count(*) into v_recent from public.audit_logs where action = 'test.recent';
  if v_recent <> 1 then
    raise exception 'TESTE 3 FAIL (B3): linha recente sumiu (% restantes)', v_recent;
  end if;

  select count(*) into v_purge_rows from public.audit_logs where action = 'audit.purge';
  if v_purge_rows <> 1 then
    raise exception 'TESTE 3 FAIL (B3): audit.purge registrado %×, esperado 1× (não 1× por lote)', v_purge_rows;
  end if;

  raise notice 'TESTE 3 PASS (B3): purga em lotes arquiva+apaga 6010, recente fica, audit.purge 1×';
end $$;

-- ============================================================================
-- TESTE 4 (B4): coerência — UPDATE sem mudar o vínculo passa
-- (early-return, sem SELECT); UPDATE mudando o vínculo continua
-- barrado. Roda como service_role (pula o RLS) para testar SÓ o trigger.
-- ============================================================================
do $$
begin
  -- Chunk: UPDATE só de embedding/conteúdo (vínculo intacto) passa.
  update public.protocol_chunks
     set content = 'Chunk global de teste 012 — revisado.'
   where id = 'f0000002-0000-4000-8000-0000000000aa';
  if not found then
    raise exception 'TESTE 4 FAIL (B4): UPDATE de conteúdo do chunk não afetou a linha';
  end if;

  update public.protocol_chunks
     set embedding = (array_fill(0.5, array[768]))::vector(768)
   where id = 'f0000002-0000-4000-8000-0000000000aa';
  if not found then
    raise exception 'TESTE 4 FAIL (B4): UPDATE de embedding do chunk não afetou a linha';
  end if;

  -- Chunk: UPDATE mudando clinic_id para outra clínica continua barrado.
  begin
    update public.protocol_chunks
       set clinic_id = 'f0000002-0000-4000-8000-0000000000a0'
     where id = 'f0000002-0000-4000-8000-0000000000aa';
    raise exception 'TESTE 4 FAIL (B4): chunk global aceitou clinic_id de outra clínica';
  exception when raise_exception then
    if sqlerrm not like '%chunk pertence a outra clínica%' then raise; end if;
  end;

  -- Consentimento: UPDATE sem mudar o vínculo passa.
  update public.consent_documents
     set storage_path = 'f0000002-0000-4000-8000-0000000000a0/f0000002-0000-4000-8000-0000000000ac/tcle-v2.pdf'
   where id = 'f0000002-0000-4000-8000-0000000000ad';
  if not found then
    raise exception 'TESTE 4 FAIL (B4): UPDATE de storage_path do consentimento não afetou a linha';
  end if;

  -- Consentimento: UPDATE mudando clinic_id continua barrado.
  begin
    update public.consent_documents
       set clinic_id = 'f0000002-0000-4000-8000-0000000000b0'
     where id = 'f0000002-0000-4000-8000-0000000000ad';
    raise exception 'TESTE 4 FAIL (B4): consentimento aceitou clinic_id de outra clínica';
  exception when raise_exception then
    if sqlerrm not like '%sessão pertence a outra clínica%' then raise; end if;
  end;

  raise notice 'TESTE 4 PASS (B4): UPDATE sem mudar o vínculo passa; mudando o vínculo, continua barrado';
end $$;

-- ============================================================================
-- TESTE 5 (B5/B8): match — piso, vetor zero, teto, não-membro, membro.
-- O embedding de consulta tem 192 dims = 1.0 e o resto 0.0:
-- similaridade com o chunk da clínica A (só 1.0s) = 0,5 — abaixo de
-- 0,70, acima de 0,30. Se o piso não existisse, threshold 0,30
-- retornaria o chunk. (O UPDATE do TESTE 4 trocou o embedding do
-- chunk global para 0,5s uniformes — cosseno 1,0 com o vetor de uns,
-- 0,5 com o vetor metade — continua abaixo do piso no 1º caso.)
-- ============================================================================
set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_count int;
  v_half vector(768) := (array_cat(array_fill(1.0, array[192]), array_fill(0.0, array[576])))::vector(768);
  v_ones vector(768) := (array_fill(1.0, array[768]))::vector(768);
  v_zero vector(768) := (array_fill(0.0, array[768]))::vector(768);
begin
  select count(*) into v_count
    from public.match_clinical_protocols('f0000002-0000-4000-8000-0000000000a0', v_half, null, 0.30, 5);
  if v_count <> 0 then
    raise exception 'TESTE 5 FAIL (B5): threshold 0,30 retornou % linha(s), esperado 0 (piso 0,70)', v_count;
  end if;

  begin
    perform public.match_clinical_protocols(null, v_zero, null, 0.70, 5);
    raise exception 'TESTE 5 FAIL (B5): vetor zero não foi rejeitado';
  exception when raise_exception then
    if sqlerrm not like '%embedding de consulta inválido%' then raise; end if;
  end;

  select count(*) into v_count
    from public.match_clinical_protocols('f0000002-0000-4000-8000-0000000000a0', v_ones, null, 0.70, 10000);
  if v_count > 50 then
    raise exception 'TESTE 5 FAIL (B5): count=10000 retornou % linhas, esperado <= 50', v_count;
  end if;
  if v_count < 1 then
    raise exception 'TESTE 5 FAIL (B5): busca válida retornou 0 linhas';
  end if;

  -- Membro da clínica A recebe o protocolo dela.
  select count(*) into v_count
    from public.match_clinical_protocols('f0000002-0000-4000-8000-0000000000a0', v_ones)
   where protocol_id = 'f0000002-0000-4000-8000-0000000000a9';
  if v_count < 1 then
    raise exception 'TESTE 5 FAIL (B5): membro da clínica A não recebeu o protocolo dela';
  end if;

  raise notice 'TESTE 5 PASS (B5): piso 0,70, vetor zero rejeitado, teto 50, membro recebe o protocolo dela';
end $$;

set local request.jwt.claims to '{"sub":"cbe8b122-dede-4fa4-81fc-4e6b9e940c7d","role":"authenticated"}';

do $$
declare
  v_test vector(768) := (array_fill(1.0, array[768]))::vector(768);
begin
  begin
    perform public.match_clinical_protocols('f0000002-0000-4000-8000-0000000000a0', v_test);
    raise exception 'TESTE 5 FAIL (C2): usuário de outra clínica buscou com UUID alheio sem erro';
  exception when raise_exception then
    if sqlerrm not like '%permissão negada%' then raise; end if;
  end;
  raise notice 'TESTE 5 PASS (2/2, C2): UUID alheio negado após o 011';
end $$;

-- ============================================================================
-- TESTE 6 (B9): quota compartilhada RPC + INSERT direto.
-- USER_C não criou clínica nenhuma nesta transação: cria 5 via RPC
-- (service_role); a 6ª via RPC é negada; e o INSERT direto como o
-- próprio USER_C também é negado — a contagem da RPC alimenta o
-- trigger do INSERT direto (mesma trava/contagem).
-- ============================================================================
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
declare
  i int;
  v_clinic public.clinics;
  v_count int;
begin
  for i in 1..5 loop
    v_clinic := public.create_clinic_with_owner('32c31296-b927-4ffb-b894-eabeef0ae726', 'Clínica 012 Quota ' || i, null, null, 'both');
  end loop;

  select count(*) into v_count from public.clinics
  where created_by = '32c31296-b927-4ffb-b894-eabeef0ae726';
  if v_count <> 5 then
    raise exception 'TESTE 6 FAIL (B9): usuário C tem % clínicas, esperado 5', v_count;
  end if;

  begin
    v_clinic := public.create_clinic_with_owner('32c31296-b927-4ffb-b894-eabeef0ae726', 'Clínica 012 Quota 6', null, null, 'both');
    raise exception 'TESTE 6 FAIL (B9): 6ª clínica criada via RPC — quota não aplicada';
  exception when raise_exception then
    if sqlerrm not like '%limite de clínicas atingido%' then raise; end if;
  end;

  raise notice 'TESTE 6 PASS (1/2, B9): quota de 5 aplicada na RPC (6ª negada)';
end $$;

set local role authenticated;
set local request.jwt.claims to '{"sub":"32c31296-b927-4ffb-b894-eabeef0ae726","role":"authenticated"}';

do $$
begin
  insert into public.clinics (name, specialty_mode)
  values ('Clínica 012 Direta após quota', 'both');
  raise exception 'TESTE 6 FAIL (B9): 6ª clínica criada via INSERT direto após 5 via RPC';
exception when raise_exception then
  if sqlerrm not like '%limite de clínicas atingido%' then raise; end if;
  raise notice 'TESTE 6 PASS (2/2, B9): INSERT direto após 5 via RPC também negado (quota compartilhada)';
end $$;

-- ============================================================================
-- TESTE 7 (regressão RLS): A vê o paciente da clínica A; B vê 0.
-- ============================================================================
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  select count(*) into v_count from public.patients;
  if v_count < 1 then
    raise exception 'TESTE 7 FAIL: usuário A vê % pacientes, esperado >= 1', v_count;
  end if;
  raise notice 'TESTE 7 PASS (1/2): usuário A vê os pacientes da clínica A';
end $$;

set local request.jwt.claims to '{"sub":"cbe8b122-dede-4fa4-81fc-4e6b9e940c7d","role":"authenticated"}';

do $$
declare
  v_count int;
begin
  select count(*) into v_count from public.patients;
  if v_count <> 0 then
    raise exception 'TESTE 7 FAIL: usuário B vê % pacientes da clínica A, esperado 0', v_count;
  end if;
  raise notice 'TESTE 7 PASS (2/2): usuário B vê 0 pacientes da clínica A';
end $$;

-- ============================================================================
-- TESTE 8 (regressão C1): service_role anonimiza (o 011 não toca o
-- anonymize_patient, mas a flag do trigger continua sendo o caminho).
-- ============================================================================
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
declare
  v_ok boolean;
begin
  v_ok := public.anonymize_patient('f0000002-0000-4000-8000-0000000000a6');
  if v_ok is not true then
    raise exception 'TESTE 8 FAIL (C1): service_role anonimizar retornou %, esperado true', v_ok;
  end if;
  raise notice 'TESTE 8 PASS (C1): service_role anonimiza após o 011';
end $$;

-- ----------------------------------------------------------------------------
-- FIM: desfaz tudo. Se chegou aqui sem exceção, TODOS os testes
-- PASSARAM.
-- ----------------------------------------------------------------------------
rollback;

-- ============================================================================
-- Fim de 012_test_delta011.sql — 8 testes (1–8), todos com ROLLBACK.
-- ============================================================================
