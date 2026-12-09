-- ============================================================================
-- DermaVoice 3D/4D — Varredura nº 5: endurecimento da assinatura (delta 029)
-- Arquivo: backend/sql/029_subscription_hardening.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Ordem: ... → 027 → 028 → 029 → 030. Pré-requisito: 001–028
--   aplicados (027 ao vivo em 06/12/2026 08:13 -03, 028 6/6 PASS).
--   NÃO aplicar sem o teste 030 em seguida.
--   Idempotente: DROP/CREATE POLICY, REVOKE/GRANT repetíveis,
--   constraint só se não existir (padrão 017), CREATE INDEX IF NOT
--   EXISTS, CREATE OR REPLACE. Pode ser rodado mais de uma vez.
--   ATENÇÃO (lição do 007): REVOKE de função vem DEPOIS da criação
--   dela. Se o arquivo inteiro falhar, aplique em partes (cada seção
--   é independente) e re-rode as restantes — EXCETO §2: se a
--   constraint falhar, existe linha plano×período inconsistente ao
--   vivo; investigue a linha (o backend responde 503 p/ ela), não
--   force a constraint.
--   NÃO re-rodar 001 depois daqui: os GRANTs genéricos dele devolvem
--   GRANT de escrita p/ authenticated nestas tabelas (o RLS sem
--   política de escrita ainda barra, mas cai a defesa em
--   profundidade) e recriam políticas de Storage/cpf_hash.
--   NÃO re-rodar 027 depois daqui: ele recria record_voice_usage
--   SEM os tetos do §4 e roda o backfill de novo. NÃO re-rodar
--   001/007/015/017/019 depois daqui: eles recriam políticas de
--   escrita SEM o gate do §5 (clínica suspensa voltaria a escrever
--   direto via PostgREST).
--   Backend tolera o pré-delta sem mudança de código: os valores
--   legítimos (sessão ≤ 7.200 s configuráveis + encerramento, mês
--   corrente de Fortaleza, plano×período das ações /admin) já
--   estão dentro das regras abaixo, e o registro de uso é
--   best-effort (falha só é logada).
--
-- O QUE FAZ (achados da varredura nº 5 sobre o delta 027):
--   §1 Reasserção do invariante "escrita só service_role": remove
--      TODAS as políticas das duas tabelas (inclusive uma criada à
--      mão com outro nome) e recria só os dois SELECT de membro;
--      REVOKE/GRANT repetidos curam um eventual re-rodar do 001
--      NESTAS tabelas (Storage/cpf_hash não são curados aqui).
--   §2 CHECK plano×período: 'active' exige current_period_ends_at
--      e 'trial' exige período NULL. Sem ele, uma linha 'active'
--      sem período (só via service_role/SQL manual) fazia o
--      backend responder 503 em todo gate da clínica, e período
--      em 'trial' era silenciosamente ignorado.
--   §3 Índice p/ GET /admin/clinics (order by created_at desc +
--      range). O gate e as consultas de assinatura/uso já usam as
--      PKs (clinic_id) e (clinic_id, month) — sem índice novo lá.
--   §4 record_voice_usage com tetos: p_seconds entre 1 e 86.400
--      (24 h; a sessão de voz tem teto configurável de 7.200 s —
--      acima disso é erro de unidade/corrupção, não sessão) e
--      p_month só no mês corrente de America/Fortaleza ou no
--      anterior (sessão que termina na virada do mês). Antes,
--      segundos enormes e mês futuro/passado distante eram
--      aceitos e pré-inflavam o uso de um mês qualquer. Clínica
--      inexistente continua barrada pela FK (23503). EXECUTE
--      continua só p/ service_role.
--   §5 Gate de assinatura no RLS (bypass grave achado na
--      consolidação da varredura nº 5): as políticas de escrita
--      liberavam membro autenticado mesmo com a clínica suspensa
--      — escrita direta via PostgREST contornava o 402 da API.
--      clinic_is_writable() espelha o backend (sem linha =
--      liberado, suspensão manual barra, vencimento por plano,
--      graça de 7 dias inclusive) e entra com AND nas 25
--      políticas INSERT/UPDATE/DELETE de patients,
--      clinical_sessions, clinical_protocols, protocol_chunks
--      (pela clínica do protocolo pai), consent_documents,
--      treatment_budgets, patient_models, clinic_members e
--      clinics UPDATE, preservando a matriz de papéis vigente.
--      INSERT/DELETE de clinics SEM gate (criar/apagar tenant,
--      decisão N7; cascata de FK não passa por política).
--      service_role ignora RLS: backend e ingestão intactos.
--      anonymize_patient() é SECURITY DEFINER (dono postgres,
--      ignora RLS): a política gateada NÃO a afeta — owner/admin
--      autenticado ainda anonimiza via RPC direta em clínica
--      suspensa, embora a API recuse (402). Exceção LGPD ou
--      fechar também a RPC é DECISÃO PENDENTE do Marcone; este
--      delta não muda essa semântica.
-- ============================================================================

-- ----------------------------------------------------------------------------
-- §1 — Invariante de acesso das duas tabelas (padrão 027, reasserido).
-- ----------------------------------------------------------------------------
alter table public.clinic_subscriptions enable row level security;
alter table public.voice_usage_monthly enable row level security;

do $$
declare
  v_policy record;
begin
  for v_policy in
    select policyname, tablename
      from pg_policies
     where schemaname = 'public'
       and tablename in ('clinic_subscriptions', 'voice_usage_monthly')
  loop
    execute format('drop policy %I on public.%I',
                   v_policy.policyname, v_policy.tablename);
  end loop;
end $$;

create policy clinic_subscriptions_select
  on public.clinic_subscriptions
  for select to authenticated
  using (public.is_clinic_member(clinic_id));

create policy voice_usage_monthly_select
  on public.voice_usage_monthly
  for select to authenticated
  using (public.is_clinic_member(clinic_id));

revoke all on public.clinic_subscriptions
  from anon, authenticated, public;
grant select on public.clinic_subscriptions to authenticated;
grant select, insert, update, delete
  on public.clinic_subscriptions to service_role;

revoke all on public.voice_usage_monthly
  from anon, authenticated, public;
grant select on public.voice_usage_monthly to authenticated;
grant select, insert, update, delete
  on public.voice_usage_monthly to service_role;

-- Trigger do trial (027): ninguém executa direto (só via trigger).
revoke execute on function public.trg_clinics_create_subscription()
  from anon, authenticated, service_role, public;

-- ----------------------------------------------------------------------------
-- §2 — Plano×período consistente (padrão de constraint do 017).
-- As ações /admin já gravam assim: activate = active + período;
-- suspend/voice-limit em linha nova = trial + período NULL.
-- ----------------------------------------------------------------------------
do $$
begin
  if not exists (
    select 1 from pg_constraint
     where conname = 'clinic_subscriptions_plan_period_consistency'
       and conrelid = 'public.clinic_subscriptions'::regclass
  ) then
    alter table public.clinic_subscriptions
      add constraint clinic_subscriptions_plan_period_consistency
      check (
        (plan = 'trial' and current_period_ends_at is null)
        or (plan = 'active' and current_period_ends_at is not null)
      );
  end if;
end $$;

-- ----------------------------------------------------------------------------
-- §3 — Índice da listagem do /admin (order by created_at desc).
-- ----------------------------------------------------------------------------
create index if not exists idx_clinics_created_at
  on public.clinics (created_at desc);

-- ----------------------------------------------------------------------------
-- §4 — record_voice_usage com tetos de segundos e janela de mês.
-- Mesma assinatura/retorno do 027 (CREATE OR REPLACE preserva a
-- ACL; o REVOKE/GRANT abaixo reasserem o padrão mesmo assim).
-- ----------------------------------------------------------------------------
create or replace function public.record_voice_usage(
  p_clinic_id uuid,
  p_month date,
  p_seconds integer
)
returns void
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_month date;
  v_current_month date;
begin
  if p_clinic_id is null or p_month is null
     or p_seconds is null or p_seconds <= 0
     or p_seconds > 86400 then
    raise exception 'record_voice_usage: parâmetros inválidos'
      using errcode = 'invalid_parameter_value';
  end if;

  v_month := date_trunc('month', p_month)::date;
  v_current_month :=
    date_trunc('month', now() at time zone 'America/Fortaleza')::date;
  if v_month > v_current_month
     or v_month < (v_current_month - interval '1 month')::date then
    raise exception 'record_voice_usage: mês fora da janela permitida'
      using errcode = 'invalid_parameter_value';
  end if;

  insert into public.voice_usage_monthly
    (clinic_id, month, seconds_used, sessions_count)
  values (
    p_clinic_id,
    v_month,
    p_seconds,
    1
  )
  on conflict (clinic_id, month) do update
    set seconds_used =
          public.voice_usage_monthly.seconds_used + excluded.seconds_used,
        sessions_count =
          public.voice_usage_monthly.sessions_count + 1,
        updated_at = now();
end;
$$;

-- REVOKE depois da criação (007/C2): só o backend registra uso.
revoke execute on function public.record_voice_usage(uuid, date, integer)
  from anon, authenticated, public;
grant execute on function public.record_voice_usage(uuid, date, integer)
  to service_role;

-- ----------------------------------------------------------------------------
-- §5 — Gate de assinatura nas políticas de escrita (bypass PostgREST).
-- clinic_is_writable espelha backend/subscription.py::derive_state:
--   sem linha de assinatura = liberado (fallback pré-delta);
--   manually_suspended = barrado; vencimento = período (active)
--   ou trial_ends_at; liberado até vencimento + 7 dias inclusive.
-- Linha 'active' sem período (impossível após o §2) = barrado
-- (fail-closed, como o 503 do backend). p_clinic_id NULL = barrado
-- (protocolo/chunk global já era barrado pela matriz de papéis).
-- SECURITY DEFINER: lê clinic_subscriptions ignorando o RLS dela.
-- EXECUTE só p/ authenticated (a política RLS invoca como o
-- chamador); efeito colateral aceito: authenticated pode chamar a
-- função direto e saber 1 bit (gravável ou não) de um UUID de
-- clínica que já conheça — nenhum outro dado vaza.
-- ----------------------------------------------------------------------------
create or replace function public.clinic_is_writable(p_clinic_id uuid)
returns boolean
language sql
stable
security definer
set search_path = public, pg_temp
as $$
  select case
    when p_clinic_id is null then false
    else coalesce((
      select not s.manually_suspended
        and (case when s.plan = 'active'
                  then s.current_period_ends_at
                  else s.trial_ends_at end) is not null
        and now() <= (case when s.plan = 'active'
                           then s.current_period_ends_at
                           else s.trial_ends_at end)
                     + interval '7 days'
        from public.clinic_subscriptions s
       where s.clinic_id = p_clinic_id
    ), true)
  end;
$$;

-- REVOKE depois da criação (007/C2).
revoke execute on function public.clinic_is_writable(uuid)
  from anon, authenticated, service_role, public;
grant execute on function public.clinic_is_writable(uuid)
  to authenticated;

-- clinics: só UPDATE gateado (INSERT/DELETE do tenant sem gate, N7).
drop policy if exists clinics_update on public.clinics;
create policy clinics_update on public.clinics
  for update to authenticated
  using (public.clinic_role(id) in ('owner', 'admin')
         and public.clinic_is_writable(id))
  with check (public.clinic_role(id) in ('owner', 'admin')
              and public.clinic_is_writable(id));

-- clinic_members: bootstrap do criador incluído — clínica nova
-- nasce em trial (trigger AFTER INSERT do 027, mesma transação),
-- então o insert do owner passa; create_clinic_with_owner roda
-- como SECURITY DEFINER/service_role e nem passa por política.
drop policy if exists clinic_members_insert_self_owner
  on public.clinic_members;
create policy clinic_members_insert_self_owner
  on public.clinic_members
  for insert to authenticated
  with check (user_id = (select auth.uid()) and role = 'owner'
    and public.is_clinic_creator(clinic_id)
    and public.clinic_is_writable(clinic_id));

drop policy if exists clinic_members_insert_by_owner_admin
  on public.clinic_members;
create policy clinic_members_insert_by_owner_admin
  on public.clinic_members
  for insert to authenticated
  with check (public.clinic_role(clinic_id) in ('owner', 'admin')
              and public.clinic_is_writable(clinic_id));

drop policy if exists clinic_members_update on public.clinic_members;
create policy clinic_members_update on public.clinic_members
  for update to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin')
         and public.clinic_is_writable(clinic_id))
  with check (public.clinic_role(clinic_id) in ('owner', 'admin')
              and public.clinic_is_writable(clinic_id));

drop policy if exists clinic_members_delete on public.clinic_members;
create policy clinic_members_delete on public.clinic_members
  for delete to authenticated
  using (public.clinic_role(clinic_id) = 'owner'
         and public.clinic_is_writable(clinic_id));

-- patients: sem política de DELETE (A1), como antes.
drop policy if exists patients_insert on public.patients;
create policy patients_insert on public.patients
  for insert to authenticated
  with check (public.clinic_role(clinic_id)
                in ('owner', 'admin', 'professional')
              and public.clinic_is_writable(clinic_id));

drop policy if exists patients_update on public.patients;
create policy patients_update on public.patients
  for update to authenticated
  using (public.clinic_role(clinic_id)
           in ('owner', 'admin', 'professional')
         and public.clinic_is_writable(clinic_id))
  with check (public.clinic_role(clinic_id)
                in ('owner', 'admin', 'professional')
              and public.clinic_is_writable(clinic_id));

-- clinical_sessions: assistant continua podendo INSERT (matriz),
-- só não em clínica suspensa.
drop policy if exists clinical_sessions_insert
  on public.clinical_sessions;
create policy clinical_sessions_insert on public.clinical_sessions
  for insert to authenticated
  with check (
    public.is_clinic_member(clinic_id)
    and (professional_id is null
         or professional_id = (select auth.uid()))
    and public.clinic_is_writable(clinic_id)
  );

drop policy if exists clinical_sessions_update
  on public.clinical_sessions;
create policy clinical_sessions_update on public.clinical_sessions
  for update to authenticated
  using (public.clinic_role(clinic_id)
           in ('owner', 'admin', 'professional')
         and public.clinic_is_writable(clinic_id))
  with check (public.clinic_role(clinic_id)
                in ('owner', 'admin', 'professional')
              and public.clinic_is_writable(clinic_id));

drop policy if exists clinical_sessions_delete
  on public.clinical_sessions;
create policy clinical_sessions_delete on public.clinical_sessions
  for delete to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin')
         and public.clinic_is_writable(clinic_id));

-- clinical_protocols: clinic_id NULL (global) segue barrado —
-- clinic_role(NULL) é NULL e clinic_is_writable(NULL) é false.
drop policy if exists clinical_protocols_insert
  on public.clinical_protocols;
create policy clinical_protocols_insert on public.clinical_protocols
  for insert to authenticated
  with check (public.clinic_role(clinic_id)
                in ('owner', 'admin', 'professional')
              and public.clinic_is_writable(clinic_id));

drop policy if exists clinical_protocols_update
  on public.clinical_protocols;
create policy clinical_protocols_update on public.clinical_protocols
  for update to authenticated
  using (public.clinic_role(clinic_id)
           in ('owner', 'admin', 'professional')
         and public.clinic_is_writable(clinic_id))
  with check (public.clinic_role(clinic_id)
                in ('owner', 'admin', 'professional')
              and public.clinic_is_writable(clinic_id));

drop policy if exists clinical_protocols_delete
  on public.clinical_protocols;
create policy clinical_protocols_delete on public.clinical_protocols
  for delete to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin')
         and public.clinic_is_writable(clinic_id));

-- protocol_chunks: gate pela clínica do protocolo PAI (a matriz
-- de papéis continua na clinic_id do chunk, como vigente; a
-- coerência de clínica chunk×protocolo é do trigger do 011).
-- Protocolo invisível p/ o chamador (outra clínica) => subquery
-- NULL => clinic_is_writable(NULL) = false.
drop policy if exists protocol_chunks_insert
  on public.protocol_chunks;
create policy protocol_chunks_insert on public.protocol_chunks
  for insert to authenticated
  with check (public.clinic_role(clinic_id)
                in ('owner', 'admin', 'professional')
              and public.clinic_is_writable((
                select p.clinic_id
                  from public.clinical_protocols p
                 where p.id = protocol_id)));

drop policy if exists protocol_chunks_update
  on public.protocol_chunks;
create policy protocol_chunks_update on public.protocol_chunks
  for update to authenticated
  using (public.clinic_role(clinic_id)
           in ('owner', 'admin', 'professional')
         and public.clinic_is_writable((
           select p.clinic_id
             from public.clinical_protocols p
            where p.id = protocol_id)))
  with check (public.clinic_role(clinic_id)
                in ('owner', 'admin', 'professional')
              and public.clinic_is_writable((
                select p.clinic_id
                  from public.clinical_protocols p
                 where p.id = protocol_id)));

drop policy if exists protocol_chunks_delete
  on public.protocol_chunks;
create policy protocol_chunks_delete on public.protocol_chunks
  for delete to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin')
         and public.clinic_is_writable((
           select p.clinic_id
             from public.clinical_protocols p
            where p.id = protocol_id)));

-- consent_documents
drop policy if exists consent_documents_insert
  on public.consent_documents;
create policy consent_documents_insert on public.consent_documents
  for insert to authenticated
  with check (public.clinic_role(clinic_id)
                in ('owner', 'admin', 'professional')
              and public.clinic_is_writable(clinic_id));

drop policy if exists consent_documents_update
  on public.consent_documents;
create policy consent_documents_update on public.consent_documents
  for update to authenticated
  using (public.clinic_role(clinic_id)
           in ('owner', 'admin', 'professional')
         and public.clinic_is_writable(clinic_id))
  with check (public.clinic_role(clinic_id)
                in ('owner', 'admin', 'professional')
              and public.clinic_is_writable(clinic_id));

drop policy if exists consent_documents_delete
  on public.consent_documents;
create policy consent_documents_delete on public.consent_documents
  for delete to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin')
         and public.clinic_is_writable(clinic_id));

-- treatment_budgets: INSERT com created_by próprio/NULL (017) e
-- DELETE só owner/admin (017), como vigente.
drop policy if exists treatment_budgets_insert
  on public.treatment_budgets;
create policy treatment_budgets_insert on public.treatment_budgets
  for insert to authenticated
  with check (
    public.clinic_role(clinic_id)
      in ('owner', 'admin', 'professional')
    and (created_by is null or created_by = (select auth.uid()))
    and public.clinic_is_writable(clinic_id)
  );

drop policy if exists treatment_budgets_update
  on public.treatment_budgets;
create policy treatment_budgets_update on public.treatment_budgets
  for update to authenticated
  using (public.clinic_role(clinic_id)
           in ('owner', 'admin', 'professional')
         and public.clinic_is_writable(clinic_id))
  with check (public.clinic_role(clinic_id)
                in ('owner', 'admin', 'professional')
              and public.clinic_is_writable(clinic_id));

drop policy if exists treatment_budgets_delete
  on public.treatment_budgets;
create policy treatment_budgets_delete on public.treatment_budgets
  for delete to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin')
         and public.clinic_is_writable(clinic_id));

-- patient_models: INSERT com created_by próprio/NULL (019).
drop policy if exists patient_models_insert on public.patient_models;
create policy patient_models_insert on public.patient_models
  for insert to authenticated
  with check (
    public.clinic_role(clinic_id)
      in ('owner', 'admin', 'professional')
    and (created_by is null or created_by = (select auth.uid()))
    and public.clinic_is_writable(clinic_id)
  );

drop policy if exists patient_models_update on public.patient_models;
create policy patient_models_update on public.patient_models
  for update to authenticated
  using (public.clinic_role(clinic_id)
           in ('owner', 'admin', 'professional')
         and public.clinic_is_writable(clinic_id))
  with check (public.clinic_role(clinic_id)
                in ('owner', 'admin', 'professional')
              and public.clinic_is_writable(clinic_id));

drop policy if exists patient_models_delete on public.patient_models;
create policy patient_models_delete on public.patient_models
  for delete to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin')
         and public.clinic_is_writable(clinic_id));

-- ============================================================================
-- Verificação (depois de rodar este delta):
--   1. Rodar backend/sql/030_test_delta029.sql (ROLLBACK no fim):
--      extremos do record_voice_usage rejeitados e uso legítimo
--      somando, CHECK plano×período, índice do /admin, políticas
--      só SELECT, authenticated sem escrita nem via upsert, e o
--      gate do §5 (suspensa não escreve direto, SELECT segue,
--      trial/grace escrevem, service_role intacto, clínica nova
--      nasce e apaga sem gate).
--   2. Regressão: 028 continua válido (6/6) — ajustado na
--      varredura nº 5 p/ meses dinâmicos (corrente/anterior),
--      porque os meses fixos antigos cairiam fora da janela do
--      §4 numa reexecução futura.
--   3. NÃO re-rodar 001/007/015/017/019/027 depois daqui (gate
--      do §5 e tetos do §4 regrediriam).
-- Fim de 029_subscription_hardening.sql
-- ============================================================================
