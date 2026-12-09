-- ============================================================================
-- DermaVoice 3D/4D — Parte 2: Retenção de audit_logs (purga de 180 dias)
-- Arquivo: backend/sql/005_audit_retention.sql
-- Prompt: Parte 2 (executor SQL), 05/12/2026
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Pré-requisito: 001_init_dermavoice.sql já aplicado (a função depende
--   de public.audit_logs, criada no 001). Ordem de execução: 001 → 003
--   → embed_seed.py → 002 → 004 → 005 (ver backend/sql/README.md).
-- Idempotente: CREATE OR REPLACE + GRANT/REVOKE repetíveis; pode ser
--   rodado mais de uma vez sem erro. Chamar a função sem nada a apagar
--   retorna 0 (não é erro).
--
-- Por que existe esta função:
-- - audit_logs é append-only (sem UPDATE/DELETE por RLS) e cresce sem
--   limite — cada mutação do backend a partir da Parte 2 escreve uma
--   linha (backend/utils/audit.py::log_action). Sem purga, a tabela
--   cresce indefinidamente no plano Free do Supabase.
-- - Retenção definida: 180 dias (padrão do parâmetro). Linhas com
--   created_at mais antigo que now() - 180 dias são apagadas.
--   180 dias é o débito documentado desde a Parte 1 (ver comentário
--   da tabela audit_logs no 001 e o docstring de audit.py).
--
-- AGENDAMENTO — o Supabase Free NÃO tem pg_cron:
-- - pg_cron (agendador de jobs dentro do Postgres) só existe no plano
--   Pro do Supabase. No plano Free deste projeto NÃO há como criar um
--   job `select public.purge_audit_logs()` agendado no banco.
-- - Opções até o upgrade / Partes 3-4:
--   (a) Chamada HTTP periódica ao backend (endpoint futuro, ex.:
--       POST /admin/purge-audit-logs, protegido por service_role ou
--       chave de admin, chamado por um agendador externo — cron do
--       servidor, GitHub Actions schedule, etc.). O endpoint ainda
--       NÃO existe: fica para as Partes 3/4.
--   (b) Execução MANUAL mensal no SQL Editor (funciona hoje, sem
--       código novo):
--         select public.purge_audit_logs();
--       O retorno é o nº de linhas apagadas. Repetir todo mês (ou
--       com o parâmetro explícito, ex.: select
--       public.purge_audit_logs(90); para reter só 90 dias).
-- - O job AUTOMÁTICO fica para a Parte 3/4 ou para o upgrade do
--   Supabase para o plano Pro (onde o pg_cron pode ser habilitado).
--   Até lá, a opção (b) é o procedimento operacional — registrar a
--   execução mensal como rotina, não como "um dia a gente faz".
--
-- ATENÇÃO — a purga ARQUIVA antes de apagar (revisão de segurança
-- 05/12/2026, delta 009): as linhas vencidas são copiadas para
-- audit_logs_archive (mesma estrutura + archived_at) antes do
-- DELETE, e a própria purga é registrada em audit_logs
-- (action 'audit.purge', sem clinic_id — é operação de sistema).
-- O arquivo não tem política de SELECT: só service_role/SQL Editor
-- lê. Sem ele, a purga destruía evidência sem deixar rastro.
-- ============================================================================

-- ----------------------------------------------------------------------------
-- Tabela de arquivo morto (revisão de segurança 05/12/2026, delta
-- 009): mesma estrutura de audit_logs + archived_at. RLS ativo sem
-- política de SELECT — arquivo só via service_role/SQL Editor.
-- O GRANT é necessário porque a tabela nasce DEPOIS do GRANT
-- genérico da seção 7b do 001 (que só cobre tabelas existentes
-- naquele ponto); sem ele, nem service_role lê o arquivo.
-- ----------------------------------------------------------------------------
create table if not exists public.audit_logs_archive (like public.audit_logs including all);
alter table public.audit_logs_archive
  add column if not exists archived_at timestamptz default now();
alter table public.audit_logs_archive enable row level security;
grant select, insert, delete on public.audit_logs_archive to service_role;

-- ----------------------------------------------------------------------------
-- Função: public.purge_audit_logs(p_retention_days int DEFAULT 180)
--   RETURNS int
--
-- Assinatura (o backend / operador vai chamar exatamente assim):
--   select public.purge_audit_logs();        -- retém 180 dias (padrão)
--   select public.purge_audit_logs(90);      -- retém 90 dias
--   select public.purge_audit_logs(365);     -- retém 1 ano
--
-- Comportamento:
-- - Linhas vencidas são ARQUIVADAS em audit_logs_archive antes do
--   DELETE, e a própria purga é registrada em audit_logs
--   (action 'audit.purge', sem clinic_id). Retorna o nº de linhas
--   apagadas (0 se não havia nada vencido).
-- - p_retention_days NULL ou negativo é erro de uso: RAISE EXCEPTION
--   em vez de apagar silenciosamente tudo (com make_interval de dias
--   negativos, o corte ficaria no futuro e apagaria linhas recentes —
--   o guarda abaixo impede isso). p_retention_days = 0 é permitido:
--   apaga tudo com created_at < now() (uso deliberado, ex.: limpeza
--   total antes de um teste — usar com consciência).
-- - Idempotente no sentido operacional: rodar duas vezes seguidas
--   apaga na 1ª e retorna 0 na 2ª.
--
-- Segurança / quem pode chamar:
-- - SECURITY DEFINER com SET search_path = public, pg_temp: a função
--   ignora o RLS (audit_logs não tem política de DELETE para
--   authenticated de qualquer forma — tabela append-only). Sem o
--   SECURITY DEFINER, o DELETE dentro da função seria barrado pelo
--   RLS para qualquer papel.
-- - NÃO há GRANT EXECUTE para authenticated (e o EXECUTE é revogado
--   de PUBLIC, o que inclui anon): nenhum usuário logado consegue
--   chamar a função nem apagar a trilha de auditoria da própria
--   clínica — apagar auditoria seria apagar a prova das próprias
--   ações. Só service_role (backend com a chave de serviço) e o
--   postgres do SQL Editor podem executar.
-- - O backend deve expor a purga, se expor, somente num endpoint de
--   admin protegido — NUNCA num endpoint aberto a qualquer usuário
--   autenticado.
-- ----------------------------------------------------------------------------
create or replace function public.purge_audit_logs(p_retention_days int default 180)
returns int
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_deleted int := 0;
begin
  -- Guarda contra uso errado: NULL ou negativo apagaria linhas
  -- recentes (corte no futuro) ou teria semântica indefinida.
  if p_retention_days is null then
    raise exception 'p_retention_days não pode ser nulo (padrão: 180 dias)';
  end if;

  if p_retention_days < 0 then
    raise exception 'p_retention_days deve ser maior ou igual a 0, recebido %', p_retention_days;
  end if;

  -- Arquiva as linhas vencidas antes de apagar (F10).
  insert into public.audit_logs_archive
  select *, now() from public.audit_logs
   where created_at < now() - make_interval(days => p_retention_days);

  delete from public.audit_logs
   where created_at < now() - make_interval(days => p_retention_days);

  get diagnostics v_deleted = row_count;

  -- Registra a própria purga (action 'audit.purge', sem clinic_id:
  -- é operação de sistema). Se nada foi apagado, ainda assim há
  -- registro — a execução da purga deixa rastro.
  insert into public.audit_logs (clinic_id, user_id, action, details)
  values (null, null, 'audit.purge',
          jsonb_build_object('retention_days', p_retention_days,
                             'archived_rows', v_deleted));

  return v_deleted;
end;
$$;

-- EXECUTE revogado de PUBLIC (inclui anon e authenticated) e de
-- anon/authenticated/service_role explícitos, e concedido SÓ a
-- service_role. Nenhum GRANT para authenticated, por desenho:
-- usuário logado não apaga trilha de auditoria. O postgres (dono da
-- função / SQL Editor) já pode executar sem GRANT. O REVOKE lista os
-- papéis explícitos (não só PUBLIC): se o 001 for re-rodado depois
-- deste arquivo, o GRANT genérico da seção 7b do 001 concede EXECUTE
-- direto a anon — e `revoke ... from public` sozinho NÃO remove
-- concessão direta (C2, revisão cirúrgica).
revoke execute on function public.purge_audit_logs(int) from anon, authenticated, service_role, public;
grant execute on function public.purge_audit_logs(int) to service_role;

-- ============================================================================
-- Verificação (bloco comentado — rodar no SQL Editor; NÃO apaga nada
-- real se não houver linhas vencidas; o exemplo usa ROLLBACK):
--
--   begin;
--   -- 1. Contar o que seria apagado com a retenção padrão (180 dias):
--   --    select count(*) from public.audit_logs
--   --     where created_at < now() - make_interval(days => 180);
--   -- 2. Rodar a purga (retorno = nº de linhas apagadas):
--   --    select public.purge_audit_logs();       -- ex.: 0
--   --    select public.purge_audit_logs(365);    -- ex.: 0
--   -- 3. Parâmetro inválido deve dar erro, sem apagar nada:
--   --    select public.purge_audit_logs(-1);     -- RAISE EXCEPTION
--   --    select public.purge_audit_logs(null);   -- RAISE EXCEPTION
--   rollback;
--
--   Como usuário authenticated (não service_role), o passo 2 deve
--   falhar com "permission denied for function purge_audit_logs" —
--   esse é o comportamento esperado, não um bug.
-- ============================================================================
-- Fim de 005_audit_retention.sql
-- ============================================================================
