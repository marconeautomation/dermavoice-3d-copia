-- ============================================================================
-- DermaVoice 3D/4D — Busca de pacientes por nome: delta 023
-- Arquivo: backend/sql/023_patient_name_search.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Ordem: ... → 021 → 022 → 023 → 024. Pré-requisito: 001–022
--   (a tabela patients é do 001). NÃO aplicar sem o teste 024 em
--   seguida.
--   O backend novo funciona ANTES deste delta: sem a coluna, a
--   busca cai p/ ilike em full_name (case-insensitive, acento
--   exato). A garantia accent-insensitive ("joao" acha "João")
--   só vale depois daqui — aplicar na mesma janela da entrega.
-- Idempotente: CREATE OR REPLACE + ADD COLUMN IF NOT EXISTS +
--   backfill só onde diverge + DROP TRIGGER IF EXISTS + CREATE
--   INDEX IF NOT EXISTS; pode ser rodado mais de uma vez (re-rodar
--   também corrige qualquer full_name_normalized divergente).
--   ATENÇÃO (lição do 007): REVOKE de função NOVA vem DEPOIS da
--   criação dela. Se o arquivo inteiro falhar, aplique em partes.
--
-- O QUE FAZ:
--   §1 normalize_patient_name(text): lower + remoção de acentos
--      latinos via translate (158 letras pré-compostas → letra-base;
--      æ→a, œ→o, ß→s, ø→o, ł→l etc.) + remoção de marcas
--      combinantes U+0300–U+036F (nome gravado decomposto, ex.:
--      "a" + til combinante, também normaliza). É o MESMO mapa do
--      backend (routers/patients.py::_normalize_search_term, via
--      unicodedata) — se um lado mudar sem o outro, a busca deixa
--      de casar.
--   §2 patients.full_name_normalized (text NOT NULL) + backfill
--      das linhas existentes. A coluna tem a mesma sensibilidade
--      de full_name: herda GRANTs/RLS da tabela, nenhuma política
--      nova, e NUNCA sai na API (select explícito + remoção
--      defensiva no backend).
--   §3 trigger BEFORE INSERT OR UPDATE OF full_name mantendo a
--      coluna sincronizada — inclusive na anonimização
--      (full_name = 'ANONIMIZADO' → 'anonimizado'; o filtro
--      deleted_at IS NULL continua tirando o anonimizado da
--      busca). INSERT com full_name_normalized forjado é
--      sobrescrito pelo trigger.
--   §4 índice (clinic_id, full_name_normalized): a busca sempre
--      filtra clinic_id + deleted_at IS NULL junto.
-- ============================================================================

-- ----------------------------------------------------------------------------
-- §1 — Normalização de nome (função pura; EXECUTE revogado no §3,
-- depois da criação — lição do 007).
-- ----------------------------------------------------------------------------
create or replace function public.normalize_patient_name(p_name text)
returns text
language sql
immutable
set search_path = public, pg_temp
as $$
  select regexp_replace(
    translate(
      lower(coalesce(p_name, '')),
      'àáâãäåāăąǎȁȃạảấầẩẫậắằẳẵặæçćĉċčďđðèéêëēĕėęěȅȇẹẻẽếềểễệĝğġģĥħìíîïĩīĭįıǐȉȋịỉĵķĸĺļľŀłñńņňŋòóôõöøōŏőơǒȍȏọỏốồổỗộớờởỡợœŕŗřȑȓśŝşšșßţťŧțþùúûüũūŭůűųưǔȕȗụủứừửữựýÿŷỳỵỷỹźżž',
      'aaaaaaaaaaaaaaaaaaaaaaaaacccccdddeeeeeeeeeeeeeeeeeeegggghhiiiiiiiiiiiiiijkklllllnnnnnoooooooooooooooooooooooooorrrrrsssssstttttuuuuuuuuuuuuuuuuuuuuuyyyyyyyzzz'
    ),
    '[' || chr(768) || '-' || chr(879) || ']',
    '',
    'g'
  )
$$;

-- ----------------------------------------------------------------------------
-- §2 — Coluna + backfill.
-- O backfill roda com o trigger de updated_at desligado: corrigir
-- a coluna de busca não é edição do paciente e não pode carimbar
-- updated_at = now() em todo mundo. O script roda numa transação
-- só no SQL Editor (o ADD COLUMN segura lock exclusivo até o fim),
-- então nenhuma escrita concorrente enxerga a coluna pela metade.
-- ----------------------------------------------------------------------------
alter table public.patients
  add column if not exists full_name_normalized text;

alter table public.patients disable trigger trg_patients_updated_at;

update public.patients
   set full_name_normalized = public.normalize_patient_name(full_name)
 where full_name_normalized is distinct from
       public.normalize_patient_name(full_name);

alter table public.patients enable trigger trg_patients_updated_at;

alter table public.patients
  alter column full_name_normalized set not null;

-- ----------------------------------------------------------------------------
-- §3 — Trigger de sincronização.
-- SECURITY DEFINER + search_path seguro: quem insere/atualiza
-- (authenticated via PostgREST ou service_role via backend) não
-- tem EXECUTE em normalize_patient_name (revogado abaixo), mas o
-- trigger roda como o dono e consegue chamá-la. O valor gravado
-- é sempre derivado de full_name — nunca o que o cliente mandou
-- na coluna normalizada.
-- ----------------------------------------------------------------------------
create or replace function public.trg_patients_normalize_name()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
  new.full_name_normalized :=
    public.normalize_patient_name(new.full_name);
  return new;
end;
$$;

drop trigger if exists trg_patients_normalize_name on public.patients;
create trigger trg_patients_normalize_name
  before insert or update of full_name on public.patients
  for each row execute function public.trg_patients_normalize_name();

-- REVOKE depois da criação (007/C2): ninguém chama as funções
-- direto — nem anon/authenticated (PostgREST), nem service_role.
-- O trigger continua disparando (execução de trigger não depende
-- do EXECUTE de quem escreve) e o backfill acima já rodou como
-- postgres/SQL Editor.
revoke execute on function public.normalize_patient_name(text)
  from anon, authenticated, service_role, public;
revoke execute on function public.trg_patients_normalize_name()
  from anon, authenticated, service_role, public;

-- ----------------------------------------------------------------------------
-- §4 — Índice da busca (sempre com clinic_id no filtro).
-- ----------------------------------------------------------------------------
create index if not exists idx_patients_clinic_full_name_normalized
  on public.patients (clinic_id, full_name_normalized);

-- ============================================================================
-- Verificação (depois de rodar este delta):
--   1. Rodar backend/sql/024_test_delta023.sql (ROLLBACK no fim):
--      coluna/índice/trigger existem, backfill sem divergência,
--      normalização no INSERT (authenticated), no UPDATE de
--      full_name e na anonimização via anonymize_patient().
--   2. Regressão: 002/008/010/012/014/016/018/020/022 continuam
--      válidos (nenhum deles toca full_name_normalized; os INSERTs
--      de paciente deles passam pelo trigger novo).
-- Fim de 023_patient_name_search.sql
-- ============================================================================
