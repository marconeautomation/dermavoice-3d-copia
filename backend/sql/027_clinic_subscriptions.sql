-- ============================================================================
-- DermaVoice 3D/4D — Comercialização: assinatura por clínica (delta 027)
-- Arquivo: backend/sql/027_clinic_subscriptions.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Ordem: ... → 025 → 026 → 027 → 028. Pré-requisito: 001–026
--   aplicados. NÃO aplicar sem o teste 028 em seguida.
--   Idempotente: CREATE TABLE IF NOT EXISTS + CREATE OR REPLACE +
--   DROP POLICY/TRIGGER IF EXISTS + GRANT/REVOKE repetíveis +
--   backfill ON CONFLICT DO NOTHING; pode ser rodado mais de uma
--   vez sem erro e sem resetar assinatura existente.
--   ATENÇÃO (lição do 007): REVOKE de função NOVA vem DEPOIS da
--   criação dela — revogar antes dá ERROR 42883 e aborta o script
--   inteiro no SQL Editor. Se o arquivo inteiro falhar, aplique em
--   partes (cada seção é independente) e re-rode as restantes.
--   NÃO re-rodar 001 depois daqui: os GRANTs genéricos dele
--   devolvem GRANT de escrita p/ authenticated nestas tabelas
--   (o RLS sem política de escrita ainda barra, mas cai a defesa
--   em profundidade) e recriam políticas de Storage/cpf_hash.
--   NÃO re-rodar este 027 depois do 029 (varredura nº 5): ele
--   recria record_voice_usage sem os tetos e roda o backfill.
--
-- O QUE FAZ (lógica aprovada; estados derivados no backend,
-- backend/subscription.py — nenhum job muda estado no banco):
--   §1 clinic_subscriptions — 1 linha por clínica (PK clinic_id,
--      FK ON DELETE CASCADE: apagar o tenant apaga a assinatura,
--      decisão N7). plan trial/active; trial_ends_at (fim do
--      trial de 30 dias); current_period_ends_at (vencimento do
--      período pago, NULL no trial); manually_suspended (suspensão
--      manual do admin da plataforma); voice_monthly_minutes_limit
--      (NULL = padrão da env VOICE_MONTHLY_MINUTES).
--      trial → grace (7 dias após o vencimento, uso completo) →
--      suspended (somente leitura) é derivado das datas no
--      backend; reativação é manual via /admin (sem cobrança
--      automática).
--   §2 voice_usage_monthly — segundos de voz usados por clínica e
--      mês (month = 1º dia do mês civil em America/Fortaleza,
--      calculado no backend). PK (clinic_id, month), cascade.
--   §3 Trigger AFTER INSERT em clinics: clínica nova nasce em
--      trial de 30 dias (now() + 30 dias), ON CONFLICT DO NOTHING.
--   §4 Backfill: clínicas já existentes ganham trial de 30 dias a
--      partir da aplicação deste delta, ON CONFLICT DO NOTHING
--      (re-rodar não estende nem reseta trial de ninguém).
--   §5 RPC record_voice_usage: incremento atômico do uso mensal
--      (INSERT ON CONFLICT DO UPDATE somando segundos e sessões),
--      SECURITY DEFINER, EXECUTE só p/ service_role.
--
-- RLS nas duas tabelas: SELECT só p/ membro da clínica
-- (is_clinic_member); NENHUMA política de escrita p/ authenticated
-- (nem owner altera a própria assinatura direto via PostgREST —
-- escrita só pelo backend service_role, endpoints /admin).
-- GRANT select p/ authenticated, tudo p/ service_role, nada p/
-- anon/public (padrão 019/025; os default privileges do Supabase
-- concederiam tudo na criação — por isso o REVOKE explícito).
-- ============================================================================

-- ----------------------------------------------------------------------------
-- §1 — clinic_subscriptions
-- ----------------------------------------------------------------------------
create table if not exists public.clinic_subscriptions (
  clinic_id uuid primary key
    references public.clinics(id) on delete cascade,
  plan text not null default 'trial'
    check (plan in ('trial', 'active')),
  trial_ends_at timestamptz not null,
  current_period_ends_at timestamptz,
  manually_suspended boolean not null default false,
  voice_monthly_minutes_limit integer
    check (voice_monthly_minutes_limit is null
           or voice_monthly_minutes_limit > 0),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

drop trigger if exists trg_clinic_subscriptions_updated_at
  on public.clinic_subscriptions;
create trigger trg_clinic_subscriptions_updated_at
  before update on public.clinic_subscriptions
  for each row execute function public.set_updated_at();

alter table public.clinic_subscriptions enable row level security;

drop policy if exists clinic_subscriptions_select
  on public.clinic_subscriptions;
create policy clinic_subscriptions_select
  on public.clinic_subscriptions
  for select to authenticated
  using (public.is_clinic_member(clinic_id));

-- Sem escrita p/ authenticated: garante que nenhuma política de
-- escrita exista (inclusive se uma tiver sido criada à mão).
drop policy if exists clinic_subscriptions_insert
  on public.clinic_subscriptions;
drop policy if exists clinic_subscriptions_update
  on public.clinic_subscriptions;
drop policy if exists clinic_subscriptions_delete
  on public.clinic_subscriptions;

revoke all on public.clinic_subscriptions
  from anon, authenticated, public;
grant select on public.clinic_subscriptions to authenticated;
grant select, insert, update, delete
  on public.clinic_subscriptions to service_role;

-- ----------------------------------------------------------------------------
-- §2 — voice_usage_monthly
--   month é sempre o 1º dia do mês (CHECK); seconds_used/sessions_count
--   só crescem via record_voice_usage (§5).
-- ----------------------------------------------------------------------------
create table if not exists public.voice_usage_monthly (
  clinic_id uuid not null
    references public.clinics(id) on delete cascade,
  month date not null
    check (extract(day from month) = 1),
  seconds_used bigint not null default 0
    check (seconds_used >= 0),
  sessions_count integer not null default 0
    check (sessions_count >= 0),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (clinic_id, month)
);

drop trigger if exists trg_voice_usage_monthly_updated_at
  on public.voice_usage_monthly;
create trigger trg_voice_usage_monthly_updated_at
  before update on public.voice_usage_monthly
  for each row execute function public.set_updated_at();

alter table public.voice_usage_monthly enable row level security;

drop policy if exists voice_usage_monthly_select
  on public.voice_usage_monthly;
create policy voice_usage_monthly_select
  on public.voice_usage_monthly
  for select to authenticated
  using (public.is_clinic_member(clinic_id));

drop policy if exists voice_usage_monthly_insert
  on public.voice_usage_monthly;
drop policy if exists voice_usage_monthly_update
  on public.voice_usage_monthly;
drop policy if exists voice_usage_monthly_delete
  on public.voice_usage_monthly;

revoke all on public.voice_usage_monthly
  from anon, authenticated, public;
grant select on public.voice_usage_monthly to authenticated;
grant select, insert, update, delete
  on public.voice_usage_monthly to service_role;

-- ----------------------------------------------------------------------------
-- §3 — Clínica nova nasce em trial de 30 dias.
-- SECURITY DEFINER: quem cria a clínica (authenticated direto, RPC
-- create_clinic_with_owner ou service_role) não tem escrita em
-- clinic_subscriptions — o trigger grava como o dono da função.
-- ON CONFLICT DO NOTHING: nunca sobrescreve assinatura existente.
-- ----------------------------------------------------------------------------
create or replace function public.trg_clinics_create_subscription()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
  insert into public.clinic_subscriptions (clinic_id, plan, trial_ends_at)
  values (new.id, 'trial', now() + interval '30 days')
  on conflict (clinic_id) do nothing;
  return new;
end;
$$;

drop trigger if exists trg_clinics_create_subscription on public.clinics;
create trigger trg_clinics_create_subscription
  after insert on public.clinics
  for each row execute function public.trg_clinics_create_subscription();

-- REVOKE depois da criação (007/C2).
revoke execute on function public.trg_clinics_create_subscription()
  from anon, authenticated, service_role, public;

-- ----------------------------------------------------------------------------
-- §4 — Backfill: clínicas existentes ganham trial de 30 dias a
-- partir da aplicação deste delta. ON CONFLICT DO NOTHING torna o
-- delta idempotente: re-rodar não estende o trial de ninguém.
-- ----------------------------------------------------------------------------
insert into public.clinic_subscriptions (clinic_id, plan, trial_ends_at)
select id, 'trial', now() + interval '30 days'
  from public.clinics
on conflict (clinic_id) do nothing;

-- ----------------------------------------------------------------------------
-- §5 — record_voice_usage: incremento atômico do uso mensal.
-- Chamado pelo backend (service_role) ao encerrar cada sessão de
-- voz, com os segundos conectados. p_month é normalizado p/ o 1º
-- dia do mês (o backend já envia o mês de America/Fortaleza).
-- SECURITY DEFINER com search_path fixo; EXECUTE só service_role
-- (authenticated não infla nem zera o próprio uso).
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
begin
  if p_clinic_id is null or p_month is null
     or p_seconds is null or p_seconds <= 0 then
    raise exception 'record_voice_usage: parâmetros inválidos'
      using errcode = 'invalid_parameter_value';
  end if;

  insert into public.voice_usage_monthly
    (clinic_id, month, seconds_used, sessions_count)
  values (
    p_clinic_id,
    date_trunc('month', p_month)::date,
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

-- ============================================================================
-- Verificação (depois de rodar este delta):
--   1. Rodar backend/sql/028_test_delta027.sql (ROLLBACK no fim):
--      clínica nova nasce trial ~30d, backfill idempotente, membro
--      lê a própria assinatura (não-membro não lê a de outra),
--      authenticated não escreve em nenhuma das duas tabelas,
--      record_voice_usage soma atomicamente e só service_role
--      executa, cascade ao apagar a clínica.
--   2. O backend já tolera o pré-delta (trial legado sem
--      vencimento); depois deste delta, GET
--      /clinics/{id}/subscription passa a mostrar o trial real.
--   3. NÃO re-rodar 001 depois daqui (GRANTs genéricos).
-- Fim de 027_clinic_subscriptions.sql
-- ============================================================================
