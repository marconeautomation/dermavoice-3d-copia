-- ============================================================================
-- DermaVoice 3D/4D — Revisão cirúrgica (05/12/2026): delta de segurança
-- Arquivo: backend/sql/007_security_fixes.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Ordem de execução: 001 → 003 → embed_seed.py → 002 → 004 → 005 → 006
--   → 007 → 008. Pré-requisito: 001, 004, 005 e 006 já aplicados no
--   projeto (o banco ao vivo está nesse estado desde 05/12/2026).
-- Idempotente: CREATE OR REPLACE + DROP POLICY/TRIGGER IF EXISTS +
--   GRANT/REVOKE repetíveis; pode ser rodado mais de uma vez sem erro.
--   Correção 05/12/2026: o REVOKE de check_session_patient_active()
--   ficava ANTES da criação da função (que é nova neste delta) e a
--   1ª tentativa falhou com ERROR 42883; o REVOKE agora vem DEPOIS
--   da criação, na seção M3.
--   Aplicação ao vivo (05/12/2026): o arquivo INTEIRO falhou 2x com o
--   mesmo ERROR 42883 mesmo corrigido — o bloco M3 isolado passou
--   ("Success") numa aba nova, então o delta foi aplicado em partes
--   (M3 separado; C1+C2+políticas; create_clinic_with_owner). O
--   arquivo continua idempotente e pode ser rodado inteiro numa
--   instalação limpa.
--
-- POR QUE EXISTE: a revisão cirúrgica de 05/12/2026 confirmou AO VIVO
-- dois problemas críticos no banco:
--   C1 — anonymize_patient() via service_role retornava SEMPRE
--        {"code":"P0001","message":"permissão negada"}: auth.uid() é
--        NULL para service_role, então is_clinic_member() sempre
--        retornava false. DELETE /patients/{id} sempre 503.
--   C2 — um chamador ANÔNIMO leu chunk de protocolo PRIVADO via
--        match_clinical_protocols passando o UUID da clínica: a
--        função é SECURITY DEFINER (ignora o RLS), não checava
--        pertinência, e tinha EXECUTE liberado para PUBLIC (GRANT
--        padrão do Postgres + GRANT genérico da seção 7b do 001).
-- Além dos dois críticos, o delta aplica: A1 (remover a política
-- patients_delete — DELETE físico de paciente é proibido), M4
-- (clinical_sessions_insert exige professional_id = auth.uid()),
-- M3 (trigger que barra sessão para paciente anonimizado) e M8
-- (quota de 5 clínicas por usuário em create_clinic_with_owner).
--
-- TODAS as mudanças deste delta estão espelhadas nos arquivos-fonte
-- (001/004/006), para uma instalação limpa já nascer corrigida. Este
-- arquivo existe só para corrigir o banco AO VIVO sem re-rodar o 001.
-- ============================================================================

-- ----------------------------------------------------------------------------
-- C1 — anonymize_patient(): bypass de service_role.
-- O backend já verificou pertinência + papel (owner/admin) no endpoint
-- DELETE /patients/{id} antes de chamar a RPC; com auth.uid() NULL, a
-- checagem dentro da função falharia sempre. Chamadas diretas de
-- usuários logados (authenticated) continuam passando pelas checagens.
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
  -- p_patient_id NULL não existe como paciente: falha rápida com a
  -- mesma mensagem de "não encontrado" (não vazar nada além disso).
  if p_patient_id is null then
    raise exception 'paciente não encontrado: id nulo';
  end if;

  -- 1. Busca o paciente (SECURITY DEFINER ignora o RLS, então a
  --    busca enxerga o paciente de qualquer clínica — a pertinência
  --    é verificada nos passos 2 e 3, nunca pelo RLS aqui).
  select p.clinic_id, p.deleted_at
    into v_clinic_id, v_deleted_at
    from public.patients p
   where p.id = p_patient_id;

  if not found then
    raise exception 'paciente não encontrado: %', p_patient_id;
  end if;

  -- 2–3. BYPASS service_role (C1, revisão cirúrgica 05/12/2026):
  --    o BACKEND chama esta RPC com a service_role key, e para
  --    service_role auth.uid() é NULL — is_clinic_member() sempre
  --    retornaria false e a chamada falharia SEMPRE com 'permissão
  --    negada' (confirmado ao vivo: DELETE /patients sempre 503).
  --    O backend já verificou pertinência + papel (owner/admin) no
  --    endpoint antes de chamar a RPC, então o service_role pula
  --    direto para o UPDATE. Chamadas diretas de usuários logados
  --    (authenticated) continuam passando pelas checagens 2 e 3.
  if auth.role() <> 'service_role' then
    -- 2. Pertinência PRIMEIRO: só membro da clínica do paciente pode
    --    continuar. Mensagem genérica — não revelar papel, clínica,
    --    nem se o paciente já estava anonimizado.
    if not public.is_clinic_member(v_clinic_id) then
      raise exception 'permissão negada';
    end if;

    -- 3. Papel: só owner ou admin anonimizam (idem DELETE em patients
    --    na matriz RLS do 001). clinic_role() retorna NULL para
    --    não-membro, mas esse caso já foi barrado no passo 2.
    if public.clinic_role(v_clinic_id) not in ('owner', 'admin') then
      raise exception 'permissão negada: anonimização de paciente requer papel owner ou admin';
    end if;
  end if;

  -- 4. UPDATE idempotente: só anonimiza quem ainda não foi
  --    anonimizado (deleted_at IS NULL). Se outra chamada concorrente
  --    anonimizou primeiro, este UPDATE afeta 0 linhas e a função
  --    retorna false em vez de reescrever os dados.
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
    -- Já estava anonimizado (deleted_at NOT NULL): idempotente.
    return false;
  end if;

  return true;
end;
$$;


revoke execute on function public.anonymize_patient(uuid) from anon, authenticated, service_role, public;
grant execute on function public.anonymize_patient(uuid) to authenticated, service_role;


-- ----------------------------------------------------------------------------
-- C2 — match_clinical_protocols(): guarda de pertinência + EXECUTE.
-- Sem a guarda, qualquer chamador lia chunks privados com UUID alheio.
-- A função virou plpgsql para poder checar antes da consulta. O bloco
-- de EXECUTE abaixo fecha também as demais funções do 001 e as
-- funções da Parte 2 (004/005/006): o GRANT genérico da seção 7b do
-- 001 concede EXECUTE direto a anon, e `revoke ... from public`
-- sozinho NÃO remove concessão direta — por isso o REVOKE aqui lista
-- os papéis explícitos. Funções de trigger não recebem GRANT a usuário.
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
  -- Guarda de pertinência (C2): com UUID de clínica, só membro da
  -- clínica (ou o backend service_role, que já verificou no endpoint)
  -- pode buscar. Chamada global (p_clinic_id NULL) só retorna os
  -- protocolos globais — o filtro da consulta garante isso.
  if p_clinic_id is not null
     and auth.role() <> 'service_role'
     and not public.is_clinic_member(p_clinic_id) then
    raise exception 'permissão negada';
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
      -- v1.5 (CORRETO): testa a COLUNA para NULL. Com o parâmetro
      -- NULL, a comparação da coluna com o parâmetro é NULL (não
      -- TRUE): só voltam os protocolos globais. Com UUID, voltam
      -- globais + os daquela clínica.
      and (p.clinic_id is null or p.clinic_id = p_clinic_id)
      and (c.clinic_id is null or c.clinic_id = p_clinic_id)
      and (p_area is null or p.area = p_area)
      and (1 - (c.embedding <=> p_query_embedding)) >= p_match_threshold
  )
  -- Referências qualificadas (r.*): os nomes das colunas de saída
  -- colidem com os parâmetros da função; sem o alias, o plpgsql
  -- substituiria as colunas pelos parâmetros (NULL).
  select r.protocol_id, r.chunk_id, r.title, r.source_ref, r.content, r.similarity
  from ranked r
  where r.rn <= 2
  order by r.similarity desc
  limit p_match_count;
end;
$$;


revoke execute on function public.set_updated_at() from anon, authenticated, service_role, public;
revoke execute on function public.set_clinic_created_by() from anon, authenticated, service_role, public;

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

revoke execute on function public.purge_audit_logs(int) from anon, authenticated, service_role, public;
grant execute on function public.purge_audit_logs(int) to service_role;


-- ----------------------------------------------------------------------------
-- A1 — remover a política patients_delete (DELETE físico proibido).
-- Sem política, DELETE por authenticated é negado por padrão. O único
-- caminho continua sendo anonymize_patient() via service_role (004).
-- ----------------------------------------------------------------------------
drop policy if exists patients_delete on public.patients;

-- ----------------------------------------------------------------------------
-- M4 — clinical_sessions_insert: professional_id tem que ser o próprio
-- usuário (ou NULL). Antes, qualquer membro criava sessão se passando
-- por outro profissional da clínica.
-- ----------------------------------------------------------------------------
drop policy if exists clinical_sessions_insert on public.clinical_sessions;
create policy clinical_sessions_insert on public.clinical_sessions
  for insert to authenticated
  with check (
    public.is_clinic_member(clinic_id)
    and (professional_id is null or professional_id = (select auth.uid()))
  );

-- ----------------------------------------------------------------------------
-- M3 — trigger trg_sessions_patient_active: sessão não pode ser criada
-- para paciente anonimizado (deleted_at NOT NULL). O backend já
-- verifica no endpoint; o trigger é a última barreira no banco.
-- ----------------------------------------------------------------------------
create or replace function public.check_session_patient_active()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_deleted_at timestamptz;
begin
  select deleted_at into v_deleted_at
    from public.patients
   where id = new.patient_id;
  -- Paciente inexistente: v_deleted_at fica NULL e o INSERT segue —
  -- a FK patient_id -> patients(id) barra o INSERT depois.
  if v_deleted_at is not null then
    raise exception 'paciente anonimizado: não é possível criar sessão';
  end if;
  return new;
end;
$$;

drop trigger if exists trg_sessions_patient_active on public.clinical_sessions;
create trigger trg_sessions_patient_active
  before insert on public.clinical_sessions
  for each row execute function public.check_session_patient_active();

-- O REVOKE vem DEPOIS da criação (a função é nova neste delta): revogar
-- antes dela existir dá o erro 42883 e aborta o script no SQL Editor.
revoke execute on function public.check_session_patient_active() from anon, authenticated, service_role, public;


-- ----------------------------------------------------------------------------
-- M8 — create_clinic_with_owner(): quota de 5 clínicas por usuário.
-- Sem ela, um usuário podia criar clínicas sem limite. O backend
-- traduz 'limite de clínicas atingido' para HTTP 409.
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

  -- M8 (revisão cirúrgica 05/12/2026): quota de 5 clínicas por
  -- usuário. Sem ela, um usuário podia criar clínicas sem limite
  -- (cada uma com Storage, RLS e auditoria associados). O backend
  -- traduz este erro para HTTP 409 (routers/clinics.py).
  if (select count(*) from public.clinics where created_by = p_user_id) >= 5 then
    raise exception 'limite de clínicas atingido';
  end if;

  insert into public.clinics (name, cnpj, cro_responsavel, specialty_mode, created_by)
  values (btrim(p_name), nullif(btrim(coalesce(p_cnpj, '')), ''), nullif(btrim(coalesce(p_cro_responsavel, '')), ''), p_specialty_mode, p_user_id)
  returning * into v_clinic;

  -- Se este INSERT falhar (ex.: usuário já era owner por corrida),
  -- a transação inteira desfaz — inclusive a clínica acima.
  insert into public.clinic_members (clinic_id, user_id, role)
  values (v_clinic.id, p_user_id, 'owner');

  return v_clinic;
end;
$$;


revoke execute on function public.create_clinic_with_owner(uuid, text, text, text, text) from anon, authenticated, service_role, public;
grant execute on function public.create_clinic_with_owner(uuid, text, text, text, text) to service_role;


-- ============================================================================
-- Verificação (depois de rodar este delta):
--   1. Rodar backend/sql/008_test_part2_functions.sql (ROLLBACK no fim):
--      cobre C1 (service_role anonimiza), C2 (outra clínica só vê
--      globais; anon negado), A1 (DELETE em patients apaga 0 linhas),
--      M3/M4 e a quota M8.
--   2. Confirmar que UPDATE em clinics ainda funciona (trigger
--      set_updated_at sem GRANT a usuário — o trigger é disparado
--      pelo sistema): o 008 já inclui esse teste.
-- Fim de 007_security_fixes.sql
-- ============================================================================
