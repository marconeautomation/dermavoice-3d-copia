-- ============================================================================
-- DermaVoice 3D/4D — Parte 1: Infraestrutura, Banco Multi-Tenant (LGPD) e RAG
-- Arquivo: backend/sql/001_init_dermavoice.sql
-- Prompt: PROMPT-1-MELHORADO.md v1.5 + correções v1.6 (auditoria criteriosa, 05/12/2026)
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
-- Idempotente: pode ser rodado mais de uma vez sem erro.
--
-- v1.7 (revisão cirúrgica, 05/12/2026):
--   (26) CRÍTICO C1 — anonymize_patient() (004) falhava SEMPRE via
--   service_role (auth.uid() NULL): bypass para service_role, que já
--   teve pertinência+papel verificados no endpoint.
--   (27) CRÍTICO C2 — match_clinical_protocols() era executável por
--   anon (GRANT padrão PUBLIC) e não checava pertinência: chamador
--   anônimo lia chunks privados com UUID alheio. Corrigido com
--   guarda de pertinência no início da função (plpgsql) + REVOKE
--   explícito de EXECUTE para anon em todas as funções do 001.
--   (28) A1 — removida a política patients_delete: DELETE físico de
--   paciente é proibido; só anonymize_patient() (service_role).
--   (29) M4 — clinical_sessions_insert agora exige professional_id
--   = auth.uid() (ou NULL): ninguém cria sessão se passando por
--   outro profissional.
--   (30) M3 — trigger trg_sessions_patient_active: sessão não pode
--   ser criada para paciente anonimizado.
--   (31) M9 — busca full-text: removida a promessa da Parte 2; a
--   busca é só vetorial, híbrida fica para as Partes 3/4.
--
-- v1.6 (auditoria criteriosa, 05/12/2026):
--   (22) CRÍTICO — escalonamento de owner: clinic_members_insert_self_owner
--   permitia a QUALQUER usuário logado se inserir como owner de QUALQUER
--   clínica. Corrigido com clinics.created_by + trigger + função
--   SECURITY DEFINER is_clinic_creator(): só o criador pode se inserir owner.
--   (23) CRÍTICO — protocolos/chunks globais editáveis por qualquer usuário:
--   INSERT/UPDATE com clinic_id IS NULL passavam no WITH CHECK para qualquer
--   authenticated. Base global agora só via service_role ou SQL Editor;
--   SELECT global continua liberado.
--   (24) audit_logs: removida a política de INSERT para authenticated —
--   qualquer membro poderia forjar entradas de auditoria. Só o backend
--   (service_role, que ignora o RLS) escreve; membros mantêm o SELECT.
--   (25) Storage clinical-docs: UPDATE/DELETE agora só owner/admin/
--   professional (assistant não apaga documento de consentimento).
--
-- Regras de segurança (LGPD):
-- - Isolamento multi-tenant obrigatório via clinic_id com RLS em TODAS
--   as tabelas. Buckets de Storage privados.
-- - NUNCA persistir áudio/vídeo bruto de consulta (processamento
--   efêmero em memória, nas Partes futuras).
-- - CPF NUNCA é guardado em texto claro. O hash é HMAC-SHA256 com a
--   chave secreta CPF_HMAC_KEY (mín. 32 bytes aleatórios, nunca
--   commitada), calculado SÓ pelo backend (service_role) em
--   backend/utils/privacy.py::hash_cpf(). O frontend NUNCA envia CPF;
--   a busca de paciente é sempre pelo UUID interno patients.id.
--   CPF tem só 1 bilhão de combinações: SHA-256 simples com salt é
--   quebrável por força bruta — por isso NÃO usar CPF_HASH_SALT.
-- - Aviso legal em toda tela clínica: "Apoio visual/documental. Não
--   substitui a avaliação do profissional habilitado."
--
-- v1.5: a tabela de auditoria (append-only, sem UPDATE por RLS) é a
-- ÚNICA exceção à regra de updated_at + trigger. Todas as demais
-- tabelas TÊM updated_at.
-- v1.5 (CRÍTICO): no filtro de clínica de match_clinical_protocols, o
-- parâmetro NUNCA é testado para NULL do lado esquerdo da condição.
-- A forma correta testa a COLUNA para NULL. Com o parâmetro NULL, a
-- comparação da coluna com o parâmetro resulta NULL (não TRUE), então
-- só voltam protocolos globais; com UUID, voltam globais + da clínica.
-- ============================================================================

-- ----------------------------------------------------------------------------
-- 1. Extensões
-- ----------------------------------------------------------------------------
create extension if not exists "uuid-ossp" with schema extensions;
create extension if not exists "pgcrypto" with schema extensions;
create extension if not exists "vector" with schema extensions;

-- ----------------------------------------------------------------------------
-- 2. Função de trigger updated_at (uma só, reutilizada por todas as tabelas,
--    EXCETO a tabela de auditoria, que é append-only)
-- ----------------------------------------------------------------------------
create or replace function public.set_updated_at()
returns trigger
language plpgsql
as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

-- ----------------------------------------------------------------------------
-- 3. Tabelas
-- ----------------------------------------------------------------------------

-- clinics: cnpj (unique, só dígitos, 14 chars) e cro_responsavel são
-- campos SEPARADOS. Nunca misturar os dois no mesmo campo.
create table if not exists public.clinics (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  cnpj text unique,
  cro_responsavel text,
  logo_url text,
  specialty_mode text check (specialty_mode in ('odonto', 'hof', 'both')) default 'both',
  -- v1.6: quem criou a clínica (preenchido pelo trigger trg_clinics_created_by).
  -- Sem ele, a política de bootstrap permitia a qualquer usuário se inserir
  -- como owner de qualquer clínica. NULL só para clínicas criadas como
  -- postgres (SQL Editor / seed) — nesse caso, o criador é o operador.
  created_by uuid references auth.users(id),
  created_at timestamptz default now(),
  updated_at timestamptz default now()
);

-- v1.6: em bancos onde o 001 já rodou (CREATE TABLE IF NOT EXISTS não
-- adiciona coluna), o ALTER abaixo aplica a mesma mudança.
alter table public.clinics
  add column if not exists created_by uuid references auth.users(id);

-- clinic_members: role define o poder dentro da clínica (ver matriz RLS).
create table if not exists public.clinic_members (
  id uuid primary key default gen_random_uuid(),
  clinic_id uuid not null references public.clinics(id) on delete cascade,
  user_id uuid not null references auth.users(id),
  role text check (role in ('owner', 'admin', 'professional', 'assistant')) default 'professional',
  created_at timestamptz default now(),
  updated_at timestamptz default now(),
  unique (clinic_id, user_id)
);

-- patients: soft-delete via deleted_at. NUNCA fazer DELETE físico de
-- paciente em produção: usar UPDATE ... SET deleted_at = now(),
-- full_name = 'ANONIMIZADO', cpf_hash = NULL, birth_date = NULL
-- via a função anonymize_patient(p_patient_id uuid), a ser criada na
-- Parte 2 (nesta Parte 1, só a coluna + esta regra).
-- O filtro deleted_at IS NULL NÃO é garantido pelo RLS: toda query de
-- paciente (backend e frontend) DEVE filtrar deleted_at IS NULL.
-- cpf_hash_version registra a versão da CPF_HMAC_KEY usada no hash
-- (CPF_HMAC_KEY_VERSION, default 1). Na rotação da chave, incrementar
-- a versão e re-hashear em job — sem a versão, hashes antigos ficam
-- órfãos e a busca por CPF quebra.
create table if not exists public.patients (
  id uuid primary key default gen_random_uuid(),
  clinic_id uuid not null references public.clinics(id) on delete cascade,
  full_name text not null,
  cpf_hash text,
  cpf_hash_version int default 1,
  birth_date date,
  lgpd_consent_at timestamptz,
  deleted_at timestamptz,
  created_at timestamptz default now(),
  updated_at timestamptz default now()
);

-- clinical_sessions: expression_state tem CHECK com valores fechados
-- (não texto livre). patient_id tem ON DELETE RESTRICT explícito:
-- apagar paciente com sessões deve falhar; a anonimização via
-- soft-delete é o caminho correto.
create table if not exists public.clinical_sessions (
  id uuid primary key default gen_random_uuid(),
  clinic_id uuid not null references public.clinics(id) on delete cascade,
  patient_id uuid not null references public.patients(id) on delete restrict,
  professional_id uuid references auth.users(id),
  mode text check (mode in ('odonto', 'hof')) not null,
  timeline_day int default 0 check (timeline_day >= 0),
  expression_state text default 'neutral'
    check (expression_state in ('neutral', 'smile', 'frown', 'open_mouth', 'closed_eyes', 'speaking')),
  markers_3d jsonb default '[]',
  odontogram_data jsonb default '{}',
  notes text,
  created_at timestamptz default now(),
  updated_at timestamptz default now()
);

-- clinical_protocols: clinic_id IS NULL = base global, visível para
-- todas as clínicas. A coluna embedding aqui fica LEGADA e é NULLABLE
-- para compatibilidade — a busca RAG oficial é por protocol_chunks.
-- Não gerar embedding do texto inteiro.
create table if not exists public.clinical_protocols (
  id uuid primary key default gen_random_uuid(),
  clinic_id uuid references public.clinics(id) on delete cascade,
  title text not null,
  area text check (area in ('odonto', 'hof')) not null,
  source_ref text,
  content text not null,
  embedding vector(768),
  created_at timestamptz default now(),
  updated_at timestamptz default now()
);

-- protocol_chunks: cada protocolo é dividido em chunks de 800–1200
-- caracteres com overlap de 150–200 caracteres antes de gerar o
-- embedding. embedding é NULLABLE nesta Parte 1 para permitir seed sem
-- chamar a API do Gemini — a função de busca filtra
-- WHERE embedding IS NOT NULL.
-- clinic_id é NULLABLE e herda o clinic_id do protocolo (NULL = chunk
-- de protocolo global, nunca um UUID inventado).
-- UNIQUE(protocol_id, chunk_index): a reingestão não duplica chunks.
-- A ingestão/chunking em si fica para a Parte 2.
create table if not exists public.protocol_chunks (
  id uuid primary key default gen_random_uuid(),
  protocol_id uuid not null references public.clinical_protocols(id) on delete cascade,
  clinic_id uuid references public.clinics(id) on delete cascade,
  chunk_index int not null,
  content text not null,
  embedding vector(768),
  created_at timestamptz default now(),
  updated_at timestamptz default now(),
  unique (protocol_id, chunk_index)
);

-- consent_documents: TCLEs/PDFs assinados (o arquivo fica no Storage
-- privado 'clinical-docs'; aqui fica só o caminho).
create table if not exists public.consent_documents (
  id uuid primary key default gen_random_uuid(),
  clinic_id uuid not null references public.clinics(id) on delete cascade,
  session_id uuid references public.clinical_sessions(id) on delete cascade,
  storage_path text not null,
  signed_at timestamptz,
  created_at timestamptz default now(),
  updated_at timestamptz default now()
);

-- audit_logs: append-only. Sem UPDATE/DELETE por RLS, só INSERT e
-- SELECT. Cresce sem limite: reter 180 dias e arquivar/apagar em job
-- da Parte 2; nesta Parte 1, apenas o índice
-- idx_audit_logs_clinic_created. Nesta Parte 1 não existe endpoint de
-- mutação (só /health), então a tabela nasce vazia por desenho — não
-- prometer "trilha de auditoria" no README. O escritor é o backend
-- (backend/utils/audit.py, com service_role, chamado em cada mutação
-- a partir da Parte 2), não um trigger de banco.
create table if not exists public.audit_logs (
  id uuid primary key default gen_random_uuid(),
  clinic_id uuid references public.clinics(id) on delete cascade,
  user_id uuid references auth.users(id),
  action text not null,
  resource_type text not null,
  resource_id uuid,
  created_at timestamptz default now()
);

-- ----------------------------------------------------------------------------
-- 4. Triggers updated_at (todas as tabelas, EXCETO a tabela de auditoria)
-- ----------------------------------------------------------------------------
drop trigger if exists trg_clinics_updated_at on public.clinics;
create trigger trg_clinics_updated_at
  before update on public.clinics
  for each row execute function public.set_updated_at();

drop trigger if exists trg_clinic_members_updated_at on public.clinic_members;
create trigger trg_clinic_members_updated_at
  before update on public.clinic_members
  for each row execute function public.set_updated_at();

drop trigger if exists trg_patients_updated_at on public.patients;
create trigger trg_patients_updated_at
  before update on public.patients
  for each row execute function public.set_updated_at();

drop trigger if exists trg_clinical_sessions_updated_at on public.clinical_sessions;
create trigger trg_clinical_sessions_updated_at
  before update on public.clinical_sessions
  for each row execute function public.set_updated_at();

drop trigger if exists trg_clinical_protocols_updated_at on public.clinical_protocols;
create trigger trg_clinical_protocols_updated_at
  before update on public.clinical_protocols
  for each row execute function public.set_updated_at();

drop trigger if exists trg_protocol_chunks_updated_at on public.protocol_chunks;
create trigger trg_protocol_chunks_updated_at
  before update on public.protocol_chunks
  for each row execute function public.set_updated_at();

drop trigger if exists trg_consent_documents_updated_at on public.consent_documents;
create trigger trg_consent_documents_updated_at
  before update on public.consent_documents
  for each row execute function public.set_updated_at();

-- M3 (revisão cirúrgica 05/12/2026): sessão NÃO pode ser criada para
-- paciente anonimizado (deleted_at NOT NULL). O backend já verifica
-- isso no endpoint, mas a checagem no banco é a última barreira:
-- sem ela, um INSERT direto (PostgREST com JWT, ou service_role sem
-- a checagem) criaria sessão para um paciente sem identidade.
-- Revisão de segurança 05/12/2026 (delta 009): M4 também no UPDATE
-- (professional_id/patient_id/clinic_id imutáveis para authenticated),
-- SELECT ... FOR UPDATE na linha do paciente (fecha a corrida entre
-- anonimização e criação de sessão) e coerência inter-tenant (a
-- sessão só pode apontar para paciente DA MESMA clínica).
-- A checagem do paciente só roda quando o vínculo é criado ou muda
-- (INSERT, ou UPDATE trocando patient_id/clinic_id) — um UPDATE de
-- notes/mode numa sessão cujo paciente foi anonimizado DEPOIS da
-- criação não é barrado (a sessão é preservada por desenho).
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

-- ----------------------------------------------------------------------------
-- 5. Índices
-- ----------------------------------------------------------------------------
-- Gargalo 2 (v1.1): índice composto obrigatório — sem ele,
-- is_clinic_member() faz scan por linha e o RLS fica lento.
create index if not exists idx_clinic_members_user_clinic
  on public.clinic_members (user_id, clinic_id);
create index if not exists idx_clinic_members_clinic
  on public.clinic_members (clinic_id);

create index if not exists idx_audit_logs_clinic_created
  on public.audit_logs (clinic_id, created_at desc);
create index if not exists idx_patients_cpf_hash
  on public.patients (clinic_id, cpf_hash);

-- v1.2 LGPD: paciente anonimizado (deleted_at NOT NULL) não bloqueia
-- um novo cadastro com o mesmo CPF, e não reaparece em listagens
-- que filtram deleted_at IS NULL.
create unique index if not exists idx_patients_cpf_hash_active
  on public.patients (clinic_id, cpf_hash)
  where deleted_at is null and cpf_hash is not null;

-- clinic_id em todas as tabelas de tenant.
create index if not exists idx_patients_clinic
  on public.patients (clinic_id);
create index if not exists idx_clinical_sessions_clinic
  on public.clinical_sessions (clinic_id);
create index if not exists idx_clinical_sessions_patient
  on public.clinical_sessions (patient_id);
create index if not exists idx_clinical_protocols_clinic
  on public.clinical_protocols (clinic_id);
create index if not exists idx_protocol_chunks_clinic
  on public.protocol_chunks (clinic_id);
create index if not exists idx_consent_documents_clinic
  on public.consent_documents (clinic_id);
create index if not exists idx_audit_logs_clinic
  on public.audit_logs (clinic_id);

-- Índices de FK (v1.3): sem eles, JOIN e DELETE CASCADE ficam lentos.
create index if not exists idx_protocol_chunks_protocol
  on public.protocol_chunks (protocol_id);
create index if not exists idx_consent_documents_session
  on public.consent_documents (session_id);
create index if not exists idx_clinical_sessions_professional
  on public.clinical_sessions (professional_id);
create index if not exists idx_audit_logs_user
  on public.audit_logs (user_id);

-- HNSW na busca RAG principal (v1.1/v1.2): parâmetros explícitos.
create index if not exists idx_protocol_chunks_embedding_hnsw
  on public.protocol_chunks
  using hnsw (embedding vector_cosine_ops)
  with (m = 16, ef_construction = 64);

-- ----------------------------------------------------------------------------
-- 6. Helpers de RLS (SQL exato da v1.4 — copiar verbatim)
--    Usar (SELECT auth.uid()) dentro das duas funções, nunca
--    auth.uid() direto. clinic_role() retorna text ou NULL (não-membro).
-- ----------------------------------------------------------------------------
create or replace function public.is_clinic_member(p_clinic_id uuid)
returns boolean
language sql
stable
security definer
set search_path = public, pg_temp
as $$
  select exists (
    select 1 from public.clinic_members
    where clinic_id = p_clinic_id and user_id = (select auth.uid())
  );
$$;

create or replace function public.clinic_role(p_clinic_id uuid)
returns text
language sql
stable
security definer
set search_path = public, pg_temp
as $$
  select role from public.clinic_members
  where clinic_id = p_clinic_id and user_id = (select auth.uid())
  limit 1;
$$;

-- v1.6: o usuário logado é o CRIADOR desta clínica? SECURITY DEFINER
-- (ignora o RLS): a checagem direta em public.clinics falharia, porque
-- clinics_select exige is_clinic_member() — e o criador ainda não é
-- membro da clínica que acabou de criar.
create or replace function public.is_clinic_creator(p_clinic_id uuid)
returns boolean
language sql
stable
security definer
set search_path = public, pg_temp
as $$
  select exists (
    select 1 from public.clinics
    where id = p_clinic_id and created_by = (select auth.uid())
  );
$$;

-- v1.6: preenche clinics.created_by com o usuário logado no INSERT.
-- Roda como dono da tabela; auth.uid() é NULL quando o INSERT é feito
-- como postgres (SQL Editor / seed) — nesse caso created_by fica NULL.
create or replace function public.set_clinic_created_by()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
  new.created_by := coalesce(new.created_by, auth.uid());
  return new;
end;
$$;

drop trigger if exists trg_clinics_created_by on public.clinics;
create trigger trg_clinics_created_by
  before insert on public.clinics
  for each row execute function public.set_clinic_created_by();

-- v1.6 (backfill, só afeta clínicas já existentes sem criador):
-- o owner atual da clínica passa a ser registrado como criador.
update public.clinics c
set created_by = (
  select cm.user_id from public.clinic_members cm
  where cm.clinic_id = c.id and cm.role = 'owner'
  order by cm.created_at asc limit 1
)
where c.created_by is null;

-- ----------------------------------------------------------------------------
-- 7. RLS: habilitar em todas as tabelas
-- ----------------------------------------------------------------------------
alter table public.clinics enable row level security;
alter table public.clinic_members enable row level security;
alter table public.patients enable row level security;
alter table public.clinical_sessions enable row level security;
alter table public.clinical_protocols enable row level security;
alter table public.protocol_chunks enable row level security;
alter table public.consent_documents enable row level security;
alter table public.audit_logs enable row level security;

-- ----------------------------------------------------------------------------
-- 7b. GRANTs (correção descoberta na execução, 05/12/2026)
--     Sem eles, o PostgREST retorna 403 "permission denied for table
--     protocol_chunks" até para o service_role: o RLS sozinho não dá
--     privilégio de tabela, ele só filtra o que o privilégio permite.
--     O RLS continua sendo a proteção — o GRANT só permite chegar até
--     ele. service_role bypassa o RLS; anon/authenticated passam
--     pelas políticas.
-- ----------------------------------------------------------------------------
grant usage on schema public to anon, authenticated, service_role;
grant select, insert, update, delete on all tables in schema public to authenticated, service_role;
grant select on all tables in schema public to anon;
grant usage, select on all sequences in schema public to authenticated, service_role;
-- C2 (revisão cirúrgica 05/12/2026): EXECUTE de funções NÃO vai para
-- anon. A forma antiga (com anon) deixava match_clinical_protocols
-- executável por chamador anônimo — e a função é SECURITY DEFINER.
-- O bloco explícito da seção 11 revoga/concede por função.
-- S5 (revisão de segurança 05/12/2026, delta 009): o GRANT genérico
-- "all functions ... to authenticated, service_role" FOI REMOVIDO
-- daqui. Ele reabria purge_audit_logs e create_clinic_with_owner
-- para qualquer usuário logado toda vez que o 001 era re-rodado
-- depois do 007 (o §11 não revoga essas duas). As funções que
-- authenticated precisa executar (is_clinic_member, clinic_role,
-- is_clinic_creator, storage_clinic_id, match_clinical_protocols)
-- já têm GRANT explícito na seção 11; funções de trigger não
-- precisam de GRANT a usuário.

-- ----------------------------------------------------------------------------
-- 8. Políticas RLS
--    Forma correta (v1.3): (SELECT auth.uid()) em toda política, papel
--    declarado (FOR ... TO authenticated), WITH CHECK obrigatório no
--    INSERT/UPDATE. anon não escreve em nenhuma tabela de tenant.
--
--    Matriz por papel (v1.2):
--    - DELETE em patients e clinical_sessions: só owner ou admin.
--    - UPDATE/INSERT em patients, clinical_sessions e
--      clinical_protocols (da própria clínica): owner, admin,
--      professional.
--    - assistant: só SELECT e INSERT em clinical_sessions (não apaga
--      paciente, não edita protocolo).
--    - DELETE em clinics e clinic_members: só owner.
-- ----------------------------------------------------------------------------

-- ---- clinics ----
drop policy if exists clinics_select on public.clinics;
create policy clinics_select on public.clinics
  for select to authenticated
  using (public.is_clinic_member(id));

-- Bootstrap da 1ª clínica (v1.3): qualquer usuário logado pode criar
-- uma clínica. Se o INSERT exigisse is_clinic_member(), ninguém
-- conseguiria criar a primeira clínica, porque ainda não é membro
-- de nenhuma — o primeiro login do sistema travaria.
drop policy if exists clinics_insert on public.clinics;
create policy clinics_insert on public.clinics
  for insert to authenticated
  with check (true);

drop policy if exists clinics_update on public.clinics;
create policy clinics_update on public.clinics
  for update to authenticated
  using (public.clinic_role(id) in ('owner', 'admin'))
  with check (public.clinic_role(id) in ('owner', 'admin'));

drop policy if exists clinics_delete on public.clinics;
create policy clinics_delete on public.clinics
  for delete to authenticated
  using (public.clinic_role(id) = 'owner');

-- ---- clinic_members ----
drop policy if exists clinic_members_select on public.clinic_members;
create policy clinic_members_select on public.clinic_members
  for select to authenticated
  using (public.is_clinic_member(clinic_id));

-- Bootstrap (v1.3) + v1.6: o criador se insere como owner da clínica que
-- acabou de criar — e SÓ dela. A forma antiga (só user_id = auth.uid()
-- AND role = 'owner') permitia a qualquer usuário se inserir como owner
-- de QUALQUER clínica. O is_clinic_creator() trava isso.
drop policy if exists clinic_members_insert_self_owner on public.clinic_members;
create policy clinic_members_insert_self_owner on public.clinic_members
  for insert to authenticated
  with check (user_id = (select auth.uid()) and role = 'owner'
    and public.is_clinic_creator(clinic_id));

-- owner/admin adicionam outros membros.
drop policy if exists clinic_members_insert_by_owner_admin on public.clinic_members;
create policy clinic_members_insert_by_owner_admin on public.clinic_members
  for insert to authenticated
  with check (public.clinic_role(clinic_id) in ('owner', 'admin'));

drop policy if exists clinic_members_update on public.clinic_members;
create policy clinic_members_update on public.clinic_members
  for update to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin'))
  with check (public.clinic_role(clinic_id) in ('owner', 'admin'));

drop policy if exists clinic_members_delete on public.clinic_members;
create policy clinic_members_delete on public.clinic_members
  for delete to authenticated
  using (public.clinic_role(clinic_id) = 'owner');

-- ---- patients ----
drop policy if exists patients_select on public.patients;
create policy patients_select on public.patients
  for select to authenticated
  using (public.is_clinic_member(clinic_id));

drop policy if exists patients_insert on public.patients;
create policy patients_insert on public.patients
  for insert to authenticated
  with check (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'));

drop policy if exists patients_update on public.patients;
create policy patients_update on public.patients
  for update to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'))
  with check (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'));

-- A1 (revisão cirúrgica 05/12/2026): NÃO existe política de DELETE em
-- patients. DELETE físico de paciente é proibido por desenho (LGPD):
-- o único caminho é a anonimização via anonymize_patient() (004),
-- que o backend chama com service_role. Com a política, um owner/
-- admin poderia apagar o paciente (e, por RESTRICT, falharia com
-- sessões — ou apagaria o histórico se não houvesse). Sem política,
-- DELETE por authenticated é negado por padrão (0 linhas, sem erro).
-- O DROP abaixo garante a remoção em bancos onde o 001 já rodou.
drop policy if exists patients_delete on public.patients;

-- ---- clinical_sessions ----
drop policy if exists clinical_sessions_select on public.clinical_sessions;
create policy clinical_sessions_select on public.clinical_sessions
  for select to authenticated
  using (public.is_clinic_member(clinic_id));

-- assistant pode INSERT em clinical_sessions (só SELECT e INSERT).
-- M4 (revisão cirúrgica 05/12/2026): professional_id tem que ser o
-- próprio usuário (ou NULL). Antes, qualquer membro podia criar uma
-- sessão se passando por OUTRO profissional da clínica.
drop policy if exists clinical_sessions_insert on public.clinical_sessions;
create policy clinical_sessions_insert on public.clinical_sessions
  for insert to authenticated
  with check (
    public.is_clinic_member(clinic_id)
    and (professional_id is null or professional_id = (select auth.uid()))
  );

drop policy if exists clinical_sessions_update on public.clinical_sessions;
create policy clinical_sessions_update on public.clinical_sessions
  for update to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'))
  with check (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'));

drop policy if exists clinical_sessions_delete on public.clinical_sessions;
create policy clinical_sessions_delete on public.clinical_sessions
  for delete to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin'));

-- ---- clinical_protocols ----
-- SELECT permite clinic_id IS NULL (base global) ou membro da clínica.
drop policy if exists clinical_protocols_select on public.clinical_protocols;
create policy clinical_protocols_select on public.clinical_protocols
  for select to authenticated
  using (clinic_id is null or public.is_clinic_member(clinic_id));

drop policy if exists clinical_protocols_insert on public.clinical_protocols;
create policy clinical_protocols_insert on public.clinical_protocols
  for insert to authenticated
  -- v1.6: SEM o bypass "clinic_id is null" — ele permitia a qualquer
  -- usuário logado criar/editar protocolos GLOBAIS (base compartilhada
  -- por todas as clínicas). Global só via service_role (ingestão) ou
  -- SQL Editor. O SELECT global continua liberado (ver select acima).
  with check (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'));

drop policy if exists clinical_protocols_update on public.clinical_protocols;
create policy clinical_protocols_update on public.clinical_protocols
  for update to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'))
  with check (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'));

drop policy if exists clinical_protocols_delete on public.clinical_protocols;
create policy clinical_protocols_delete on public.clinical_protocols
  for delete to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin'));

-- ---- protocol_chunks ----
drop policy if exists protocol_chunks_select on public.protocol_chunks;
create policy protocol_chunks_select on public.protocol_chunks
  for select to authenticated
  using (clinic_id is null or public.is_clinic_member(clinic_id));

drop policy if exists protocol_chunks_insert on public.protocol_chunks;
create policy protocol_chunks_insert on public.protocol_chunks
  for insert to authenticated
  -- v1.6: idem protocolos — sem bypass de global (ver comentário acima).
  with check (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'));

drop policy if exists protocol_chunks_update on public.protocol_chunks;
create policy protocol_chunks_update on public.protocol_chunks
  for update to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'))
  with check (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'));

drop policy if exists protocol_chunks_delete on public.protocol_chunks;
create policy protocol_chunks_delete on public.protocol_chunks
  for delete to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin'));

-- ---- consent_documents ----
drop policy if exists consent_documents_select on public.consent_documents;
create policy consent_documents_select on public.consent_documents
  for select to authenticated
  using (public.is_clinic_member(clinic_id));

drop policy if exists consent_documents_insert on public.consent_documents;
create policy consent_documents_insert on public.consent_documents
  for insert to authenticated
  with check (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'));

drop policy if exists consent_documents_update on public.consent_documents;
create policy consent_documents_update on public.consent_documents
  for update to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'))
  with check (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'));

drop policy if exists consent_documents_delete on public.consent_documents;
create policy consent_documents_delete on public.consent_documents
  for delete to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin'));

-- ---- audit_logs ----
-- Só SELECT para membros. NÃO criar política de INSERT para authenticated:
-- v1.6 — ela permitia a qualquer membro forjar entradas de auditoria na
-- própria clínica. Quem escreve é só o backend com service_role
-- (backend/utils/audit.py), que ignora o RLS. Sem política de INSERT,
-- o INSERT por authenticated é negado por padrão. Sem UPDATE/DELETE
-- por RLS: tabela append-only.
drop policy if exists audit_logs_select on public.audit_logs;
create policy audit_logs_select on public.audit_logs
  for select to authenticated
  using (public.is_clinic_member(clinic_id));

drop policy if exists audit_logs_insert on public.audit_logs;

-- ----------------------------------------------------------------------------
-- 9. Função match_clinical_protocols (busca RAG oficial — v1.5)
--    Busca em protocol_chunks, não no protocolo inteiro.
--    SECURITY DEFINER com search_path fixo: ela ignora o RLS, então o
--    filtro por clínica/área dentro dela é a ÚNICA proteção.
--    "Híbrido" nesta Parte 1 = vetorial + filtro por clínica/área;
--    a busca é SÓ vetorial — busca full-text/híbrida fica para as
--    Partes 3/4 (a promessa de full-text na Parte 2 foi removida na
--    revisão cirúrgica de 05/12/2026, M9).
--    C2 (revisão cirúrgica 05/12/2026): a guarda de pertinência no
--    início é obrigatória — sem ela, QUALQUER chamador (inclusive
--    anon) lia chunks PRIVADOS passando o UUID de uma clínica alheia
--    (confirmado ao vivo). A função é plpgsql (não sql) justamente
--    para poder fazer essa checagem antes da consulta.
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

  -- Piso/teto internos (revisão de segurança 05/12/2026, delta 009):
  -- o piso 0,70 só existia na API; a RPC direta aceitava threshold 0
  -- (dump em massa) e count arbitrário (DoS). Vetor zero/nulo: o
  -- pgvector retorna NaN na distância cosseno e NaN >= 0,70 é TRUE.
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

-- ----------------------------------------------------------------------------
-- v1.6: extrai o clinic_id do path do Storage com guarda GARANTIDA.
-- A guarda v1.4 (regex AND cast no mesmo AND) não garantia a ordem de
-- avaliação: o Postgres pode avaliar o cast antes do regex e o path
-- malformado geraria erro 500 em vez de negação. O CASE abaixo garante
-- a ordem — path fora do formato retorna NULL (negado), nunca erro.
create or replace function public.storage_clinic_id(p_name text)
returns uuid
language sql
stable
security definer
set search_path = public, pg_temp
as $$
  select case
    when (storage.foldername(p_name))[1] ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    then ((storage.foldername(p_name))[1])::uuid
    else null
  end;
$$;

-- ----------------------------------------------------------------------------
-- 10. Storage: bucket privado 'clinical-docs'
--     Path obrigatório: <clinic_id>/<session_id>/<arquivo>.pdf
--     Limite de 50 MB por arquivo, só PDF (regra a validar no backend
--     na Parte 2). Guarda v1.6: o 1º segmento do path passa por
--     storage_clinic_id() (CASE com regex) antes de qualquer cast —
--     path fora do formato é negado, não gera erro 500.
-- ----------------------------------------------------------------------------
insert into storage.buckets (id, name, public)
values ('clinical-docs', 'clinical-docs', false)
on conflict (id) do nothing;

drop policy if exists "clinical-docs select" on storage.objects;
create policy "clinical-docs select" on storage.objects
  for select to authenticated
  using (
    bucket_id = 'clinical-docs'
    and public.is_clinic_member(public.storage_clinic_id(name))
  );

drop policy if exists "clinical-docs insert" on storage.objects;
create policy "clinical-docs insert" on storage.objects
  for insert to authenticated
  with check (
    bucket_id = 'clinical-docs'
    and public.is_clinic_member(public.storage_clinic_id(name))
  );

drop policy if exists "clinical-docs update" on storage.objects;
create policy "clinical-docs update" on storage.objects
  for update to authenticated
  using (
    bucket_id = 'clinical-docs'
    -- v1.6: assistant não altera documento de consentimento (só
    -- owner/admin/professional, como em consent_documents).
    and public.clinic_role(public.storage_clinic_id(name)) in ('owner', 'admin', 'professional')
  )
  with check (
    bucket_id = 'clinical-docs'
    and public.clinic_role(public.storage_clinic_id(name)) in ('owner', 'admin', 'professional')
  );

drop policy if exists "clinical-docs delete" on storage.objects;
create policy "clinical-docs delete" on storage.objects
  for delete to authenticated
  using (
    bucket_id = 'clinical-docs'
    -- v1.6: idem update — assistant não apaga documento de consentimento.
    and public.clinic_role(public.storage_clinic_id(name)) in ('owner', 'admin', 'professional')
  );

-- ----------------------------------------------------------------------------
-- 11. EXECUTE explícito das funções (C2, revisão cirúrgica 05/12/2026)
--     O GRANT genérico da seção 7b ("all functions ... to anon,
--     authenticated, service_role") e o GRANT padrão do Postgres para
--     funções novas (PUBLIC) deixavam TODAS as funções executáveis
--     por anon — inclusive match_clinical_protocols, que é SECURITY
--     DEFINER e ignora o RLS. Foi assim que um chamador ANÔNIMO leu
--     chunk de protocolo PRIVADO passando o UUID da clínica (C2,
--     confirmado ao vivo). Este bloco fecha isso de forma explícita:
--     revoga de todos (anon, authenticated, service_role, public) e
--     concede só o necessário. Funções de trigger não recebem GRANT
--     a usuário: o trigger é disparado pelo sistema, não por chamada
--     direta — o UPDATE continua funcionando (coberto pelo 008).
--     Este bloco DEVE ficar no fim do arquivo, depois de todas as
--     funções (a seção 7b só concede às funções que já existem
--     naquele ponto; match/storage_clinic_id nascem depois dela).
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

-- ============================================================================
-- Fim de 001_init_dermavoice.sql (v1.7 — revisão cirúrgica 05/12/2026)
-- Próximos passos: rodar 003_seed_example.sql e, para testar o RAG,
-- python backend/scripts/embed_seed.py (gera os embeddings dos chunks
-- do seed). Sem esse passo, match_clinical_protocols retorna vazio
-- por desenho — marcar o teste do RAG como "não verificado", não
-- como "passou". Depois, rodar 002_test_rls_isolation.sql.
-- ============================================================================
