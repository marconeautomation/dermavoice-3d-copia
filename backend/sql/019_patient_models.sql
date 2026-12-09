-- ============================================================================
-- DermaVoice 3D/4D — Importação de modelos 3D reais: delta 019
-- Arquivo: backend/sql/019_patient_models.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Ordem de execução: 001 → 003 → embed_seed.py → 002 → 004 → 005
--   → 006 → 007 → 008 → 009 → 010 → 011 → 012 → 013 → 014 → 015
--   → 016 → 017 → 018 → 019 → 020.
--   Pré-requisito: 001–018 já aplicados. NÃO aplicar sem o teste 020
--   em seguida.
-- Idempotente: CREATE TABLE/INDEX IF NOT EXISTS + CREATE OR REPLACE
--   + DROP POLICY/TRIGGER IF EXISTS + GRANT/REVOKE repetíveis +
--   bucket com ON CONFLICT DO UPDATE; pode ser rodado mais de uma
--   vez sem erro. ATENÇÃO (lição do 007): o REVOKE de uma função
--   NOVA vem DEPOIS da criação dela — revogar antes dá ERROR 42883
--   e aborta o script inteiro no SQL Editor. Se o arquivo inteiro
--   falhar, aplique em partes (cada seção é independente) e re-rode
--   as partes restantes.
-- ATENÇÃO 2 — NÃO re-rodar deltas antigos depois deste (regra geral
--   do README de sql/): em especial 001 (recria políticas/GRANTs
--   antigos), 005/007/009/011/015/017 (recriam funções/políticas
--   superadas). Este delta só ADICIONA objetos novos
--   (patient_models + bucket patient-models); nenhum objeto
--   existente é alterado.
--
-- O QUE FAZ (importação de modelos 3D reais, backend/routers/models.py):
--   §1 patient_models — metadados do modelo importado (stl/ply/glb/
--      obj, até 30 MiB = 31457280 bytes). clinic_id ON DELETE
--      CASCADE (apagar o tenant apaga os dados dele, decisão N7);
--      patient_id ON DELETE RESTRICT (anonimizar não apaga o
--      modelo; DELETE físico de paciente continua inexistente, A1);
--      session_id ON DELETE CASCADE (como consent_documents/
--      treatment_budgets — o objeto no Storage é limpo pelo
--      backend no DELETE de sessão/clínica via Storage API).
--      CHECKs de kind/format/size_bytes/display_name, índices
--      (clinic_id+created_at desc p/ a listagem, patient, session,
--      created_by), RLS (SELECT membro; INSERT/UPDATE owner/admin/
--      professional com created_by NULL ou o próprio usuário no
--      INSERT; DELETE só owner/admin), GRANTs explícitos e revoke
--      de anon.
--   §2 triggers: clinic_id imutável e created_by imutável p/
--      authenticated (padrões N2 do 013 / P4 do 017) + coerência
--      (paciente/sessão da MESMA clínica, sessão do paciente e
--      paciente anonimizado barrado no INSERT/troca de vínculo,
--      padrão P1/P2 do 017). REVOKE depois de cada CREATE.
--   §3 bucket privado patient-models (30 MiB, mimes model/stl,
--      model/ply, model/gltf-binary, model/obj) + 4 políticas de
--      storage.objects via storage_clinic_id(): SELECT p/ membro,
--      INSERT/UPDATE owner/admin/professional, DELETE só
--      owner/admin. Path obrigatório (validado no backend):
--      <clinic_id>/<session_id|sem-sessao>/<model_id>.<ext>, só
--      UUIDs — nenhuma string do cliente entra no path.
-- ============================================================================

-- ----------------------------------------------------------------------------
-- §1 — patient_models
--   display_name: nome original sanitizado no backend (basename, sem
--   path/controle, teto de 120 caracteres) — o CHECK repete o teto e
--   barra separador/controle p/ INSERT direto também não gravar
--   path. size_bytes: 1..31457280 (30 MiB, mesmo teto do endpoint
--   e do bucket). storage_path: path no bucket patient-models.
-- ----------------------------------------------------------------------------
create table if not exists public.patient_models (
  id uuid primary key default gen_random_uuid(),
  clinic_id uuid not null references public.clinics(id) on delete cascade,
  patient_id uuid references public.patients(id) on delete restrict,
  session_id uuid references public.clinical_sessions(id) on delete cascade,
  kind text not null check (kind in ('dental_arch', 'face', 'other')),
  format text not null check (format in ('stl', 'ply', 'glb', 'obj')),
  display_name text not null check (
    char_length(display_name) between 1 and 120
    and display_name !~ '[[:cntrl:]/\\]'
  ),
  size_bytes bigint not null check (size_bytes between 1 and 31457280),
  storage_path text not null,
  created_by uuid references auth.users(id),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- Listagem (GET /clinics/{id}/models: eq clinic_id + order
-- created_at desc + range + count exact) usa o composto; patient/
-- session/created_by são FKs consultadas/filtradas (padrão P6 do
-- 017: FK sem índice não fica).
create index if not exists idx_patient_models_clinic_created
  on public.patient_models (clinic_id, created_at desc);
create index if not exists idx_patient_models_patient
  on public.patient_models (patient_id);
create index if not exists idx_patient_models_session
  on public.patient_models (session_id);
create index if not exists idx_patient_models_created_by
  on public.patient_models (created_by);

drop trigger if exists trg_patient_models_updated_at on public.patient_models;
create trigger trg_patient_models_updated_at
  before update on public.patient_models
  for each row execute function public.set_updated_at();

-- RLS: SELECT p/ qualquer membro (assistant incluído, padrão
-- documentos); INSERT/UPDATE só owner/admin/professional, com
-- created_by NULL ou o próprio usuário no INSERT (autoria não
-- forjável, P4 do 017); DELETE só owner/admin (matriz de
-- consent_documents/sessions). O backend usa service_role e
-- verifica pertinência/papel fresco antes; o RLS é a segunda
-- camada p/ PostgREST direto com JWT de usuário.
alter table public.patient_models enable row level security;

drop policy if exists patient_models_select on public.patient_models;
create policy patient_models_select on public.patient_models
  for select to authenticated
  using (public.is_clinic_member(clinic_id));

drop policy if exists patient_models_insert on public.patient_models;
create policy patient_models_insert on public.patient_models
  for insert to authenticated
  with check (
    public.clinic_role(clinic_id) in ('owner', 'admin', 'professional')
    and (created_by is null or created_by = (select auth.uid()))
  );

drop policy if exists patient_models_update on public.patient_models;
create policy patient_models_update on public.patient_models
  for update to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'))
  with check (public.clinic_role(clinic_id) in ('owner', 'admin', 'professional'));

drop policy if exists patient_models_delete on public.patient_models;
create policy patient_models_delete on public.patient_models
  for delete to authenticated
  using (public.clinic_role(clinic_id) in ('owner', 'admin'));

-- GRANTs explícitos: a tabela nasce DEPOIS do GRANT genérico da
-- seção 7b do 001 (que só cobre tabelas existentes naquele ponto);
-- sem eles, nem service_role lê a tabela (lição do 009). Nada p/ anon.
grant select, insert, update, delete on public.patient_models
  to authenticated, service_role;
revoke all on public.patient_models from anon;

-- ----------------------------------------------------------------------------
-- §2 — Triggers: clinic_id/created_by imutáveis + coerência
-- ----------------------------------------------------------------------------

-- clinic_id imutável p/ authenticated (padrão N2 do 013 §4):
-- membro de duas clínicas não move modelo entre tenants;
-- service_role (backend/SQL Editor) continua podendo.
create or replace function public.trg_patient_models_no_clinic_change()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
  if tg_op = 'UPDATE' and auth.role() = 'authenticated'
     and new.clinic_id is distinct from old.clinic_id then
    raise exception 'clinic_id de modelo não pode ser alterado';
  end if;
  return new;
end;
$$;

drop trigger if exists trg_patient_models_no_clinic_change on public.patient_models;
create trigger trg_patient_models_no_clinic_change
  before update on public.patient_models
  for each row execute function public.trg_patient_models_no_clinic_change();

revoke execute on function public.trg_patient_models_no_clinic_change() from anon, authenticated, service_role, public;

-- created_by imutável p/ authenticated (padrão P4 do 017 §3):
-- autoria do modelo não muda depois do INSERT.
create or replace function public.trg_patient_models_no_created_by_change()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
  if tg_op = 'UPDATE' and auth.role() = 'authenticated'
     and new.created_by is distinct from old.created_by then
    raise exception 'created_by de modelo não pode ser alterado';
  end if;
  return new;
end;
$$;

drop trigger if exists trg_patient_models_no_created_by_change on public.patient_models;
create trigger trg_patient_models_no_created_by_change
  before update on public.patient_models
  for each row execute function public.trg_patient_models_no_created_by_change();

revoke execute on function public.trg_patient_models_no_created_by_change() from anon, authenticated, service_role, public;

-- Coerência (padrão P1/P2 do 017, adaptado a patient/session
-- OPCIONAIS): patient_id e session_id, quando presentes, da MESMA
-- clínica do modelo; os dois presentes, a sessão tem que ser do
-- paciente; INSERT ou troca de vínculo (patient_id/session_id)
-- exige paciente NÃO anonimizado — inclusive quando só há sessão
-- (o paciente efetivo é o da sessão; o backend deriva o
-- patient_id dela, mas INSERT direto sem patient_id não pode
-- vincular modelo a paciente anonimizado pela sessão). UPDATE que
-- não troca o vínculo continua livre após a anonimização
-- (retenção do modelo importado antes, como nos documentos).
-- SELECT ... FOR SHARE trava paciente/sessão até o fim da
-- transação: fecha a corrida com anonymize_patient().
-- Paciente/sessão inexistentes: variáveis NULL e a checagem de
-- clínica barra (a FK barraria depois de qualquer forma).
-- Vale para qualquer papel (inclusive service_role): o backend já
-- valida os mesmos casos (404/409/422), então nada legítimo é
-- barrado — só o erro muda de HTTP para exceção de banco no
-- caminho direto.
create or replace function public.trg_patient_models_coherence()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_session_clinic_id uuid;
  v_session_patient_id uuid;
  v_effective_patient_id uuid;
  v_patient_clinic_id uuid;
  v_patient_deleted_at timestamptz;
  v_check_patient_active boolean;
begin
  if tg_op = 'INSERT' then
    v_check_patient_active := true;
  else
    v_check_patient_active :=
      new.patient_id is distinct from old.patient_id
      or new.session_id is distinct from old.session_id;
  end if;

  if new.session_id is not null then
    select clinic_id, patient_id
      into v_session_clinic_id, v_session_patient_id
      from public.clinical_sessions
     where id = new.session_id
       for share;

    if v_session_clinic_id is distinct from new.clinic_id then
      raise exception 'sessão pertence a outra clínica';
    end if;

    if new.patient_id is not null
       and v_session_patient_id is distinct from new.patient_id then
      raise exception 'sessão pertence a outro paciente';
    end if;
  end if;

  v_effective_patient_id := coalesce(new.patient_id, v_session_patient_id);

  if v_effective_patient_id is not null then
    select clinic_id, deleted_at
      into v_patient_clinic_id, v_patient_deleted_at
      from public.patients
     where id = v_effective_patient_id
       for share;

    if v_patient_clinic_id is distinct from new.clinic_id then
      raise exception 'paciente pertence a outra clínica';
    end if;

    if v_check_patient_active and v_patient_deleted_at is not null then
      raise exception 'paciente anonimizado: não é possível criar modelo';
    end if;
  end if;
  return new;
end;
$$;

drop trigger if exists trg_patient_models_coherence on public.patient_models;
create trigger trg_patient_models_coherence
  before insert or update on public.patient_models
  for each row execute function public.trg_patient_models_coherence();

revoke execute on function public.trg_patient_models_coherence() from anon, authenticated, service_role, public;

-- ----------------------------------------------------------------------------
-- §3 — Bucket privado patient-models (modelos 3D importados)
--   Path obrigatório: <clinic_id>/<session_id|sem-sessao>/<model_id>.<ext>
--   (validado no backend; a política valida o 1º segmento via
--   storage_clinic_id()). Limite 30 MiB e só os 4 mimes de modelo
--   no bucket (defesa em profundidade — o backend já valida o
--   conteúdo antes do upload). SELECT p/ qualquer membro;
--   INSERT/UPDATE owner/admin/professional; DELETE só owner/admin
--   (mesma matriz da tabela).
-- ----------------------------------------------------------------------------
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
  'patient-models', 'patient-models', false,
  31457280,
  array['model/stl', 'model/ply', 'model/gltf-binary', 'model/obj']
)
on conflict (id) do update
  set public = false,
      file_size_limit = excluded.file_size_limit,
      allowed_mime_types = excluded.allowed_mime_types;

drop policy if exists "patient-models select" on storage.objects;
create policy "patient-models select" on storage.objects
  for select to authenticated
  using (
    bucket_id = 'patient-models'
    and public.is_clinic_member(public.storage_clinic_id(name))
  );

drop policy if exists "patient-models insert" on storage.objects;
create policy "patient-models insert" on storage.objects
  for insert to authenticated
  with check (
    bucket_id = 'patient-models'
    and public.clinic_role(public.storage_clinic_id(name)) in ('owner', 'admin', 'professional')
  );

drop policy if exists "patient-models update" on storage.objects;
create policy "patient-models update" on storage.objects
  for update to authenticated
  using (
    bucket_id = 'patient-models'
    and public.clinic_role(public.storage_clinic_id(name)) in ('owner', 'admin', 'professional')
  )
  with check (
    bucket_id = 'patient-models'
    and public.clinic_role(public.storage_clinic_id(name)) in ('owner', 'admin', 'professional')
  );

drop policy if exists "patient-models delete" on storage.objects;
create policy "patient-models delete" on storage.objects
  for delete to authenticated
  using (
    bucket_id = 'patient-models'
    and public.clinic_role(public.storage_clinic_id(name)) in ('owner', 'admin')
  );

-- ============================================================================
-- Verificação (depois de rodar este delta):
--   1. Rodar backend/sql/020_test_patient_models.sql (ROLLBACK no
--      fim): isolamento RLS, assistant sem INSERT, created_by
--      forjado/imutável, coerência cruzada (paciente/sessão de
--      outra clínica, sessão de outro paciente), anonimizado
--      barrado, DELETE só owner/admin, bucket/políticas e
--      clinic_id imutável.
--   2. Re-rodar 002 (9/9), 008 (13/13), 010 (19/19), 012 (8/8),
--      014 (7/7), 016 (8/8) e 018 (6/6) como regressão.
-- Fim de 019_patient_models.sql
-- ============================================================================
