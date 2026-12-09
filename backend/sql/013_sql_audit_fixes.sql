-- ============================================================================
-- DermaVoice 3D/4D — Auditoria SQL (06/12/2026): delta 013
-- Arquivo: backend/sql/013_sql_audit_fixes.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Ordem de execução: 001 → 003 → embed_seed.py → 002 → 004 → 005 → 006
--   → 007 → 008 → 009 → 010 → 011 → 012 → 013 → 014. Pré-requisito:
--   001–012 já aplicados (o banco ao vivo está nesse estado desde
--   05/12/2026).
-- Idempotente: CREATE OR REPLACE + DROP TRIGGER IF EXISTS + REVOKE/GRANT
--   repetíveis; pode ser rodado mais de uma vez sem erro.
--   ATENÇÃO (lição do 007/009): o REVOKE de uma função vem DEPOIS da
--   criação dela. As funções recriadas aqui JÁ existem, mas o REVOKE
--   continua depois do CREATE OR REPLACE, no mesmo padrão.
--   ATENÇÃO 2 — NÃO re-rodar 005, 007 ou 009 depois deste delta:
--   o 005 recria purge_audit_logs() na versão COM BUG (coluna
--   `details` inexistente — 42703 na 1ª execução, B10 do 011); o 007
--   recria match SEM piso/teto/guarda de vetor zero (F8), anonymize
--   SEM a flag do trigger (S4 — anonimizar passa a falhar), o trigger
--   de sessão SÓ para INSERT (F7 — UPDATE sem guarda) e a RPC de
--   clínica SEM trava consultiva (S3); o 009 recria a purga SEM lotes
--   (B3). O 013 é a versão canônica das funções que ele toca.
--
-- POR QUE EXISTE: auditoria nova da frente SQL/BANCO (06/12/2026) sobre
-- 001–012. Achados NOVOS (nada aqui estava em AGENTS.md/README.md/
-- sql/README.md como corrigido, decidido ou débito):
--
--   N1 (MÉDIA-BAIXA, fail-closed) — a guarda do match E do anonymize
--        usa `auth.role() <> 'service_role'`: com papel NULL a
--        comparação é NULL e a guarda é PULADA (o `IF` não dispara).
--        O endurecimento estava anotado só para o match (AGENTS.md);
--        o anonymize_patient() tem o MESMO padrão nas 3 cópias
--        (004:144, 007:88, 009:402) e também pula as checagens de
--        pertinência+papel com papel NULL. Ao vivo o PostgREST sempre
--        tem papel (anon/authenticated/service_role) — não é
--        vulnerabilidade ao vivo, e sim coerência fail-closed: uma
--        sessão sem JWT (SQL Editor, script direto) não pode
--        anonimizar qualquer paciente nem buscar com UUID alheio.
--        Correção §1/§2: `is distinct from 'service_role'` nos dois.
--   N2 (MÉDIA, coerência multi-tenant) — clinical_protocols UPDATE
--        permite trocar clinic_id: a política só checa o PAPEL na
--        clínica antiga (USING) e na nova (WITH CHECK). Um membro de
--        DUAS clínicas (professional nas duas) move o protocolo de A
--        para B — roubo de protocolo entre tenants — e os chunks
--        ficam órfãos (clinic_id A, protocolo B): o match não os
--        retorna para ninguém (filtro exige p.clinic_id = B E
--        c.clinic_id = B) e os membros de A continuam lendo o
--        conteúdo dos chunks por SELECT direto. clinical_protocols
--        era a ÚNICA tabela de tenant sem trava de clinic_id:
--        patients (guarda S4), sessions (check_session_patient_active)
--        e clinic_members (guarda S1) já travam. O mesmo vale para
--        consent_documents com session_id NULL (a coerência só checa
--        quando há sessão) e para protocol_chunks quando protocol_id
--        E clinic_id mudam juntos (a coerência compara só os
--        clinic_ids novos). Correção §4: trigger travando clinic_id
--        para authenticated nas 3 tabelas (service_role isento, como
--        nas demais — o backend nunca muda clinic_id: ProtocolUpdate
--        não tem o campo; ingestão só insere chunks).
--   N3 (MÉDIA, corrida sem trava) — o invariante de último owner
--        (trg_clinic_members_guard, 009) conta owners SEM trava:
--        dois DELETEs/UPDATEs concorrentes de dois owners veem 1
--        outro owner cada um, passam os dois e a clínica fica com
--        ZERO owners (ninguém mais gerencia membros nem apaga a
--        clínica; só SQL Editor/service_role recupera). A quota de
--        clínicas já usa trava consultiva; o último owner, não.
--        Correção §3: pg_advisory_xact_lock por clínica antes da
--        contagem (só no ramo DELETE/demote de owner).
--   N4 (BAIXA, flag transacional) — anonymize_patient() liga a flag
--        dermavoice.allow_patient_identity_update e NUNCA a desliga:
--        ela vive até o fim da transação. Numa transação com mais de
--        um statement, um UPDATE direto de deleted_at/cpf_hash/
--        cpf_hash_version/clinic_id DEPOIS de uma anonimização
--        legítima passa pelo trg_patients_guard (a RPC é 1 statement
--        por transação, por isso nunca mordeu ao vivo). Correção §2:
--        reset da flag para 'false' logo após o UPDATE.
--   N5 (BAIXA, corrida sem trava) — purge_audit_logs() em lotes
--        (011 §5) não trava o lote: duas purgas simultâneas leem o
--        MESMO lote, arquivam as mesmas linhas 2× e uma delas
--        apaga 0 (ou aborta com 23505, se o arquivo tiver índice
--        único em id). Correção §5: FOR UPDATE SKIP LOCKED no
--        SELECT do lote — cada purga pega só linhas não travadas.
--
-- O QUE NÃO MUDA (decisão do arquiteto — ver relatório da auditoria):
-- - C2 fail-closed mantido (raise, sem "retornar só os globais").
-- - DELETE de clínica em cascata apaga pacientes fisicamente
--   (residual de S2): bloquear o DELETE com pacientes exigiria
--   anonimização em massa sem endpoint — decisão pendente.
-- - HNSW continua sem ser usado pelo planner (B8, Partes 3/4).
-- ============================================================================

-- ----------------------------------------------------------------------------
-- §1 — match_clinical_protocols(): guarda fail-closed com papel NULL.
--   Idêntica à versão canônica do 011 §4 (CTE base com distância 1×,
--   piso 0,70, teto 50, rejeição de vetor zero/nulo, guarda C2),
--   exceto o operador: `auth.role() is distinct from 'service_role'`.
--   Com papel NULL (sessão sem JWT), `<> 'service_role'` é NULL e a
--   guarda era pulada — a busca com UUID alheio rodava. Agora papel
--   NULL é tratado como "não é service_role": sem pertinência, raise.
-- ----------------------------------------------------------------------------
create or replace function public.match_clinical_protocols(
  p_clinic_id uuid,
  p_query_embedding vector(768),
  p_area text default null,
  p_match_threshold float default 0.70,
  p_match_count int default 5
)
returns table (
  protocol_id uuid,
  chunk_id uuid,
  title text,
  source_ref text,
  content text,
  similarity float
)
language plpgsql
stable
security definer
set search_path = public, extensions, pg_temp
as $$
begin
  -- N1: IS DISTINCT FROM trata papel NULL como diferente de
  -- 'service_role' (antes, NULL <> ... era NULL e a guarda pulava).
  if p_clinic_id is not null
     and auth.role() is distinct from 'service_role'
     and not public.is_clinic_member(p_clinic_id) then
    raise exception 'permissão negada';
  end if;

  p_match_threshold := greatest(coalesce(p_match_threshold, 0.70), 0.70);
  p_match_count := least(greatest(coalesce(p_match_count, 5), 1), 50);

  if p_query_embedding is null
     or (p_query_embedding <#> p_query_embedding) = 0 then
    raise exception 'embedding de consulta inválido';
  end if;

  return query
  with base as (
    select
      p.id as protocol_id,
      c.id as chunk_id,
      p.title as title,
      p.source_ref as source_ref,
      c.content as content,
      (c.embedding <=> p_query_embedding) as dist
    from public.clinical_protocols p
    join public.protocol_chunks c on c.protocol_id = p.id
    where c.embedding is not null
      and (p.clinic_id is null or p.clinic_id = p_clinic_id)
      and (c.clinic_id is null or c.clinic_id = p_clinic_id)
      and (p_area is null or p.area = p_area)
  ),
  ranked as (
    select
      b.protocol_id as protocol_id,
      b.chunk_id as chunk_id,
      b.title as title,
      b.source_ref as source_ref,
      b.content as content,
      (1 - b.dist)::float as similarity,
      row_number() over (
        partition by b.protocol_id
        order by b.dist asc
      ) as rn
    from base b
    where (1 - b.dist) >= p_match_threshold
  )
  select r.protocol_id, r.chunk_id, r.title, r.source_ref, r.content, r.similarity
  from ranked r
  where r.rn <= 2
  order by r.similarity desc
  limit p_match_count;
end;
$$;

revoke execute on function public.match_clinical_protocols(uuid, vector, text, float, int) from anon, authenticated, service_role, public;
grant execute on function public.match_clinical_protocols(uuid, vector, text, float, int) to authenticated, service_role;

-- ----------------------------------------------------------------------------
-- §2 — anonymize_patient(): guarda fail-closed (N1) + reset da flag (N4).
--   Idêntica à versão do 009, exceto: (a) o bypass de service_role usa
--   `is distinct from` — com papel NULL as checagens de pertinência
--   +papel passam a rodar (antes, NULL <> ... era NULL e o IF não
--   disparava, então qualquer sessão sem JWT anonimizava qualquer
--   paciente); (b) a flag dermavoice.allow_patient_identity_update é
--   resetada para 'false' logo após o UPDATE — antes ela vivia até o
--   fim da transação e um UPDATE direto de identidade no mesmo
--   statement seguinte passava pelo trg_patients_guard.
-- ----------------------------------------------------------------------------
create or replace function public.anonymize_patient(p_patient_id uuid)
returns boolean
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_clinic_id public.patients.clinic_id%type;
  v_deleted_at public.patients.deleted_at%type;
  v_updated int;
begin
  if p_patient_id is null then
    raise exception 'paciente não encontrado: id nulo';
  end if;

  select p.clinic_id, p.deleted_at
    into v_clinic_id, v_deleted_at
    from public.patients p
   where p.id = p_patient_id;

  if not found then
    raise exception 'paciente não encontrado: %', p_patient_id;
  end if;

  -- N1: IS DISTINCT FROM — papel NULL não pula as checagens.
  if auth.role() is distinct from 'service_role' then
    if not public.is_clinic_member(v_clinic_id) then
      raise exception 'permissão negada';
    end if;

    if public.clinic_role(v_clinic_id) not in ('owner', 'admin') then
      raise exception 'permissão negada: anonimização de paciente requer papel owner ou admin';
    end if;
  end if;

  perform set_config('dermavoice.allow_patient_identity_update', 'true', true);

  update public.patients
     set deleted_at = now(),
         full_name = 'ANONIMIZADO',
         cpf_hash = null,
         cpf_hash_version = 1,
         birth_date = null,
         lgpd_consent_at = null
   where id = p_patient_id
     and deleted_at is null;

  -- O nº de linhas do UPDATE tem que ser lido ANTES do reset: o
  -- PERFORM do set_config sobrescreve a variável FOUND do plpgsql
  -- (todo SELECT/PERFORM a redefine) e o teste de idempotência
  -- abaixo leria o FOUND do set_config (sempre true), não do UPDATE.
  get diagnostics v_updated = row_count;

  -- N4: a flag morre AQUI, não no fim da transação — um UPDATE direto
  -- de identidade no mesmo statement seguinte volta a ser barrado
  -- pelo trg_patients_guard. (Se o UPDATE acima levantasse erro, a
  -- transação aborta e a flag morre com ela do mesmo jeito.)
  perform set_config('dermavoice.allow_patient_identity_update', 'false', true);

  if v_updated = 0 then
    return false;
  end if;

  return true;
end;
$$;

revoke execute on function public.anonymize_patient(uuid) from anon, authenticated, service_role, public;
grant execute on function public.anonymize_patient(uuid) to authenticated, service_role;

-- ----------------------------------------------------------------------------
-- §3 — trg_clinic_members_guard(): trava o invariante de último owner (N3).
--   Idêntica à versão do 009, exceto a trava consultiva por clínica
--   antes da contagem de owners no ramo DELETE/demote de owner. Sem
--   ela, dois DELETEs concorrentes de dois owners veem 1 outro owner
--   cada um e a clínica fica com zero owners. A trava é
--   pg_advisory_xact_lock (liberada no fim da transação) e só é
--   tomada quando um owner está sendo removido/rebaixado — INSERT e
--   DELETE de não-owner não pagam contenção. O early return de
--   DELETE em cascata (clínica já apagada) continua antes da trava.
-- ----------------------------------------------------------------------------
create or replace function public.trg_clinic_members_guard()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_owners int;
begin
  -- Sessão sem usuário real (SQL Editor como postgres, seed, script
  -- admin): auth.role() é NULL e `<> 'authenticated'` dá NULL (não
  -- retorna) — a guarda barraria até o fixture do 010. IS DISTINCT
  -- FROM trata NULL como diferente; uid NULL também retorna cedo.
  if auth.role() is distinct from 'authenticated' or auth.uid() is null then
    return coalesce(new, old);
  end if;

  -- DELETE em cascata da clínica: quando a clínica é apagada, os
  -- membros somem junto — a guarda de "último owner" não se aplica
  -- (a linha da clínica já não existe quando o cascade dispara; o
  -- DELETE direto de membro sempre encontra a clínica viva).
  if tg_op = 'DELETE'
     and not exists (select 1 from public.clinics where id = old.clinic_id) then
    return old;
  end if;

  if tg_op = 'INSERT' then
    if new.role = 'owner'
       and not public.is_clinic_creator(new.clinic_id)
       and public.clinic_role(new.clinic_id) is distinct from 'owner' then
      -- Negação de autorização: mesmo código de erro de uma política
      -- RLS (42501), para o cliente tratar como negação de acesso.
      raise exception 'só owner pode criar outro owner' using errcode = 'insufficient_privilege';
    end if;
    return new;
  end if;

  -- UPDATE / DELETE
  if tg_op = 'UPDATE' then
    if new.user_id is distinct from old.user_id
       or new.clinic_id is distinct from old.clinic_id then
      raise exception 'user_id/clinic_id de membro não podem ser alterados' using errcode = 'insufficient_privilege';
    end if;
    if new.role is distinct from old.role
       and public.clinic_role(old.clinic_id) is distinct from 'owner' then
      raise exception 'só owner pode alterar papel de membro' using errcode = 'insufficient_privilege';
    end if;
  end if;

  if (tg_op = 'DELETE' and old.role = 'owner')
     or (tg_op = 'UPDATE' and old.role = 'owner'
         and new.role is distinct from 'owner') then
    -- N3: serializa remoções/rebaixamentos de owner da MESMA clínica.
    -- Sem a trava, duas remoções simultâneas contam 1 outro owner
    -- cada uma (a outra ainda não commitou) e zeram os owners.
    perform pg_advisory_xact_lock(
      hashtext('dermavoice-clinic-members:' || old.clinic_id::text)::bigint
    );
    select count(*) into v_owners
      from public.clinic_members
     where clinic_id = old.clinic_id
       and role = 'owner'
       and id <> old.id;
    if v_owners < 1 then
      raise exception 'a clínica precisa manter ao menos 1 owner';
    end if;
  end if;

  return coalesce(new, old);
end;
$$;

drop trigger if exists trg_clinic_members_guard on public.clinic_members;
create trigger trg_clinic_members_guard
  before insert or update or delete on public.clinic_members
  for each row execute function public.trg_clinic_members_guard();

revoke execute on function public.trg_clinic_members_guard() from anon, authenticated, service_role, public;

-- ----------------------------------------------------------------------------
-- §4 — clinic_id imutável em protocolos, chunks e consentimentos (N2).
--   Mesma regra que já vale para patients (guarda S4), sessions
--   (check_session_patient_active) e clinic_members (guarda S1):
--   authenticated NÃO muda clinic_id; service_role (backend/SQL
--   Editor) continua podendo. Sem isso, um membro de duas clínicas
--   movia o protocolo de A para B (a política RLS só checa o papel
--   nas duas pontas) e órfão de chunks. O backend nunca muda
--   clinic_id (ProtocolUpdate não tem o campo; a ingestão só insere
--   chunks novos), então nada legítimo é barrado. UPDATE de título/
--   conteúdo/embedding/storage_path continua livre.
--   Ordem dos triggers BEFORE UPDATE (alfabética): a coerência
--   (009/011) roda antes e barra o vínculo cruzado com a mensagem
--   dela; este trigger barra o resto com a mensagem própria.
-- ----------------------------------------------------------------------------
create or replace function public.trg_clinical_protocols_no_clinic_change()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
  if tg_op = 'UPDATE' and auth.role() = 'authenticated'
     and new.clinic_id is distinct from old.clinic_id then
    raise exception 'clinic_id de protocolo não pode ser alterado';
  end if;
  return new;
end;
$$;

drop trigger if exists trg_clinical_protocols_no_clinic_change on public.clinical_protocols;
create trigger trg_clinical_protocols_no_clinic_change
  before update on public.clinical_protocols
  for each row execute function public.trg_clinical_protocols_no_clinic_change();

revoke execute on function public.trg_clinical_protocols_no_clinic_change() from anon, authenticated, service_role, public;

create or replace function public.trg_protocol_chunks_no_clinic_change()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
  if tg_op = 'UPDATE' and auth.role() = 'authenticated'
     and new.clinic_id is distinct from old.clinic_id then
    raise exception 'clinic_id de chunk não pode ser alterado';
  end if;
  return new;
end;
$$;

drop trigger if exists trg_protocol_chunks_no_clinic_change on public.protocol_chunks;
create trigger trg_protocol_chunks_no_clinic_change
  before update on public.protocol_chunks
  for each row execute function public.trg_protocol_chunks_no_clinic_change();

revoke execute on function public.trg_protocol_chunks_no_clinic_change() from anon, authenticated, service_role, public;

create or replace function public.trg_consent_documents_no_clinic_change()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
  if tg_op = 'UPDATE' and auth.role() = 'authenticated'
     and new.clinic_id is distinct from old.clinic_id then
    raise exception 'clinic_id de consentimento não pode ser alterado';
  end if;
  return new;
end;
$$;

drop trigger if exists trg_consent_documents_no_clinic_change on public.consent_documents;
create trigger trg_consent_documents_no_clinic_change
  before update on public.consent_documents
  for each row execute function public.trg_consent_documents_no_clinic_change();

revoke execute on function public.trg_consent_documents_no_clinic_change() from anon, authenticated, service_role, public;

-- ----------------------------------------------------------------------------
-- §5 — purge_audit_logs(): lote com SKIP LOCKED (N5).
--   Idêntica à versão canônica do 011 §5 (lotes de 5.000, arquivo
--   antes de apagar, audit.purge 1×, guardas NULL/negativo), exceto o
--   SELECT do lote com FOR UPDATE SKIP LOCKED. Sem ele, duas purgas
--   simultâneas leem o mesmo lote e arquivam as mesmas linhas 2×
--   (ou uma aborta com 23505). Com ele, cada purga trava só o lote
--   que vai processar e a outra pula para as próximas linhas.
-- ----------------------------------------------------------------------------
create or replace function public.purge_audit_logs(p_retention_days int default 180)
returns int
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_deleted int := 0;
  v_batch int := 0;
  v_batch_size int := 5000;
  v_cutoff timestamptz;
begin
  if p_retention_days is null then
    raise exception 'p_retention_days não pode ser nulo (padrão: 180 dias)';
  end if;

  if p_retention_days < 0 then
    raise exception 'p_retention_days deve ser maior ou igual a 0, recebido %', p_retention_days;
  end if;

  v_cutoff := now() - make_interval(days => p_retention_days);

  loop
    with batch as (
      select id
        from public.audit_logs
       where created_at < v_cutoff
       order by created_at
       limit v_batch_size
       for update skip locked
    ),
    ins as (
      insert into public.audit_logs_archive
      select a.*, now()
        from public.audit_logs a
       where a.id in (select id from batch)
      returning id
    ),
    del as (
      delete from public.audit_logs
       where id in (select id from ins)
      returning id
    )
    select count(*) into v_batch from del;

    exit when v_batch = 0;
    v_deleted := v_deleted + v_batch;
  end loop;

  if v_deleted > 0 then
    insert into public.audit_logs (clinic_id, user_id, action, resource_type, resource_id)
    values (null, null, 'audit.purge', 'audit_logs', null);
  end if;

  return v_deleted;
end;
$$;

revoke execute on function public.purge_audit_logs(int) from anon, authenticated, service_role, public;
grant execute on function public.purge_audit_logs(int) to service_role;

-- ============================================================================
-- Verificação (depois de rodar este delta):
--   1. Rodar backend/sql/014_test_delta013.sql (ROLLBACK no fim):
--      cobre N1 (papel NULL no match e no anonymize), N2 (clinic_id
--      imutável em protocolos/chunks/consentimentos), N3 (trava de
--      último owner — o teste de concorrência real usa 2 sessões,
--      ver o arquivo), N4 (flag resetada após anonimizar) e N5
--      (purga com SKIP LOCKED — concorrência real em 2 sessões).
--   2. Re-rodar 002 (9/9), 008 (13/13), 010 (19/19) e 012 (8/8).
-- Fim de 013_sql_audit_fixes.sql
-- ============================================================================
