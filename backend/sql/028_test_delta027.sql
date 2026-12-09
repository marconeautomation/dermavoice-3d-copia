-- ============================================================================
-- DermaVoice 3D/4D — Testes do delta 027 (assinatura por clínica)
-- Arquivo: backend/sql/028_test_delta027.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar > Run.
--   Pré-requisito: 001–027 aplicados. Roda numa transação que
--   termina em ROLLBACK: nada do teste permanece no banco.
--   Fixtures com UUIDs fixos prefixo f0000011- (o 026 usa
--   f0000010-; sem colisão), ON CONFLICT DO NOTHING.
--
-- Usuários de teste (os mesmos do 002/008/.../026):
--   USER_A (owner da clínica A) ......... 52b75888-a9b8-4ea0-97cf-65d3226487d5
--   USER_C (professional da clínica A) .. 32c31296-b927-4ffb-b894-eabeef0ae726
--
-- Cobertura:
--   1  clínica nova nasce em trial ~30 dias via trigger
--   2  backfill idempotente: cria p/ clínica sem assinatura e
--      re-rodar não duplica nem estende o trial
--   3  membro lê a própria assinatura/uso; não-membro não lê os
--      de outra clínica (RLS)
--   4  authenticated NÃO insere/atualiza/apaga assinatura nem uso
--      (nem o owner); privilégios conferidos
--   5  record_voice_usage soma atomicamente (service_role) e
--      authenticated não executa
--   6  apagar a clínica remove assinatura e uso (cascade)
-- ============================================================================

begin;

-- ----------------------------------------------------------------------------
-- Fixtures (postgres/SQL Editor: RLS não se aplica; triggers valem —
-- inserir as clínicas já cria as assinaturas trial via trigger).
-- ----------------------------------------------------------------------------
insert into public.clinics (id, name, specialty_mode)
values
  ('f0000011-0000-4000-8000-0000000000a0', 'Clínica A (teste 028)', 'both'),
  ('f0000011-0000-4000-8000-0000000000b0', 'Clínica B (teste 028)', 'both')
on conflict (id) do nothing;

insert into public.clinic_members (id, clinic_id, user_id, role)
values
  ('f0000011-0000-4000-8000-0000000000a1', 'f0000011-0000-4000-8000-0000000000a0', '52b75888-a9b8-4ea0-97cf-65d3226487d5', 'owner'),
  ('f0000011-0000-4000-8000-0000000000a2', 'f0000011-0000-4000-8000-0000000000a0', '32c31296-b927-4ffb-b894-eabeef0ae726', 'professional')
on conflict (clinic_id, user_id) do nothing;

-- Mês dinâmico (corrente em America/Fortaleza): desde o delta 029
-- record_voice_usage só aceita o mês corrente/anterior, e o
-- TESTE 5 soma sobre esta fixture — mês fixo quebraria a
-- reexecução fora da janela.
insert into public.voice_usage_monthly
  (clinic_id, month, seconds_used, sessions_count)
values
  ('f0000011-0000-4000-8000-0000000000a0',
   date_trunc('month', now() at time zone 'America/Fortaleza')::date,
   60, 1),
  ('f0000011-0000-4000-8000-0000000000b0',
   date_trunc('month', now() at time zone 'America/Fortaleza')::date,
   120, 2)
on conflict (clinic_id, month) do nothing;

-- ============================================================================
-- TESTE 1: clínica nova nasce em trial ~30 dias via trigger.
-- ============================================================================
insert into public.clinics (id, name, specialty_mode)
values
  ('f0000011-0000-4000-8000-0000000000c0', 'Clínica C (teste 028)', 'both')
on conflict (id) do nothing;

do $$
declare
  v_sub public.clinic_subscriptions%rowtype;
begin
  select * into v_sub
    from public.clinic_subscriptions
   where clinic_id = 'f0000011-0000-4000-8000-0000000000c0';
  if not found then
    raise exception 'TESTE 1 FAIL: clínica nova sem assinatura (trigger)';
  end if;
  if v_sub.plan <> 'trial'
     or v_sub.current_period_ends_at is not null
     or v_sub.manually_suspended
     or v_sub.voice_monthly_minutes_limit is not null then
    raise exception 'TESTE 1 FAIL: assinatura inicial inesperada (plan=%, period=%, suspended=%, limit=%)',
      v_sub.plan, v_sub.current_period_ends_at,
      v_sub.manually_suspended, v_sub.voice_monthly_minutes_limit;
  end if;
  if v_sub.trial_ends_at < now() + interval '29 days'
     or v_sub.trial_ends_at > now() + interval '31 days' then
    raise exception 'TESTE 1 FAIL: trial_ends_at fora de ~30 dias (%)',
      v_sub.trial_ends_at;
  end if;
  raise notice 'TESTE 1 PASS: clínica nova nasce em trial de ~30 dias';
end $$;

-- ============================================================================
-- TESTE 2: backfill idempotente (mesma instrução do 027 §4).
-- Simula clínica pré-delta apagando a assinatura da B, roda o
-- backfill 2x: cria 1 linha trial ~30d e a 2ª vez não muda nada.
-- ============================================================================
delete from public.clinic_subscriptions
 where clinic_id = 'f0000011-0000-4000-8000-0000000000b0';

insert into public.clinic_subscriptions (clinic_id, plan, trial_ends_at)
select id, 'trial', now() + interval '30 days'
  from public.clinics
on conflict (clinic_id) do nothing;

do $$
declare
  v_count int;
  v_trial_ends timestamptz;
begin
  select count(*), max(trial_ends_at) into v_count, v_trial_ends
    from public.clinic_subscriptions
   where clinic_id = 'f0000011-0000-4000-8000-0000000000b0';
  if v_count <> 1
     or v_trial_ends < now() + interval '29 days'
     or v_trial_ends > now() + interval '31 days' then
    raise exception 'TESTE 2 FAIL: backfill criou % linhas, trial_ends_at=%',
      v_count, v_trial_ends;
  end if;
  -- Guarda p/ comparar depois da 2ª rodada (mesma transação).
  perform set_config('dermavoice_test.trial_ends_b',
                     v_trial_ends::text, true);
  raise notice 'TESTE 2 PASS (1ª rodada): backfill criou o trial da B';
end $$;

insert into public.clinic_subscriptions (clinic_id, plan, trial_ends_at)
select id, 'trial', now() + interval '30 days'
  from public.clinics
on conflict (clinic_id) do nothing;

do $$
declare
  v_count int;
  v_trial_ends timestamptz;
begin
  select count(*), max(trial_ends_at) into v_count, v_trial_ends
    from public.clinic_subscriptions
   where clinic_id = 'f0000011-0000-4000-8000-0000000000b0';
  if v_count <> 1
     or v_trial_ends::text
        <> current_setting('dermavoice_test.trial_ends_b') then
    raise exception 'TESTE 2 FAIL: 2ª rodada duplicou/estendeu (% linhas, %)',
      v_count, v_trial_ends;
  end if;
  raise notice 'TESTE 2 PASS: backfill idempotente, sem duplicar/estender';
end $$;

-- ============================================================================
-- TESTE 3: membro lê a própria assinatura/uso; não-membro não lê
-- os de outra clínica (USER_C é professional da A, estranho à B).
-- ============================================================================
set local role authenticated;
set local request.jwt.claims to '{"sub":"32c31296-b927-4ffb-b894-eabeef0ae726","role":"authenticated"}';

do $$
declare
  v_own_sub int;
  v_other_sub int;
  v_own_usage int;
  v_other_usage int;
begin
  select count(*) into v_own_sub
    from public.clinic_subscriptions
   where clinic_id = 'f0000011-0000-4000-8000-0000000000a0';
  select count(*) into v_other_sub
    from public.clinic_subscriptions
   where clinic_id = 'f0000011-0000-4000-8000-0000000000b0';
  select count(*) into v_own_usage
    from public.voice_usage_monthly
   where clinic_id = 'f0000011-0000-4000-8000-0000000000a0';
  select count(*) into v_other_usage
    from public.voice_usage_monthly
   where clinic_id = 'f0000011-0000-4000-8000-0000000000b0';
  if v_own_sub <> 1 or v_own_usage <> 1 then
    raise exception 'TESTE 3 FAIL: membro não leu a própria (sub=%, uso=%)',
      v_own_sub, v_own_usage;
  end if;
  if v_other_sub <> 0 or v_other_usage <> 0 then
    raise exception 'TESTE 3 FAIL: não-membro leu outra clínica (sub=%, uso=%)',
      v_other_sub, v_other_usage;
  end if;
  raise notice 'TESTE 3 PASS: RLS isola assinatura e uso por clínica';
end $$;

-- ============================================================================
-- TESTE 4: authenticated não escreve (nem o owner da clínica).
-- Clínica D sem assinatura (apagada como postgres) p/ o INSERT
-- tentado não esbarrar antes na PK.
-- ============================================================================
reset role;
set local request.jwt.claims to '{}';

insert into public.clinics (id, name, specialty_mode)
values
  ('f0000011-0000-4000-8000-0000000000d0', 'Clínica D (teste 028)', 'both')
on conflict (id) do nothing;

delete from public.clinic_subscriptions
 where clinic_id = 'f0000011-0000-4000-8000-0000000000d0';

do $$
begin
  if not has_table_privilege('authenticated',
                             'public.clinic_subscriptions', 'select')
     or has_table_privilege('authenticated',
                            'public.clinic_subscriptions', 'insert')
     or has_table_privilege('authenticated',
                            'public.clinic_subscriptions', 'update')
     or has_table_privilege('authenticated',
                            'public.clinic_subscriptions', 'delete')
     or not has_table_privilege('authenticated',
                                'public.voice_usage_monthly', 'select')
     or has_table_privilege('authenticated',
                            'public.voice_usage_monthly', 'insert')
     or has_table_privilege('authenticated',
                            'public.voice_usage_monthly', 'update')
     or has_table_privilege('authenticated',
                            'public.voice_usage_monthly', 'delete')
     or has_table_privilege('anon',
                            'public.clinic_subscriptions', 'select')
     or has_table_privilege('anon',
                            'public.voice_usage_monthly', 'select')
     or not has_table_privilege('service_role',
                                'public.clinic_subscriptions', 'update')
     or not has_table_privilege('service_role',
                                'public.voice_usage_monthly', 'insert') then
    raise exception 'TESTE 4 FAIL: privilégios fora do padrão (select membro, escrita só service_role)';
  end if;
  raise notice 'TESTE 4 PASS (privilégios): escrita só service_role';
end $$;

set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_denied int := 0;
begin
  begin
    insert into public.clinic_subscriptions
      (clinic_id, plan, trial_ends_at)
    values ('f0000011-0000-4000-8000-0000000000d0', 'active',
            now() + interval '3650 days');
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  begin
    update public.clinic_subscriptions
       set manually_suspended = false,
           current_period_ends_at = now() + interval '3650 days'
     where clinic_id = 'f0000011-0000-4000-8000-0000000000a0';
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  begin
    delete from public.clinic_subscriptions
     where clinic_id = 'f0000011-0000-4000-8000-0000000000a0';
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  begin
    insert into public.voice_usage_monthly
      (clinic_id, month, seconds_used, sessions_count)
    values ('f0000011-0000-4000-8000-0000000000a0',
            date '2027-02-01', 0, 0);
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  begin
    update public.voice_usage_monthly
       set seconds_used = 0
     where clinic_id = 'f0000011-0000-4000-8000-0000000000a0';
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  begin
    delete from public.voice_usage_monthly
     where clinic_id = 'f0000011-0000-4000-8000-0000000000a0';
  exception when insufficient_privilege then
    v_denied := v_denied + 1;
  end;

  if v_denied <> 6 then
    raise exception 'TESTE 4 FAIL: %/6 escritas de authenticated barradas',
      v_denied;
  end if;
  raise notice 'TESTE 4 PASS: authenticated não escreve assinatura nem uso';
end $$;

-- ============================================================================
-- TESTE 5: record_voice_usage soma atomicamente (service_role);
-- authenticated não executa.
-- ============================================================================
set local role service_role;
set local request.jwt.claims to '{"role":"service_role"}';

do $$
declare
  v_current date :=
    date_trunc('month', now() at time zone 'America/Fortaleza')::date;
  v_prev date := (v_current - interval '1 month')::date;
  v_seconds bigint;
  v_sessions int;
begin
  -- A já tem 60s/1 sessão no mês corrente (fixture): +30 e +45.
  perform public.record_voice_usage(
    'f0000011-0000-4000-8000-0000000000a0', v_current, 30);
  perform public.record_voice_usage(
    'f0000011-0000-4000-8000-0000000000a0', v_current, 45);
  select seconds_used, sessions_count into v_seconds, v_sessions
    from public.voice_usage_monthly
   where clinic_id = 'f0000011-0000-4000-8000-0000000000a0'
     and month = v_current;
  if v_seconds <> 135 or v_sessions <> 3 then
    raise exception 'TESTE 5 FAIL: soma esperada 135s/3, obtido %s/%',
      v_seconds, v_sessions;
  end if;

  -- Mês sem linha nasce com a 1ª sessão (anterior: dentro da
  -- janela do delta 029 em qualquer data de reexecução).
  perform public.record_voice_usage(
    'f0000011-0000-4000-8000-0000000000a0', v_prev, 10);
  select seconds_used, sessions_count into v_seconds, v_sessions
    from public.voice_usage_monthly
   where clinic_id = 'f0000011-0000-4000-8000-0000000000a0'
     and month = v_prev;
  if v_seconds <> 10 or v_sessions <> 1 then
    raise exception 'TESTE 5 FAIL: mês novo esperado 10s/1, obtido %s/%',
      v_seconds, v_sessions;
  end if;
  raise notice 'TESTE 5 PASS: record_voice_usage soma atomicamente';
end $$;

set local role authenticated;
set local request.jwt.claims to '{"sub":"52b75888-a9b8-4ea0-97cf-65d3226487d5","role":"authenticated"}';

do $$
declare
  v_denied boolean := false;
begin
  if has_function_privilege(
       'authenticated',
       'public.record_voice_usage(uuid, date, integer)', 'execute')
     or has_function_privilege(
       'anon',
       'public.record_voice_usage(uuid, date, integer)', 'execute')
     or not has_function_privilege(
       'service_role',
       'public.record_voice_usage(uuid, date, integer)', 'execute') then
    raise exception 'TESTE 5 FAIL: EXECUTE de record_voice_usage fora do padrão';
  end if;

  begin
    perform public.record_voice_usage(
      'f0000011-0000-4000-8000-0000000000a0',
      date_trunc('month', now() at time zone 'America/Fortaleza')::date,
      9999);
  exception when insufficient_privilege then
    v_denied := true;
  end;
  if not v_denied then
    raise exception 'TESTE 5 FAIL: authenticated executou record_voice_usage';
  end if;
  raise notice 'TESTE 5 PASS: só service_role executa record_voice_usage';
end $$;

-- ============================================================================
-- TESTE 6: apagar a clínica remove assinatura e uso (cascade);
-- a outra clínica não é afetada.
-- ============================================================================
reset role;
set local request.jwt.claims to '{}';

delete from public.clinics
 where id = 'f0000011-0000-4000-8000-0000000000b0';

do $$
declare
  v_sub_b int;
  v_usage_b int;
  v_sub_a int;
begin
  select count(*) into v_sub_b
    from public.clinic_subscriptions
   where clinic_id = 'f0000011-0000-4000-8000-0000000000b0';
  select count(*) into v_usage_b
    from public.voice_usage_monthly
   where clinic_id = 'f0000011-0000-4000-8000-0000000000b0';
  select count(*) into v_sub_a
    from public.clinic_subscriptions
   where clinic_id = 'f0000011-0000-4000-8000-0000000000a0';
  if v_sub_b <> 0 or v_usage_b <> 0 or v_sub_a <> 1 then
    raise exception 'TESTE 6 FAIL: cascade sub_b=% uso_b=% sub_a=%',
      v_sub_b, v_usage_b, v_sub_a;
  end if;
  raise notice 'TESTE 6 PASS: cascade remove assinatura e uso da clínica';
end $$;

-- ----------------------------------------------------------------------------
-- FIM: desfaz tudo. Se chegou aqui sem exceção, TODOS os testes
-- PASSARAM.
-- ----------------------------------------------------------------------------
rollback;

-- ============================================================================
-- Fim de 028_test_delta027.sql — 6 testes (1–6), com ROLLBACK.
-- ============================================================================
