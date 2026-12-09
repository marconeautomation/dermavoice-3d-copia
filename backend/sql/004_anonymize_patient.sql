-- ============================================================================
-- DermaVoice 3D/4D — Parte 2: Anonimização LGPD de paciente
-- Arquivo: backend/sql/004_anonymize_patient.sql
-- Prompt: Parte 2 (executor SQL), 05/12/2026
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Pré-requisito: 001_init_dermavoice.sql já aplicado (a função depende
--   de public.patients, public.is_clinic_member() e public.clinic_role(),
--   criadas no 001). Ordem de execução: 001 → 003 → embed_seed.py → 002
--   → 004 → 005 (ver backend/sql/README.md).
-- Idempotente: CREATE OR REPLACE + GRANT/REVOKE repetíveis; pode ser
--   rodado mais de uma vez sem erro. Chamar a função duas vezes para o
--   mesmo paciente também é seguro (2ª chamada retorna false).
--
-- LGPD / soft-delete (regra do projeto, ver AGENTS.md e 001):
-- - NUNCA fazer DELETE físico de paciente em produção. A anonimização
--   é um UPDATE que marca deleted_at e apaga os dados identificadores
--   (nome, CPF hash, data de nascimento, consentimento LGPD).
-- - As sessões clínicas do paciente (clinical_sessions.patient_id com
--   ON DELETE RESTRICT) são PRESERVADAS: o histórico clínico continua
--   existindo, mas sem vínculo a uma pessoa identificável — o
--   patient_id passa a apontar para um registro anonimizado. É por
--   isso que o soft-delete existe em vez do DELETE físico.
-- - Toda query de paciente (backend e frontend) DEVE filtrar
--   deleted_at IS NULL (o RLS não garante esse filtro). Paciente
--   anonimizado não reaparece em listagens e o índice parcial único
--   idx_patients_cpf_hash_active permite recadastrar o mesmo CPF.
-- - A anonimização é IRREVERSÍVEL no nível dos dados apagados (nome,
--   CPF hash, nascimento, consentimento não são recuperáveis depois
--   do UPDATE). O backend deve registrar a ação em audit_logs
--   (backend/utils/audit.py::log_action, action "patient.anonymize")
--   ANTES ou IMEDIATAMENTE DEPOIS de chamar esta função, para que
--   reste trilha de QUEM anonimizou e QUANDO — sem o conteúdo apagado.
-- ============================================================================

-- ----------------------------------------------------------------------------
-- Função: public.anonymize_patient(p_patient_id uuid) RETURNS boolean
--
-- Assinatura (o backend vai chamar exatamente assim):
--   select public.anonymize_patient('00000000-0000-0000-0000-000000000000');
--   -- via PostgREST RPC: POST /rest/v1/rpc/anonymize_patient
--   --   { "p_patient_id": "<uuid>" }
--
-- Comportamento:
--   1. Busca o paciente. Se não existir, RAISE EXCEPTION
--      'paciente não encontrado'.
--   2. Checagem de pertinência PRIMEIRO, via is_clinic_member():
--      se o usuário logado não é membro da clínica do paciente,
--      RAISE EXCEPTION 'permissão negada' — mensagem genérica, sem
--      revelar papel, clínica, nem o estado do paciente (por exemplo,
--      se já estava anonimizado). Um não-membro nunca aprende nada
--      sobre o paciente além do fato de a chamada ter sido negada.
--      (Nota de segurança: as mensagens 'não encontrado' e 'permissão
--      negada' são distintas por exigência da especificação; isso
--      deixa um oráculo mínimo — um UUID aleatório devolve
--      'não encontrado' e um UUID real de outra clínica devolve
--      'permissão negada'. Se o projeto quiser eliminar até esse
--      oráculo, o endpoint DELETE /patients/{id} do backend deve
--      mapear os dois erros para a mesma resposta HTTP genérica.)
--      EXCEÇÃO (C1, revisão cirúrgica 05/12/2026): quando o BACKEND
--      chama via RPC com a service_role key, auth.uid() é NULL e
--      is_clinic_member() sempre retornaria false — a chamada
--      falharia SEMPRE com 'permissão negada' (foi o que aconteceu
--      ao vivo: DELETE /patients sempre 503). Por isso, com
--      auth.role() = 'service_role', as checagens 2 e 3 são puladas:
--      o backend já verificou pertinência + papel (owner/admin) no
--      endpoint DELETE /patients/{id} antes de chamar a RPC.
--   3. Checagem de papel: só 'owner' ou 'admin' da clínica podem
--      anonimizar. 'professional' e 'assistant' recebem
--      RAISE EXCEPTION 'permissão negada'. (Coerente com a matriz RLS
--      do 001, onde DELETE em patients é só owner/admin — a
--      anonimização é o equivalente LGPD desse DELETE.)
--   4. UPDATE idempotente: só anonimiza se deleted_at IS NULL.
--      Retorna true se anonimizou agora, false se o paciente JÁ
--      estava anonimizado (2ª chamada, ou condição de corrida entre
--      duas chamadas simultâneas — o WHERE deleted_at IS NULL faz
--      só uma delas atualizar a linha).
--
--   O que o UPDATE apaga:
--     deleted_at       = now()   (marca o soft-delete / anonimização)
--     full_name        = 'ANONIMIZADO'
--     cpf_hash         = NULL    (o hash some; sem ele não há como
--                                  reidentificar o paciente pelo CPF)
--     cpf_hash_version = 1       (valor neutro; o hash não existe mais,
--                                  então a versão perde o sentido)
--     birth_date       = NULL
--     lgpd_consent_at  = NULL    (o consentimento deixa de existir
--                                  junto com os dados que ele cobria)
--   O que o UPDATE NÃO toca: id, clinic_id, created_at (o registro
--   continua existindo como âncora das sessões clínicas) e updated_at
--   (atualizado automaticamente pelo trigger trg_patients_updated_at).
--
-- Segurança:
-- - SECURITY DEFINER com SET search_path = public, pg_temp: a função
--   ignora o RLS (o UPDATE direto em patients seria barrado para
--   professional/assistant e, para owner/admin, passaria pelo RLS —
--   mas a checagem de papel precisa acontecer DENTRO da função, de
--   forma única e auditável, e não depender da política da tabela).
--   Por isso a checagem de pertinência + papel dentro da função é a
--   ÚNICA proteção: não remover nenhuma das duas checagens.
-- - GRANT EXECUTE só para authenticated (e service_role, para o
--   backend chamar via RPC com a chave de serviço quando necessário).
--   EXECUTE é revogado de PUBLIC/anon: sem login não há nem como
--   chamar a função. auth.uid() é NULL fora de uma sessão logada,
--   então is_clinic_member() devolveria false de qualquer forma —
--   o REVOKE é defesa em profundidade.
-- ----------------------------------------------------------------------------
create or replace function public.anonymize_patient(p_patient_id uuid)
returns boolean
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_clinic_id public.patients.clinic_id%type;
  v_deleted_at public.patients.deleted_at%type;
begin
  -- p_patient_id NULL não existe como paciente: falha rápida com a
  -- mesma mensagem de "não encontrado" (não vazar nada além disso).
  if p_patient_id is null then
    raise exception 'paciente não encontrado: id nulo';
  end if;

  -- 1. Busca o paciente (SECURITY DEFINER ignora o RLS, então a
  --    busca enxerga o paciente de qualquer clínica — a pertinência
  --    é verificada nos passos 2 e 3, nunca pelo RLS aqui).
  select p.clinic_id, p.deleted_at
    into v_clinic_id, v_deleted_at
    from public.patients p
   where p.id = p_patient_id;

  if not found then
    raise exception 'paciente não encontrado: %', p_patient_id;
  end if;

  -- 2–3. BYPASS service_role (C1, revisão cirúrgica 05/12/2026):
  --    o BACKEND chama esta RPC com a service_role key, e para
  --    service_role auth.uid() é NULL — is_clinic_member() sempre
  --    retornaria false e a chamada falharia SEMPRE com 'permissão
  --    negada' (confirmado ao vivo: DELETE /patients sempre 503).
  --    O backend já verificou pertinência + papel (owner/admin) no
  --    endpoint antes de chamar a RPC, então o service_role pula
  --    direto para o UPDATE. Chamadas diretas de usuários logados
  --    (authenticated) continuam passando pelas checagens 2 e 3.
  if auth.role() <> 'service_role' then
    -- 2. Pertinência PRIMEIRO: só membro da clínica do paciente pode
    --    continuar. Mensagem genérica — não revelar papel, clínica,
    --    nem se o paciente já estava anonimizado.
    if not public.is_clinic_member(v_clinic_id) then
      raise exception 'permissão negada';
    end if;

    -- 3. Papel: só owner ou admin anonimizam (idem DELETE em patients
    --    na matriz RLS do 001). clinic_role() retorna NULL para
    --    não-membro, mas esse caso já foi barrado no passo 2.
    if public.clinic_role(v_clinic_id) not in ('owner', 'admin') then
      raise exception 'permissão negada: anonimização de paciente requer papel owner ou admin';
    end if;
  end if;

  -- 4. UPDATE idempotente: só anonimiza quem ainda não foi
  --    anonimizado (deleted_at IS NULL). Se outra chamada concorrente
  --    anonimizou primeiro, este UPDATE afeta 0 linhas e a função
  --    retorna false em vez de reescrever os dados.
  --    Flag local (revisão de segurança 05/12/2026, delta 009): o
  --    trigger trg_patients_guard do 009 barra UPDATEs de
  --    authenticated em deleted_at/cpf_hash/cpf_hash_version/
  --    clinic_id — inclusive este UPDATE legítimo. A flag é
  --    transacional (set_config ... true = local) e só a própria
  --    função a liga, então nenhum chamador externo pode usá-la.
  perform set_config('dermavoice.allow_patient_identity_update', 'true', true);
  update public.patients
     set deleted_at = now(),
         full_name = 'ANONIMIZADO',
         cpf_hash = null,
         cpf_hash_version = 1,
         birth_date = null,
         lgpd_consent_at = null
   where id = p_patient_id
     and deleted_at is null;

  if not found then
    -- Já estava anonimizado (deleted_at NOT NULL): idempotente.
    return false;
  end if;

  return true;
end;
$$;

-- EXECUTE revogado de PUBLIC (inclui anon) e de anon/authenticated/
-- service_role explícitos, e concedido só a quem pode ter sessão
-- logada (authenticated) e ao backend (service_role). O REVOKE tem
-- que listar os papéis explícitos, não só PUBLIC: se o 001 for
-- re-rodado depois deste arquivo, o GRANT genérico da seção 7b do
-- 001 concede EXECUTE direto a anon — e `revoke ... from public`
-- sozinho NÃO remove concessão direta (C2, revisão cirúrgica).
revoke execute on function public.anonymize_patient(uuid) from anon, authenticated, service_role, public;
grant execute on function public.anonymize_patient(uuid) to authenticated, service_role;

-- ============================================================================
-- Verificação (bloco comentado — NÃO rodar em produção; rodar no SQL
-- Editor com um paciente de teste e ROLLBACK, como no 002):
--
--   begin;
--   -- 1. Crie um paciente de teste (UUIDs reais de clínica/usuário):
--   --    insert into public.patients (clinic_id, full_name, cpf_hash,
--   --      birth_date, lgpd_consent_at)
--   --    values ('<clinic-uuid>', 'Paciente Teste',
--   --      'hash-teste', '1990-01-01', now())
--   --    returning id;  -- anote o id
--   -- 2. Anonimizar (como owner/admin da clínica):
--   --    select public.anonymize_patient('<patient-uuid>');  -- true
--   --    select public.anonymize_patient('<patient-uuid>');  -- false
--   -- 3. Conferir o registro anonimizado:
--   --    select id, clinic_id, full_name, cpf_hash, cpf_hash_version,
--   --           birth_date, lgpd_consent_at, deleted_at
--   --      from public.patients where id = '<patient-uuid>';
--   --    -- esperado: 'ANONIMIZADO', NULL, 1, NULL, NULL, deleted_at
--   --    -- preenchido com now().
--   -- 4. Como professional/assistant da mesma clínica, o passo 2
--   --    deve dar RAISE 'permissão negada'; como usuário de OUTRA
--   --    clínica, também 'permissão negada' (genérica).
--   -- 5. UUID inexistente: RAISE 'paciente não encontrado'.
--   rollback;
--
--   ATENÇÃO: fora da transação de teste, a anonimização é
--   IRREVERSÍVEL — os dados apagados não voltam. Nunca testar com
--   paciente real.
-- ============================================================================
-- Fim de 004_anonymize_patient.sql
-- Próximo passo: rodar 005_audit_retention.sql.
-- ============================================================================
