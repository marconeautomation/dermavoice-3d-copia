-- ============================================================================
-- DermaVoice 3D/4D — Parte 2 (auditoria de gargalos, 05/12/2026)
-- Arquivo: backend/sql/006_create_clinic.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Pré-requisito: 001_init_dermavoice.sql já aplicado (tabelas clinics,
--   clinic_members, trigger trg_clinics_created_by, is_clinic_creator).
--   Ordem: 001 → 003 → embed_seed.py → 002 → 004 → 005 → 006.
-- Idempotente: CREATE OR REPLACE + GRANT/REVOKE repetíveis.
--
-- POR QUE EXISTE: o POST /clinics do backend criava a clínica e o
-- membro owner em DUAS chamadas PostgREST separadas. Se a segunda
-- falhasse (rede, duplicata, erro), a clínica ficava ÓRFÃ sem owner:
-- ninguém conseguia acessá-la (clinics_select exige membership) nem
-- consertá-la (não há endpoint de "adicionar membro" para órfãos).
-- Esta função faz os DOIS inserts numa ÚNICA transação: ou a clínica
-- nasce com owner, ou não nasce. É o equivalente SQL da atomicidade
-- que o PostgREST não oferece entre tabelas.
--
-- Segurança:
-- - SECURITY DEFINER com SET search_path = public, pg_temp.
-- - p_user_id é passado pelo backend (service_role) e DEVE existir em
--   auth.users: created_by e clinic_members.user_id têm FK para
--   auth.users(id) — UUID inventado falha e nada é criado.
-- - GRANT EXECUTE só para service_role: usuário logado NÃO chama a
--   função direto (passaria a criar clínicas sem passar pelo backend);
--   o endpoint POST /clinics continua sendo a única porta de entrada.
--   O trigger trg_clinics_created_by preenche created_by com
--   auth.uid() quando NULL — aqui o backend passa created_by
--   explicitamente, porque auth.uid() é NULL para service_role.
-- - CNPJ duplicado: a UNIQUE de clinics dispara erro 23505 — o
--   backend traduz para HTTP 409.
-- ============================================================================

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
  -- Trava consultiva (revisão de segurança 05/12/2026, delta 009):
  -- a quota de 5 clínicas é um count(*) lido antes do INSERT —
  -- sem a trava, duas chamadas simultâneas do mesmo usuário leem
  -- "4 clínicas" e criam 2, burlando a quota (TOCTOU). A trava é por
  -- usuário e é liberada no fim da transação.
  perform pg_advisory_xact_lock(hashtext('create_clinic:' || p_user_id::text));

  -- Quota (M8): no máximo 5 clínicas por usuário.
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

-- EXECUTE revogado de PUBLIC (inclui anon e authenticated) e de
-- anon/authenticated/service_role explícitos, e concedido SÓ a
-- service_role. Nenhum GRANT para authenticated, por desenho:
-- usuário logado não cria clínica direto (passaria a criar sem
-- passar pelo backend); o endpoint POST /clinics é a única porta.
-- O postgres (SQL Editor) já pode executar sem GRANT. O REVOKE lista
-- os papéis explícitos (não só PUBLIC): se o 001 for re-rodado
-- depois deste arquivo, o GRANT genérico da seção 7b do 001 concede
-- EXECUTE direto a anon — e `revoke ... from public` sozinho NÃO
-- remove concessão direta (C2, revisão cirúrgica).
revoke execute on function public.create_clinic_with_owner(uuid, text, text, text, text) from anon, authenticated, service_role, public;
grant execute on function public.create_clinic_with_owner(uuid, text, text, text, text) to service_role;

-- ============================================================================
-- Verificação (bloco comentado — rodar no SQL Editor com ROLLBACK):
--
--   begin;
--   select public.create_clinic_with_owner(
--     '32c31296-b927-4ffb-b894-eabeef0ae726',  -- UUID real de auth.users
--     'Clínica Teste RPC', null, null, 'both');
--   -- esperado: 1 linha com created_by = o UUID acima.
--   select * from public.clinic_members
--    where user_id = '32c31296-b927-4ffb-b894-eabeef0ae726'
--      and role = 'owner';
--   -- esperado: 1 linha (o criador virou owner na mesma transação).
--   -- CNPJ duplicado deve falhar com 23505 e não deixar clínica órfã:
--   -- (rode 2x com o mesmo CNPJ e confira que a 2ª falha)
--   rollback;
-- ============================================================================
-- Fim de 006_create_clinic.sql
-- ============================================================================
