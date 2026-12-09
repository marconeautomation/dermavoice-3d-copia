-- ============================================================================
-- DermaVoice 3D/4D — Varredura nº 4: fechar bypass de acesso direto
-- Arquivo: backend/sql/025_direct_access_hardening.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Ordem: ... → 023 → 024 → 025 → 026. Pré-requisito: 001–024
--   (023 aplicado ao vivo em 06/12/2026). NÃO aplicar sem o teste
--   026 em seguida. Idempotente: DROP POLICY IF EXISTS + REVOKE/
--   GRANT repetíveis + CREATE OR REPLACE + DROP TRIGGER IF EXISTS.
--   ATENÇÃO (lição do 007): REVOKE de função NOVA vem DEPOIS da
--   criação dela. Se o arquivo inteiro falhar, aplique em partes.
--
-- O QUE FAZ (3 bypasses do acesso direto via PostgREST/Storage com
-- JWT de usuário — o frontend só usa Supabase p/ Auth; todo dado
-- passa pelo backend service_role, que bypassa RLS e NÃO é
-- afetado por este delta):
--   §1 Remove as 12 políticas de storage.objects (4 por bucket:
--      clinical-docs, clinic-assets, patient-models). Com elas,
--      qualquer membro listava/baixava objetos direto na Storage
--      API, contornando o bloqueio 409 de modelo de paciente
--      anonimizado, a auditoria de download e a validação de
--      upload (insert/update/delete de objeto sem passar pelo
--      backend). Sem política, authenticated não acessa objeto
--      nenhum; o backend (service_role) continua acessando tudo.
--   §2 patients: SELECT por coluna p/ authenticated SEM cpf_hash/
--      cpf_hash_version (o F15 tirou o hash da API, mas o SELECT
--      direto via PostgREST ainda o devolvia a qualquer membro,
--      assistant incluído) e sem SELECT nenhum p/ anon.
--      full_name_normalized continua legível: tem a mesma
--      sensibilidade de full_name, que o membro já lê.
--   §3 Trigger de INSERT em patients: authenticated não nasce
--      paciente com cpf_hash/cpf_hash_version forjados nem com
--      deleted_at preenchido (a guarda S4 do 009 só cobria
--      UPDATE). Hash só quem grava é o backend (service_role,
--      HMAC com CPF_HMAC_KEY); anonimizar só via
--      anonymize_patient().
-- ============================================================================

-- ----------------------------------------------------------------------------
-- §1 — Storage: nenhuma política p/ authenticated nos 3 buckets.
-- (service_role bypassa RLS; buckets continuam privados.)
-- ----------------------------------------------------------------------------
drop policy if exists "clinical-docs select" on storage.objects;
drop policy if exists "clinical-docs insert" on storage.objects;
drop policy if exists "clinical-docs update" on storage.objects;
drop policy if exists "clinical-docs delete" on storage.objects;

drop policy if exists "clinic-assets select" on storage.objects;
drop policy if exists "clinic-assets insert" on storage.objects;
drop policy if exists "clinic-assets update" on storage.objects;
drop policy if exists "clinic-assets delete" on storage.objects;

drop policy if exists "patient-models select" on storage.objects;
drop policy if exists "patient-models insert" on storage.objects;
drop policy if exists "patient-models update" on storage.objects;
drop policy if exists "patient-models delete" on storage.objects;

-- ----------------------------------------------------------------------------
-- §2 — patients: SELECT por coluna, sem cpf_hash/cpf_hash_version.
-- Coluna nova futura NÃO entra no GRANT: nasce ilegível p/
-- authenticated até alguém conceder de propósito (fail closed).
-- INSERT/UPDATE/DELETE de tabela não mudam (RLS + guardas valem;
-- INSERT ... RETURNING cpf_hash passa a falhar, RETURNING das
-- colunas concedidas continua funcionando).
-- ----------------------------------------------------------------------------
revoke select on public.patients from anon, authenticated;
grant select (
  id, clinic_id, full_name, full_name_normalized, birth_date,
  lgpd_consent_at, deleted_at, created_at, updated_at
) on public.patients to authenticated;

-- ----------------------------------------------------------------------------
-- §3 — INSERT direto não forja identidade nem nasce anonimizado.
-- Só authenticated é barrado: backend (service_role) grava o
-- cpf_hash legítimo e o SQL Editor (postgres) semeia fixtures.
-- ----------------------------------------------------------------------------
create or replace function public.trg_patients_insert_guard()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
  if auth.role() = 'authenticated'
     and (new.cpf_hash is not null
       or new.cpf_hash_version is distinct from 1
       or new.deleted_at is not null) then
    raise exception
      'cpf_hash/deleted_at de paciente só via backend/anonimização'
      using errcode = 'insufficient_privilege';
  end if;
  return new;
end;
$$;

drop trigger if exists trg_patients_insert_guard on public.patients;
create trigger trg_patients_insert_guard
  before insert on public.patients
  for each row execute function public.trg_patients_insert_guard();

-- REVOKE depois da criação (007/C2).
revoke execute on function public.trg_patients_insert_guard()
  from anon, authenticated, service_role, public;

-- ============================================================================
-- Verificação (depois de rodar este delta):
--   1. Rodar backend/sql/026_test_delta025.sql (ROLLBACK no fim):
--      0 políticas nos 3 buckets, cpf_hash ilegível p/
--      authenticated/anon (legível p/ service_role), INSERT
--      direto forjado barrado e INSERT legítimo funcionando.
--   2. Regressões: 002/008/010/012/014/018/022/024 continuam
--      válidos (008/024 ajustados na varredura nº 4 p/ não ler/
--      gravar cpf_hash como authenticated). 016 TESTE 7 e 020
--      TESTE 8 afirmam "4 políticas" do bucket — afirmação
--      SUPERADA por este delta (agora são 0); não re-rodar essas
--      duas asserções depois do 025.
--   3. NÃO re-rodar 001/015/019 depois daqui: eles recriam as
--      políticas de Storage e os GRANTs antigos.
-- Fim de 025_direct_access_hardening.sql
-- ============================================================================
