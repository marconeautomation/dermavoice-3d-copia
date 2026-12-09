# PROMPT 1 — MELHORADO PARA MUSE IA — v1.7 (7ª revisão em 05/12/2026)
## DermaVoice 3D/4D — Parte 1: Infraestrutura, Banco Multi-Tenant (LGPD) e Base RAG

> Use este prompt no Muse. Não execute as Partes 2, 3 e 4.
> Correções v1.1: (1) RAG com chunking via `protocol_chunks`, (2) índice composto + teste de isolamento RLS, (3) `cpf_hash` via HMAC-SHA256 com chave secreta separada.
> Correções v1.2 (2ª revisão): (4) RAG com deduplicação por protocolo + `embedding` nullable para seed, (5) RLS por papel (role) — assistente não apaga, (6) `is_clinic_member()` com `search_path` fixo, (7) `audit_logs` com índice + retenção, `patients.deleted_at` + anonimização LGPD, (8) version pinning + `.gitignore` + pooler Supabase + HNSW com parâmetros.
> Correções v1.3 (3ª revisão): (9) bootstrap da 1ª clínica/owner — sem ele, o RLS bloqueia a criação da clínica; (10) `match_clinical_protocols` com `SECURITY DEFINER` + `search_path` decididos, JOIN corrigido e RAG testável com embeddings reais no seed; (11) teste RLS 002 executável — o SQL Editor como `postgres` ignora o RLS, então SELECT puro não prova nada; (12) seed 003 sem FK falsa para `auth.users`; (13) matriz de compatibilidade de versões (fiber 9/drei 10/React 19, Tailwind, ESLint, `@supabase/ssr`); (14) escritor de `audit_logs`, soft-delete reforçado e auth/config do backend decididos.
> Correções v1.4 (4ª revisão): (15) snippet `is_clinic_member()` corrigido para `(SELECT auth.uid())` + `clinic_role()` definido com SQL exato, (16) Storage com guarda contra path malformado, (17) `match_clinical_protocols` com `p_clinic_id` NULL tratado, (18) Tailwind sem contradição na estrutura, (19) `embed_seed.py` idempotente, `cpf_hash_version`, `cnpj`/`cro` separados, `expression_state` com CHECK e FK de sessão com `ON DELETE RESTRICT`.
> Correções v1.6 (6ª revisão — auditoria criteriosa do backend, 05/12/2026): (22) CRÍTICO — escalonamento de owner no bootstrap corrigido com `clinics.created_by` + `is_clinic_creator()`; (23) CRÍTICO — protocolos/chunks globais não são mais editáveis por qualquer usuário (só service_role); (24) `audit_logs` sem INSERT para authenticated (só service_role escreve); (25) Storage UPDATE/DELETE só owner/admin/professional + guarda de path com `CASE` garantido via `storage_clinic_id()`; (26) frontend usa `NEXT_PUBLIC_BACKEND_URL` em vez de `localhost:8000` fixo; (27) `log_action()` exige `clinic_id`.
> Correções v1.5 (5ª revisão — pré-autorização): (20) CRÍTICO — filtro NULL do RAG vazava protocolos de outra clínica: `(p_clinic_id IS NULL OR ...)` era TRUE pra todas as linhas; corrigido para `(p.clinic_id IS NULL OR p.clinic_id = p_clinic_id)`, (21) `updated_at` adicionado a `clinic_members`, `protocol_chunks` e `consent_documents`; `audit_logs` explicitamente isento do trigger por ser append-only.
> Correções v1.7 (7ª revisão — revisão cirúrgica, 05/12/2026): (28) CRÍTICO — `anonymize_patient()` chamada com `service_role` sempre falhava (`auth.uid()` é NULL para service_role): função SECURITY DEFINER chamada pelo backend precisa de bypass explícito para `service_role` quando o backend já verificou pertinência+papel; (29) CRÍTICO — `match_clinical_protocols()` vazava protocolos privados para qualquer chamador (SECURITY DEFINER ignora o RLS e EXECUTE estava aberto para PUBLIC): a guarda de pertinência tem que estar DENTRO da função (fail closed, `RAISE 'permissão negada'`) E o EXECUTE tem que ser revogado de `public`/`anon` (REVOKE de `public` sozinho NÃO remove GRANT direto ao `anon`); (30) sem política `patients_delete` — DELETE físico de paciente não existe, só anonimização; (31) mudar `content` de protocolo invalida os chunks — apagar e sinalizar `reingest_required: true`; (32) rota por id, não-membro → 404 (não 403); (33) toda operação PostgREST com try/except → 503 genérico; (34) `hash_cpf()` valida os dois dígitos verificadores; (35) limites de payload (notes ≤ 5000, content ≤ 200000, `q` ≤ 500, markers_3d ≤ 200); (36) trigger barra sessão para paciente anonimizado; (37) `professional_id` tem que ser o próprio `auth.uid()`; (38) quota de 5 clínicas por usuário (RPC + HTTP 409); (39) busca é SÓ vetorial (full-text/híbrida fica para Partes 3/4); (40) toda função SQL nova precisa de arquivo de teste executável ao vivo (moldes do 002/008: troca de papel + JWT + ROLLBACK) — mock sem semântica de RLS/`auth.uid()` NÃO prova segurança; (41) em delta SQL, REVOKE de função nova vem DEPOIS da criação dela (antes dá ERROR 42883 e aborta o script inteiro no SQL Editor).

## Contexto
Você é o Arquiteto Principal do DermaVoice 3D/4D: copiloto clínico por voz em tempo real com visualização anatômica 3D/4D para Odontologia e Harmonização Orofacial / Estética.

Objetivo desta Parte 1: **somente a base**. Nada de voz ao vivo, nada de UI 3D final, nada de TCLE/PDF. Só monorepo, banco, RLS, Storage e esqueleto testável.

## Stack fixa (não trocar)
- Frontend: Next.js 15 (App Router, TypeScript strict, Tailwind CSS), React Three Fiber (`@react-three/fiber`, `@react-three/drei`, `three`)
- Backend: FastAPI, Python 3.11+, Pydantic v2, `google-genai`
- Banco: Supabase gratuito (PostgreSQL, Auth, RLS, `pgvector`, Storage privado)
- Embeddings: Gemini `text-embedding-004` = `vector(768)` — não mudar a dimensão sem migrar a coluna
- **v1.3 — compatibilidade 3D (não trocar os majors separados):** Next.js 15 exige React 19; React 19 exige `@react-three/fiber` **v9** + `@react-three/drei` **v10** + `three >= 0.156`. Fiber v8 só aceita React 18 e quebra no carregamento com React 19 — nunca resolver isso com `--legacy-peer-deps` / `--force`.

## Regras que o Muse deve salvar
1. Crie `dermavoice-3d/.cursor/rules/dermavoice_rules.mdc` com as regras abaixo, E copie o mesmo conteúdo para `dermavoice-3d/AGENTS.md` (o Muse lê o AGENTS.md como regra do workspace).
2. Regras:
   - Latência & Voz (Partes futuras): exclusivamente WebSockets bidirecionais com Gemini Multimodal Live API (áudio nativo + Function Calling). Proibido pipeline em cascata (Whisper + TTS) ou Web Speech API.
   - 3D & 4D (Partes futuras): arquivos `.glb` otimizados em `frontend/public/models/` (`face_anatomy.glb`, `dental_arch.glb`), com morph targets e fallback limpo se o arquivo não existir. Nesta Parte 1, criar apenas a pasta vazia + `.gitkeep` e um componente placeholder que não quebre sem o .glb.
   - LGPD & Segurança: isolamento multi-tenant obrigatório via `clinic_id` com RLS ativo em TODAS as tabelas. Buckets privados. Nunca persistir áudio/vídeo bruto (processamento efêmero em memória). Aviso legal em toda tela clínica: "Apoio visual/documental. Não substitui a avaliação do profissional habilitado."
   - **v1.7 — regras da revisão cirúrgica (valem para todas as partes):** (a) função SECURITY DEFINER chamada pelo backend com `service_role` precisa de bypass explícito para `service_role` quando o backend já verificou pertinência+papel — `auth.uid()` é NULL para service_role e a checagem dentro da função falharia sempre; (b) função SECURITY DEFINER ignora o RLS: a guarda de pertinência tem que estar DENTRO da função (fail closed, `RAISE 'permissão negada'`) E o EXECUTE tem que ser revogado de `public`/`anon` explicitamente (só `authenticated`/`service_role` conforme o uso); (c) sem política de DELETE em `patients` — só anonimização; (d) rota por id, não-membro → 404 (não 403, que vaza existência); (e) toda operação PostgREST com try/except → 503 genérico, nunca 500 cru; (f) `hash_cpf()` valida os dois dígitos verificadores; (g) limites de tamanho em todo payload (notes, content, `q`, markers_3d); (h) quota de 5 clínicas por usuário; (i) busca é SÓ vetorial até as Partes 3/4; (j) **teste ao vivo obrigatório:** toda função SQL nova ganha arquivo de teste executável (troca de papel + JWT + ROLLBACK, moldes do 002/008) — mock sem semântica de RLS/`auth.uid()` NÃO prova segurança; (k) **ordem em delta SQL:** REVOKE de função nova vem DEPOIS da criação dela (antes dá ERROR 42883 e o SQL Editor aborta o script inteiro e desfaz tudo).

## Tarefa 1 — Estrutura do monorepo
Crie em `~/workspace/dermavoice-3d/`:
```
dermavoice-3d/
  .cursor/rules/dermavoice_rules.mdc
  AGENTS.md
  README.md
  .gitignore
  backend/
    main.py
    config.py
    supabase_client.py
    deps.py
    utils/privacy.py
    utils/audit.py
    scripts/embed_seed.py
    tests/test_privacy.py
    requirements.txt
    .env.example
    sql/001_init_dermavoice.sql
    sql/002_test_rls_isolation.sql
    sql/003_seed_example.sql
    sql/README.md
  frontend/
    package.json
    tsconfig.json
    next.config.ts
    eslint.config.mjs
    .env.local.example
    types/dermavoice.ts
    lib/supabase.ts
    app/layout.tsx
    app/page.tsx
    public/models/.gitkeep
```
**v1.4 — Tailwind sem contradição:** a estrutura acima NÃO lista `tailwind.config.ts` nem `postcss.config.js` como obrigatórios. O executor deve criar **ou** Tailwind 3.4.x com `tailwind.config.ts` + `postcss.config.js`, **ou** Tailwind v4 com `@tailwindcss/postcss` e sem `tailwind.config.ts` — e registrar a escolha no README. Nunca criar os dois juntos.
- `package.json` deve ser um Next.js 15 funcional, com scripts `dev`, `build`, `lint`. **v1.3 — version pinning (corrige a v1.2, que usava faixas como `15.1.x` / `==2.*` e não fixava fiber/drei/tailwind):** fixar versões **exatas, sem `^`/`~`/`.*`**, em `package.json` e `requirements.txt`, gerar `package-lock.json` e registrar as versões resolvidas no README. Matriz obrigatória: `react` + `react-dom` 19.x juntos, `@react-three/fiber` 9.x, `@react-three/drei` 10.x, `three` 0.17x/0.18x compatível com o fiber escolhido, `@supabase/supabase-js` 2.x, `typescript` 5.x. Tailwind: **ou** `tailwindcss` 3.4.x com `tailwind.config.ts` + `postcss.config.js`, **ou** Tailwind v4 sem `tailwind.config.ts` (usar `@tailwindcss/postcss`) — nunca misturar os dois. `npm run lint` só conta como passando se `eslint.config.mjs` existir (Next 15 não cria config de lint sozinho).
- Criar `.gitignore` na raiz com no mínimo: `.env`, `.env.local`, `.venv/`, `node_modules/`, `.next/`, `__pycache__/`, `*.log`. Nunca commitar chave.
- Node 20 LTS e Python 3.11+ — declare no README.
- Não invente URL/chave do Supabase. Use placeholders.

## Tarefa 2 — SQL completo: `backend/sql/001_init_dermavoice.sql`
Requisitos obrigatórios:
- Idempotente: use `CREATE EXTENSION IF NOT EXISTS`, `CREATE TABLE IF NOT EXISTS`, `CREATE POLICY` com `DROP POLICY IF EXISTS` antes.
- Extensões: `uuid-ossp` (ou `pgcrypto` com `gen_random_uuid()`) e `vector` no schema `extensions`.
- `created_at timestamptz DEFAULT now()` e `updated_at timestamptz DEFAULT now()` em todas as tabelas, com trigger de `updated_at` via função nomeada `set_updated_at()` (uma só, reutilizada por todas as tabelas). **v1.5:** `audit_logs` é a ÚNICA exceção — é append-only e não tem UPDATE por RLS, então NÃO recebe `updated_at` nem trigger. Todas as outras tabelas, incluindo `clinic_members`, `protocol_chunks` e `consent_documents`, TÊM `updated_at`.
- Índices: `clinic_id` em todas as tabelas de tenant, `patient_id` em `clinical_sessions`, e índice HNSW em `protocol_chunks.embedding` com `vector_cosine_ops` (busca RAG principal) **com parâmetros explícitos: `WITH (m = 16, ef_construction = 64)`**. **Gargalo 2 corrigido:** criar obrigatoriamente o índice composto `CREATE INDEX idx_clinic_members_user_clinic ON clinic_members(user_id, clinic_id);` + `CREATE INDEX idx_clinic_members_clinic ON clinic_members(clinic_id);` — sem ele, `is_clinic_member()` faz scan por linha e o RLS fica lento com muitas clínicas. Adicionar também `CREATE INDEX idx_audit_logs_clinic_created ON audit_logs(clinic_id, created_at DESC);` e `CREATE INDEX idx_patients_cpf_hash ON patients(clinic_id, cpf_hash);`. **v1.3 — índices de FK que faltavam:** `protocol_chunks(protocol_id)`, `consent_documents(session_id)`, `clinical_sessions(professional_id)`, `audit_logs(user_id)`, `patients(clinic_id)` — sem eles, JOIN e `DELETE CASCADE` ficam lentos.
- **v1.3 — políticas RLS: forma correta.** Em toda política, usar `(SELECT auth.uid())` (não `auth.uid()` direto, que o Postgres reavalia por linha) e declarar o papel: `FOR SELECT TO authenticated USING (...)`, `FOR INSERT TO authenticated WITH CHECK (...)` (o `WITH CHECK` é obrigatório no INSERT/UPDATE, senão o usuário consegue gravar com `clinic_id` de outra clínica). `anon` não escreve em nenhuma tabela de tenant.
- `cpf_hash text`: **Gargalo 3 corrigido — NÃO usar SHA-256 simples com salt.** CPF tem só 1 bilhão de combinações e é quebrável por força bruta. Usar HMAC-SHA256 com chave secreta separada `CPF_HMAC_KEY` (mín. 32 bytes aleatórios, nunca commitada, nunca igual a outras chaves, com procedimento de rotação documentado no README). Em Python: `hmac.new(key.encode(), cpf_somente_digitos.encode(), hashlib.sha256).hexdigest()`. Em SQL, se precisar, usar `hmac()` do `pgcrypto`. Nunca guardar CPF em texto claro. **v1.4 — versionamento da chave:** adicionar coluna `cpf_hash_version int default 1` em `patients`. `hash_cpf()` deve receber/registrar a versão atual (`CPF_HMAC_KEY_VERSION`, default 1). Na rotação, incrementar a versão e re-hashear em job — sem a versão, hashes antigos ficam órfãos e a busca por CPF quebra. **Regra de uso:** o frontend NUNCA envia CPF; só o backend (service_role) calcula o HMAC. Não expor busca por CPF no frontend/anon — a busca de paciente é sempre pelo UUID interno `patients.id`. Comente isso no SQL.
- Tabelas e colunas exatas:
  - `clinics (id uuid PK default gen_random_uuid(), name text not null, cnpj text unique, cro_responsavel text, logo_url text, specialty_mode text check in ('odonto','hof','both') default 'both', created_at, updated_at)` — **v1.4:** `cnpj_cro` foi dividido em `cnpj` (unique, só dígitos, 14 chars) e `cro_responsavel` (CRO do responsável técnico). Nunca misturar os dois no mesmo campo.
  - `clinic_members (id uuid PK, clinic_id uuid FK clinics on delete cascade, user_id uuid not null references auth.users(id), role text check in ('owner','admin','professional','assistant') default 'professional', created_at, updated_at, unique(clinic_id, user_id))`
  - `patients (id uuid PK, clinic_id uuid FK, full_name text not null, cpf_hash text, cpf_hash_version int default 1, birth_date date, lgpd_consent_at timestamptz, deleted_at timestamptz, created_at, updated_at)` — **v1.2 LGPD:** `deleted_at` para soft-delete. Nunca fazer `DELETE` físico de paciente em produção: usar `UPDATE patients SET deleted_at = now(), full_name = 'ANONIMIZADO', cpf_hash = NULL, birth_date = NULL WHERE id = ...` via função `anonymize_patient(p_patient_id uuid)` a ser criada na Parte 2 (nesta Parte 1, criar a coluna + comentar a regra). **v1.3:** o filtro `deleted_at IS NULL` não é garantido pelo RLS — criar índice parcial único `CREATE UNIQUE INDEX idx_patients_cpf_hash_active ON patients(clinic_id, cpf_hash) WHERE deleted_at IS NULL AND cpf_hash IS NOT NULL;` e exigir que toda query de paciente (backend e frontend) filtre `deleted_at IS NULL`; documentar isso no `sql/README.md`. Sem isso, paciente anonimizado reaparece nas listagens e o mesmo CPF pode ser cadastrado 2 vezes.
  - `clinical_sessions (id uuid PK, clinic_id uuid FK, patient_id uuid FK patients ON DELETE RESTRICT, professional_id uuid FK auth.users, mode text check in ('odonto','hof') not null, timeline_day int default 0 check >=0, expression_state text default 'neutral' check (expression_state in ('neutral','smile','frown','open_mouth','closed_eyes','speaking')), markers_3d jsonb default '[]', odontogram_data jsonb default '{}', notes text, created_at, updated_at)` — **v1.4:** `expression_state` agora tem CHECK com valores fechados (não texto livre) e `patient_id` tem `ON DELETE RESTRICT` explícito — apagar paciente com sessões deve falhar, e a anonimização via soft-delete é o caminho correto.
  - `clinical_protocols (id uuid PK, clinic_id uuid FK nullable, title text not null, area text check in ('odonto','hof') not null, source_ref text, content text not null, embedding vector(768), created_at, updated_at)` — `clinic_id IS NULL` = base global, visível para todas as clínicas. **Atenção Gargalo 1:** a coluna `embedding` aqui fica LEGADA e deve ser criada como NULLABLE para compatibilidade — a busca RAG oficial é pela tabela `protocol_chunks` abaixo. Não gerar embedding do texto inteiro.
  - `protocol_chunks (id uuid PK, protocol_id uuid FK clinical_protocols on delete cascade, clinic_id uuid FK clinics, chunk_index int not null, content text not null, embedding vector(768), created_at, updated_at)` — **Gargalo 1 corrigido.** Cada protocolo é dividido em chunks de 800–1200 caracteres com overlap de 150–200 caracteres antes de gerar o embedding. **v1.2:** `embedding` é NULLABLE nesta Parte 1 para permitir seed sem chamar a API do Gemini — a função de busca deve filtrar `WHERE embedding IS NOT NULL`. **v1.3:** `clinic_id` é NULLABLE e deve herdar o `clinic_id` do protocolo (`NULL` = chunk de protocolo global, nunca um UUID inventado); e `UNIQUE(protocol_id, chunk_index)` para a reingestão não duplicar chunks. Na Parte 1, criar a tabela + índice + função; a ingestão/chunking em si fica para a Parte 2, com 2–3 chunks de exemplo no seed (`003_seed_example.sql`: 2 protocolos globais, cada um com 2 chunks). Índice HNSW obrigatório aqui.
  - `consent_documents (id uuid PK, clinic_id uuid FK, session_id uuid FK clinical_sessions, storage_path text not null, signed_at timestamptz, created_at, updated_at)`
  - `audit_logs (id uuid PK, clinic_id uuid FK, user_id uuid, action text not null, resource_type text not null, resource_id uuid, created_at)` — **v1.5:** sem `updated_at` e sem trigger, por ser append-only. Sem UPDATE/DELETE por RLS, só INSERT e SELECT. **v1.2 retenção:** comentar no SQL que `audit_logs` cresce sem limite — reter 180 dias e arquivar/apagar em job da Parte 2; nesta Parte 1, apenas criar o índice `idx_audit_logs_clinic_created`. **v1.3 — quem escreve:** na Parte 1 não existe endpoint de mutação (só `/health`), então a tabela nasce vazia por desenho — não prometer "trilha de auditoria" no README. Decisão: o escritor é o backend (`backend/utils/audit.py`, com `service_role`, chamado em cada mutação a partir da Parte 2), não um trigger de banco. A retenção de 180 dias continua sem execução nesta parte; registrar isso como débito explícito no README, não como item "resolvido".
- Função `match_clinical_protocols` com assinatura exata — **Gargalo 1 corrigido: buscar em `protocol_chunks`, não no protocolo inteiro:**
  ```sql
  match_clinical_protocols(
    p_clinic_id uuid,
    p_query_embedding vector(768),
    p_area text default null,
    p_match_threshold float default 0.70,
    p_match_count int default 5
  ) returns table (protocol_id uuid, chunk_id uuid, title text, source_ref text, content text, similarity float)
  ```
  Lógica: `FROM clinical_protocols p JOIN protocol_chunks c ON c.protocol_id = p.id` (nesta ordem — o texto da v1.2 invertia o JOIN e referenciava `p` antes de defini-lo), similaridade `1 - (c.embedding <=> p_query_embedding)`, filtro `c.embedding IS NOT NULL`, filtro `similarity >= p_match_threshold`, filtro **v1.5 — CRÍTICO, corrige o vazamento da v1.4:** usar `(p.clinic_id IS NULL OR p.clinic_id = p_clinic_id)` e `(c.clinic_id IS NULL OR c.clinic_id = p_clinic_id)`. **NUNCA** escrever `(p_clinic_id IS NULL OR ...)` — com `p_clinic_id` NULL, esse primeiro termo é TRUE pra todas as linhas e protocolos de outra clínica vazam na busca global. Por quê a forma correta funciona: com `p_clinic_id` NULL, `p.clinic_id = NULL` é NULL (não TRUE), então só voltam os globais; com UUID, voltam globais + daquela clínica. Nunca escrever `clinic_id = p_clinic_id` sem qualificar a tabela (`p.` / `c.`), senão o Postgres resolve o nome do parâmetro como coluna. Filtro opcional `area`, **v1.2 deduplicação: no máximo 2 chunks por protocolo — usar `ROW_NUMBER() OVER (PARTITION BY protocol_id ORDER BY similarity DESC) AS rn` e filtrar `rn <= 2` antes do `LIMIT p_match_count`, senão 1 protocolo domina os 5 resultados**. Retornar o `content` do **chunk**, não do protocolo inteiro. Se 0 resultados, retornar vazio (não baixar o threshold automaticamente). **v1.3 — segurança decidida:** declarar a função `SECURITY DEFINER` com `SET search_path = public, extensions, pg_temp` (ela ignora o RLS, então o filtro por clínica/área dentro dela é a única proteção — revisar isso no teste) e `STABLE`. **v1.3 — RAG testável:** com `embedding` NULL no seed, a função sempre retorna 0 linhas e o checklist da v1.2 não podia ser verificado. Criar `backend/scripts/embed_seed.py` (usa Gemini `text-embedding-004`, lê `GEMINI_API_KEY`, gera os embeddings dos 2–3 chunks do seed e faz `UPDATE protocol_chunks SET embedding = ...`); **v1.4 — idempotência obrigatória:** o script deve pular chunks que já têm `embedding IS NOT NULL` (`WHERE embedding IS NULL`) e ser seguro rodar 2 vezes sem custo duplicado da API. Documentar no README que, sem rodar esse script, o teste do RAG fica marcado como "não verificado", não como "passou". Comente que "híbrido" nesta Parte 1 = vetorial + filtro por clínica/área; a busca é SÓ vetorial — busca full-text/híbrida fica para as Partes 3/4 (M9, revisão cirúrgica 05/12/2026: a promessa de full-text na Parte 2 foi removida).
- RLS: `ALTER TABLE ... ENABLE ROW LEVEL SECURITY` em todas. Crie as funções helper com SQL exato — **v1.4: o snippet da v1.3 estava desatualizado, este é o correto, copiar verbatim:**
  ```sql
  create or replace function public.is_clinic_member(p_clinic_id uuid)
  returns boolean language sql stable security definer
  set search_path = public, pg_temp as $$
    select exists (
      select 1 from public.clinic_members
      where clinic_id = p_clinic_id and user_id = (select auth.uid())
    );
  $$;

  create or replace function public.clinic_role(p_clinic_id uuid)
  returns text language sql stable security definer
  set search_path = public, pg_temp as $$
    select role from public.clinic_members
    where clinic_id = p_clinic_id and user_id = (select auth.uid())
    limit 1;
  $$;
  ```
  **v1.4:** `clinic_role()` retorna `text` ou `NULL` (não-membro) — nunca inventar outra assinatura. Usar `(SELECT auth.uid())` dentro das duas funções, nunca `auth.uid()` direto.
  Depois crie políticas SELECT/INSERT/UPDATE/DELETE por tabela usando `is_clinic_member(clinic_id)` e `clinic_role(clinic_id) IN ('owner','admin','professional')` onde a matriz exigir. Para `clinical_protocols` e `protocol_chunks`, SELECT permite `clinic_id IS NULL OR is_clinic_member(clinic_id)`. Para `audit_logs`, negue UPDATE e DELETE.
  **v1.3 — bootstrap da 1ª clínica (bloqueador que a v1.2 não resolvia):** se a política de INSERT em `clinics` exigir `is_clinic_member(clinic_id)`, ninguém consegue criar a primeira clínica, porque ainda não é membro de nenhuma. Políticas obrigatórias: (a) `clinics` — `INSERT TO authenticated WITH CHECK (true)` (qualquer usuário logado pode criar uma clínica); (b) `clinic_members` — `INSERT TO authenticated WITH CHECK (user_id = (SELECT auth.uid()) AND role = 'owner')` para o criador se inserir como `owner` da clínica que acabou de criar, e `INSERT` por `owner`/`admin` para adicionar outros membros; (c) `DELETE` em `clinics` só `owner`. Documentar esse fluxo no `sql/README.md` e cobri-lo no teste 002 — sem ele, o primeiro login do sistema trava.
  **v1.2 — RLS por papel (antes todos os membros tinham o mesmo poder):** usar `clinic_role()` definido acima. Matriz mínima:
  - `DELETE` em `patients` e `clinical_sessions`: só `owner` ou `admin`.
  - `UPDATE/INSERT` em `patients`, `clinical_sessions`, `clinical_protocols` (da própria clínica): `owner`, `admin`, `professional`.
  - `assistant`: só `SELECT` e `INSERT` em `clinical_sessions` (não apaga paciente, não edita protocolo).
  - `DELETE` em `clinics` e `clinic_members`: só `owner`.
  Documentar a matriz no `sql/README.md` e no teste de isolamento.
  **Gargalo 2 corrigido — teste de isolamento obrigatório:** criar `backend/sql/002_test_rls_isolation.sql` com o roteiro de teste (não rodar em produção): criar 2 clínicas (A e B) e 2 usuários membros, inserir 1 paciente na clínica A, e verificar que `SELECT` como usuário B retorna 0 linhas em `patients`, `clinical_sessions` e `protocol_chunks` da clínica A. Documentar o resultado esperado no `sql/README.md`. Sem esse teste, a Parte 1 não está pronta.
  **v1.3 — o teste da v1.2 não era executável:** o SQL Editor do Supabase roda como `postgres`, que tem `BYPASSRLS` — ele vê todas as linhas e `auth.uid()` é NULL, então um `SELECT` puro "passa" mesmo com a política quebrada. O teste 002 deve ser escrito assim, dentro de transação com `ROLLBACK` no fim:
  ```sql
  begin;
  set local role authenticated;
  set local request.jwt.claims to '{"sub":"<uuid-do-usuario-B>","role":"authenticated"}';
  select auth.uid(); -- tem que retornar o UUID de B
  select count(*) from patients; -- tem que ser 0 para os pacientes da clínica A
  rollback;
  ```
  Alternativa no Editor: usar o seletor de papel (Role) e escolher "Authenticated" + um usuário real. O teste deve cobrir também: usuário A vê 1 paciente, `anon` vê 0, `assistant` tentando `DELETE` em `patients` falha, protocolo global (`clinic_id IS NULL`) é visível para A e B, e o fluxo de bootstrap (criar clínica + se inserir como `owner`).
  **v1.3 — seed 003 sem FK falsa:** `clinic_members.user_id` referencia `auth.users(id)` — o seed **não** pode inventar UUIDs de usuário nem inserir `clinic_members`/`patients` com usuários falsos, porque o FK falha. O seed 003 só insere protocolos globais + chunks (`clinic_id NULL`); clínicas, membros e pacientes de exemplo só entram com UUIDs reais de usuários criados no Auth, marcados no arquivo como `SUBSTITUIR_PELO_UUID_REAL`.
- Storage: `insert into storage.buckets (id, name, public) values ('clinical-docs','clinical-docs', false) on conflict (id) do nothing;` + 4 políticas em `storage.objects` para `clinical-docs` — explique no `sql/README.md` que o path deve ser `<clinic_id>/<session_id>/<arquivo>.pdf`. Se a sintaxe de Storage mudar, ajuste e documente. **v1.3:** cada política de Storage deve filtrar `bucket_id = 'clinical-docs'`, o INSERT deve usar `WITH CHECK` (não só `USING`), e o README deve registrar o limite de 50 MB por arquivo e o tipo permitido (PDF) como regra a validar no backend na Parte 2. **v1.4 — guarda contra path malformado (o `(storage.foldername(name))[1]::uuid` da v1.3 quebrava com erro se o path não fosse UUID):** em cada política, primeiro validar o formato com `storage.foldername(name)[1] ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'` antes do cast, e só então chamar `is_clinic_member((storage.foldername(name))[1]::uuid)`. Path fora do formato deve ser negado, não gerar erro 500.

## Tarefa 3 — Esqueleto backend
- `config.py`: Pydantic `Settings` lendo `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, `GEMINI_API_KEY`, `CPF_HMAC_KEY`, `CPF_HMAC_KEY_VERSION`, `ENV`, `FRONTEND_URL`. Nunca logar chaves. `CPF_HMAC_KEY` é obrigatória em produção e deve ter no mínimo 32 bytes aleatórios; se faltar, o backend deve falhar na inicialização com erro claro, não gerar hash fraco. **v1.3 — o que é obrigatório para subir:** `GEMINI_API_KEY` **não** é usada nesta Parte 1 (só voz/embeddings nas Partes 2+), então ela deve ser **opcional** no `Settings` — se for obrigatória, o backend não sobe no teste do `/health` sem uma chave que a Parte 1 nem usa. Em dev, `CPF_HMAC_KEY` ausente deve falhar só ao chamar `hash_cpf()`, com erro claro, não na importação do app.
- `supabase_client.py`: dois clientes — `get_supabase_anon()` e `get_supabase_service()` — com erro claro se a env faltar. Adicionar `backend/utils/privacy.py` com `hash_cpf(cpf: str, version: int | None = None) -> tuple[str, int]` usando HMAC-SHA256 + `CPF_HMAC_KEY`, normalizando o CPF para só dígitos antes do hash, e `backend/tests/test_privacy.py` com ao menos 2 testes (mesmo CPF gera o mesmo hash; CPF com máscara `000.000.000-00` gera o mesmo hash que só dígitos).
- `deps.py`: **v1.3 — placeholder de auth, não deixar para a Parte 2 inventar:** criar `get_current_user()` (dependência FastAPI) que valida o JWT do Supabase e retorna o `user_id`; nesta Parte 1 ela pode existir sem endpoint que a use, mas deve estar escrita e documentada, porque todo endpoint futuro vai depender dela. Sem ela, a Parte 2 vai criar endpoints sem autenticação.
- `main.py`: FastAPI com `GET /health` retornando `{"status":"ok","service":"dermavoice-backend"}`, **v1.2:** adicionar `GET /health/db` que testa a conexão com o Supabase e retorna 200 só se o banco responder, e CORS liberado via env `FRONTEND_URL` (default `http://localhost:3000` em dev), e `GET /` com aviso legal. **v1.3:** `/health/db` deve usar o cliente `service_role` e fazer só um `select 1` leve, sem expor detalhes do erro ou da conexão na resposta.
- `requirements.txt`: `fastapi`, `uvicorn[standard]`, `pydantic`, `pydantic-settings`, `supabase`, `google-genai`, `python-dotenv`, `httpx` — **v1.2 com versões fixas (`==`)**, **v1.3:** versões exatas, sem `.*` (ver matriz na Tarefa 1).
- `.env.example`: todas as chaves acima com valores `PASTE_HERE`, incluindo `FRONTEND_URL=http://localhost:3000`.

## Tarefa 4 — Esqueleto frontend
- `types/dermavoice.ts`: types `Clinic`, `Patient`, `ClinicalSession`, `ClinicalProtocol`, `ProtocolChunk`, `Marker3D`, `SpecialtyMode`, `SessionMode`, `ExpressionState`. `ProtocolChunk` deve ter `protocol_id`, `chunk_index`, `content`, `similarity?`.
- `lib/supabase.ts`: `createClient()` com `@supabase/supabase-js` usando `NEXT_PUBLIC_SUPABASE_URL` e `NEXT_PUBLIC_SUPABASE_ANON_KEY`, com erro se faltar. **v1.2:** nunca usar `service_role` no frontend — só anon key. Comentar isso no arquivo. **v1.3:** este cliente é só para o navegador (browser client). Em Server Components o `supabase-js` direto não lê os cookies de auth — para isso, a partir da Parte 2, usar `@supabase/ssr`; nesta Parte 1, documentar a limitação no arquivo e não criar página de login/autenticação (o login e a criação da 1ª clínica ficam para a Parte 2, com o bootstrap SQL já previsto acima).
- `.env.local.example`: as duas vars acima.
- `app/page.tsx`: página mínima com título DermaVoice 3D/4D, aviso legal, e status "Backend: verificar /health". Não criar tela 3D nesta parte.

## Tarefa 5 — README e comandos (Windows PowerShell)
Crie `README.md` na raiz com:
1. Pré-requisitos: Node 20, Python 3.11, conta Supabase gratuita.
2. Passo manual no Supabase (o Muse NÃO cria o projeto sozinho): criar projeto em supabase.com → SQL Editor → colar `001_init_dermavoice.sql` → rodar → copiar URL + anon key + service_role key para os `.env`. **v1.2 pooler:** se o backend for conectar via Postgres direto no futuro, usar a URL do pooler (porta 6543, modo transaction) — o plano Free tem só 60 conexões diretas e 200 via pooler, e o FastAPI sem pooler esgota conexão rápido. A conexão direta é só IPv6 — em rede IPv4, usar o pooler. **v1.3:** depois do SQL, rodar `003_seed_example.sql` e, para testar o RAG, `python backend/scripts/embed_seed.py` (gera os embeddings dos chunks do seed); sem esse passo, `match_clinical_protocols` retorna vazio por desenho.
3. Comandos exatos PowerShell:
   ```powershell
   # Backend
   cd dermavoice-3d\backend
   python -m venv .venv; .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   copy .env.example .env
   uvicorn main:app --reload --port 8000
   # testar: http://localhost:8000/health

   # Frontend (outro terminal)
   cd dermavoice-3d\frontend
   npm install
   copy .env.local.example .env.local
   npm run dev
   # testar: http://localhost:3000
   ```
4. Limites do Supabase gratuito: 500 MB de banco, 1 GB de Storage, 2 projetos ativos, pausa após 1 semana sem uso, sem backup automático. Para produção, migrar para Pro (US$ 25/mês) antes do lançamento.
5. **v1.3 — PowerShell:** se o `Activate.ps1` for bloqueado pela política de execução, documentar a alternativa `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` ou rodar o Python direto com `.\.venv\Scripts\python.exe -m uvicorn main:app --reload --port 8000`, sem mudar a política do sistema.
6. **v1.3 — débitos explícitos desta Parte 1 (não esconder no checklist):** retenção de `audit_logs` (180 dias) sem job; função `anonymize_patient()` só na Parte 2; login/criação de clínica no frontend só na Parte 2; ingestão/chunking de protocolos só na Parte 2.

## Critério de pronto (o Muse deve verificar antes de dizer que terminou)
- [ ] `001_init_dermavoice.sql` roda sem erro no SQL Editor do Supabase (ou, se não houver projeto, o Muse valida a sintaxe e lista o que falta).
- [ ] **Gargalo 1 verificado:** tabela `protocol_chunks` existe, com índice HNSW, e `match_clinical_protocols` retorna chunks (não o protocolo inteiro).
- [ ] **Gargalo 2 verificado:** índice `idx_clinic_members_user_clinic` existe e o teste `002_test_rls_isolation.sql` passa — usuário da clínica B vê 0 linhas da clínica A.
- [ ] **Gargalo 3 verificado:** `CPF_HMAC_KEY` está no `.env.example` (sem valor real), `CPF_HASH_SALT` foi removido, e `hash_cpf()` usa HMAC-SHA256. Nenhum CPF em texto claro no banco ou nos logs.
- [ ] **v1.2 verificado:** `match_clinical_protocols` deduplica (máx. 2 chunks por protocolo), `protocol_chunks.embedding` é nullable no seed, RLS por papel existe (assistant não deleta paciente), `is_clinic_member()` tem `search_path` fixo, `.gitignore` existe, `requirements.txt`/`package.json` têm versões fixas, e `/health/db` responde 200.
- [ ] **v1.3 verificado:** bootstrap funciona (usuário logado cria clínica e vira `owner` dela); teste 002 roda como `authenticated` com `request.jwt.claims` e `ROLLBACK` (não como `postgres`); após `embed_seed.py`, `match_clinical_protocols` retorna chunks com `similarity` — sem ele, marcar RAG como "não verificado"; `package.json`/`requirements.txt` sem `^`/`~`/`.*` e com `package-lock.json`; `npm run lint` passa com `eslint.config.mjs`; `pytest backend/tests/test_privacy.py` passa; seed 003 não insere `clinic_members` com UUID falso.
- [ ] **v1.4 verificado:** `is_clinic_member()` e `clinic_role()` usam `(SELECT auth.uid())` no código (não só na nota); `clinic_role()` retorna o papel ou NULL; Storage nega path malformado sem erro 500; `embed_seed.py` rodado 2 vezes não duplica custo; `patients` tem `cpf_hash_version`; `clinics` tem `cnpj` unique e `cro_responsavel` separados; `clinical_sessions.expression_state` rejeita valor fora do enum.
- [ ] **v1.5 verificado:** `match_clinical_protocols` usa `(p.clinic_id IS NULL OR p.clinic_id = p_clinic_id)` — sem o termo `(p_clinic_id IS NULL OR ...)` que vazava; com 1 protocolo + chunk específicos de uma clínica semeados, chamada com `p_clinic_id = NULL` retorna 0 linhas específicas e chamada com o UUID da clínica retorna elas; `clinic_members`, `protocol_chunks` e `consent_documents` têm `updated_at` + trigger, e `audit_logs` NÃO tem `updated_at` nem trigger.
- [ ] **v1.7 verificado:** `anonymize_patient()` via `service_role` anonimiza (não dá mais 'permissão negada'); `match_clinical_protocols()` com UUID de outra clínica dá 'permissão negada' e `anon` não executa a função; não existe política `patients_delete`; rota por id para não-membro devolve 404; toda função SQL nova tem arquivo de teste executável ao vivo com ROLLBACK.
- [ ] `uvicorn main:app --reload` sobe e `/health` responde 200.
- [ ] `npm run dev` sobe e a página abre sem erro de import.
- [ ] Nenhum arquivo `.env` real com chave foi criado — só `.example`.
- [ ] Ao final, listar todos os arquivos criados + o que NÃO foi feito (voz, 3D final, TCLE) e o próximo passo da Parte 2.


## Adendo pós-v1.7 (06/12/2026 — não reexecutar este prompt como está)

Este arquivo é o prompt histórico da Parte 1. As 4 partes estão
prontas; o estado atual vive em `AGENTS.md`/`README.md`/`GUIA-ENTREGA.md`.
Correções que superam o texto acima:

- `@react-three/drei` foi **removido** (nenhum arquivo o importava;
  só `@react-three/fiber` + `three`).
- Embeddings: `gemini-embedding-001` com `outputDimensionality: 768`
  (`text-embedding-004` foi aposentado pelo Google).
- Tailwind v4 exige `frontend/postcss.config.mjs` com o plugin
  `@tailwindcss/postcss` — sem ele o build passa e a UI renderiza
  sem estilo.
- Instalação do frontend é `npm ci` (não `npm install`), para
  respeitar o `package-lock.json`.
- Delta SQL 015 aplicado ao vivo em 06/12/2026 (016 8/8); modelo de
  voz padrão `gemini-3.1-flash-live-preview`.
