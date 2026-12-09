-- ============================================================================
-- DermaVoice 3D/4D — Auditoria de gargalos do BANCO DE DADOS (05/12/2026)
-- Arquivo: backend/sql/011_db_bottlenecks.sql
-- Como rodar: Supabase Dashboard > SQL Editor > colar este arquivo > Run.
--   Ordem de execução: 001 → 003 → embed_seed.py → 002 → 004 → 005 → 006
--   → 007 → 008 → 009 → 010 → 011 → 012. Pré-requisito: 001–010 já
--   aplicados (o banco ao vivo está nesse estado desde 05/12/2026).
-- Idempotente: CREATE INDEX IF NOT EXISTS / DROP INDEX IF EXISTS /
--   CREATE OR REPLACE + REVOKE/GRANT repetíveis; pode ser rodado mais
--   de uma vez sem erro.
--   ATENÇÃO (lição do 007): o REVOKE de uma função vem DEPOIS da
--   criação dela. As funções recriadas aqui JÁ existem (009), mas o
--   REVOKE continua depois do CREATE OR REPLACE, no mesmo padrão.
--   ATENÇÃO 2: os índices são CREATE INDEX simples (não CONCURRENTLY):
--   o SQL Editor roda o arquivo numa transação só e CREATE INDEX
--   CONCURRENTLY não pode rodar dentro de transação. As tabelas são
--   pequenas no MVP; o SHARE lock de cada CREATE INDEX é breve.
--   NÃO re-rodar 005 ou 009 depois deste delta: o 005 recriaria
--   purge_audit_logs() na versão COM BUG (INSERT com coluna
--   `details`, que não existe em audit_logs — falha em execução com
--   42703), e o 009 recriaria a versão sem lotes; o 011 é a versão
--   canônica das três funções que ele toca (match, purge,
--   create_clinic_with_owner).
--
-- POR QUE EXISTE: auditoria de gargalos restantes do banco, após as
-- correções anteriores (HNSW m=16/ef=64, índices de FK, paginação,
-- quota com advisory lock, triggers de guarda/coerência, audit_logs
-- SET NULL, purge com arquivo). Cada achado foi PROVADO antes de
-- virar mudança — medições locais (Postgres 16 + pgvector, instalação
-- limpa 001→009, dados sintéticos) no relatório da auditoria:
--
--   B1 (MÉDIA) — clinics.created_by SEM ÍNDICE. A quota (006/009:
--        count(*) where created_by = ...) faz SEQ SCAN em clinics a
--        cada criação de clínica. Medido: com 2.000 clínicas, o
--        count varre 1.995 linhas (0,25 ms — cresce linearmente com
--        o nº de clínicas). Correção §1: idx_clinics_created_by.
--   B2 (MÉDIA) — purge_audit_logs() sem índice em created_at. O
--        DELETE/INSERT-SELECT com WHERE created_at < corte não usa o
--        índice (clinic_id, created_at) — o predicado não tem
--        clinic_id — e faz SEQ SCAN em audit_logs. Medido: 20k
--        linhas vencidas de 40k totais, scan de 11,4 ms + DELETE de
--        20 ms (cresce linearmente com a tabela). Correção §1:
--        idx_audit_logs_created_at (+ o mesmo em archive).
--   B3 (MÉDIA) — purge em UMA transação só (INSERT arquivo + DELETE
--        de tudo + registro). Com 180 dias de logs de clínica ativa
--        (~200 mutações/dia/clínica × 10 clínicas = 360k linhas),
--        um DELETE único segura as linhas + WAL por segundos e, se
--        falhar no meio, recomeça do zero. Correção §5: purga em
--        lotes de 5.000 (arquiva+apaga o mesmo lote, atomicamente por
--        lote; o registro audit.purge sai uma só vez, no fim).
--        A assinatura NÃO muda (purge_audit_logs(int)) de propósito:
--        criar uma sobrecarga (int, int) tornaria chamadas com 0/1
--        argumento ambíguas (42725) se 005/009 fossem re-rodados.
--        O tamanho do lote é a constante v_batch_size no corpo.
--   B4 (BAIXA) — triggers de coerência (009) fazem 1 SELECT por
--        chunk/consentimento MESMO quando o UPDATE não muda o
--        vínculo (ex.: run_embed.py atualiza só o embedding de cada
--        chunk: 500 UPDATEs = 500 SELECTs inúteis em
--        clinical_protocols). Medido: UPDATE de embedding em 499
--        chunks = 1,39 s no baseline — a maior parte é a manutenção
--        do índice HNSW, não o trigger, mas o SELECT some no §3.
--        Correção §3: early-return no UPDATE quando protocol_id/
--        clinic_id (chunks) ou session_id/clinic_id (consent) não
--        mudaram — a checagem continua idêntica no INSERT e em todo
--        UPDATE que muda o vínculo. check_session_patient_active
--        (001/009) JÁ tinha essa otimização; nada muda nele.
--   B5 (BAIXA) — match_clinical_protocols() calcula a distância
--        cosseno ATÉ 3× por chunk: (c.embedding <=> q) aparece na
--        lista do SELECT (similaridade), no ORDER BY do row_number()
--        e no filtro (1 - dist) >= threshold. Correção §4: a
--        distância é calculada UMA vez (CTE base) e reutilizada.
--        Semântica idêntica (mesmo filtro, mesmo rn <= 2, mesmo
--        ORDER BY/LIMIT, mesma guarda C2, mesmo piso/teto).
--   B6 (BAIXA) — 2 índices redundantes, pagos em TODO INSERT:
--        idx_audit_logs_clinic (clinic_id) é prefixo de
--        idx_audit_logs_clinic_created (clinic_id, created_at);
--        idx_patients_clinic (clinic_id) é prefixo de
--        idx_patients_cpf_hash (clinic_id, cpf_hash). Correção §2:
--        DROP dos dois. A checagem de FK (SET NULL em audit_logs,
--        CASCADE em patients) continua servida pelos índices
--        compostos que ficam.
--   B7 (BAIXA) — listagens ordenadas por created_at DESC sem índice
--        que sirva (filtro + ordem): patients (routers/patients.py:
--        eq clinic_id + deleted_at IS NULL + order created_at desc),
--        clinical_sessions (routers/sessions.py: eq clinic_id +
--        order created_at desc) e clinical_protocols (or_ global/
--        própria + order created_at desc). Hoje o planner ordena em
--        memória (sort de até 200 linhas por página — barato agora,
--        mas o sort cresce com a clínica). Correção §1: índices
--        (clinic_id, created_at DESC), parcial em patients.
--   B8 (MÉDIA, só documentada aqui — NÃO muda neste delta) — o
--        índice HNSW NÃO é usado pela busca RAG como ela está
--        escrita: a query interna não tem ORDER BY distância + LIMIT,
--        então o planner faz Bitmap/Seq Scan em protocol_chunks e
--        calcula a distância de TODOS os chunks com embedding, com
--        WindowAgg (row_number por protocolo) por cima. Medido:
--        2.000 chunks = 52 ms (query interna) / 74 ms (RPC);
--        escala LINEAR: ~500 ms com 20k chunks, ~2,5 s com 100k.
--        No MVP (poucos milhares de chunks) está ok; usar o HNSW de
--        verdade exigiria LIMIT interno por distância, o que MUDA a
--        semântica (um protocolo cujo melhor chunk rankeia além do
--        limite sumiria do resultado) — decisão do arquiteto para
--        as Partes 3/4, não deste delta. m=16/ef_construction=64
--        continuam adequados ao volume do MVP.
--   B9 (BAIXA, só documentada) — 006 (arquivo-fonte) ainda recria
--        create_clinic_with_owner() com a trava consultiva ANTIGA:
--        hashtext('create_clinic:' || ...) sem o prefixo canônico
--        'dermavoice-clinic-quota:' do 009. Prefixo diferente =
--        hash diferente = chave de trava DIFERENTE: se o 006 for
--        re-rodado depois do 009, a RPC e o trigger
--        trg_clinics_guard deixam de se serializar entre si (cada
--        caminho continua serializado consigo mesmo) e a quota pode
--        ser furada por uma RPC concorrente com um INSERT direto.
--        Correção §6: o 011 recria a RPC idêntica à versão do 009
--        (prefixo canônico), então re-rodar o 011 depois de um
--        006 acidental restaura a trava única.
--  B10 (MÉDIA, só documentada — débito latente no 005) — a versão
--        do purge_audit_logs() no ARQUIVO 005 referencia a coluna
--        `details`, que NÃO existe em audit_logs (001: id,
--        clinic_id, user_id, action, resource_type, resource_id,
--        created_at). A função cria sem erro (o corpo plpgsql só é
--        validado na 1ª execução), mas QUALQUER chamada falha com
--        42703. Ao vivo isso nunca mordeu porque o 009 sobrescreveu
--        a função com a versão correta — mas re-rodar o 005 hoje
--        quebraria a purga. O 011 (§5) é a versão canônica; o 005
--        não deve ser re-rodado (ver ATENÇÃO 2 acima). Não se edita
--        o 005 (histórico).
--
-- O QUE FOI AVALIADO E NÃO MUDOU (com o porquê):
-- - RLS clinic_role() 2× por linha em políticas de UPDATE (USING +
--   WITH CHECK): 2 lookups indexados por linha atualizada; UPDATEs
--   em massa são operação de admin, raros — custo ~0,1 ms/linha.
-- - is_clinic_member()/clinic_role() por linha em SELECTs: 1 lookup
--   indexado em idx_clinic_members_user_clinic por linha; listagens
--   paginadas (≤200 linhas) — dezenas de ms no pior caso.
-- - clinic_members (user_id, created_at) para GET /clinics: poucos
--   membros por usuário (quota 5 criadas) — sort trivial.
-- - audit_logs_archive JÁ tem índices (o LIKE ... INCLUDING ALL do
--   005/009 copiou clinic_created/clinic/user — verificado no
--   pg_indexes local); faltava só created_at (§1).
-- - FOR UPDATE no paciente (sessão × anonimização): sem deadlock
--   possível — as duas operações travam UM só recurso (a linha do
--   paciente) e nenhuma trava um segundo recurso em ordem inversa;
--   a sessão só espera a anonimização terminar. Sem lock_timeout
--   configurado, a espera é indefinida se a transação da
--   anonimização travar — débito BAIXO, sem mudança (um
--   lock_timeout dentro do trigger afetaria a transação inteira).
-- - Advisory lock hashtext(): colisão de 32 bits só causa contenção
--   espúria (nunca liberação indevida); ~0,0001 pares esperados com
--   1.000 usuários, ~1 par com 100k — desprezível no MVP.
-- - Ingestão: o gargalo dominante NÃO é o trigger (1 SELECT barato
--   em PK por chunk via service_role + 2 FKs + manutenção HNSW) e
--   sim o script ingest_protocol.py, que faz 1 POST HTTP por chunk
--   (500 chunks × ~80–150 ms p/ o Supabase nos EUA = 40–75 s de
--   round-trips, fora o Gemini por chunk). Mudar o script é Parte
--   3 — aqui só se documenta; o §3 tira o SELECT inútil do caminho.
-- - Free tier (pausa após 1 semana sem uso, sem backup automático,
--   sem pg_cron): sem mudança no banco — mitigação operacional
--   (keep-alive externo e pg_dump manual) fica para o README da
--   Parte 3. O backend reusa o httpx.Client (lru_cache em
--   supabase_client.py) e fala com o PostgREST por HTTPS — não abre
--   conexão Postgres direta por request; o pool é o do Supabase.
-- - protocol_chunks sem teto: 1 chunk ≈ 3 KB de embedding + grafo
--   HNSW; 10k chunks ≈ 30–60 MB — cabe no Free do MVP; revisar
--   quando passar de ~50k chunks.
-- ============================================================================

-- ----------------------------------------------------------------------------
-- §1 — Índices novos.
--   * idx_clinics_created_by: B1 — a quota conta clinics por
--     created_by; sem índice, SEQ SCAN por criação de clínica.
--   * idx_audit_logs_created_at / idx_audit_logs_archive_created_at:
--     B2 — a purga filtra SÓ por created_at; o índice composto
--     (clinic_id, created_at) não serve para esse predicado.
--   * idx_patients_clinic_created_active: B7 — listagem de pacientes
--     (eq clinic_id + deleted_at IS NULL + order created_at desc);
--     o predicado do índice parcial é EXATAMENTE o da query.
--   * idx_clinical_sessions_clinic_created / 
--     idx_clinical_protocols_clinic_created: B7 — listagens com
--     eq clinic_id + order created_at desc. Em protocolos o filtro
--     é OR (global NULL ou própria): o índice serve o ramo eq e a
--     ordenação parcial; a tabela é pequena no MVP.
-- ----------------------------------------------------------------------------
create index if not exists idx_clinics_created_by
  on public.clinics (created_by);

create index if not exists idx_audit_logs_created_at
  on public.audit_logs (created_at);

create index if not exists idx_audit_logs_archive_created_at
  on public.audit_logs_archive (created_at);

create index if not exists idx_patients_clinic_created_active
  on public.patients (clinic_id, created_at desc)
  where deleted_at is null;

create index if not exists idx_clinical_sessions_clinic_created
  on public.clinical_sessions (clinic_id, created_at desc);

create index if not exists idx_clinical_protocols_clinic_created
  on public.clinical_protocols (clinic_id, created_at desc);

-- ----------------------------------------------------------------------------
-- §2 — Índices redundantes removidos (B6).
--   * idx_audit_logs_clinic (clinic_id): prefixo exato de
--     idx_audit_logs_clinic_created (clinic_id, created_at desc).
--     Nenhuma query prefere o índice menor: igualdade em clinic_id
--     + checagem de FK (SET NULL) usam o composto da mesma forma.
--   * idx_patients_clinic (clinic_id): prefixo exato de
--     idx_patients_cpf_hash (clinic_id, cpf_hash). O CASCADE
--     clinics → patients e a busca por clínica continuam servidos
--     por ele (o índice parcial novo NÃO serve o CASCADE, porque
--     não há predicado deleted_at IS NULL nele — por isso o
--     composto (clinic_id, cpf_hash) fica).
--   Mantidos de propósito: idx_patients_cpf_hash (cobre buscas por
--   CPF sem filtro de deleted_at) e idx_clinic_members_clinic
--   (clinic_id sozinho — o composto (user_id, clinic_id) NÃO serve
--   buscas só por clinic_id).
-- ----------------------------------------------------------------------------
drop index if exists public.idx_audit_logs_clinic;
drop index if exists public.idx_patients_clinic;

-- ----------------------------------------------------------------------------
-- §3 — Coerência: sem SELECT quando o UPDATE não muda o vínculo (B4).
--   * protocol_chunks: o vínculo é (protocol_id, clinic_id). UPDATE
--     de embedding/conteúdo sem trocar o vínculo não precisa
--     re-ler o protocolo — era 1 SELECT por chunk em toda
--     reingestão/backfill de embeddings.
--   * consent_documents: o vínculo é (session_id, clinic_id).
--     Mesma regra.
--   INSERT continua checando sempre; UPDATE que MUDA o vínculo
--   continua checando. Nenhuma garantia enfraquecida: a checagem é
--   pulada só quando os dois lados da comparação são idênticos aos
--   já validados na escrita anterior.
-- ----------------------------------------------------------------------------
create or replace function public.trg_protocol_chunks_coherence()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_clinic_id uuid;
begin
  -- B4: UPDATE que não muda o vínculo já foi validado quando o
  -- vínculo foi criado — não re-ler o protocolo por chunk.
  if tg_op = 'UPDATE'
     and new.protocol_id is not distinct from old.protocol_id
     and new.clinic_id is not distinct from old.clinic_id then
    return new;
  end if;

  select clinic_id into v_clinic_id
    from public.clinical_protocols
   where id = new.protocol_id;

  if v_clinic_id is distinct from new.clinic_id then
    raise exception 'chunk pertence a outra clínica';
  end if;
  return new;
end;
$$;

drop trigger if exists trg_protocol_chunks_coherence on public.protocol_chunks;
create trigger trg_protocol_chunks_coherence
  before insert or update on public.protocol_chunks
  for each row execute function public.trg_protocol_chunks_coherence();

revoke execute on function public.trg_protocol_chunks_coherence() from anon, authenticated, service_role, public;

create or replace function public.trg_consent_documents_coherence()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_clinic_id uuid;
begin
  -- B4: idem chunks — UPDATE que não muda o vínculo não re-lê a sessão.
  if tg_op = 'UPDATE'
     and new.session_id is not distinct from old.session_id
     and new.clinic_id is not distinct from old.clinic_id then
    return new;
  end if;

  if new.session_id is not null then
    select clinic_id into v_clinic_id
      from public.clinical_sessions
     where id = new.session_id;

    if v_clinic_id is distinct from new.clinic_id then
      raise exception 'sessão pertence a outra clínica';
    end if;
  end if;
  return new;
end;
$$;

drop trigger if exists trg_consent_documents_coherence on public.consent_documents;
create trigger trg_consent_documents_coherence
  before insert or update on public.consent_documents
  for each row execute function public.trg_consent_documents_coherence();

revoke execute on function public.trg_consent_documents_coherence() from anon, authenticated, service_role, public;

-- ----------------------------------------------------------------------------
-- §4 — match_clinical_protocols(): distância calculada UMA vez (B5).
--   Idêntica à versão do 009, exceto a CTE `base`: (c.embedding <=>
--   p_query_embedding) é calculado uma vez como `dist` e reutilizado
--   no filtro de threshold, na similaridade e no ORDER BY do
--   row_number(). Antes, a mesma expressão aparecia 3× por chunk.
--   Guarda C2, piso 0,70, teto 50, rejeição de vetor zero/nulo:
--   TODOS intactos, na mesma ordem. A forma da busca NÃO muda
--   (sem ORDER BY + LIMIT interno — ver B8 no cabeçalho): o HNSW
--   continua sem ser usado pelo planner, por desenho, até decisão
--   do arquiteto nas Partes 3/4.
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
  if p_clinic_id is not null
     and auth.role() <> 'service_role'
     and not public.is_clinic_member(p_clinic_id) then
    raise exception 'permissão negada';
  end if;

  p_match_threshold := greatest(coalesce(p_match_threshold, 0.70), 0.70);
  p_match_count := least(greatest(coalesce(p_match_count, 5), 1), 50);

  if p_query_embedding is null
     or (p_query_embedding <#> p_query_embedding) = 0 then
    raise exception 'embedding de consulta inválido';
  end if;

  return query
  with base as (
    select
      p.id as protocol_id,
      c.id as chunk_id,
      p.title as title,
      p.source_ref as source_ref,
      c.content as content,
      (c.embedding <=> p_query_embedding) as dist
    from public.clinical_protocols p
    join public.protocol_chunks c on c.protocol_id = p.id
    where c.embedding is not null
      and (p.clinic_id is null or p.clinic_id = p_clinic_id)
      and (c.clinic_id is null or c.clinic_id = p_clinic_id)
      and (p_area is null or p.area = p_area)
  ),
  ranked as (
    select
      b.protocol_id as protocol_id,
      b.chunk_id as chunk_id,
      b.title as title,
      b.source_ref as source_ref,
      b.content as content,
      (1 - b.dist)::float as similarity,
      row_number() over (
        partition by b.protocol_id
        order by b.dist asc
      ) as rn
    from base b
    where (1 - b.dist) >= p_match_threshold
  )
  select r.protocol_id, r.chunk_id, r.title, r.source_ref, r.content, r.similarity
  from ranked r
  where r.rn <= 2
  order by r.similarity desc
  limit p_match_count;
end;
$$;

revoke execute on function public.match_clinical_protocols(uuid, vector, text, float, int) from anon, authenticated, service_role, public;
grant execute on function public.match_clinical_protocols(uuid, vector, text, float, int) to authenticated, service_role;

-- ----------------------------------------------------------------------------
-- §5 — purge_audit_logs(): purga em lotes (B3) + versão canônica (B10).
--   Mesma assinatura purge_audit_logs(int) — sem sobrecarga, para não
--   criar ambiguidade 42725 se 005/009 forem re-rodados. O tamanho
--   do lote é a constante v_batch_size (5.000): ajustar editando-a.
--   Cada lote arquiva E apaga as MESMAS linhas (CTE batch → ins →
--   del, atômico por lote): se a purga cair no meio, os lotes já
--   feitos ficam feitos e a próxima execução retoma do corte — sem
--   recomeçar do zero e sem segurar 360k linhas numa transação só.
--   O corte (v_cutoff) é calculado UMA vez, então linhas criadas
--   durante a purga (inclusive o próprio registro audit.purge, com
--   created_at = now()) nunca entram no corte. Guardas do 009
--   intactas (NULL/negativo = erro) e o registro audit.purge só é
--   inserido se algo foi apagado (semântica do 009, não do 005).
--   Esta versão SUBSTITUI a do 005 (que referencia a coluna
--   inexistente `details` e falha em execução com 42703) — ver B10.
-- ----------------------------------------------------------------------------
create or replace function public.purge_audit_logs(p_retention_days int default 180)
returns int
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_deleted int := 0;
  v_batch int := 0;
  v_batch_size int := 5000;
  v_cutoff timestamptz;
begin
  if p_retention_days is null then
    raise exception 'p_retention_days não pode ser nulo (padrão: 180 dias)';
  end if;

  if p_retention_days < 0 then
    raise exception 'p_retention_days deve ser maior ou igual a 0, recebido %', p_retention_days;
  end if;

  v_cutoff := now() - make_interval(days => p_retention_days);

  loop
    with batch as (
      select id
        from public.audit_logs
       where created_at < v_cutoff
       order by created_at
       limit v_batch_size
    ),
    ins as (
      insert into public.audit_logs_archive
      select a.*, now()
        from public.audit_logs a
       where a.id in (select id from batch)
      returning id
    ),
    del as (
      delete from public.audit_logs
       where id in (select id from ins)
      returning id
    )
    select count(*) into v_batch from del;

    exit when v_batch = 0;
    v_deleted := v_deleted + v_batch;
  end loop;

  -- A própria purga deixa rastro (created_at = now(), fora do corte).
  if v_deleted > 0 then
    insert into public.audit_logs (clinic_id, user_id, action, resource_type, resource_id)
    values (null, null, 'audit.purge', 'audit_logs', null);
  end if;

  return v_deleted;
end;
$$;

revoke execute on function public.purge_audit_logs(int) from anon, authenticated, service_role, public;
grant execute on function public.purge_audit_logs(int) to service_role;

-- ----------------------------------------------------------------------------
-- §6 — create_clinic_with_owner(): trava consultiva canônica (B9).
--   Recriada IDÊNTICA à versão do 009 (mesma trava
--   hashtext('dermavoice-clinic-quota:' || ...) ::bigint, mesma
--   quota de 5, mesmo INSERT atômico). O arquivo 006 ainda traz a
--   trava antiga ('create_clinic:'), que usa OUTRA chave: se o 006
--   for re-rodado depois do 009, RPC e trigger deixam de se
--   serializar entre si. Este §6 restaura a trava única — rodar o
--   011 depois de um 006 acidental cura o desvio. EXECUTE só para
--   service_role, como no 006/007/009.
-- ----------------------------------------------------------------------------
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

  -- Trava por usuário (revisão de segurança 05/12/2026): serializa
  -- criações simultâneas do mesmo usuário; o trigger
  -- trg_clinics_guard retoma a mesma trava no INSERT (reentrante).
  -- A chave é 'dermavoice-clinic-quota:' + user_id — NÃO trocar o
  -- prefixo: o 006 usa 'create_clinic:' (chave diferente) e as
  -- duas travas não se veem (ver B9 no cabeçalho).
  perform pg_advisory_xact_lock(
    hashtext('dermavoice-clinic-quota:' || p_user_id::text)::bigint
  );

  -- M8 (revisão cirúrgica 05/12/2026): quota de 5 clínicas por
  -- usuário. O backend traduz este erro para HTTP 409.
  if (select count(*) from public.clinics where created_by = p_user_id) >= 5 then
    raise exception 'limite de clínicas atingido';
  end if;

  insert into public.clinics (name, cnpj, cro_responsavel, specialty_mode, created_by)
  values (btrim(p_name), nullif(btrim(coalesce(p_cnpj, '')), ''), nullif(btrim(coalesce(p_cro_responsavel, '')), ''), p_specialty_mode, p_user_id)
  returning * into v_clinic;

  insert into public.clinic_members (clinic_id, user_id, role)
  values (v_clinic.id, p_user_id, 'owner');

  return v_clinic;
end;
$$;

revoke execute on function public.create_clinic_with_owner(uuid, text, text, text, text) from anon, authenticated, service_role, public;
grant execute on function public.create_clinic_with_owner(uuid, text, text, text, text) to service_role;

-- ============================================================================
-- Verificação (depois de rodar este delta):
--   1. Rodar backend/sql/012_test_delta011.sql (ROLLBACK no fim):
--      cobre índices novos/removidos, purga em lotes (6.000 linhas
--      vencidas = 2 lotes de 5.000), guardas da purga, coerência
--      (early-return no UPDATE sem mudar o vínculo + barreira quando
--      muda), match (piso/teto/vetor zero/não-membro) e quota
--      compartilhada RPC + INSERT direto.
--   2. Re-rodar backend/sql/010_test_delta009.sql: 19/19 (regressão).
--   3. Re-rodar backend/sql/008_test_part2_functions.sql: 13/13.
--   4. Re-rodar backend/sql/002_test_rls_isolation.sql: 9/9.
--   5. Conferir os planos (EXPLAIN): count(*) por created_by usa
--      idx_clinics_created_by e o DELETE da purga usa
--      idx_audit_logs_created_at — com tabelas pequenas o planner
--      pode preferir Seq Scan (correto); os índices pagam quando as
--      tabelas crescem (medido localmente: 2.000 clínicas / 40k logs).
-- Fim de 011_db_bottlenecks.sql
-- ============================================================================
