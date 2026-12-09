-- ============================================================================
-- DermaVoice 3D/4D — Testes do delta 029 (endurecimento da assinatura)
-- Arquivo: backend/sql/030_test_delta029.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar > Run.
--   Pré-requisito: 001–029 aplicados. Roda numa transação que
--   termina em ROLLBACK: nada do teste permanece no banco.
--   Fixtures com UUIDs fixos prefixo f0000012- (o 028 usa
--   f0000011-; sem colisão), ON CONFLICT DO NOTHING.
--   Meses dinâmicos (corrente/anterior em America/Fortaleza):
--   now() é o instante da transação, o mesmo que a função enxerga
--   — o teste passa em qualquer data.
--
-- Usuários de teste (os mesmos do 002/008/.../028):
--   USER_A (owner da clínica A) ......... 52b75888-a9b8-4ea0-97cf-65d3226487d5
--
-- Cobertura:
--   1  record_voice_usage rejeita extremos (0/negativo/enorme,
--      NULLs, mês futuro e mês distante) e clínica inexistente
--      cai na FK
--   2  uso legítimo soma (mês corrente e anterior, fronteira
--      de 86.400 s aceita)
--   3  CHECK plano×período barra active sem período e trial com
--      período; formas do /admin passam
--   4  índice do /admin existe; políticas das duas tabelas são
--      só SELECT; authenticated/anon sem truncate/references/
--      trigger
--   5  authenticated (owner) não escreve nem via upsert, não
--      executa record_voice_usage nem a função do trigger
--   6  clinic_is_writable espelha o backend (trial/grace/sem
--      linha liberam; suspensão manual barra; NULL barra)
--   7  clínica suspensa: authenticated (owner) não insere
--      paciente/sessão/protocolo/chunk/consentimento/orçamento/
--      modelo/membro nem atualiza/apaga; SELECT segue
--   8  trial/active e grace escrevem direto normalmente
--   9  service_role intacto na suspensa; clínica nova nasce
--      (bootstrap owner) e clínica suspensa apaga sem gate (N7)
-- ============================================================================

begin;

-- ----------------------------------------------------------------------------
-- Fixtures (postgres/SQL Editor: RLS não se aplica; o trigger do
-- 027 cria as assinaturas trial das clínicas).
-- ----------------------------------------------------------------------------
insert into public.clinics (id, name, specialty_mode)
values
  ('f0000012-0000-4000-8000-0000000000a0', 'Clínica A (teste 030)', 'both'),
  ('f0000012-0000-4000-8000-0000000000b0', 'Clínica B (teste 030)', 'both')
on conflict (id) do nothing;

insert into public.clinic_members (id, clinic_id, user_id, role)
values
  ('f0000012-0000-4000-8000-0000000000a1', 'f0000012-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'owner')
on conflict (clinic_id, user_id) do nothing;

-- ============================================================================
-- TESTE 1: extremos rejeitados (service_role, quem chama de verdade).
-- ============================================================================
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
declare
  v_current date :=
    date_trunc('month', now() at time zone 'America/Fortaleza')::date;
  v_clinic uuid := 'f0000012-0000-4000-8000-0000000000a0';
  v_denied int := 0;
  v_fk boolean := false;
  v_rows int;
begin
  begin
    perform public.record_voice_usage(v_clinic, v_current, 0);
  exception when invalid_parameter_value then
    v_denied := v_denied + 1;
  end;

  begin
    perform public.record_voice_usage(v_clinic, v_current, -60);
  exception when invalid_parameter_value then
    v_denied := v_denied + 1;
  end;

  begin
    perform public.record_voice_usage(v_clinic, v_current, 86401);
  exception when invalid_parameter_value then
    v_denied := v_denied + 1;
  end;

  begin
    perform public.record_voice_usage(v_clinic, v_current, 2147483647);
  exception when invalid_parameter_value then
    v_denied := v_denied + 1;
  end;

  begin
    perform public.record_voice_usage(v_clinic, v_current, null);
  exception when invalid_parameter_value then
    v_denied := v_denied + 1;
  end;

  begin
    perform public.record_voice_usage(v_clinic, null, 60);
  exception when invalid_parameter_value then
    v_denied := v_denied + 1;
  end;

  begin
    perform public.record_voice_usage(null, v_current, 60);
  exception when invalid_parameter_value then
    v_denied := v_denied + 1;
  end;

  begin
    perform public.record_voice_usage(
      v_clinic, (v_current + interval '2 months')::date, 60);
  exception when invalid_parameter_value then
    v_denied := v_denied + 1;
  end;

  begin
    perform public.record_voice_usage(
      v_clinic, (v_current - interval '2 months')::date, 60);
  exception when invalid_parameter_value then
    v_denied := v_denied + 1;
  end;

  if v_denied <> 9 then
    raise exception 'TESTE 1 FAIL: %/9 extremos barrados', v_denied;
  end if;

  -- Clínica inexistente: parâmetros válidos, FK barra (23503).
  begin
    perform public.record_voice_usage(
      'f0000012-0000-4000-8000-0000000000ff', v_current, 60);
  exception when foreign_key_violation then
    v_fk := true;
  end;
  if not v_fk then
    raise exception 'TESTE 1 FAIL: clínica inexistente não caiu na FK';
  end if;

  select count(*) into v_rows
    from public.voice_usage_monthly
   where clinic_id = v_clinic;
  if v_rows <> 0 then
    raise exception 'TESTE 1 FAIL: tentativa rejeitada gravou % linhas',
      v_rows;
  end if;
  raise notice 'TESTE 1 PASS: extremos rejeitados, FK barra clínica inexistente';
end $$;

-- ============================================================================
-- TESTE 2: uso legítimo soma no mês corrente e no anterior.
-- ============================================================================
do $$
declare
  v_current date :=
    date_trunc('month', now() at time zone 'America/Fortaleza')::date;
  v_prev date := (v_current - interval '1 month')::date;
  v_clinic uuid := 'f0000012-0000-4000-8000-0000000000a0';
  v_seconds bigint;
  v_sessions int;
begin
  perform public.record_voice_usage(v_clinic, v_current, 30);
  -- Dia qualquer do mês é normalizado p/ o 1º dia.
  perform public.record_voice_usage(v_clinic, v_current + 14, 45);
  select seconds_used, sessions_count into v_seconds, v_sessions
    from public.voice_usage_monthly
   where clinic_id = v_clinic and month = v_current;
  if v_seconds <> 75 or v_sessions <> 2 then
    raise exception 'TESTE 2 FAIL: mês corrente esperado 75s/2, obtido %s/%',
      v_seconds, v_sessions;
  end if;

  -- Fronteira do teto (86.400 s) no mês anterior: aceita.
  perform public.record_voice_usage(v_clinic, v_prev, 86400);
  select seconds_used, sessions_count into v_seconds, v_sessions
    from public.voice_usage_monthly
   where clinic_id = v_clinic and month = v_prev;
  if v_seconds <> 86400 or v_sessions <> 1 then
    raise exception 'TESTE 2 FAIL: mês anterior esperado 86400s/1, obtido %s/%',
      v_seconds, v_sessions;
  end if;
  raise notice 'TESTE 2 PASS: uso legítimo soma (corrente, anterior, fronteira)';
end $$;

-- ============================================================================
-- TESTE 3: CHECK plano×período.
-- ============================================================================
reset role;
set local request.jwt.claims to '{}';

insert into public.clinics (id, name, specialty_mode)
values
  ('f0000012-0000-4000-8000-0000000000c0', 'Clínica C (teste 030)', 'both')
on conflict (id) do nothing;

delete from public.clinic_subscriptions
 where clinic_id = 'f0000012-0000-4000-8000-0000000000c0';

do $$
declare
  v_denied int := 0;
  v_plan text;
begin
  -- UPDATE: trial -> active sem período (forma que o /admin nunca grava).
  begin
    update public.clinic_subscriptions
       set plan = 'active'
     where clinic_id = 'f0000012-0000-4000-8000-0000000000a0';
  exception when check_violation then
    v_denied := v_denied + 1;
  end;

  -- UPDATE: trial com período preenchido.
  begin
    update public.clinic_subscriptions
       set current_period_ends_at = now() + interval '30 days'
     where clinic_id = 'f0000012-0000-4000-8000-0000000000a0';
  exception when check_violation then
    v_denied := v_denied + 1;
  end;

  -- INSERT: active sem período.
  begin
    insert into public.clinic_subscriptions
      (clinic_id, plan, trial_ends_at, current_period_ends_at)
    values ('f0000012-0000-4000-8000-0000000000c0', 'active',
            now() + interval '30 days', null);
  exception when check_violation then
    v_denied := v_denied + 1;
  end;

  -- INSERT: trial com período.
  begin
    insert into public.clinic_subscriptions
      (clinic_id, plan, trial_ends_at, current_period_ends_at)
    values ('f0000012-0000-4000-8000-0000000000c0', 'trial',
            now() + interval '30 days', now() + interval '30 days');
  exception when check_violation then
    v_denied := v_denied + 1;
  end;

  if v_denied <> 4 then
    raise exception 'TESTE 3 FAIL: %/4 formas inconsistentes barradas',
      v_denied;
  end if;

  -- Formas do /admin passam: INSERT active+período e UPDATE
  -- trial -> active+período de uma vez (activate).
  insert into public.clinic_subscriptions
    (clinic_id, plan, trial_ends_at, current_period_ends_at)
  values ('f0000012-0000-4000-8000-0000000000c0', 'active',
          now() + interval '30 days', now() + interval '30 days');

  update public.clinic_subscriptions
     set plan = 'active',
         current_period_ends_at = now() + interval '30 days',
         manually_suspended = false
   where clinic_id = 'f0000012-0000-4000-8000-0000000000a0';

  select plan into v_plan
    from public.clinic_subscriptions
   where clinic_id = 'f0000012-0000-4000-8000-0000000000a0';
  if v_plan <> 'active' then
    raise exception 'TESTE 3 FAIL: activate (active+período) não gravou';
  end if;
  raise notice 'TESTE 3 PASS: CHECK plano×período barra inconsistência';
end $$;

-- ============================================================================
-- TESTE 4: índice do /admin, políticas só SELECT, privilégios.
-- ============================================================================
do $$
declare
  v_policies int;
  v_write_policies int;
begin
  if not exists (
    select 1 from pg_indexes
     where schemaname = 'public'
       and tablename = 'clinics'
       and indexname = 'idx_clinics_created_at'
       and indexdef ilike '%created_at desc%'
  ) then
    raise exception 'TESTE 4 FAIL: idx_clinics_created_at ausente';
  end if;

  select count(*),
         count(*) filter (where cmd <> 'SELECT')
    into v_policies, v_write_policies
    from pg_policies
   where schemaname = 'public'
     and tablename in ('clinic_subscriptions', 'voice_usage_monthly');
  if v_policies <> 2 or v_write_policies <> 0 then
    raise exception 'TESTE 4 FAIL: políticas=% escrita=% (esperado 2/0)',
      v_policies, v_write_policies;
  end if;

  if has_table_privilege('authenticated',
                         'public.clinic_subscriptions', 'truncate')
     or has_table_privilege('authenticated',
                            'public.clinic_subscriptions', 'references')
     or has_table_privilege('authenticated',
                            'public.clinic_subscriptions', 'trigger')
     or has_table_privilege('authenticated',
                            'public.voice_usage_monthly', 'truncate')
     or has_table_privilege('anon',
                            'public.clinic_subscriptions', 'truncate')
     or has_table_privilege('anon',
                            'public.voice_usage_monthly', 'select')
     or not has_table_privilege('authenticated',
                                'public.clinic_subscriptions', 'select')
     or not has_table_privilege('service_role',
                                'public.clinic_subscriptions', 'update')
     or not has_table_privilege('service_role',
                                'public.voice_usage_monthly', 'insert') then
    raise exception 'TESTE 4 FAIL: privilégios fora do padrão';
  end if;
  raise notice 'TESTE 4 PASS: índice, políticas só SELECT e privilégios';
end $$;

-- ============================================================================
-- TESTE 5: authenticated (owner) não escreve nem via upsert.
-- ============================================================================
set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_denied int := 0;
begin
  if has_function_privilege(
       'authenticated',
       'public.record_voice_usage(uuid, date, integer)', 'execute')
     or has_function_privilege(
       'authenticated',
       'public.trg_clinics_create_subscription()', 'execute')
     or has_function_privilege(
       'anon',
       'public.trg_clinics_create_subscription()', 'execute')
     or has_function_privilege(
       'service_role',
       'public.trg_clinics_create_subscription()', 'execute') then
    raise exception 'TESTE 5 FAIL: EXECUTE fora do padrão';
  end if;

  begin
    insert into public.clinic_subscriptions
      (clinic_id, plan, trial_ends_at)
    values ('f0000012-0000-4000-8000-0000000000a0', 'trial',
            now() + interval '3650 days')
    on conflict (clinic_id) do update
      set trial_ends_at = excluded.trial_ends_at;
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  begin
    insert into public.voice_usage_monthly
      (clinic_id, month, seconds_used, sessions_count)
    values ('f0000012-0000-4000-8000-0000000000a0',
            date_trunc('month',
                       now() at time zone 'America/Fortaleza')::date,
            0, 0)
    on conflict (clinic_id, month) do update
      set seconds_used = 0;
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  begin
    perform public.record_voice_usage(
      'f0000012-0000-4000-8000-0000000000a0',
      date_trunc('month',
                 now() at time zone 'America/Fortaleza')::date,
      60);
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  if v_denied <> 3 then
    raise exception 'TESTE 5 FAIL: %/3 escritas de authenticated barradas',
      v_denied;
  end if;
  raise notice 'TESTE 5 PASS: authenticated não escreve nem via upsert/RPC';
end $$;

-- ----------------------------------------------------------------------------
-- Fixtures do gate (§5): clínica D suspensa manual, clínica E em
-- graça (trial vencido há 3 dias). Owner das duas: USER_A.
-- ----------------------------------------------------------------------------
reset role;
set local request.jwt.claims to '{}';

insert into public.clinics (id, name, specialty_mode)
values
  ('f0000012-0000-4000-8000-0000000000d0', 'Clínica D suspensa (teste 030)', 'both'),
  ('f0000012-0000-4000-8000-0000000000e0', 'Clínica E graça (teste 030)', 'both')
on conflict (id) do nothing;

insert into public.clinic_members (id, clinic_id, user_id, role)
values
  ('f0000012-0000-4000-8000-0000000000d4', 'f0000012-0000-4000-8000-0000000000d0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'owner'),
  ('f0000012-0000-4000-8000-0000000000e4', 'f0000012-0000-4000-8000-0000000000e0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'owner')
on conflict (clinic_id, user_id) do nothing;

update public.clinic_subscriptions
   set manually_suspended = true
 where clinic_id = 'f0000012-0000-4000-8000-0000000000d0';

update public.clinic_subscriptions
   set trial_ends_at = now() - interval '3 days'
 where clinic_id = 'f0000012-0000-4000-8000-0000000000e0';

insert into public.patients (id, clinic_id, full_name)
values
  ('f0000012-0000-4000-8000-0000000000d1',
   'f0000012-0000-4000-8000-0000000000d0', 'Paciente D (teste 030)')
on conflict (id) do nothing;

insert into public.clinical_sessions
  (id, clinic_id, patient_id, professional_id, mode)
values
  ('f0000012-0000-4000-8000-0000000000d2',
   'f0000012-0000-4000-8000-0000000000d0',
   'f0000012-0000-4000-8000-0000000000d1',
   '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'odonto')
on conflict (id) do nothing;

insert into public.clinical_protocols (id, clinic_id, title, area, content)
values
  ('f0000012-0000-4000-8000-0000000000d3',
   'f0000012-0000-4000-8000-0000000000d0',
   'Protocolo D (teste 030)', 'odonto', 'conteúdo de teste')
on conflict (id) do nothing;

-- ============================================================================
-- TESTE 6: clinic_is_writable espelha o backend.
-- ============================================================================
set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
begin
  if has_function_privilege('anon',
       'public.clinic_is_writable(uuid)', 'execute')
     or has_function_privilege('service_role',
       'public.clinic_is_writable(uuid)', 'execute')
     or not has_function_privilege('authenticated',
       'public.clinic_is_writable(uuid)', 'execute') then
    raise exception 'TESTE 6 FAIL: EXECUTE de clinic_is_writable fora do padrão';
  end if;
  -- A virou active+30d no TESTE 3; D suspensa manual; E em graça.
  if not public.clinic_is_writable(
       'f0000012-0000-4000-8000-0000000000a0')
     or public.clinic_is_writable(
       'f0000012-0000-4000-8000-0000000000d0')
     or not public.clinic_is_writable(
       'f0000012-0000-4000-8000-0000000000e0')
     or not public.clinic_is_writable(
       'f0000012-0000-4000-8000-0000000000ff')
     or public.clinic_is_writable(null) then
    raise exception 'TESTE 6 FAIL: semântica divergente do backend';
  end if;
  raise notice 'TESTE 6 PASS: clinic_is_writable espelha o backend';
end $$;

-- ============================================================================
-- TESTE 7: clínica suspensa não escreve direto; SELECT segue.
-- INSERT barrado = 42501 (WITH CHECK); UPDATE/DELETE = 0 linhas.
-- ============================================================================
do $$
declare
  v_denied int := 0;
  v_rows int;
  v_count int;
begin
  begin
    insert into public.patients (clinic_id, full_name)
    values ('f0000012-0000-4000-8000-0000000000d0', 'Direto D');
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  begin
    insert into public.clinical_sessions (clinic_id, patient_id, mode)
    values ('f0000012-0000-4000-8000-0000000000d0',
            'f0000012-0000-4000-8000-0000000000d1', 'odonto');
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  begin
    insert into public.clinical_protocols
      (clinic_id, title, area, content)
    values ('f0000012-0000-4000-8000-0000000000d0',
            'Direto D', 'odonto', 'conteúdo');
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  begin
    insert into public.protocol_chunks
      (protocol_id, clinic_id, chunk_index, content)
    values ('f0000012-0000-4000-8000-0000000000d3',
            'f0000012-0000-4000-8000-0000000000d0', 0, 'chunk direto');
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  begin
    insert into public.consent_documents
      (clinic_id, patient_id, storage_path)
    values ('f0000012-0000-4000-8000-0000000000d0',
            'f0000012-0000-4000-8000-0000000000d1',
            'f0000012-0000-4000-8000-0000000000d0/sem-sessao/direto.pdf');
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  begin
    insert into public.treatment_budgets
      (clinic_id, patient_id, items, subtotal, discount_amount,
       total, valid_until, storage_path, created_by)
    values ('f0000012-0000-4000-8000-0000000000d0',
            'f0000012-0000-4000-8000-0000000000d1',
            '[{"description":"x","quantity":1,"unit_price":100}]'::jsonb,
            100, 0, 100, current_date + 30,
            'f0000012-0000-4000-8000-0000000000d0/sem-sessao/direto.pdf',
            '52b75888-a9b8-4ea0-97cf-65d3226487d5');
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  begin
    insert into public.patient_models
      (id, clinic_id, kind, format, display_name, size_bytes,
       storage_path, created_by)
    values ('f0000012-0000-4000-8000-0000000000d5',
            'f0000012-0000-4000-8000-0000000000d0',
            'other', 'stl', 'modelo-direto', 100,
            'f0000012-0000-4000-8000-0000000000d0/sem-sessao/'
              || 'f0000012-0000-4000-8000-0000000000d5.stl',
            '52b75888-a9b8-4ea0-97cf-65d3226487d5');
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  begin
    insert into public.clinic_members (clinic_id, user_id, role)
    values ('f0000012-0000-4000-8000-0000000000d0',
            '32c31296-b927-4ffb-b894-eabeef0ae726', 'professional');
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  if v_denied <> 8 then
    raise exception 'TESTE 7 FAIL: %/8 INSERTs diretos barrados na suspensa',
      v_denied;
  end if;

  update public.clinics set name = 'Renomeada D'
   where id = 'f0000012-0000-4000-8000-0000000000d0';
  get diagnostics v_rows = row_count;
  if v_rows <> 0 then
    raise exception 'TESTE 7 FAIL: UPDATE em clinics suspensa afetou %', v_rows;
  end if;

  update public.patients set full_name = 'Renomeado D'
   where id = 'f0000012-0000-4000-8000-0000000000d1';
  get diagnostics v_rows = row_count;
  if v_rows <> 0 then
    raise exception 'TESTE 7 FAIL: UPDATE em patients suspensa afetou %', v_rows;
  end if;

  delete from public.clinical_sessions
   where id = 'f0000012-0000-4000-8000-0000000000d2';
  get diagnostics v_rows = row_count;
  if v_rows <> 0 then
    raise exception 'TESTE 7 FAIL: DELETE em sessions suspensa afetou %', v_rows;
  end if;

  delete from public.clinical_protocols
   where id = 'f0000012-0000-4000-8000-0000000000d3';
  get diagnostics v_rows = row_count;
  if v_rows <> 0 then
    raise exception 'TESTE 7 FAIL: DELETE em protocols suspensa afetou %', v_rows;
  end if;

  -- Somente leitura de verdade: SELECT continua.
  select count(*) into v_count from public.patients
   where clinic_id = 'f0000012-0000-4000-8000-0000000000d0';
  if v_count <> 1 then
    raise exception 'TESTE 7 FAIL: SELECT na suspensa retornou %', v_count;
  end if;
  raise notice 'TESTE 7 PASS: suspensa não escreve direto, SELECT segue';
end $$;

-- ============================================================================
-- TESTE 8: active (A) e graça (E) escrevem direto normalmente.
-- ============================================================================
do $$
declare
  v_rows int;
begin
  insert into public.patients (clinic_id, full_name)
  values ('f0000012-0000-4000-8000-0000000000a0', 'Direto A');
  insert into public.patients (clinic_id, full_name)
  values ('f0000012-0000-4000-8000-0000000000e0', 'Direto E graça');

  update public.clinics set name = 'Clínica E renomeada (teste 030)'
   where id = 'f0000012-0000-4000-8000-0000000000e0';
  get diagnostics v_rows = row_count;
  if v_rows <> 1 then
    raise exception 'TESTE 8 FAIL: UPDATE em clínica em graça afetou %', v_rows;
  end if;
  raise notice 'TESTE 8 PASS: active e graça escrevem direto';
end $$;

-- ============================================================================
-- TESTE 9: service_role intacto; clínica nova nasce; suspensa apaga.
-- ============================================================================
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

insert into public.patients (clinic_id, full_name)
values ('f0000012-0000-4000-8000-0000000000d0', 'Backend D');

-- Bootstrap direto (USER_C sem clínica neste teste): INSERT em
-- clinics (sem gate) dispara o trigger do trial; o INSERT do
-- owner passa porque a clínica nova está em trial.
set local role authenticated;
set local request.jwt.claims to '{"sub":"32c31296-b927-4ffb-b894-eabeef0ae726","role":"authenticated"}';

insert into public.clinics (id, name, specialty_mode)
values ('f0000012-0000-4000-8000-0000000000f0', 'Clínica F nova (teste 030)', 'both');

insert into public.clinic_members (clinic_id, user_id, role)
values ('f0000012-0000-4000-8000-0000000000f0',
        '32c31296-b927-4ffb-b894-eabeef0ae726', 'owner');

do $$
declare
  v_count int;
begin
  select count(*) into v_count from public.clinic_subscriptions
   where clinic_id = 'f0000012-0000-4000-8000-0000000000f0'
     and plan = 'trial';
  if v_count <> 1 then
    raise exception 'TESTE 9 FAIL: clínica nova sem trial do trigger';
  end if;
  raise notice 'TESTE 9 PASS (bootstrap): clínica nova nasce em trial';
end $$;

-- Apagar o tenant suspenso continua sem gate (N7, eliminação LGPD).
set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

delete from public.clinics
 where id = 'f0000012-0000-4000-8000-0000000000d0';

reset role;
set local request.jwt.claims to '{}';

do $$
declare
  v_count int;
begin
  select count(*) into v_count from public.clinics
   where id = 'f0000012-0000-4000-8000-0000000000d0';
  if v_count <> 0 then
    raise exception 'TESTE 9 FAIL: clínica suspensa não apagou (N7)';
  end if;
  select count(*) into v_count from public.patients
   where clinic_id = 'f0000012-0000-4000-8000-0000000000d0';
  if v_count <> 0 then
    raise exception 'TESTE 9 FAIL: cascata do DELETE de clínica quebrou';
  end if;
  raise notice 'TESTE 9 PASS: service_role intacto, suspensa apaga sem gate';
end $$;

-- ----------------------------------------------------------------------------
-- FIM: desfaz tudo. Se chegou aqui sem exceção, TODOS os testes
-- PASSARAM.
-- ----------------------------------------------------------------------------
rollback;

-- ============================================================================
-- Fim de 030_test_delta029.sql — 9 testes (1–9), com ROLLBACK.
-- ============================================================================
