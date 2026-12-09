-- ============================================================================
-- DermaVoice 3D/4D — Revisão de segurança (05/12/2026, 2ª rodada): delta
-- Arquivo: backend/sql/009_security_fixes_2.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Ordem de execução: 001 → 003 → embed_seed.py → 002 → 004 → 005 → 006
--   → 007 → 008 → 009 → 010. Pré-requisito: 001–008 já aplicados no
--   projeto (o banco ao vivo está nesse estado desde 05/12/2026).
--   Correção 05/12/2026 (ao vivo): a guarda de clinic_members usava
--   `auth.role() <> 'authenticated'` — com sessão sem JWT o role é
--   NULL, `NULL <> ...` é NULL e a guarda NÃO retornava cedo,
--   barrando até insert de fixture/seed como owner (o 010 falhou
--   com 42501). Trocado por `IS DISTINCT FROM` + `auth.uid() IS NULL`.
-- Idempotente: CREATE OR REPLACE + DROP POLICY/TRIGGER IF EXISTS +
--   GRANT/REVOKE repetíveis; pode ser rodado mais de uma vez sem erro.
--   ATENÇÃO (lição do 007): o REVOKE de uma função NOVA vem DEPOIS da
--   criação dela — revogar antes dá ERROR 42883 e aborta o script no
--   SQL Editor. Se o arquivo inteiro falhar, aplique em partes (cada
--   seção é independente) e re-rode as partes restantes.
--
-- POR QUE EXISTE: a revisão de segurança de 05/12/2026 auditou TODO o
-- sistema (backend, frontend, banco, Storage, scripts) e encontrou
-- 5 problemas ALTOS que quebram, por caminho DIRETO ao PostgREST,
-- garantias que as revisões v1.6/v1.7 consideravam fechadas — nenhum
-- deles passa pela API FastAPI nem pela UI:
--   S1 — admin promove a si mesmo (ou qualquer um) a owner via UPDATE/
--        INSERT direto em clinic_members (a política só checa o papel
--        de quem chama, não o papel inserido/alterado).
--   S2 — DELETE de clínica (owner, via REST direto) apaga fisicamente
--        pacientes + sessões + TODA a audit_logs (CASCADE) — burla A1
--        (nunca DELETE físico de paciente) e destrói a evidência.
--   S3 — quota de 5 clínicas só existe na RPC; clinics_insert com
--        WITH CHECK (true) permite criar clínicas ilimitadas via REST
--        direto, e created_by pode ser FORJADO (quota-DoS contra a
--        vítima: 5 clínicas com created_by dela travam o backend dela
--        com 409 para sempre).
--   S4 — professional anonimiza paciente por UPDATE direto em patients
--        (seta deleted_at + cpf_hash NULL) — burla a restrição
--        owner/admin do anonymize_patient e não gera auditoria.
--   S5 — re-rodar o 001 reabre purge_audit_logs e
--        create_clinic_with_owner para authenticated (GRANT genérico
--        da seção 7b do 001; o §11 não os revoga).
-- Além dos ALTOS, o delta aplica: F6 (created_by imutável), F7
-- (M3/M4 também no UPDATE de sessão + coerência clinic_id × FK em
-- chunks/consent), F8 (piso 0,70 e teto 50 DENTRO de
-- match_clinical_protocols + rejeição de vetor zero), F9 (Storage:
-- limite 50 MB, só PDF, INSERT só owner/admin/professional, limpeza
-- de objetos ao apagar a clínica), F10 (purga arquiva + se registra).
--
-- ESPELHAMENTO NOS ARQUIVOS-FONTE (como no 007): as mudanças em
-- FUNÇÕES JÁ EXISTENTES estão espelhadas em 001/004/005/006 (match
-- com piso/teto, check_session_patient_active estendido, set_config
-- no anonymize_patient, purge com arquivo, trava na RPC de clínica,
-- remoção do GRANT genérico da seção 7b do 001). Os objetos NOVOS
-- (triggers de guarda, tabela de arquivo, política de Storage)
-- vivem SÓ neste delta — uma instalação limpa DEVE rodar o 009
-- depois do 008 (ver backend/sql/README.md).
-- ============================================================================

-- ----------------------------------------------------------------------------
-- S5 — re-aplicar os EXECUTEs (autocura caso o 001 seja re-rodado).
-- O GRANT genérico da seção 7b do 001 ("all functions ... to
-- authenticated, service_role") reabre purge_audit_logs e
-- create_clinic_with_owner para qualquer usuário logado se o 001
-- for re-rodado depois do 007. Este bloco fecha tudo de novo — e o
-- 001-fonte teve a linha genérica REMOVIDA (ver 001 §7b). O REVOKE
-- lista os papéis explícitos: `revoke ... from public` sozinho NÃO
-- remove concessão direta a anon/authenticated (C2).
-- ----------------------------------------------------------------------------
revoke execute on function public.set_updated_at() from anon, authenticated, service_role, public;
revoke execute on function public.set_clinic_created_by() from anon, authenticated, service_role, public;
revoke execute on function public.check_session_patient_active() from anon, authenticated, service_role, public;

revoke execute on function public.is_clinic_member(uuid) from anon, authenticated, service_role, public;
grant execute on function public.is_clinic_member(uuid) to authenticated, service_role;

revoke execute on function public.clinic_role(uuid) from anon, authenticated, service_role, public;
grant execute on function public.clinic_role(uuid) to authenticated, service_role;

revoke execute on function public.is_clinic_creator(uuid) from anon, authenticated, service_role, public;
grant execute on function public.is_clinic_creator(uuid) to authenticated, service_role;

revoke execute on function public.storage_clinic_id(text) from anon, authenticated, service_role, public;
grant execute on function public.storage_clinic_id(text) to authenticated, service_role;

revoke execute on function public.match_clinical_protocols(uuid, vector, text, float, int) from anon, authenticated, service_role, public;
grant execute on function public.match_clinical_protocols(uuid, vector, text, float, int) to authenticated, service_role;

revoke execute on function public.anonymize_patient(uuid) from anon, authenticated, service_role, public;
grant execute on function public.anonymize_patient(uuid) to authenticated, service_role;

revoke execute on function public.purge_audit_logs(int) from anon, authenticated, service_role, public;
grant execute on function public.purge_audit_logs(int) to service_role;

revoke execute on function public.create_clinic_with_owner(uuid, text, text, text, text) from anon, authenticated, service_role, public;
grant execute on function public.create_clinic_with_owner(uuid, text, text, text, text) to service_role;


-- ----------------------------------------------------------------------------
-- S3 — trigger de guarda em clinics: criador forçado + quota atômica.
--   * INSERT direto por authenticated: NEW.created_by é SEMPRE o
--     usuário logado — created_by fornecido é ignorado (antes, um
--     usuário criava clínicas com created_by da vítima e travava a
--     quota dela com 409).
--   * Quota de 5 clínicas por criador com pg_advisory_xact_lock por
--     criador: duas criações simultâneas do mesmo usuário se
--     serializam — sem a trava, as duas contagens viam < 5 e a quota
--     era furada por corrida. A mesma trava foi adicionada dentro de
--     create_clinic_with_owner (abaixo).
--   * A trava e a contagem valem também para a RPC (service_role):
--     o INSERT da RPC dispara este trigger; a trava é reentrante na
--     mesma transação.
--   * Ordem dos triggers BEFORE INSERT em clinics: trg_clinics_created_by
--     (alfabeticamente antes) preenche created_by; este roda depois.
-- ----------------------------------------------------------------------------
create or replace function public.trg_clinics_guard()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
  if auth.role() = 'authenticated' then
    -- Ignora created_by fornecido: o criador é sempre quem chama.
    new.created_by := auth.uid();
  end if;

  if new.created_by is not null then
    -- Trava por criador (chave derivada do UUID; colisão de hash só
    -- causaria contenção espúria, nunca liberação indevida).
    perform pg_advisory_xact_lock(
      hashtext('dermavoice-clinic-quota:' || new.created_by::text)::bigint
    );
    if (select count(*) from public.clinics where created_by = new.created_by) >= 5 then
      raise exception 'limite de clínicas atingido';
    end if;
  end if;

  return new;
end;
$$;

drop trigger if exists trg_clinics_guard on public.clinics;
create trigger trg_clinics_guard
  before insert on public.clinics
  for each row execute function public.trg_clinics_guard();

-- O REVOKE vem DEPOIS da criação (a função é nova neste delta).
revoke execute on function public.trg_clinics_guard() from anon, authenticated, service_role, public;


-- ----------------------------------------------------------------------------
-- S3 (RPC) — create_clinic_with_owner(): mesma trava da quota.
-- Recriada idêntica à versão do 007, só com o pg_advisory_xact_lock
-- antes da contagem. Sem ela, duas RPCs simultâneas do mesmo usuário
-- viam < 5 e criavam a 6ª clínica.
-- ----------------------------------------------------------------------------
create or replace function public.create_clinic_with_owner(
  p_user_id uuid,
  p_name text,
  p_cnpj text default null,
  p_cro_responsavel text default null,
  p_specialty_mode text default 'both'
)
returns public.clinics
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_clinic public.clinics;
begin
  if p_user_id is null then
    raise exception 'p_user_id é obrigatório';
  end if;

  if p_name is null or btrim(p_name) = '' then
    raise exception 'p_name é obrigatório';
  end if;

  if p_specialty_mode not in ('odonto', 'hof', 'both') then
    raise exception 'p_specialty_mode inválido: %', p_specialty_mode;
  end if;

  -- Trava por usuário (revisão de segurança 05/12/2026): serializa
  -- criações simultâneas do mesmo usuário; o trigger
  -- trg_clinics_guard retoma a mesma trava no INSERT (reentrante).
  perform pg_advisory_xact_lock(
    hashtext('dermavoice-clinic-quota:' || p_user_id::text)::bigint
  );

  -- M8 (revisão cirúrgica 05/12/2026): quota de 5 clínicas por
  -- usuário. O backend traduz este erro para HTTP 409.
  if (select count(*) from public.clinics where created_by = p_user_id) >= 5 then
    raise exception 'limite de clínicas atingido';
  end if;

  insert into public.clinics (name, cnpj, cro_responsavel, specialty_mode, created_by)
  values (btrim(p_name), nullif(btrim(coalesce(p_cnpj, '')), ''), nullif(btrim(coalesce(p_cro_responsavel, '')), ''), p_specialty_mode, p_user_id)
  returning * into v_clinic;

  insert into public.clinic_members (clinic_id, user_id, role)
  values (v_clinic.id, p_user_id, 'owner');

  return v_clinic;
end;
$$;

revoke execute on function public.create_clinic_with_owner(uuid, text, text, text, text) from anon, authenticated, service_role, public;
grant execute on function public.create_clinic_with_owner(uuid, text, text, text, text) to service_role;


-- ----------------------------------------------------------------------------
-- F6 — created_by imutável: owner/admin não pode reescrever o criador
-- da clínica (antes, mudar created_by para um terceiro fazia ele
-- satisfazer is_clinic_creator() e se inserir owner; também poluía
-- a contagem de quota da vítima). O backend nunca atualiza esse campo.
-- ----------------------------------------------------------------------------
create or replace function public.trg_clinics_no_created_by_change()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
  if auth.role() = 'authenticated'
     and new.created_by is distinct from old.created_by then
    raise exception 'created_by não pode ser alterado';
  end if;
  return new;
end;
$$;

drop trigger if exists trg_clinics_no_created_by_change on public.clinics;
create trigger trg_clinics_no_created_by_change
  before update on public.clinics
  for each row execute function public.trg_clinics_no_created_by_change();

revoke execute on function public.trg_clinics_no_created_by_change() from anon, authenticated, service_role, public;


-- ----------------------------------------------------------------------------
-- S1 + F11 — trigger de guarda em clinic_members.
--   * INSERT com role='owner': só o criador (bootstrap) ou um owner
--     existente pode criar outro owner. Admin NÃO cria owner — antes,
--     um admin se promovia (ou promovia um cúmplice) sozinho, e a
--     matriz separava admin de owner justamente por isso.
--   * UPDATE: user_id/clinic_id são imutáveis; só owner altera papel.
--   * UPDATE/DELETE: remover ou rebaixar um owner só é permitido se
--     restar ao menos 1 outro owner na clínica (sem isso, a clínica
--     ficava órfã de owner — ninguém mais gerencia membros nem apaga
--     a clínica — e um admin podia rebaixar o único owner e assumir).
--   * service_role (backend/RPC) não passa por estas travas: o
--     backend não gerencia membros pela API, e a RPC de criação
--     insere o owner como service_role.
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
-- S4 — trigger de guarda em patients: identidade protegida.
--   * UPDATE direto por authenticated NÃO pode mudar deleted_at,
--     cpf_hash, cpf_hash_version nem clinic_id. Antes, um professional
--     (que o 004 proíbe explicitamente de anonimizar) executava a
--     anonimização de fato — deleted_at + cpf_hash NULL — sem ser
--     owner/admin e SEM audit_logs.
--   * A ÚNICA exceção é o próprio anonymize_patient(): antes do seu
--     UPDATE ele liga a flag transaction-local
--     dermavoice.allow_patient_identity_update (set_config ... true);
--     a flag morre com a transação, e nenhum usuário authenticated
--     consegue ligá-la (o PostgREST não expõe SQL arbitrário).
--   * UPDATE de full_name/birth_date/lgpd_consent_at continua livre
--     para owner/admin/professional (política RLS inalterada); o
--     backend (service_role) não passa por esta trava.
-- ----------------------------------------------------------------------------
create or replace function public.trg_patients_guard()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
  if auth.role() = 'authenticated'
     and current_setting('dermavoice.allow_patient_identity_update', true) is distinct from 'true'
     and (new.deleted_at is distinct from old.deleted_at
       or new.cpf_hash is distinct from old.cpf_hash
       or new.cpf_hash_version is distinct from old.cpf_hash_version
       or new.clinic_id is distinct from old.clinic_id) then
    raise exception 'alteração de identidade/clínica de paciente só via anonimização';
  end if;
  return new;
end;
$$;

drop trigger if exists trg_patients_guard on public.patients;
create trigger trg_patients_guard
  before update on public.patients
  for each row execute function public.trg_patients_guard();

revoke execute on function public.trg_patients_guard() from anon, authenticated, service_role, public;


-- ----------------------------------------------------------------------------
-- S4 (continuação) — anonymize_patient(): liga a flag antes do UPDATE.
-- Recriada idêntica à versão do 007, só com o set_config antes do
-- UPDATE idempotente. Sem a flag, o trigger trg_patients_guard acima
-- barraria a própria anonimização legítima.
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

  if auth.role() <> 'service_role' then
    if not public.is_clinic_member(v_clinic_id) then
      raise exception 'permissão negada';
    end if;

    if public.clinic_role(v_clinic_id) not in ('owner', 'admin') then
      raise exception 'permissão negada: anonimização de paciente requer papel owner ou admin';
    end if;
  end if;

  -- Autoriza o trigger trg_patients_guard para ESTE update, só nesta
  -- transação (set_config local morre no fim da transação).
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

  if not found then
    return false;
  end if;

  return true;
end;
$$;

revoke execute on function public.anonymize_patient(uuid) from anon, authenticated, service_role, public;
grant execute on function public.anonymize_patient(uuid) to authenticated, service_role;


-- ----------------------------------------------------------------------------
-- F7 — check_session_patient_active(): M3/M4 também no UPDATE + coerência.
--   * UPDATE por authenticated NÃO pode trocar professional_id,
--     patient_id nem clinic_id (antes, o M4 só valia no INSERT: um
--     professional editava sessão alheia e trocava a autoria).
--   * SELECT ... FOR UPDATE na linha do paciente: fecha a corrida
--     entre anonimização e criação de sessão (TOCTOU) — a sessão
--     espera a anonimização terminar antes de decidir.
--   * Coerência inter-tenant: a sessão só pode apontar para paciente
--     DA MESMA clínica (antes, bastava conhecer o UUID de um paciente
--     de outra clínica para vinculá-lo).
--   * O trigger passa a ser BEFORE INSERT OR UPDATE (antes, só INSERT).
--     Nuance: a checagem do paciente só roda quando o vínculo é criado
--     ou muda (INSERT, ou UPDATE trocando patient_id/clinic_id) — um
--     UPDATE de notes/mode numa sessão cujo paciente foi anonimizado
--     DEPOIS da criação não é barrado (a sessão é preservada).
-- ----------------------------------------------------------------------------
create or replace function public.check_session_patient_active()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_deleted_at timestamptz;
  v_clinic_id uuid;
begin
  if tg_op = 'UPDATE' and auth.role() = 'authenticated'
     and (new.professional_id is distinct from old.professional_id
       or new.patient_id is distinct from old.patient_id
       or new.clinic_id is distinct from old.clinic_id) then
    raise exception 'professional_id/patient_id/clinic_id da sessão não podem ser alterados';
  end if;

  -- A checagem do paciente só vale quando o vínculo é criado ou muda:
  -- INSERT sempre; UPDATE só se patient_id/clinic_id mudaram. Um UPDATE
  -- de notes/mode numa sessão cujo paciente foi anonimizado DEPOIS da
  -- criação não pode ser barrado — a sessão é preservada por desenho
  -- (o histórico clínico continua existindo sem a identidade).
  if tg_op = 'INSERT'
     or (tg_op = 'UPDATE'
         and (new.patient_id is distinct from old.patient_id
              or new.clinic_id is distinct from old.clinic_id)) then
    select deleted_at, clinic_id into v_deleted_at, v_clinic_id
      from public.patients
     where id = new.patient_id
       for update;

    -- Paciente inexistente: v_deleted_at/v_clinic_id ficam NULL e o
    -- INSERT/UPDATE segue — a FK patient_id -> patients(id) barra depois.
    if v_deleted_at is not null then
      raise exception 'paciente anonimizado: não é possível criar sessão';
    end if;

    if v_clinic_id is not null and v_clinic_id is distinct from new.clinic_id then
      raise exception 'paciente pertence a outra clínica';
    end if;
  end if;

  return new;
end;
$$;

drop trigger if exists trg_sessions_patient_active on public.clinical_sessions;
create trigger trg_sessions_patient_active
  before insert or update on public.clinical_sessions
  for each row execute function public.check_session_patient_active();

revoke execute on function public.check_session_patient_active() from anon, authenticated, service_role, public;


-- ----------------------------------------------------------------------------
-- F7 (coerência) — chunks e consentimentos não podem cruzar clínicas.
--   * protocol_chunks.clinic_id tem que ser igual ao clinic_id do
--     protocolo (NULL = global nos dois lados).
--   * consent_documents.session_id, quando preenchido, tem que ser
--     uma sessão DA MESMA clínica.
--   * Valem para qualquer papel (inclusive service_role): a ingestão
--     do backend sempre usa clinic_ids coerentes, então nada legítimo
--     é barrado.
-- ----------------------------------------------------------------------------
create or replace function public.trg_protocol_chunks_coherence()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_clinic_id uuid;
begin
  select clinic_id into v_clinic_id
    from public.clinical_protocols
   where id = new.protocol_id;

  if v_clinic_id is distinct from new.clinic_id then
    raise exception 'chunk pertence a outra clínica';
  end if;
  return new;
end;
$$;

drop trigger if exists trg_protocol_chunks_coherence on public.protocol_chunks;
create trigger trg_protocol_chunks_coherence
  before insert or update on public.protocol_chunks
  for each row execute function public.trg_protocol_chunks_coherence();

revoke execute on function public.trg_protocol_chunks_coherence() from anon, authenticated, service_role, public;

create or replace function public.trg_consent_documents_coherence()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_clinic_id uuid;
begin
  if new.session_id is not null then
    select clinic_id into v_clinic_id
      from public.clinical_sessions
     where id = new.session_id;

    if v_clinic_id is distinct from new.clinic_id then
      raise exception 'sessão pertence a outra clínica';
    end if;
  end if;
  return new;
end;
$$;

drop trigger if exists trg_consent_documents_coherence on public.consent_documents;
create trigger trg_consent_documents_coherence
  before insert or update on public.consent_documents
  for each row execute function public.trg_consent_documents_coherence();

revoke execute on function public.trg_consent_documents_coherence() from anon, authenticated, service_role, public;


-- ----------------------------------------------------------------------------
-- F8 — match_clinical_protocols(): piso e teto DENTRO da função.
--   * O piso 0,70 só existia na API; a RPC direta aceitava threshold 0
--     (dump em massa de todos os protocolos globais + da clínica) e
--     count arbitrário (scan pesado = DoS). Agora: threshold é elevado
--     para 0,70 no mínimo, count é limitado a 1–50.
--   * Vetor zero/nulo: o pgvector retorna NaN na distância cosseno e
--     NaN >= 0,70 é TRUE no Postgres — o filtro de similaridade era
--     burlado. (<#> é o produto interno negativo: zero só para o
--     vetor 0.) A guarda C2 continua intacta — não há vazamento
--     inter-clínica aqui, só exfiltração em massa + DoS.
-- Recriada idêntica à versão do 007, só com as 3 proteções após a
-- guarda de pertinência.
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
  if p_clinic_id is not null
     and auth.role() <> 'service_role'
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
  with ranked as (
    select
      p.id as protocol_id,
      c.id as chunk_id,
      p.title as title,
      p.source_ref as source_ref,
      c.content as content,
      (1 - (c.embedding <=> p_query_embedding))::float as similarity,
      row_number() over (
        partition by p.id
        order by (c.embedding <=> p_query_embedding) asc
      ) as rn
    from public.clinical_protocols p
    join public.protocol_chunks c on c.protocol_id = p.id
    where c.embedding is not null
      and (p.clinic_id is null or p.clinic_id = p_clinic_id)
      and (c.clinic_id is null or c.clinic_id = p_clinic_id)
      and (p_area is null or p.area = p_area)
      and (1 - (c.embedding <=> p_query_embedding)) >= p_match_threshold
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
-- F9 — Storage clinical-docs: limite, tipo e papel no INSERT + limpeza.
--   * Bucket passa a ter limite de 50 MB por arquivo e só PDF (antes,
--     sem limite nem MIME: qualquer tipo/tamanho até encher 1 GB do
--     plano Free). O comentário do 001 já prometia "50 MB, só PDF".
--   * INSERT no Storage passa a exigir owner/admin/professional
--     (antes, qualquer membro, inclusive assistant, subia arquivo —
--     mas assistant não pode criar a linha em consent_documents que
--     o referencia: arquivo órfão + abuso de quota).
--   * DELETE de clínica apaga os objetos do Storage dela (antes, o
--     TCLE assinado sobrevivia à "exclusão" do registro — LGPD — e
--     consumia quota para sempre).
--   * DÉBITO DOCUMENTADO (fica para a Parte 3, quando existir endpoint
--     de consentimento): o 2º segmento do path (session_id) não é
--     validado — pode ser UUID inexistente ou de outra clínica. A
--     política valida só o 1º segmento (clinic_id) via
--     storage_clinic_id().
-- ----------------------------------------------------------------------------
update storage.buckets
   set file_size_limit = 52428800,
       allowed_mime_types = array['application/pdf']
 where id = 'clinical-docs';

drop policy if exists "clinical-docs insert" on storage.objects;
create policy "clinical-docs insert" on storage.objects
  for insert to authenticated
  with check (
    bucket_id = 'clinical-docs'
    and public.clinic_role(public.storage_clinic_id(name)) in ('owner', 'admin', 'professional')
  );

-- REMOVIDO 05/12/2026 (ao vivo): o trigger trg_clinics_cleanup_storage
-- fazia `delete from storage.objects` direto — o Supabase bloqueia
-- isso com storage.protect_delete() ("Direct deletion from storage
-- tables is not allowed. Use the Storage API instead."), então o
-- trigger QUEBRAVA qualquer DELETE de clínica (o 010 TESTE 15 provou:
-- 42501). A limpeza de objetos do Storage na exclusão da clínica só
-- pode ser feita via Storage API (chamada do backend com service_role)
-- — débito para a Parte 3 / endpoint de exclusão de clínica. Arquivos
-- órfãos no bucket são o mal menor até lá; o trigger foi removido do
-- banco ao vivo e deste arquivo.


-- ----------------------------------------------------------------------------
-- S2 + F10 — a auditoria sobrevive à clínica; a purga arquiva e se registra.
--   * audit_logs.clinic_id passa de ON DELETE CASCADE para ON DELETE
--     SET NULL: apagar a clínica NÃO apaga mais a trilha dela. O
--     nome da constraint é descoberto em pg_constraint (o nome
--     padrão é audit_logs_clinic_id_fkey, mas não se assume).
--   * Tabela audit_logs_archive (mesma estrutura + archived_at):
--     a purga MOVE as linhas vencidas para o arquivo antes de apagar.
--     RLS habilitado SEM política: só service_role/SQL Editor leem.
--   * purge_audit_logs() recriada: arquiva, apaga e, se apagou algo,
--     insere uma linha action='audit.purge' (a própria purga deixa
--     rastro; a linha nasce com created_at=now(), fora do corte).
-- ----------------------------------------------------------------------------
do $$
declare
  v_conname text;
begin
  select c.conname into v_conname
    from pg_constraint c
    join pg_attribute a
      on a.attrelid = c.conrelid
     and a.attnum = any(c.conkey)
   where c.conrelid = 'public.audit_logs'::regclass
     and c.contype = 'f'
     and a.attname = 'clinic_id';

  if v_conname is not null then
    execute format('alter table public.audit_logs drop constraint %I', v_conname);
  end if;
end $$;

alter table public.audit_logs
  add constraint audit_logs_clinic_id_fkey
  foreign key (clinic_id) references public.clinics(id) on delete set null;

create table if not exists public.audit_logs_archive (like public.audit_logs including all);
alter table public.audit_logs_archive
  add column if not exists archived_at timestamptz default now();
alter table public.audit_logs_archive enable row level security;
-- Sem política de SELECT: arquivo só via service_role/SQL Editor.
-- O GRANT é necessário porque a tabela nasce DEPOIS do GRANT genérico
-- da seção 7b do 001 (que só cobre tabelas existentes naquele ponto);
-- sem ele, nem service_role lê o arquivo.
grant select, insert, delete on public.audit_logs_archive to service_role;

create or replace function public.purge_audit_logs(p_retention_days int default 180)
returns int
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_deleted int := 0;
begin
  if p_retention_days is null then
    raise exception 'p_retention_days não pode ser nulo (padrão: 180 dias)';
  end if;

  if p_retention_days < 0 then
    raise exception 'p_retention_days deve ser maior ou igual a 0, recebido %', p_retention_days;
  end if;

  -- Arquiva antes de apagar: a evidência sobrevive à purga.
  insert into public.audit_logs_archive
    select *, now() from public.audit_logs
     where created_at < now() - make_interval(days => p_retention_days);

  delete from public.audit_logs
   where created_at < now() - make_interval(days => p_retention_days);

  get diagnostics v_deleted = row_count;

  -- A própria purga deixa rastro (created_at = now(), fora do corte).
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
--   1. Rodar backend/sql/010_test_delta009.sql (ROLLBACK no fim):
--      cobre S1 (admin não se promove), S3 (quota no INSERT direto +
--      created_by forjado), S4 (professional não muda deleted_at),
--      F6 (created_by imutável), F7 (sessão/chunks/consent), F8
--      (threshold/count/vetor zero), F9 (bucket), F10 (arquivo +
--      purga), F11 (último owner), S2 (auditoria sobrevive à clínica)
--      e S5 (EXECUTE negado para authenticated em purge/RPC).
--   2. Re-rodar backend/sql/008_test_part2_functions.sql: 13/13 deve
--      continuar passando (regressão de C1/C2/A1/M3/M4/M8).
--   3. Re-rodar backend/sql/002_test_rls_isolation.sql: 9/9.
-- Fim de 009_security_fixes_2.sql
-- ============================================================================
