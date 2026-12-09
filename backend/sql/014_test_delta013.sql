-- ============================================================================
-- DermaVoice 3D/4D — Testes do delta 013 (auditoria SQL 06/12/2026)
-- Arquivo: backend/sql/014_test_delta013.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Pré-requisito: 001–013 aplicados (ordem: 001 → 003 → embed_seed.py
--   → 002 → 004 → 005 → 006 → 007 → 008 → 009 → 010 → 011 → 012 → 013
--   → 014). O arquivo roda numa transação que termina em ROLLBACK:
--   nada do teste permanece no banco.
-- Idempotente: os fixtures usam ON CONFLICT DO NOTHING e UUIDs fixos
--   com prefixo f0000003- (o 008 usa f0000000-, o 010, f0000001-, e o
--   012, f0000002-; não há colisão).
--
-- Usuários de teste (os mesmos do 002/008/010/012 — UUIDs reais do Auth):
--   USER_A (owner da clínica A; professional da clínica B — membro dual)
--                                    .... 52b75888-a9b8-4ea0-97cf-65d3226487d5
--   USER_B (owner da clínica B) .... cbe8b122-dede-4fa4-81fc-4e6b9e940c7d
--   USER_C (owner da clínica A) .... 32c31296-b927-4ffb-b894-eabeef0ae726
--   USER_ASSISTANT (assistant da clínica A) .... 690931a8-3e17-4b61-83be-d78f2941c5ac
--
-- Cobertura (TESTE → achado do 013):
--   1  N1 — match com papel NULL (sem JWT): UUID alheio negado; busca
--        global continua funcionando
--   2  N1 — anonymize com papel NULL: negado; service_role e owner
--        autenticado continuam anonimizando (regressão C1)
--   3  N2 — clinic_id imutável em protocolos/chunks/consentimentos
--        para authenticated (membro dual não move nada); service_role
--        continua podendo mover (isenção); UPDATEs legítimos passam
--   4  N3 — último owner: remover um de dois owners ok; remover o
--        último negado; a trava consultiva fica retida na transação
--        (a prova de concorrência real — 2 sessões simultâneas —
--        está no relatório da auditoria, sonda probe_n3.sh)
--   5  N4 — flag de anonimização: UPDATE direto de identidade na
--        MESMA transação após anonimizar continua barrado
--   6  N5 — purga em lotes com SKIP LOCKED: 6.000 linhas vencidas
--        (2 lotes) arquivadas + apagadas; audit.purge 1× (a prova de
--        2 purgas simultâneas está no relatório, sonda probe_n5.sh)
--   7  Regressão RLS/C2 — A vê os pacientes, B vê 0; B com UUID de A
--        negado no match; A recebe o protocolo dela
-- ============================================================================

begin;

-- ----------------------------------------------------------------------------
-- Fixtures (rodam como postgres/SQL Editor: os triggers de guarda só
-- travam authenticated; RLS não se aplica a postgres).
-- ----------------------------------------------------------------------------
insert into public.clinics (id, name, specialty_mode)
values
  ('f0000003-0000-4000-8000-0000000000a0', 'Clínica A (teste 014)', 'both'),
  ('f0000003-0000-4000-8000-0000000000b0', 'Clínica B (teste 014)', 'both')
on conflict (id) do nothing;

insert into public.clinic_members (id, clinic_id, user_id, role)
values
  ('f0000003-0000-4000-8000-0000000000a1', 'f0000003-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'owner'),
  ('f0000003-0000-4000-8000-0000000000a2', 'f0000003-0000-4000-8000-0000000000a0', '32c31296-b927-4ffb-b894-eabeef0ae726', 'owner'),
  ('f0000003-0000-4000-8000-0000000000a3', 'f0000003-0000-4000-8000-0000000000a0', '690931a8-3e17-4b61-83be-d78f2941c5ac', 'assistant'),
  ('f0000003-0000-4000-8000-0000000000b1', 'f0000003-0000-4000-8000-0000000000b0', 'cbe8b122-dede-4fa4-81fc-4e6b9e940c7d', 'owner'),
  ('f0000003-0000-4000-8000-0000000000b2', 'f0000003-0000-4000-8000-0000000000b0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'professional')
on conflict (clinic_id, user_id) do nothing;

insert into public.patients (id, clinic_id, full_name, cpf_hash, birth_date, lgpd_consent_at)
values
  ('f0000003-0000-4000-8000-0000000000a5', 'f0000003-0000-4000-8000-0000000000a0', 'Paciente P1', 'hash-p1', '1990-01-01', now()),
  ('f0000003-0000-4000-8000-0000000000a6', 'f0000003-0000-4000-8000-0000000000a0', 'Paciente P2', 'hash-p2', '1991-02-02', now()),
  ('f0000003-0000-4000-8000-0000000000a7', 'f0000003-0000-4000-8000-0000000000a0', 'Paciente P3', 'hash-p3', '1992-03-03', now())
on conflict (id) do nothing;

insert into public.clinical_protocols (id, clinic_id, title, area, source_ref, content)
values
  ('f0000003-0000-4000-8000-0000000000a8', null, 'Protocolo Global Teste 014', 'odonto', 'seed-teste-014', 'Conteúdo global de teste.'),
  ('f0000003-0000-4000-8000-0000000000a9', 'f0000003-0000-4000-8000-0000000000a0', 'Protocolo Clínica A 014', 'odonto', 'seed-teste-014', 'Conteúdo da clínica A.'),
  ('f0000003-0000-4000-8000-0000000000b9', 'f0000003-0000-4000-8000-0000000000b0', 'Protocolo Clínica B 014', 'odonto', 'seed-teste-014', 'Conteúdo da clínica B.')
on conflict (id) do nothing;

insert into public.protocol_chunks (id, protocol_id, clinic_id, chunk_index, content, embedding)
values
  ('f0000003-0000-4000-8000-0000000000aa', 'f0000003-0000-4000-8000-0000000000a8', null, 0, 'Chunk global de teste 014.', (array_fill(1.0, array[768]))::vector(768)),
  ('f0000003-0000-4000-8000-0000000000ab', 'f0000003-0000-4000-8000-0000000000a9', 'f0000003-0000-4000-8000-0000000000a0', 0, 'Chunk da clínica A 014.', (array_fill(1.0, array[768]))::vector(768)),
  ('f0000003-0000-4000-8000-0000000000bb', 'f0000003-0000-4000-8000-0000000000b9', 'f0000003-0000-4000-8000-0000000000b0', 0, 'Chunk da clínica B 014.', (array_fill(1.0, array[768]))::vector(768))
on conflict (protocol_id, chunk_index) do nothing;

insert into public.clinical_sessions (id, clinic_id, patient_id, professional_id, mode)
values
  ('f0000003-0000-4000-8000-0000000000ac', 'f0000003-0000-4000-8000-0000000000a0', 'f0000003-0000-4000-8000-0000000000a5', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'odonto')
on conflict (id) do nothing;

-- Consentimento SEM sessão (session_id NULL): a coerência do 009 só
-- checa quando há sessão — é o caso que o trigger novo precisa cobrir.
insert into public.consent_documents (id, clinic_id, session_id, storage_path)
values
  ('f0000003-0000-4000-8000-0000000000ad', 'f0000003-0000-4000-8000-0000000000a0', null, 'f0000003-0000-4000-8000-0000000000a0/sem-sessao/tcle.pdf'),
  ('f0000003-0000-4000-8000-0000000000ae', 'f0000003-0000-4000-8000-0000000000a0', 'f0000003-0000-4000-8000-0000000000ac', 'f0000003-0000-4000-8000-0000000000a0/f0000003-0000-4000-8000-0000000000ac/tcle.pdf')
on conflict (id) do nothing;

-- ============================================================================
-- TESTE 1 (N1): match com papel NULL (sem JWT, como no SQL Editor).
-- Antes do 013, `auth.role() <> 'service_role'` era NULL e a guarda
-- pulava: a busca com UUID alheio retornava linhas. Agora papel NULL
-- é "não é service_role" e sem pertinência dá 'permissão negada'.
-- A busca global (NULL) continua funcionando sem JWT.
-- ============================================================================
do $$
declare
  v_count int;
  v_ones vector(768) := (array_fill(1.0, array[768]))::vector(768);
begin
  if auth.role() is not null or auth.uid() is not null then
    raise exception 'TESTE 1 FAIL (N1): esperava papel/uid NULL neste trecho, veio %/%', auth.role(), auth.uid();
  end if;

  begin
    perform public.match_clinical_protocols('f0000003-0000-4000-8000-0000000000a0', v_ones);
    raise exception 'TESTE 1 FAIL (N1): papel NULL buscou com UUID de clínica sem erro';
  exception when raise_exception then
    if sqlerrm not like '%permissão negada%' then raise; end if;
  end;

  select count(*) into v_count
    from public.match_clinical_protocols(null, v_ones)
   where protocol_id = 'f0000003-0000-4000-8000-0000000000a8';
  if v_count < 1 then
    raise exception 'TESTE 1 FAIL (N1): busca global sem JWT retornou 0 linhas do protocolo global';
  end if;

  raise notice 'TESTE 1 PASS (N1): papel NULL negado com UUID de clínica; busca global funciona';
end $$;

-- ============================================================================
-- TESTE 2 (N1): anonymize com papel NULL (sem JWT).
-- Antes do 013, o bypass `<> 'service_role'` era NULL e as checagens
-- pulavam: qualquer sessão sem JWT anonimizava qualquer paciente.
-- Agora dá 'permissão negada' e o paciente continua ativo. Regressão:
-- service_role e owner autenticado continuam anonimizando.
-- ============================================================================
do $$
declare
  v_ok boolean;
  v_deleted timestamptz;
begin
  begin
    v_ok := public.anonymize_patient('f0000003-0000-4000-8000-0000000000a5');
    raise exception 'TESTE 2 FAIL (N1): papel NULL anonimizou o paciente (retornou %)', v_ok;
  exception when raise_exception then
    if sqlerrm not like '%permissão negada%' then raise; end if;
  end;

  select deleted_at into v_deleted from public.patients
   where id = 'f0000003-0000-4000-8000-0000000000a5';
  if v_deleted is not null then
    raise exception 'TESTE 2 FAIL (N1): paciente P1 foi anonimizado pela tentativa com papel NULL';
  end if;

  raise notice 'TESTE 2 PASS (1/3, N1): papel NULL negado no anonymize; P1 continua ativo';
end $$;

set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
declare
  v_ok boolean;
begin
  v_ok := public.anonymize_patient('f0000003-0000-4000-8000-0000000000a5');
  if v_ok is not true then
    raise exception 'TESTE 2 FAIL (C1): service_role anonimizar retornou %, esperado true', v_ok;
  end if;
  raise notice 'TESTE 2 PASS (2/3, C1): service_role continua anonimizando';
end $$;

set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_ok boolean;
begin
  v_ok := public.anonymize_patient('f0000003-0000-4000-8000-0000000000a6');
  if v_ok is not true then
    raise exception 'TESTE 2 FAIL (C1): owner autenticado anonimizar retornou %, esperado true', v_ok;
  end if;
  raise notice 'TESTE 2 PASS (3/3, C1): owner autenticado continua anonimizando';
end $$;

-- ============================================================================
-- TESTE 3 (N2): clinic_id imutável para authenticated.
-- USER_A é owner da clínica A E professional da clínica B (membro
-- dual): a política RLS deixaria o UPDATE passar (papel nas duas
-- pontas), mas o trigger novo barra. service_role continua podendo
-- mover (isenção, como nas demais travas). UPDATEs legítimos passam.
-- ============================================================================
do $$
declare
  v_clinic uuid;
begin
  -- Protocolo A -> B barrado.
  begin
    update public.clinical_protocols
       set clinic_id = 'f0000003-0000-4000-8000-0000000000b0'
     where id = 'f0000003-0000-4000-8000-0000000000a9';
    raise exception 'TESTE 3 FAIL (N2): membro dual moveu o protocolo A->B';
  exception when raise_exception then
    if sqlerrm not like '%clinic_id de protocolo não pode ser alterado%' then raise; end if;
  end;

  select clinic_id into v_clinic from public.clinical_protocols
   where id = 'f0000003-0000-4000-8000-0000000000a9';
  if v_clinic is distinct from 'f0000003-0000-4000-8000-0000000000a0' then
    raise exception 'TESTE 3 FAIL (N2): protocolo saiu da clínica A (%).', v_clinic;
  end if;

  -- Chunk: trocar protocol_id E clinic_id juntos (a coerência do 009
  -- compara só os clinic_ids novos e deixaria passar) barrado.
  begin
    update public.protocol_chunks
       set protocol_id = 'f0000003-0000-4000-8000-0000000000b9',
           clinic_id = 'f0000003-0000-4000-8000-0000000000b0'
     where id = 'f0000003-0000-4000-8000-0000000000ab';
    raise exception 'TESTE 3 FAIL (N2): membro dual moveu o chunk A->B';
  exception when raise_exception then
    if sqlerrm not like '%clinic_id de chunk não pode ser alterado%' then raise; end if;
  end;

  -- Consentimento sem sessão: a coerência do 009 pula (session NULL);
  -- o trigger novo barra a mudança de clinic_id.
  begin
    update public.consent_documents
       set clinic_id = 'f0000003-0000-4000-8000-0000000000b0'
     where id = 'f0000003-0000-4000-8000-0000000000ad';
    raise exception 'TESTE 3 FAIL (N2): membro dual moveu o consentimento A->B';
  exception when raise_exception then
    if sqlerrm not like '%clinic_id de consentimento não pode ser alterado%' then raise; end if;
  end;

  -- UPDATEs legítimos continuam passando.
  update public.clinical_protocols
     set title = 'Protocolo Clínica A 014 — revisado'
   where id = 'f0000003-0000-4000-8000-0000000000a9';
  if not found then
    raise exception 'TESTE 3 FAIL (N2): UPDATE de título do protocolo não afetou a linha';
  end if;

  update public.protocol_chunks
     set content = 'Chunk da clínica A 014 — revisado.'
   where id = 'f0000003-0000-4000-8000-0000000000ab';
  if not found then
    raise exception 'TESTE 3 FAIL (N2): UPDATE de conteúdo do chunk não afetou a linha';
  end if;

  update public.consent_documents
     set storage_path = 'f0000003-0000-4000-8000-0000000000a0/sem-sessao/tcle-v2.pdf'
   where id = 'f0000003-0000-4000-8000-0000000000ad';
  if not found then
    raise exception 'TESTE 3 FAIL (N2): UPDATE de storage_path do consentimento não afetou a linha';
  end if;

  raise notice 'TESTE 3 PASS (1/2, N2): membro dual não move protocolo/chunk/consentimento; UPDATEs legítimos passam';
end $$;

-- service_role move o protocolo e devolve (isenção preservada).
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
declare
  v_clinic uuid;
begin
  update public.clinical_protocols
     set clinic_id = 'f0000003-0000-4000-8000-0000000000b0'
   where id = 'f0000003-0000-4000-8000-0000000000a9';
  if not found then
    raise exception 'TESTE 3 FAIL (N2): service_role não conseguiu mover o protocolo (isenção quebrada?)';
  end if;
  update public.clinical_protocols
     set clinic_id = 'f0000003-0000-4000-8000-0000000000a0'
   where id = 'f0000003-0000-4000-8000-0000000000a9';
  select clinic_id into v_clinic from public.clinical_protocols
   where id = 'f0000003-0000-4000-8000-0000000000a9';
  if v_clinic is distinct from 'f0000003-0000-4000-8000-0000000000a0' then
    raise exception 'TESTE 3 FAIL (N2): service_role não devolveu o protocolo para a clínica A';
  end if;
  raise notice 'TESTE 3 PASS (2/2, N2): service_role move e devolve o protocolo (isenção ok)';
end $$;

set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

-- ============================================================================
-- TESTE 4 (N3): último owner — remover um de dois ok; remover o último,
-- negado. A trava consultiva por clínica fica retida até o fim da
-- transação (pg_locks): é ela que serializa duas remoções simultâneas
-- (a prova de 2 sessões está no relatório da auditoria).
-- ============================================================================
do $$
declare
  v_locks int;
  v_owners int;
begin
  -- USER_A remove USER_C (owner): sobra USER_A, ok.
  delete from public.clinic_members
   where clinic_id = 'f0000003-0000-4000-8000-0000000000a0'
     and user_id = '32c31296-b927-4ffb-b894-eabeef0ae726';
  if not found then
    raise exception 'TESTE 4 FAIL (N3): owner não conseguiu remover outro owner';
  end if;

  -- A trava consultiva da clínica A está retida nesta transação.
  select count(*) into v_locks from pg_locks
   where locktype = 'advisory'
     and pid = pg_backend_pid()
     and granted;
  if v_locks < 1 then
    raise exception 'TESTE 4 FAIL (N3): nenhuma trava consultiva retida após remover owner';
  end if;

  -- USER_A tenta remover a si mesmo (último owner): negado.
  begin
    delete from public.clinic_members
     where clinic_id = 'f0000003-0000-4000-8000-0000000000a0'
       and user_id = '52b75888-a9b8-4ea0-97cf-65d3226487d5';
    raise exception 'TESTE 4 FAIL (N3): último owner foi removido';
  exception when raise_exception then
    if sqlerrm not like '%ao menos 1 owner%' then raise; end if;
  end;

  select count(*) into v_owners from public.clinic_members
   where clinic_id = 'f0000003-0000-4000-8000-0000000000a0' and role = 'owner';
  if v_owners <> 1 then
    raise exception 'TESTE 4 FAIL (N3): clínica A tem % owners, esperado 1', v_owners;
  end if;

  raise notice 'TESTE 4 PASS (N3): remover um de dois owners ok; último negado; trava retida (% trava(s) advisory)', v_locks;
end $$;

-- ============================================================================
-- TESTE 5 (N4): flag de anonimização resetada.
-- USER_A anonimiza P3 e, NA MESMA transação, tenta UPDATE direto de
-- identidade em P3 (ressuscitar / forjar cpf_hash). Antes do 013 a
-- flag vazada deixava passar; agora o trigger barra.
-- ============================================================================
do $$
declare
  v_ok boolean;
begin
  v_ok := public.anonymize_patient('f0000003-0000-4000-8000-0000000000a7');
  if v_ok is not true then
    raise exception 'TESTE 5 FAIL (N4): anonymize de P3 retornou %, esperado true', v_ok;
  end if;

  begin
    update public.patients set deleted_at = null
     where id = 'f0000003-0000-4000-8000-0000000000a7';
    raise exception 'TESTE 5 FAIL (N4): UPDATE direto de deleted_at após anonimizar passou';
  exception when raise_exception then
    if sqlerrm not like '%alteração de identidade%' then raise; end if;
  end;

  begin
    update public.patients set cpf_hash = 'hash-forjado'
     where id = 'f0000003-0000-4000-8000-0000000000a7';
    raise exception 'TESTE 5 FAIL (N4): UPDATE direto de cpf_hash após anonimizar passou';
  exception when raise_exception then
    if sqlerrm not like '%alteração de identidade%' then raise; end if;
  end;

  raise notice 'TESTE 5 PASS (N4): após anonimizar, UPDATE direto de identidade na mesma transação continua barrado';
end $$;

-- ============================================================================
-- TESTE 6 (N5): purga em lotes com SKIP LOCKED — regressão do 012 T3.
-- 6.000 linhas vencidas (2 lotes de 5.000) arquivadas + apagadas;
-- recente fica; audit.purge 1×. (A prova de 2 purgas simultâneas
-- está no relatório da auditoria.)
-- ============================================================================
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
declare
  v_n int;
  v_archived int;
  v_recent int;
  v_purge_rows int;
  v_purge_before int;
begin
  -- O contador de audit.purge é DELTA (antes/depois): a tabela pode
  -- já ter linhas audit.purge de purgas anteriores (ex.: sonda de
  -- concorrência, ou re-rodar o 014 no mesmo banco) — contar o total
  -- global quebraria na 2ª execução.
  select count(*) into v_purge_before from public.audit_logs where action = 'audit.purge';

  insert into public.audit_logs (clinic_id, user_id, action, resource_type, resource_id, created_at)
  select 'f0000003-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'test.batch14', 'patients', 'f0000003-0000-4000-8000-0000000000a5', now() - interval '200 days'
  from generate_series(1, 6000);

  insert into public.audit_logs (clinic_id, user_id, action, resource_type, resource_id, created_at)
  values ('f0000003-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'test.recent14', 'patients', 'f0000003-0000-4000-8000-0000000000a5', now());

  v_n := public.purge_audit_logs(180);
  if v_n <> 6000 then
    raise exception 'TESTE 6 FAIL (N5): purge retornou %, esperado 6000', v_n;
  end if;

  select count(*) into v_archived from public.audit_logs_archive
   where action = 'test.batch14';
  if v_archived <> 6000 then
    raise exception 'TESTE 6 FAIL (N5): arquivo tem % linhas, esperado 6000', v_archived;
  end if;

  select count(*) into v_recent from public.audit_logs where action = 'test.recent14';
  if v_recent <> 1 then
    raise exception 'TESTE 6 FAIL (N5): linha recente sumiu (% restantes)', v_recent;
  end if;

  select count(*) into v_purge_rows from public.audit_logs where action = 'audit.purge';
  if v_purge_rows <> v_purge_before + 1 then
    raise exception 'TESTE 6 FAIL (N5): audit.purge registrado %× no total (% antes), esperado +1', v_purge_rows, v_purge_before;
  end if;

  raise notice 'TESTE 6 PASS (N5): purga em lotes com SKIP LOCKED arquiva+apaga 6000, recente fica, audit.purge 1×';
end $$;

-- ============================================================================
-- TESTE 7 (regressão RLS/C2): A vê os pacientes da clínica A; B vê 0;
-- B com UUID de A negado no match; A recebe o protocolo dela.
-- ============================================================================
set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_count int;
  v_ones vector(768) := (array_fill(1.0, array[768]))::vector(768);
begin
  select count(*) into v_count from public.patients;
  if v_count < 1 then
    raise exception 'TESTE 7 FAIL: usuário A vê % pacientes, esperado >= 1', v_count;
  end if;

  select count(*) into v_count
    from public.match_clinical_protocols('f0000003-0000-4000-8000-0000000000a0', v_ones)
   where protocol_id = 'f0000003-0000-4000-8000-0000000000a9';
  if v_count < 1 then
    raise exception 'TESTE 7 FAIL: membro da clínica A não recebeu o protocolo dela';
  end if;

  raise notice 'TESTE 7 PASS (1/2): usuário A vê os pacientes e o protocolo da clínica A';
end $$;

set local request.jwt.claims to '{"sub":"cbe8b122-dede-4fa4-81fc-4e6b9e940c7d","role":"authenticated"}';

do $$
declare
  v_count int;
  v_ones vector(768) := (array_fill(1.0, array[768]))::vector(768);
begin
  select count(*) into v_count from public.patients;
  if v_count <> 0 then
    raise exception 'TESTE 7 FAIL: usuário B vê % pacientes da clínica A, esperado 0', v_count;
  end if;

  begin
    perform public.match_clinical_protocols('f0000003-0000-4000-8000-0000000000a0', v_ones);
    raise exception 'TESTE 7 FAIL (C2): usuário de outra clínica buscou com UUID alheio sem erro';
  exception when raise_exception then
    if sqlerrm not like '%permissão negada%' then raise; end if;
  end;

  raise notice 'TESTE 7 PASS (2/2): usuário B vê 0 pacientes e é negado com UUID alheio';
end $$;

-- ----------------------------------------------------------------------------
-- FIM: desfaz tudo. Se chegou aqui sem exceção, TODOS os testes
-- PASSARAM.
-- ----------------------------------------------------------------------------
rollback;

-- ============================================================================
-- Fim de 014_test_delta013.sql — 7 testes (1–7), todos com ROLLBACK.
-- ============================================================================
