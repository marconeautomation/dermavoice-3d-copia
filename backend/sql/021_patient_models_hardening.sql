-- ============================================================================
-- DermaVoice 3D/4D — Modelos 3D: endurecimento (varredura nº 3): delta 021
-- Arquivo: backend/sql/021_patient_models_hardening.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Ordem: ... → 019 → 020 → 021 → 022. Pré-requisito: 001–020
--   aplicados (019 ao vivo). NÃO aplicar sem o teste 022 em seguida.
--   O backend novo funciona ANTES deste delta (insert/download têm
--   fallback sem content_sha256), mas quota/path/imutabilidade só
--   valem no banco depois dele — aplicar na mesma janela da entrega.
-- Idempotente: ADD COLUMN IF NOT EXISTS + CREATE OR REPLACE +
--   DROP TRIGGER IF EXISTS + blocos DO que só criam constraint se
--   ela ainda não existir; pode ser rodado mais de uma vez.
--   ATENÇÃO (lição do 007): REVOKE de função NOVA vem DEPOIS da
--   criação dela. Se o arquivo inteiro falhar, aplique em partes.
-- ATENÇÃO 2 — NÃO re-rodar 019 depois deste delta: o 019 recriaria
--   a FK patient_id como RESTRICT e as políticas antigas (regra
--   geral do README de sql/).
--
-- O QUE FAZ (achados da varredura nº 3, frente modelos+SQL):
--   §1 content_sha256 — hash do objeto gravado no upload; o
--      download confere tamanho+hash+formato. Objeto trocado no
--      bucket (mesmo formato/tamanho) não é mais entregue.
--      Linhas antigas ficam NULL (download confere tamanho/formato).
--   §2 CHECK de storage_path exato:
--      <clinic_id>/<session_id|sem-sessao>/<id>.<format>. Antes,
--      INSERT direto podia gravar path arbitrário (outra clínica,
--      outra sessão): a linha cascata-apagava na sessão/clínica mas
--      o objeto ficava órfão fora do prefixo limpo, e o download
--      dependia só da conferência no backend. ATENÇÃO: se existir
--      linha com path fora do padrão (só via INSERT direto — o
--      backend sempre gera o padrão), este CHECK falha ao ser
--      criado; corrija/remova a linha antes de re-rodar.
--   §3 quota de 100 modelos/clínica no BANCO (trigger com trava
--      consultiva por clínica). Antes era só lock em memória do
--      processo do backend: 2 workers ou INSERT direto via
--      PostgREST passavam do teto (TOCTOU).
--   §4 campos substantivos imutáveis p/ authenticated
--      (patient_id/session_id/kind/format/size_bytes/storage_path/
--      display_name/content_sha256). Antes, professional via
--      PostgREST direto reatribuía modelo a outro paciente, mudava
--      tamanho/nome — sem auditoria. Backend (service_role) não é
--      afetado; não há UPDATE legítimo de modelo na API.
--   §5 FK patient_id RESTRICT → NO ACTION. RESTRICT checa na hora
--      e pode barrar a cascata do DELETE de clínica (paciente e
--      modelo apagados na mesma instrução, ordem dos triggers RI
--      não garantida); NO ACTION checa no fim da instrução — a
--      cascata do tenant (N7) passa e DELETE físico direto de
--      paciente com modelo continua barrado (A1 preservado).
-- ============================================================================

-- ----------------------------------------------------------------------------
-- §1 — content_sha256 (hex minúsculo de 64 chars, ou NULL legado)
-- ----------------------------------------------------------------------------
alter table public.patient_models
  add column if not exists content_sha256 text
  check (content_sha256 is null or content_sha256 ~ '^[0-9a-f]{64}$');

-- ----------------------------------------------------------------------------
-- §2 — storage_path exatamente no padrão gerado pelo backend.
-- A expressão usa as próprias colunas (clinic/session/id/format):
-- path de outra clínica/sessão/modelo ou extensão divergente não
-- entra nem por INSERT direto.
-- ----------------------------------------------------------------------------
do $$
begin
  if not exists (
    select 1 from pg_constraint
     where conname = 'patient_models_storage_path_pattern'
       and conrelid = 'public.patient_models'::regclass
  ) then
    alter table public.patient_models
      add constraint patient_models_storage_path_pattern check (
        storage_path =
          clinic_id::text || '/' ||
          coalesce(session_id::text, 'sem-sessao') || '/' ||
          id::text || '.' || format
      );
  end if;
end $$;

-- ----------------------------------------------------------------------------
-- §3 — Quota de 100 modelos/clínica no banco.
-- Trava consultiva transacional por clínica serializa inserts
-- concorrentes (backend multi-worker e PostgREST direto); a
-- contagem usa o índice (clinic_id, created_at). A mensagem é a
-- que o backend mapeia p/ HTTP 409.
-- ----------------------------------------------------------------------------
create or replace function public.trg_patient_models_quota()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_count bigint;
begin
  perform pg_advisory_xact_lock(
    hashtextextended('patient_models_quota:' || new.clinic_id::text, 0)
  );
  select count(*) into v_count
    from public.patient_models
   where clinic_id = new.clinic_id;
  if v_count >= 100 then
    raise exception 'limite de modelos por clínica atingido';
  end if;
  return new;
end;
$$;

drop trigger if exists trg_patient_models_quota on public.patient_models;
create trigger trg_patient_models_quota
  before insert on public.patient_models
  for each row execute function public.trg_patient_models_quota();

revoke execute on function public.trg_patient_models_quota() from anon, authenticated, service_role, public;

-- ----------------------------------------------------------------------------
-- §4 — Campos substantivos imutáveis p/ authenticated (padrão
-- clinic_id/created_by do 019, estendido): reatribuir paciente/
-- sessão, trocar formato/tamanho/path/nome/hash via PostgREST
-- direto deixa de ser possível. service_role (backend/SQL Editor)
-- continua podendo — é o único caminho de escrita da API.
-- ----------------------------------------------------------------------------
create or replace function public.trg_patient_models_no_field_change()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
  if tg_op = 'UPDATE' and auth.role() = 'authenticated' and (
       new.patient_id is distinct from old.patient_id
    or new.session_id is distinct from old.session_id
    or new.kind is distinct from old.kind
    or new.format is distinct from old.format
    or new.size_bytes is distinct from old.size_bytes
    or new.storage_path is distinct from old.storage_path
    or new.display_name is distinct from old.display_name
    or new.content_sha256 is distinct from old.content_sha256
  ) then
    raise exception 'campos do modelo não podem ser alterados';
  end if;
  return new;
end;
$$;

drop trigger if exists trg_patient_models_no_field_change on public.patient_models;
create trigger trg_patient_models_no_field_change
  before update on public.patient_models
  for each row execute function public.trg_patient_models_no_field_change();

revoke execute on function public.trg_patient_models_no_field_change() from anon, authenticated, service_role, public;

-- ----------------------------------------------------------------------------
-- §5 — FK patient_id: RESTRICT → NO ACTION (ver cabeçalho).
-- Localiza a FK atual pelo catálogo (nome pode variar) e só troca
-- se ela ainda for RESTRICT (confdeltype = 'r'); re-rodar é no-op.
-- ----------------------------------------------------------------------------
do $$
declare
  v_constraint text;
  v_deltype "char";
begin
  select con.conname, con.confdeltype
    into v_constraint, v_deltype
    from pg_constraint con
    join pg_attribute att
      on att.attrelid = con.conrelid
     and att.attnum = any (con.conkey)
   where con.conrelid = 'public.patient_models'::regclass
     and con.contype = 'f'
     and att.attname = 'patient_id'
   limit 1;

  if v_constraint is not null and v_deltype = 'r' then
    execute format(
      'alter table public.patient_models drop constraint %I',
      v_constraint
    );
    alter table public.patient_models
      add constraint patient_models_patient_id_fkey
      foreign key (patient_id) references public.patients(id)
      on delete no action;
  end if;
end $$;

-- ============================================================================
-- Verificação (depois de rodar este delta):
--   1. Rodar backend/sql/022_test_delta021.sql (ROLLBACK no fim):
--      quota 100/101, CHECK de path, imutabilidade p/ authenticated,
--      FK NO ACTION (delete direto de paciente barrado; cascata da
--      clínica passa) e CHECK do hash.
--   2. Regressão: 020 continua válido após o 021 (os INSERTs dele
--      usam path no padrão; os do TESTE 9 falham por CHECK 23514
--      de qualquer forma). Re-rodar 002/008/010/012/014/016/018/020.
-- Fim de 021_patient_models_hardening.sql
-- ============================================================================
