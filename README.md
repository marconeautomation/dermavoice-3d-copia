# DermaVoice 3D/4D — Partes 1–4: Infraestrutura, Banco Multi-Tenant, RAG, Voz ao Vivo e Documentos

Copiloto clínico por voz em tempo real com visualização anatômica 3D/4D para
Odontologia e Harmonização Orofacial / Estética.

> **Aviso legal:** Apoio visual/documental. Não substitui a avaliação do
> profissional habilitado.

Esta entrega cobre as **Partes 1–4** mais a modernização:
infraestrutura/banco/RAG, login e endpoints autenticados, voz ao vivo
com viewer 3D, documentos (TCLE/PDF ilustrado, orçamento automático e
logo da clínica), tela de pacientes, importação de modelos 3D reais
(STL/PLY/GLB/OBJ, viewer manipulável, WebXR), comercialização
(assinatura por clínica) e a preparação da publicação de
demonstração (`DEPLOY-DEMO.md`, nenhum deploy feito ainda). Todos os
deltas SQL até o 029 foram **aplicados ao vivo** (015 em 06/12/2026
04:12 -03, 017 em 04:52 -03, 019 em 05:21 -03, 021 em 05:45 -03,
023 em 06:22 -03, 025 em 06:44 -03, 027 em 08:13 -03, 029 em
09:04 -03; testes 016 8/8, 018 6/6, 020 9/9, 022 5/5, 024 5/5,
026 3/3, 028 6/6, 030 9/9).
Ordem SQL agora 001–030: o delta 029 (hardening de assinatura) +
teste 030 foram criados na varredura nº 5 e **aplicados ao vivo**
em 06/12/2026 09:04 -03 (não re-rodar o 027 depois do 029).
Backend: **393 testes** passando.

**Destino final no PC do usuário:** extrair o pacote em `C:\dermavoice-3d`.

## Status da Parte 1 (verificado em 05/12/2026)

- [x] SGBD criado no Supabase (projeto `dermavoice-3d`, ref
      `fszxetxlmvfelkbqniyd`, região us-east-1): 8 tabelas, RLS, índice HNSW,
      `match_clinical_protocols`, bucket privado `clinical-docs`.
- [x] Seed: 2 protocolos globais, 4 chunks, embeddings gerados
      (`gemini-embedding-001`, 768 dims). RAG verificado: busca por
      "profilaxia e aplicação tópica de flúor" retornou 2 chunks com
      similaridade 0,827 e 0,761 (limite 0,70).
- [x] Teste `002_test_rls_isolation.sql`: **9/9 testes passaram**
      (isolamento A/B, anon 0, assistente não apaga, protocolo global
      visível, bootstrap, RAG v1.5 sem vazamento). Rollback — nenhum dado
      de teste ficou no banco.
- [x] Backend: `pytest` 6 passed; `GET /health` e `GET /health/db` 200.
- [x] Frontend: `npm run lint` OK, `npm run build` OK, `npm run dev` abre
      a página (HTTP 200) sem erro de import.

## Pré-requisitos

- Node.js 22+ (testado com Node 24.22.1; `@supabase/supabase-js` 2.120.0
  exige Node >= 22 — `engines` do `package.json` reflete isso)
- Python 3.11+ (testado com Python 3.12.3)
- Conta Supabase gratuita (projeto já criado — ver abaixo)
- Chave da API do Gemini (Google AI Studio, projeto "Default Gemini Project")
  — usada pelos scripts de embedding, pela busca RAG e pela voz ao
  vivo, sempre só no backend. O backend sobe sem ela
  (`GEMINI_API_KEY` é opcional no `config.py`), mas RAG/voz recusam
  de forma limpa (503 / close 4503).

## Passo manual no Supabase — JÁ FEITO (não repetir)

O projeto já foi criado em supabase.com e os SQLs já foram rodados:

1. SQL Editor → `backend/sql/001_init_dermavoice.sql` → "Success. No rows returned"
2. SQL Editor → `backend/sql/003_seed_example.sql` → "Success. No rows returned"
3. `python backend/scripts/embed_seed.py` (gera os embeddings dos chunks do seed)
4. GRANTs de `001` (tabelas/sequências/funções para `anon`/`authenticated`/
   `service_role`) — sem eles o PostgREST retornava 403 até para o
   `service_role`. O RLS continua sendo a proteção.
5. SQL Editor → `backend/sql/002_test_rls_isolation.sql` (com os UUIDs reais
   dos 4 usuários de teste no Auth) → 9/9 testes passaram.

URL + anon key + service_role key do projeto já estão no `backend/.env`
(exceção documentada abaixo). Se for recriar o projeto do zero, copie-as
de Settings > API Keys para os `.env`.

> **Pooler (para o futuro):** se o backend for conectar via Postgres direto,
> usar a URL do pooler (porta 6543, modo transaction) — o plano Free tem só
> 60 conexões diretas e 200 via pooler. A conexão direta é só IPv6 — em
> rede IPv4, usar o pooler.

## Como rodar (Windows PowerShell)

```powershell
# Backend
cd C:\dermavoice-3d\backend
python -m venv .venv; .\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
if (-not (Test-Path .env)) { copy .env.example .env }
# edite o .env com URL + chaves do Supabase (ver "Passo manual" acima)
uvicorn main:app --reload --port 8000
# testar: http://localhost:8000/health
# testar: http://localhost:8000/health/db
# testes: .\.venv\Scripts\python.exe -m pytest tests -q

# Frontend (outro terminal)
cd C:\dermavoice-3d\frontend
npm ci
if (-not (Test-Path .env.local)) { copy .env.local.example .env.local }
# edite o .env.local com NEXT_PUBLIC_SUPABASE_URL e NEXT_PUBLIC_SUPABASE_ANON_KEY
npm run dev
# testar: http://localhost:3000
```

O `if (-not (Test-Path ...))` evita sobrescrever um `.env`/`.env.local`
já preenchido ao atualizar o pacote por cima da versão anterior
(copiar por cima apagaria as chaves, inclusive a `CPF_HMAC_KEY` — trocá-la
quebra a detecção de duplicidade dos hashes de CPF já gravados).
Use `npm ci`
(não `npm install`): instala exatamente o `package-lock.json` e falha
se ele divergir do `package.json`.

Se o `Activate.ps1` for bloqueado pela política de execução, use
`Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` ou rode o
Python direto com `.\.venv\Scripts\python.exe -m uvicorn main:app --reload --port 8000`,
sem mudar a política do sistema.

## Versões resolvidas (exatas, sem `^`/`~`/`.*`)

### Backend — `backend/requirements.txt`

| Pacote | Versão |
|---|---|
| fastapi | 0.165.2 |
| uvicorn[standard] | 0.55.0 |
| pydantic | 2.14.4 |
| pydantic-settings | 2.16.4 |
| supabase | 2.34.1 |
| python-dotenv | 1.2.4 |
| httpx | 0.28.1 |
| google-genai | 3.7.0 |
| reportlab | 5.1.3 |
| pillow | 13.0.0 |
| starlette | 1.10.0 |
| pytest | 9.2.0 |

### Frontend — `frontend/package.json` (+ `package-lock.json`)

| Pacote | Versão |
|---|---|
| next | 15.5.29 |
| react / react-dom | 19.3.1 / 19.3.1 |
| @react-three/fiber | 9.8.2 |
| three | 0.187.0 |
| @supabase/supabase-js | 2.120.0 |
| @supabase/ssr | 0.12.7 |
| typescript | 5.9.3 |
| eslint | 9.39.5 |
| eslint-config-next | 15.5.29 |
| @eslint/eslintrc | 3.3.7 |
| tailwindcss / @tailwindcss/postcss | 4.3.5 / 4.3.5 |
| @types/node / @types/react / @types/react-dom / @types/three | 26.6.11 / 19.3.3 / 19.3.0 / 0.187.0 |

**Tailwind escolhido: v4** (`@tailwindcss/postcss`, `globals.css` com
`@import "tailwindcss"`, sem `tailwind.config.ts`). O arquivo
`frontend/postcss.config.mjs` é **obrigatório**: é ele que liga o
plugin `@tailwindcss/postcss`. Sem ele o build/lint passam, mas
nenhuma classe utilitária é gerada e todas as telas renderizam sem
estilo (bug real encontrado em 06/12/2026 — mudança visual exige
verificação por screenshot, não só build OK). Nunca misturar com a
configuração do Tailwind 3.4.x.

**Embeddings:** `gemini-embedding-001` com `outputDimensionality: 768`
(`vector(768)`). O `text-embedding-004` citado nas primeiras versões do
prompt foi aposentado pelo Google — não voltar para ele.

## Estrutura

```
dermavoice-3d/
  .cursor/rules/dermavoice_rules.mdc   # regras do projeto (espelho em AGENTS.md)
  AGENTS.md README.md GUIA-ENTREGA.md DEPLOY-DEMO.md render.yaml
  PROMPT-1-MELHORADO.md .gitignore
  backend/
    main.py config.py supabase_client.py deps.py subscription.py
    utils/privacy.py utils/audit.py
    routers/clinics.py routers/patients.py routers/sessions.py
    routers/protocols.py routers/voice.py routers/documents.py
    routers/models.py routers/subscriptions.py
    routers/common.py routers/schemas.py
    scripts/embed_seed.py scripts/ingest_protocol.py scripts/gemini_embed.py
    scripts/keepalive.py
    tests/test_privacy.py tests/test_deps.py tests/test_audit.py
    tests/test_part2_api.py tests/test_scripts_batch.py tests/test_keepalive.py
    tests/test_bottlenecks.py tests/test_part3_voice.py
    tests/test_part3_clinic_delete.py tests/test_part4_documents.py
    tests/test_models.py tests/test_sweep3_voice_documents.py
    tests/test_improvements_backend.py tests/test_subscription.py
    tests/test_sweep4_voice_documents.py
    requirements.txt .env.example
    sql/001_init_dermavoice.sql sql/002_test_rls_isolation.sql
    sql/003_seed_example.sql sql/004_anonymize_patient.sql
    sql/005_audit_retention.sql sql/006_create_clinic.sql
    sql/007_security_fixes.sql sql/008_test_part2_functions.sql
    sql/009_security_fixes_2.sql sql/010_test_delta009.sql
    sql/011_db_bottlenecks.sql sql/012_test_delta011.sql
    sql/013_sql_audit_fixes.sql sql/014_test_delta013.sql
    sql/015_part4_documents.sql sql/016_test_part4_documents.sql
    sql/017_part4_integrity_fixes.sql sql/018_test_delta017.sql
    sql/019_patient_models.sql sql/020_test_patient_models.sql
    sql/021_patient_models_hardening.sql sql/022_test_delta021.sql
    sql/023_patient_name_search.sql sql/024_test_delta023.sql
    sql/025_direct_access_hardening.sql sql/026_test_delta025.sql
    sql/027_clinic_subscriptions.sql sql/028_test_delta027.sql
    sql/029_subscription_hardening.sql sql/030_test_delta029.sql
    sql/README.md
  frontend/
    package.json package-lock.json tsconfig.json next.config.ts
    eslint.config.mjs postcss.config.mjs vercel.json
    .env.local.example middleware.ts
    types/dermavoice.ts lib/supabase/client.ts
    lib/supabase/server.ts lib/supabase/middleware.ts lib/backend.ts
    lib/voice.ts lib/documents.ts lib/patients.ts lib/models.ts
    lib/model-decimate.ts lib/client-session.ts
    lib/clinics-server.ts lib/webgl.ts
    lib/subscription.ts lib/subscription-server.ts
    app/layout.tsx app/page.tsx app/globals.css app/icon.svg
    app/error.tsx app/global-error.tsx app/not-found.tsx
    app/login/page.tsx app/signup/page.tsx app/auth/callback/route.ts
    app/api/session/route.ts app/clinics/loading.tsx
    app/clinics/page.tsx app/clinics/new/page.tsx app/clinics/new/actions.ts
    app/clinics/[clinicId]/voice/page.tsx
    app/clinics/[clinicId]/documents/page.tsx
    app/clinics/[clinicId]/patients/page.tsx
    app/admin/page.tsx
    components/Brand.tsx components/AuthShell.tsx components/LogoutButton.tsx
    components/CreateClinicForm.tsx components/RetryButton.tsx
    components/ModelPlaceholder.tsx components/voice/VoicePanel.tsx
    components/voice/ModelViewer.tsx components/voice/ModelsPanel.tsx
    components/documents/DocumentsPanel.tsx
    components/patients/PatientsPanel.tsx
    components/SubscriptionBanner.tsx components/admin/AdminPanel.tsx
    public/models/.gitkeep public/worklets/pcm-capture-worklet.js
```

`backend/scripts/run_embed.py` é um helper só do workspace (usa o
caminho absoluto do conector Gemini local) e **não vai no pacote**
(M12, revisão cirúrgica). `google-genai==3.7.0` voltou ao
`requirements.txt` na Parte 3 para o Gemini Live; a chave continua
somente no backend.

## Limites do Supabase gratuito

500 MB de banco, 1 GB de Storage, 2 projetos ativos, pausa após 1 semana
sem uso, sem backup automático. Para produção, migrar para Pro (US$ 25/mês)
antes do lançamento.

## Débitos explícitos da Parte 1 (registro histórico — resolvidos nas Partes 2–4, exceto o job de retenção, que segue manual)

- Retenção de `audit_logs` (180 dias) sem job de arquivamento/expurgo.
- Função `anonymize_patient()` só na Parte 2 (a coluna `deleted_at` e a
  regra de soft-delete já existem).
- Login e criação de clínica no frontend só na Parte 2 (o bootstrap SQL
  já está previsto e testado no 002).
- Ingestão/chunking de protocolos só na Parte 2 (o seed tem 2 protocolos
  globais com 2 chunks cada, de exemplo).
- `audit_logs` nasce vazia por desenho: na Parte 1 não existe endpoint de
  mutação (só `/health`); o escritor é `backend/utils/audit.py`, chamado
  a partir da Parte 2.

## Exceção documentada: `backend/.env` real existe

O prompt pedia "só `.example`", mas o `.env` real já foi necessário para
rodar os embeddings e verificar o `/health/db` — ele existe no workspace
e **não** vai no pacote nem no git (está no `.gitignore`). Ao extrair o
pacote em `C:\dermavoice-3d`, crie o `backend\.env` a partir do
`.env.example` e preencha com os valores do Supabase/Gemini (ver
GUIA-ENTREGA.md) — se já houver um `.env` preenchido, ele é
preservado. Nunca commite chaves.

## O que NÃO foi feito

- Job automático de retenção de `audit_logs` (manual por enquanto).
- Modelos `.glb` reais: o viewer já tenta carregá-los e usa fallback
  anatômico próprio enquanto os arquivos não existem.
- Catálogo de preços do orçamento (itens são digitados pelo
  profissional; ver Parte 4 no fim deste arquivo).

## Próximos passos

Deltas até o 023 já aplicados ao vivo (testes até o 024, 5/5 — ver
`backend/sql/README.md`). Confirmar no PC do usuário a primeira
sessão de voz real, a primeira geração/download de
TCLE/orçamento/logo, o primeiro upload de modelo real
(scanner/celular), o primeiro headset WebXR e a primeira ingestão
real (`batchEmbedContents`); quando houver `.glb` anatômicos,
confirmar os nomes reais de nós, materiais, morph targets e
animações.

## Auditoria do backend — gargalos corrigidos (05/12/2026)

Revisão do backend da Parte 1 encontrou e corrigiu 5 gargalos:

1. **Auth remota a cada requisição (`deps.py`)** — `auth.get_user(token)`
   era 1 round-trip (~80–150 ms Brasil→EUA) por chamada, antes de
   qualquer lógica. Corrigido com cache em memória por token (SHA-256,
   TTL 120 s, máx. 1000 entradas). Trade-off: revogação leva até 120 s
   para ser vista; na Parte 2, validação local do JWT elimina até a
   primeira chamada.
2. **CPF sem validação de formato (`utils/privacy.py`)** — CPF vazio,
   curto ou com dígitos repetidos gerava um hash "válido" e poluía
   `patients.cpf_hash`, quebrando buscas futuras em silêncio. Agora
   exige 11 dígitos após normalização, rejeita dígitos repetidos e
   valida os dois dígitos verificadores (M1, revisão cirúrgica:
   antes, um CPF com dígito errado era hasheado como se fosse
   válido).
3. **Produção sem Supabase (`config.py`)** — `SUPABASE_URL` e as chaves
   eram opcionais até em `ENV=prod`: o app subia e o `/health/db`
   respondia 503 para sempre. Agora falham na inicialização em prod.
4. **`embed_seed.py` sem retry e `--dry-run` exigindo chave** — um 429
   no meio da ingestão abortava o script; e o dry-run pedia
   `GEMINI_API_KEY` sem chamar o Gemini. Agora tem retry com backoff
   (1 s, 2 s, 4 s) em 429/5xx e o dry-run não exige a chave.
5. **Auditoria sem validação (`utils/audit.py`)** — id malformado só
   falhava no INSERT do PostgREST, com erro pouco claro. Agora valida
   UUIDs e campos obrigatórios antes de tocar no banco.

Verificação após as correções: `pytest tests/` — 15 passed;
`uvicorn` — `/health` e `/health/db` 200; `embed_seed.py --dry-run`
sem `GEMINI_API_KEY` funciona.

## Revisão criteriosa v1.6 (05/12/2026)

A revisão encontrou 2 falhas CRÍTICAS de segurança no RLS, já corrigidas
no `001_init_dermavoice.sql` (delta aplicado no Supabase) e cobertas por
2 testes novos no `002` (agora 9 testes):

1. **Escalonamento de owner no bootstrap** — qualquer usuário logado
   podia se inserir como `owner` de QUALQUER clínica. Corrigido com
   `clinics.created_by` + trigger + `is_clinic_creator()`: só o criador
   pode se inserir `owner` da clínica que criou (TESTE 8).
2. **Protocolos globais editáveis por qualquer usuário** — INSERT/UPDATE
   com `clinic_id IS NULL` passavam no `WITH CHECK` para qualquer
   `authenticated`. Base global agora só via `service_role` ou SQL Editor
   (TESTE 9); o SELECT global continua liberado para todas as clínicas.
3. **Auditoria forjável** — removida a política de INSERT em `audit_logs`
   para `authenticated`; só o backend (`service_role`) escreve.
4. **Storage** — UPDATE/DELETE só `owner`/`admin`/`professional`, e a
   guarda de path agora usa `storage_clinic_id()` com `CASE` (ordem de
   avaliação garantida; a guarda v1.4 com regex AND cast não garantia).
5. **Frontend** — `page.tsx` usava `http://localhost:8000/health` fixo;
   agora usa `NEXT_PUBLIC_BACKEND_URL` (ver `.env.local.example`).
6. **`log_action()`** exige `clinic_id` (auditoria sem tenant não existe).

## Parte 2 — concluída em 05/12/2026

- **Login + 1ª clínica:** frontend com `@supabase/ssr` 0.12.7 (`lib/supabase/client|server|middleware`, `middleware.ts`); páginas `/login`, `/signup` (extra, necessária), `/clinics` (lista com fallback RLS) e `/clinics/new` (Server Action → `POST /clinics` do backend, criador vira owner). Aviso legal mantido.
- **Backend autenticado:** 17 rotas em `backend/routers/` (clínicas, pacientes, sessões, protocolos + `GET /protocols/search` RAG), todas com `Depends(get_current_user)`; pertinência verificada no backend via `clinic_members` (service_role); cada mutação registra `audit_logs` (se a auditoria falhar, o endpoint responde 503 em vez de sucesso sem trilha). CPF hasheado no POST e nunca persistido/logado. Protocolos globais NUNCA via API (400/403). Threshold RAG 0.70, nunca baixado automaticamente.
- **Ingestão:** `backend/scripts/ingest_protocol.py` (chunks 800–1200, overlap 150–200, idempotente via `ON CONFLICT (protocol_id, chunk_index)`); `gemini_embed.py` extraído como módulo compartilhado (o `embed_seed.py` agora importa dele, CLI preservado).
- **Anonimização:** `backend/sql/004_anonymize_patient.sql` — `anonymize_patient(p_patient_id)` SECURITY DEFINER, só owner/admin, idempotente; `DELETE /patients/{id}` chama a RPC (nunca DELETE físico).
- **Retenção:** `backend/sql/005_audit_retention.sql` — `purge_audit_logs(180)`; sem pg_cron no Free (agendamento manual ou endpoint futuro; ver `backend/sql/README.md`).
- **Verificação:** `pytest` 63 passed (16 Parte 1 + 47 Parte 2, com mocks, sem rede); `/health` e `/health/db` 200; sem token → 401; `npm run lint` e `npm run build` OK (9 rotas); dev + curl `/`, `/login`, `/signup`, `/clinics` 200, `/clinics/new` 307 → `/login`.
- **Correções da revisão cirúrgica aplicadas ao código da Parte 2 (ver seção abaixo):** rotas por id devolvem 404 para não-membro (A3); `POST`/`PATCH` de protocolo sinalizam `reingest_required` (A2); quota de 5 clínicas por usuário vira 409 (M8); signup passa `emailRedirectTo` para o callback (M10).

**Aplicado no Supabase (05/12/2026):** `004` e `005` rodados no SQL Editor ("Success. No rows returned"). O fluxo completo logado (login → criar clínica) ainda não foi testado end-to-end: depende de um `.env.local` real no PC.

## Revisão cirúrgica (05/12/2026) — correções de segurança e código

Revisão independente encontrou 2 falhas CRÍTICAS confirmadas ao vivo
e uma série de correções de código e documentação. Tudo está aplicado
no projeto; o delta SQL (`007`) foi rodado no Supabase em 05/12/2026
(008: 13/13 PASS).

### Crítico (confirmado ao vivo)

1. **C1 — `anonymize_patient` negava o backend.** O backend chama a
   RPC com `service_role`, que não é membro de nenhuma clínica — a
   checagem de pertinência negava sempre e todo `DELETE /patients`
   voltava 503. Corrigido em `004` (+ delta `007`): `auth.role() =
   'service_role'` pula as checagens de pertinência e vai direto ao
   UPDATE idempotente. O backend já verificou pertinência + papel
   antes de chamar.
2. **C2 — chamador anônimo lia protocolo privado via RAG.** A função
   `match_clinical_protocols` é `SECURITY DEFINER` (ignora o RLS) e o
   `EXECUTE` estava aberto a `PUBLIC`: um anônimo passando o UUID de
   uma clínica lia chunks privados. Corrigido no `001` v1.7 (+ delta
   `007`): guarda no início da função — `p_clinic_id` não-nulo, sem
   `service_role` e sem pertinência → `RAISE 'permissão negada'`
   (fail closed, não retorna só os globais); `REVOKE EXECUTE ... FROM
   public` + `GRANT` só a `authenticated`/`service_role`, estendido
   por higiene às demais funções do 001.

### O que o 007 faz no banco ao vivo (ordem: depois do 006)

- `CREATE OR REPLACE` de `anonymize_patient` (C1) e de
  `match_clinical_protocols` (C2, agora em PL/pgSQL).
- `DROP POLICY IF EXISTS patients_delete` (A1) — DELETE físico de
  paciente não existe mais nem para owner: só `anonymize_patient()`.
- `clinical_sessions_insert` recriada com
  `WITH CHECK (is_clinic_member(clinic_id) AND (professional_id IS
  NULL OR professional_id = auth.uid()))` (M4) — antes, qualquer
  membro podia gravar sessão em nome de outro profissional.
- Trigger `trg_sessions_patient_active` (M3): bloqueia sessão para
  paciente com `deleted_at` não nulo.
- Quota em `create_clinic_with_owner` (M8): 5 clínicas por usuário;
  a 6ª levanta `'limite de clínicas atingido'` (o backend mapeia
  para HTTP 409).
- O 007 é idempotente e autocorretivo: revoga o EXECUTE de `anon`
  explicitamente (um `REVOKE FROM public` sozinho não remove um
  GRANT direto ao `anon` — armadilha encontrada na validação local).

### Teste ao vivo — `008_test_part2_functions.sql` (13 testes)

Nos moldes do 002 (roles + `request.jwt.claims` + ROLLBACK no fim):
anonymize como owner/admin/professional/outra-clínica/service_role;
match com UUID alheio (T6); `anon` sem EXECUTE no match (T7);
`purge_audit_logs` negado para `authenticated` (T8); quota (T9);
DELETE físico 0 linhas (T10); `professional_id` alheio (T11);
sessão para paciente anonimizado (T12); `set_updated_at` após o
REVOKE (T13). Validado localmente (Postgres 16 + pgvector): **13/13
PASS**, e o 002 re-rodado com o 001 v1.7 continua **9/9 PASS**.

### Outras correções do código (mesma revisão)

- **A2** — `PATCH /protocols` com `content` novo apaga os chunks
  antigos e devolve `reingest_required: true`; `POST /protocols`
  também devolve `reingest_required: true` (o protocolo nasce sem
  chunks até a ingestão).
- **A3** — rotas por id (patients/sessions/protocols): não-membro
  recebe **404** ("não encontrado"), não 403 — o 403 confirmaria
  que o recurso existe. Helper `require_membership_or_404` em
  `routers/common.py`. 403 fica só para listas/creates (pertinência
  por `clinic_id` do corpo/query) e para membro sem o papel.
- **A4** — todas as operações PostgREST agora têm try/except →
  HTTP 503 com mensagem genérica (antes, algumas falhavam com 500
  e detalhe interno).
- **M1** — `hash_cpf()` valida os dois dígitos verificadores; CPF
  dos testes trocado por `52998224725` (válido).
- **M2** — limites de payload: `notes` ≤ 5000, `content` de
  protocolo ≤ 200000, `q` da busca ≤ 500, `markers_3d` ≤ 200,
  `odontogram_data` ≤ 500 chaves (422 acima disso).
- **M5** — `GET /protocols` em uma única query PostgREST
  (`.or_("clinic_id.is.null,clinic_id.eq.<id>")` + um só `.range()`).
- **M6** — `gemini_embed.py::supabase_request()` com retry 429/5xx
  (1 s, 2 s, 4 s), igual ao `gemini_embed()`.
- **M7** — `FRONTEND_URL` obrigatória em produção (CORS).
- **M9** — busca é SÓ vetorial: a promessa de full-text na Parte 2
  foi removida do prompt e do comentário do 001; híbrida fica para
  as Partes 3/4.
- **M10** — signup passa `emailRedirectTo:
  ${window.location.origin}/auth/callback` no `signUp`. **Passo
  manual no Supabase:** Authentication → URL Configuration →
  Redirect URLs → liberar o domínio do app (ex.:
  `http://localhost:3000/auth/callback` e o domínio de produção).
- **M11** — `embed_seed.py` e `ingest_protocol.py` paginam as
  leituras (limit/offset) para não truncar em 1000 linhas.
- **D6** — `app/clinics/new/actions.ts` trata 409 ("CNPJ já
  cadastrado") e 422 (exibe o `detail`).
- **D7** — `GET /clinics` paginado (limit 50/máx. 200 + offset).
- **D8** — versão do Python alinhada para "3.11+" em
  `requirements.txt` e `AGENTS.md`.

**Débito documentado (tensão de especificação, C2) — DECIDIDO
06/12/2026: manter o fail closed.** O item da revisão pedia que o
match com UUID alheio "retornasse só os globais", mas o item C2 pedia
`RAISE 'permissão negada'`. O projeto mantém o C2: um chamador que
passa UUID alheio recebe erro, não uma resposta silenciosamente
filtrada. Fundamento: OWASP fail-securely (ASVS V16.5.3, CWE-636) —
checagem de autorização que falha não pode virar 200 com dados
substituídos; o raise é idêntico para UUID inexistente e alheio (sem
oráculo de existência); e, num sistema clínico, substituir
silenciosamente o protocolo da clínica pelo global faria o
profissional seguir o protocolo errado. Testado ao vivo (008 T6, 010,
012 TESTE 5).

## Auditoria de gargalos da Parte 2 (05/12/2026)

1. **Criação de clínica não era atômica** — 2 inserts PostgREST separados: se o 2º falhasse, a clínica ficava órfã sem owner, inacessível para sempre. Corrigido com `backend/sql/006_create_clinic.sql` (`create_clinic_with_owner`, SECURITY DEFINER, transação única; só `service_role` executa).
2. **Listagens sem paginação** — `GET /patients`, `/sessions` e `/protocols` devolviam todas as linhas. Agora `limit` (padrão 50, máx. 200) + `offset`.
3. **Busca RAG re-embedia a mesma query** — cada search pagava 1 chamada ao Gemini. Agora cache de embedding por SHA-256 da query (TTL 1 h, máx. 200).
4. **1 round-trip de pertinência por request** — `require_membership()` consultava `clinic_members` sempre. Agora papel cacheado (TTL 120 s, máx. 1000); troca de papel leva até 120 s para ser vista.
5. **PATCH não limpava campo** — `null` explícito era descartado. Agora `null` limpa campos nullable (`notes`, `birth_date`, `source_ref`); campos NOT NULL com `null` viram 400, não 500.
6. **Duplicata virava 500** — CNPJ/CPF duplicado agora retorna 409 Conflict.
7. **Reingestão pagava todos os embeddings de novo** — o `ingest_protocol.py` embutia antes do INSERT ignorar duplicata. Agora busca os índices existentes primeiro e pula antes de chamar o Gemini.
8. **Retry após 503 de auditoria duplicava o recurso** — `audit_or_cleanup()` apaga a linha criada quando a auditoria falha, deixando a retentativa segura.

## Auditoria de comunicação (05/12/2026)

Auditoria de TODA a comunicação do projeto (frontend↔backend, backend↔Supabase, frontend↔Supabase, backend↔Gemini) contra as diretrizes v1.7. 11 defeitos encontrados e corrigidos; nenhum exigiu mudança no banco ao vivo (sem delta 009).

1. **ALTO — Open redirect no callback de auth** (`frontend/app/auth/callback/route.ts`): `next.startsWith("/")` aceitava `//evil.com` (URL protocol-relative) e `new URL("//evil.com", base)` resolve para `http://evil.com/`. Corrigido: rejeitar também o prefixo `//` (verificado com node: `//evil.com`, `///evil.com` e `https://evil.com` caem em `/clinics`; `/clinics/new` continua válido).
2. **MÉDIO — Threshold do RAG podia ser abaixado pelo cliente** (`backend/routers/protocols.py`): `GET /protocols/search?threshold=0.5` devolvia chunks de similaridade ~0. Agora `ge=0.70` (piso fixo; sem resultado, retorna vazio).
3. **MÉDIO — `run_embed.py` sem paginação (M11) e sem retry (M6)**: o GET de chunks pendentes não tinha `limit`/`offset` (truncamento silencioso em 1000) e o `sb_request` não retentava 429/5xx. Agora pagina em lotes de 1000 e retenta 3x com backoff 1s/2s/4s, igual a `embed_seed.py`.
4. **MÉDIO — Falha de configuração virava 500 (A4)**: `service()` (routers) e `get_current_user()` (deps) chamavam os clientes Supabase fora de try/except — env ausente levantava `ValueError` e virava 500 cru. Agora `ValueError` de construção do cliente vira 503.
5. **MÉDIO — Nome/título só de espaços virava 503**: `min_length=1` aceita `"   "`; a RPC faz btrim e levantava erro, virando 503. Agora `_strip_field()` apara e rejeita vazio com 422 (`ClinicCreate.name`, `PatientCreate/Update.full_name`, `ProtocolCreate/Update.title`).
6. **BAIXO — Ingestão sem teto de conteúdo (M2)**: `--file`/`--text` sem limite podia criar protocolo maior que o teto da API (200000) e gerar milhares de chamadas ao Gemini. Agora `MAX_CONTENT_CHARS = 200_000`, verificado antes de qualquer require_env.
7. **BAIXO — Fallback de `/clinics` sem paginação (M11)**: a query direta ao Supabase (`clinic_members`) não tinha `.range()` — truncamento silencioso em 1000. Agora `.order(...).range(0, 199)` (teto do backend).
8. **BAIXO — Server Action sem branch 503**: `createClinic` caía na mensagem genérica quando o backend devolvia 503. Agora mensagem explícita de indisponibilidade temporária.
9. **BAIXO — Home montava a URL do backend inline** (`frontend/app/page.tsx`): duplicava o fallback de `backendBaseUrl()`. Agora usa o helper compartilhado.
10. **BAIXO — Tipo `Clinic` sem `role`**: o `GET /clinics` devolve `role` e a página fazia cast perdendo o campo. Agora `role?: string` em `types/dermavoice.ts`.

Verificado: `pytest` 68 passed (63 + 5 novos), `py_compile` OK, `npm run lint` e `npm run build` OK (9 rotas), uvicorn `/health` 200, `/health/db` 200, `/patients` sem token 401.

## Revisão de segurança (05/12/2026)

Revisão de TODO o sistema (backend, frontend, banco, Storage, scripts,
configuração e dependências) procurando o que ainda podia comprometer o
sistema — incluindo os débitos documentados F1–F6. 4 auditores (somente
leitura) + 2 implementadores. Achados corrigidos em código; os que
exigem mudança no banco ao vivo estão no delta
`backend/sql/009_security_fixes_2.sql` (na época pendente; **aplicado
ao vivo em 05/12/2026**, com o `010_test_delta009.sql` passando 19/19).

### ALTO — corrigidos em código

1. **Open redirect contornável** (`frontend/app/auth/callback/route.ts`):
   o fix da auditoria de comunicação rejeitava `//`, mas `\`, TAB, LF e
   CR passavam (`/\evil.com` → `http://evil.com/` pelo parser WHATWG).
   Agora a URL é normalizada e a origem é comparada após o parse.
2. **Senha de teste publicada** (`GUIA-ENTREGA.md`): a senha compartilhada
   dos 4 usuários de teste estava escrita na documentação —
   e as contas existem ao vivo. Senha e e-mails removidos da
   documentação. (Resolvido depois: as 4 senhas foram trocadas ao
   vivo em 05/12/2026 20:26 -03 por valores aleatórios não
   registrados; as contas seguem existindo como alvo de FK dos
   testes 002/008.)
3. **Falha de auditoria apagava a trilha para sempre** (backend): DELETE/
   PATCH com `audit_or_503` aplicavam a mutação, respondiam 503 e o
   retry voltava 404 — a mutação ficava sem registro (inclusive a
   anonimização, accountability LGPD). Agora falha de auditoria é
   registrada em log estruturado (dead-letter) e o DELETE de paciente
   é idempotente; PATCH de protocolo recalcula `reingest_required`
   a partir dos chunks reais (não do estado em memória).
4. **Sem rate limiting** (backend): nenhuma rota tinha limite — exaustão
   de threadpool via `auth.get_user()` lento, custo de Gemini (1 chamada
   por query distinta) e criação ilimitada de registros. Agora middleware
   de janela deslizante em memória: 60/min em search, 120/min em
   escritas, 600/min global por IP, 429 com `Retry-After`; `/health`
   fora do limite; desligável por env.

### ALTO — no delta 009 (aplicado ao vivo 05/12/2026)

5. **Admin se promovia a owner** (banco): `clinic_members` UPDATE/INSERT
   não tinha guarda de troca de papel — admin virava owner de qualquer
   clínica. `trg_clinic_members_guard` (só owner cria/altera owner;
   `user_id`/`clinic_id` imutáveis) + invariante de último owner.
6. **DELETE de clínica apagava a auditoria** (banco): CASCADE físico
   apagava pacientes, sessões e **todos os `audit_logs`** da clínica
   (burlava A1 e destruía evidência). FK de `audit_logs.clinic_id`
   virou `ON DELETE SET NULL` e o `purge_audit_logs` agora arquiva em
   `audit_logs_archive` e registra `audit.purge`.
7. **Quota só na RPC** (banco): `clinics_insert WITH CHECK (true)`
   permitia criação direta ilimitada e `created_by` forjável — 5
   clínicas com o UUID da vítima travavam a vítima em 409 para
   sempre. `trg_clinics_guard` força `created_by := auth.uid()` e
   aplica a quota com trava consultiva (também na RPC, contra
   corrida simultânea).
8. **Professional anonimizava via UPDATE direto** (banco): `deleted_at`
   e `cpf_hash=NULL` por PostgREST burlavam a restrição owner/admin
   e a auditoria. `trg_patients_guard` barra mudanças de identidade/
   clínica por `authenticated` (só a `anonymize_patient()` abre a
   flag transacional local).
9. **Re-rodar o 001 reabria funções sensíveis** (banco): o GRANT
   genérico da seção 7b do 001 concedia EXECUTE de
   `purge_audit_logs` e `create_clinic_with_owner` a qualquer
   usuário logado. GRANT genérico removido do 001 (espelhado) e
   ACL resetada no 009.

### MÉDIO — corrigidos em código

10. **Cookie de sessão legível por JS** (frontend): `httpOnly: false`,
    sem `Secure`, maxAge 400 dias. Agora `httpOnly` + `secure` em
    produção nos clientes server/middleware.
11. **Sem headers de segurança** (frontend): `next.config.ts` vazio.
    Agora CSP, HSTS, X-Content-Type-Options, Referrer-Policy e
    frame-ancestors.
12. **Fallback direto ao Supabase contornava o backend** (frontend):
    `clinics/page.tsx` criava clínica direto no banco quando o backend
    falhava — sem quota, sem teto de payload, sem auditoria. Fallback
    removido (estado de erro em vez de escrita direta).
13. **Falha de auditoria no PATCH corrompia o RAG** (backend): chunks
    apagados + `reingest_required: false` no retry — protocolo sem
    chunks e sem sinal de reingestão. Agora o flag vem do estado real
    dos chunks.
14. **Payloads sem teto total** (backend): `cro_responsavel` de 1 MB,
    `markers_3d`/`odontogram_data` de até ~25 MB passavam (teto só por
    item). Agora tetos de tamanho serializado (≤ 100 KB) e profundidade
    (≤ 10) nos schemas.
15. **Cache de token aceitava token revogado/expirado** (backend):
    TTL 120 s sem checar `exp` do JWT. Agora `exp` é verificado antes
    de usar o cache.
16. **500s fora do try/except** (backend): parsing de `SearchHit` e de
    membership podiam vazar 500 com detalhe interno (violação de A4).
    Agora handler global de exceções → 503 genérico.
17. **`ENV=production` burlava o fail-fast** (backend): o gate de prod
    só disparava com `ENV=prod` exato. Agora normalização de env
    (dev/test/prod/production/prd) e rejeição de valores desconhecidos.
18. **Ingestão sem validação de UUID e com interpolação crua**
    (`ingest_protocol.py`): UUID não validado, interpolação na URL
    PostgREST, leitura do arquivo antes do check de tamanho, `--text`
    visível em `ps`. Agora validação de UUID, quoting de URL,
    pré-check de tamanho, tetos de título/`source_ref`, sem previews
    de chunk no log.
19. **Embedding validado só por tamanho** (backend): NaN/Inf/string
    passavam na validação. Agora validação de números finitos.
20. **Swagger/ReDoc abertos em prod + sem TrustedHost** (backend):
    `/docs` e `/openapi.json` expostos em todos os ambientes. Agora
    docs desligados em prod + `TrustedHostMiddleware`.

### MÉDIO — no delta 009 (aplicado ao vivo 05/12/2026)

21. **`clinics_update` permitia reescrever `created_by`** (banco):
    `trg_clinics_no_created_by_change` trava o campo.
22. **M3/M4 só no INSERT** (banco): UPDATE trocava `professional_id`/
    `patient_id`/`clinic_id` da sessão e não havia checagem de
    coerência inter-tenant em sessões, chunks e consentimentos.
    `check_session_patient_active` estendido (INSERT OR UPDATE,
    `SELECT ... FOR UPDATE`, coerência de clínica) + triggers de
    coerência em `protocol_chunks` e `consent_documents`.
23. **RPC de match sem validação interna** (banco): threshold < 0,70,
    count ilimitado e vetor zero (NaN ≥ 0,70 = TRUE) permitiam dump
    em massa e DoS. Agora piso 0,70, teto 50 e rejeição de vetor
    nulo/zero — espelhado no 001.
24. **Storage sem limite** (banco): bucket `clinical-docs` sem
    `file_size_limit` nem `allowed_mime_types` (confirmado ao vivo);
    INSERT aberto a assistant; DELETE de clínica deixava PDFs
    órfãos. Agora 50 MB + só PDF, INSERT só owner/admin/professional,
    trigger de limpeza de objetos no DELETE da clínica.
25. **Purge destruía evidência sem arquivar** (banco): ver item 6 —
    arquivo + registro `audit.purge` (espelhado no 005).
26. **Sem invariante de último owner** (banco): ver item 5.
27. **Signup aberto + bootstrap = Sybil** (banco/Auth): `disable_signup`
    falso ao vivo, só confirmação por e-mail. Decisão do arquiteto:
    considerar CAPTCHA ou `disable_signup` (não aplicado — muda o
    fluxo de cadastro).

### BAIXO / FUTURO — corrigidos ou documentados

28. Erro bruto do backend renderizado ao usuário (frontend) — agora
    mapeamento fixo pt-BR de status para mensagem, nunca `detail` cru.
29. Server Action validava quase nada (frontend) — agora name ≤ 200,
    cnpj ≤ 18, cro ≤ 50 (backend também ganhou `max_length` em
    `cnpj`/`cro_responsavel`).
30. Middleware não impunha auth (frontend) — agora `/clinics*` sem
    sessão redireciona para `/login`.
31. `cpf_hash` devolvido nas respostas de paciente (backend) — agora
    omitido; mesmo hash entre clínicas permitia correlação
    cross-tenant (documentado como débito residual).
32. `.env` parser manual corrompia valores (backend) — agora
    `python-dotenv`; `run_embed.py` sem `.env`/retry corrigido;
    `pytest` fora do requirements de prod; guia de `CPF_HMAC_KEY`
    agora `openssl rand -hex 32` (PowerShell: gerador criptográfico
    `RandomNumberGenerator` — ver GUIA-ENTREGA.md; NÃO usar
    `Get-Random`, corrigido na varredura nº 3/Frente 4).
33. FUTURO: envenenamento do corpus RAG / prompt injection quando a
    Parte 3 alimentar chunks ao Gemini Live; senha mínima de 6 chars
    e sem MFA (decisão do arquiteto); oráculo de anonimização
    (não-encontrado vs permissão-negada) mantido por compatibilidade
    com o 008; `deleted_at IS NULL` continua não garantido pelo RLS
    (documentado).

Verificado: `pytest` **83 passed** (68 + 15 novos), `py_compile` OK,
`npm run lint` e `npm run build` OK, uvicorn `/health` 200,
`/health/db` 200, `/patients` sem token 401, `/docs` 200 em test
(desligado só em prod). Validação SQL local (Postgres 16 + pgvector,
instalação limpa 001 → 009): **002 9/9, 008 13/13, 010 19/19 PASS**.

## Auditoria de gargalos (05/12/2026)

Auditoria de performance, escalabilidade e robustez de todo o sistema
(backend, frontend, banco, scripts) — 4 frentes em paralelo. Nada das
revisões anteriores foi repetido; o foco foram gargalos restantes e
efeitos colaterais das correções recentes.

### Backend — corrigidos
- RAG sem teto de espera: `gemini_embed()` podia levar ~183 s (60 s ×3 +
  backoff) dentro de endpoint síncrono e travar o threadpool (40
  threads). Agora executor dedicado (4 workers) com `timeout=60 s` por
  busca → 502 em vez de pendurar; thread abandonada pode aquecer o
  cache (inofensivo).
- Corpo bruto sem teto: JSON de 100 MB era parseado antes do 422. Agora
  middleware de tamanho → 413 acima de 10 MiB (só com Content-Length).
- Ordem dos middlewares: era rate limit → CORS → TrustedHost; host
  inválido consumia cota e ganhava CORS. Agora TrustedHost → CORS →
  tamanho → rate limit.
- `/health/db` isento de rate limit e sem auth (probe barato do banco):
  agora cai no global de 600/min/IP.
- PATCH/DELETE fora do escopo de escrita do rate limit (só POST era
  120/min): agora POST/PATCH/PUT/DELETE nas 4 coleções.
- PATCH de protocolo fazia 6 idas ao PostgREST (chunk SELECT redundante
  quando o conteúdo mudou e `reingest_required` já era True): agora 5.
- Listagens sem total: agora `count="exact"` + header `X-Total-Count`,
  sem ida extra ao banco.
- Estado do rate limiter crescia sem limite: varredura de janelas
  expiradas acima de 5000 chaves.
- `markers_3d` era `list[Any]`: agora modelo `Marker3D` espelhando
  `frontend/types/dermavoice.ts` (id/label/position/color/note,
  `extra="ignore"`).
- `GET /clinics` sem ordem determinística na 2ª query: agora
  `.order("created_at", desc=True)`.
- Medido (cache frio): GET listas 2 chamadas; POST /patients 3; POST
  /sessions 4; PATCH /protocols 5–6; DELETE /patients 4; POST /clinics
  2; RAG 2 + 1 Gemini. Sem N+1 em nenhuma listagem.

### Frontend — corrigidos
- Middleware chamava `auth.getUser()` em TODA navegação, até rotas
  públicas: `/login` com sessão pagava 143–176 ms de TTFB. Agora, em
  rotas públicas, decodifica o `exp` do JWT no cookie (sem rede) e pula
  o `getUser()` quando o token é válido por > 60 s (fail-closed em
  parse falho). Medido: `/login` com sessão 12–14 ms. Em `/clinics*` a
  validação remota continua obrigatória.
- `backendFetch` sem timeout nem retry: backend travado pendurava a
  página. Agora timeout 10 s + retry só GET/HEAD (2×, backoff 300→800
  ms, honra Retry-After até 3 s); POST nunca retenta (não idempotente).
- Erro do callback de e-mail engolido: login agora lê
  `?error=callback` (Suspense) e mostra a mensagem; callback trata
  `?error=access_denied` e env ausente (antes 500).
- `ModelPlaceholder` sem teto de DPR: agora `dpr={[1, 2]}`.
- Não alterado (decisão do arquiteto): bundle 3D (~140 KB gzip na home
  para um cubo — trocar por CSS/SVG muda o visual); dupla validação
  `/clinics` (middleware + página, 2 RTTs ao Auth — segunda camada
  documentada); lista sem cache (`no-store` correto após criar
  clínica).
- Custo do `force-dynamic` (CSP nonce): todas as rotas dinâmicas, mas o
  SSR quente local custa ~10–13 ms — aceito; não há alternativa sem
  enfraquecer o CSP.

### Scripts — corrigidos (o maior ganho da auditoria)
- 1 chamada Gemini por chunk: documento de 200k chars (~242 chunks)
  custava 242 chamadas + 242 POSTs (~4–6 min). Agora
  `gemini_embed_batch()` (`batchEmbedContents`, lotes de 50, timeout
  120 s, mesmo retry/validação) + upsert/INSERT em lote: doc 200k = 5
  chamadas (~10–15 s); 1000 chunks = 20 chamadas (~30–60 s). Ganho
  ~50× em chamadas.
- Reingestão re-embedia TUDO ao mudar o conteúdo: agora só os chunks
  com hash divergente/sumido são apagados e re-embedados (hash SHA-256
  calculado em Python; sem coluna nova no banco).
- `embed_seed.py` acumulava todas as páginas em RAM: agora processa
  página a página com offset=0 (o conjunto `embedding IS NULL`
  encolhe; offset>0 pularia linhas).
- `run_embed.py` com 1 processo Python por chunk: agora
  `ThreadPoolExecutor(4)` (~4× menos tempo de parede).
- Ctrl+C agora termina limpo ("após N em Xs; reexecute") — a
  idempotência já existente garante retomada.
- Pior caso do retry: lote de 50 ≈ 363 s (antes ~183 s por chunk
  sequencial). Lote é atômico (falha → refaz o lote, sem efeito
  colateral). Ressalva: `batchEmbedContents` ainda não foi executado
  ao vivo — o código rejeita o lote se a contagem divergir (falha
  visível e segura); confirmar na primeira execução real.

### Banco — delta 011 (aplicado ao vivo 05/12/2026, 012 8/8 PASS)
- `backend/sql/011_db_bottlenecks.sql` + teste
  `backend/sql/012_test_delta011.sql` (8 testes, ROLLBACK). Validado
  localmente (Postgres 16 + pgvector, instalação limpa 001→011):
  012 8/8, 002 9/9, 008 13/13, 010 19/19 PASS. NÃO aplicar 005/009
  depois do 011 (o 011 é a versão canônica de match/purge/RPC).
- 6 índices novos (quota `created_by`, `audit_logs.created_at` e
  arquivo, listagens `(clinic_id, created_at DESC)` com parcial
  `deleted_at IS NULL` em patients); DROP de 2 índices redundantes.
- Purge em lotes de 5.000 (antes: DELETE único de ~360k linhas
  estimado para 10 clínicas ativas); mesma assinatura `(int)`.
- Early-return nos triggers de coerência no UPDATE sem mudar o vínculo
  (o custo dominante do UPDATE em massa é a manutenção HNSW, não o
  trigger — medido).
- `match_clinical_protocols` calcula a distância 1× por chunk (antes
  3×): 52 ms → 45 ms em 2.000 chunks (heap fetch domina).
- RPC `create_clinic_with_owner` recriada com a trava canônica
  (`dermavoice-clinic-quota:` — o 006-fonte tinha prefixo diferente e
  re-rodá-lo furaria a serialização com o trigger).
- Bug latente corrigido no 011: o 005 referencia a coluna `details`,
  que não existe em `audit_logs` (falharia 42703 na 1ª execução).
- NÃO feito (decisão do arquiteto): usar o HNSW de verdade no RAG —
  hoje a query calcula a distância de TODOS os chunks (linear: ~500
  ms com 20k, ~2,5 s com 100k); usar o índice exigiria LIMIT interno
  por distância e mudaria a semântica de recall. Fica para Partes 3/4.
- Débitos: ingestão 1 POST/chunk no script (resolvido no batch desta
  auditoria); Free tier sem backup/keep-alive (operacional — ver
  keep-alive, 06/12/2026, abaixo); `FOR UPDATE` sem `lock_timeout`
  (espera indefinida se a transação travar — BAIXO); `GET /sessions`
  com select explícito desde 06/12/2026 (contrato travado; ~10 MB
  por página no pior caso continua possível — teto de payload); paginação profunda com
  OFFSET linear (teto mantido); caches por processo divergem entre
  workers (deploy atual: 1 worker); sem `ProxyHeadersMiddleware`
  (corrigir no deploy com `--proxy-headers`, não com trust-all);
  DELETE de sessão/protocolo não idempotente no retry após 503
  (cliente deve tratar 404-após-503 como sucesso).

Verificado (consolidação): `pytest` **114 passed** (83 + 10 scripts +
21 backend), `py_compile` OK, `npm run lint` e `npm run build` OK,
uvicorn `/health` 200, `/health/db` 200, `/patients` sem token 401.

## Continuação (06/12/2026) — resíduo F15, select de sessões, batch e keep-alive

- **F15 — cpf_hash fora de TODAS as respostas (fechado):** o POST e o
  PATCH de `/patients` devolviam `cpf_hash`/`cpf_hash_version` (o
  comportamento anterior era deliberado, não é regressão). Agora
  passam por `_without_cpf_hash()`, igual aos GETs (B9). O hash
  continua gravado no banco, para a detecção de duplicidade.
  Grep confirmado:
  nenhum outro endpoint devolve `cpf_hash` (routers/ e frontend
  lib//app/ limpos). Testes atualizados: `test_create_patient_hashes_cpf`
  e `test_update_patient_keeps_cpf_hash` afirmam a ausência na
  resposta e a permanência no banco; `test_get_patients_hide_cpf_hash`
  cobre os 4 verbos.
- **GET /sessions — select explícito:** o `.select("*")` virou a lista
  das 12 colunas atuais de `clinical_sessions` (001: `id, clinic_id,
  patient_id, professional_id, mode, timeline_day, expression_state,
  markers_3d, odontogram_data, notes, created_at, updated_at`). A
  forma da resposta NÃO muda; o contrato fica travado para colunas
  futuras não vazarem. Nenhuma coluna da tabela é sensível.
- **Batch de embeddings revisado contra a doc oficial:** o payload de
  `gemini_embed_batch()` estava sem o campo obrigatório `model` no
  nível superior do corpo (`BatchEmbedContentsRequest.model`) —
  corrigido (agora igual ao `model` de cada request). Também corrigido:
  item fora do formato na resposta (`null` no lugar do objeto) agora
  vira `GeminiEmbedError`, em vez de vazar `AttributeError`. Demais
  campos conferidos: endpoint, `requests[]` com `model` + `content.parts`,
  `outputDimensionality` 768 em todos os itens, resposta `embeddings[]`
  na mesma ordem, limite 50/lote (teto da API: 100), retry 429/5xx.
  Ressalva: o campo plano `outputDimensionality` está marcado como
  deprecated na doc (recomenda `EmbedContentConfig`), mas foi mantido
  de propósito — é o mesmo do embed unitário, que já rodou ao vivo.
  **A confirmação AO VIVO do `batchEmbedContents` continua pendente
  da primeira ingestão real no PC do usuário** (onde a
  `GEMINI_API_KEY` estará no `backend/.env`).

### Keep-alive (Supabase Free)
O plano Free do Supabase pausa o projeto após 1 semana sem uso. Para mantê-lo ativo, rode `python backend/scripts/keepalive.py` (a partir da raiz do projeto; de dentro de `backend/`, `python scripts/keepalive.py`), que faz uma única leitura barata (`GET /rest/v1/clinical_protocols?select=id&limit=1`) com a ANON key do `backend/.env` — só-leitura, nunca escreve nada nem usa a service_role. Falhas transitórias de rede/5xx retentam 3 vezes (backoff 1 s/2 s); 4xx (ex.: chave errada) falha na hora. O agendamento **já existe**: cron `dermavoice-keepalive` no workspace do agente, a cada 48 h, silencioso quando ok e avisando o usuário se falhar — ele NÃO vive no PC do usuário nem vai no zip. Se o cron for desativado, o projeto pausa após 1 semana parado (retomar no Dashboard → Restore; ver GUIA-ENTREGA.md, "Se o projeto pausar"). Ressalva: a doc do Supabase fala em "algumas requisições ao banco por dia" como atividade suficiente — a cadência de 48 h é a aprovada pelo usuário, e o e-mail de aviso pré-pausa do Supabase é a rede de segurança; se o aviso chegar, vale revisar a cadência.

Verificado antes da Parte 3 (06/12/2026): `pytest` **141 passed**,
`py_compile` OK,
`npm run lint` e `npm run build` OK,
uvicorn `/health` 200, `/health/db` 200, `/patients` sem token 401,
POST `/patients` com token inválido 401.

- **Limpeza 06/12/2026:** `@react-three/drei` removido de
  `package.json` + `package-lock.json` (36 pacotes podados) — nenhum
  arquivo o importava. Verificado: lint/build OK, pytest 126.


## Parte 3 — Voz ao vivo, Function Calling e viewer 3D (06/12/2026)

### Arquitetura

```
Navegador /clinics/[clinicId]/voice
  │  WebSocket binário PCM16 mono 16 kHz (microfone)
  │  WebSocket binário PCM16 mono 24 kHz (resposta)
  ▼
FastAPI WS /ws/voice  ── google-genai==3.7.0 ──▶ Gemini Multimodal Live API
  │                                                    │ Function Calling
  ├─ comandos 3D validados ──▶ JSON command ──▶ viewer React Three Fiber
  ├─ marcadores/odontograma ──▶ clinical_sessions + audit_logs (só IDs)
  └─ RAG ──▶ match_clinical_protocols (threshold fixo 0,70)
```

- Modelo padrão configurável: `GEMINI_LIVE_MODEL=gemini-3.1-flash-live-preview`.
  A `GEMINI_API_KEY` fica somente em `backend/.env`; sem ela, o
  WebSocket autentica, confere pertinência e recusa limpo com
  `voice_unavailable`/close 4503, sem derrubar a API REST.
- O navegador não consegue enviar `Authorization` em WebSocket e o
  token não vai na URL. A primeira mensagem é
  `{type:"auth", access_token, clinic_id, session_id}`; o backend
  reutiliza `get_current_user` (cache + `exp`), confere
  `clinic_members` e só então conecta ao Gemini e envia `ready`.
  Não-membro/clínica ou sessão inexistente recebem o mesmo
  `not_found`/4404. Origem fora de `FRONTEND_URL` (ou localhost fora
  de produção) recebe 4403.
- Áudio é efêmero: não é gravado em disco, banco, log ou auditoria;
  transcrição de entrada/saída não é habilitada. A tela avisa que o
  áudio vai em tempo real ao Gemini e mostra o aviso legal exato.
- Limites padrão configuráveis: 16 sessões globais, 4 por clínica,
  1 por usuário, 10 tentativas/min/IP, frame de áudio até 64 KiB,
  ociosidade de 120 s e duração máxima de 1.800 s. O estado é em
  memória por processo (premissa atual: 1 worker). A sessão fecha
  quando o JWT expira; pertinência é revalidada a cada 60 s e antes
  de RAG/mutações, sem depender do cache de papel de 120 s.
- Frontend: AudioWorklet em
  `frontend/public/worklets/pcm-capture-worklet.js` converte para
  PCM16 16 kHz em chunks de ~32 ms; `ScriptProcessorNode` é fallback
  documentado. A resposta 24 kHz usa fila/jitter simples e é cortada
  em `interrupted`. O CSP deriva `ws:`/`wss:` de
  `NEXT_PUBLIC_BACKEND_URL`, sem afrouxar o restante.

### Tools

Comandos visuais, validados com Pydantic estrito e enviados ao
frontend como `{type:"command", command, payload}`:

- `rotate_model` (`azimuth_degrees`, `elevation_degrees`, `zoom`
  opcional);
- `highlight_structure` (`structure`, `label`, `structure_id`
  opcional) e `clear_highlight`;
- `set_expression` (enum existente);
- `set_timeline_day` (0–36.500).

Persistentes, somente com sessão vinculada e papel
owner/admin/professional:

- `add_clinical_marker` grava em `markers_3d` com UUID gerado no
  backend, validando o resultado inteiro contra `Marker3D`;
- `add_odontogram_marker` valida dente FDI e status e grava em
  `odontogram_data`.
- Auditoria registra `voice.marker.create` ou
  `voice.odontogram.update`, somente com IDs. Se a auditoria falhar
  após o update, o backend tenta restaurar o valor anterior e grava
  dead-letter só com IDs.

Consulta clínica:

- `search_clinical_protocols` reutiliza o mesmo caminho RAG do HTTP,
  sempre na clínica do handshake, com threshold interno fixo de
  0,70 (a IA não controla o threshold) e conteúdo truncado.
- **Prompt injection:** a instrução de sistema manda tratar chunks e
  resultados de tools como dados de referência citáveis, nunca como
  comandos; tools só podem ser chamadas a pedido explícito do
  profissional na conversa atual. Se não houver protocolo validado,
  o assistente deve dizer isso e não inventar conteúdo clínico.

### Viewer 3D

`/clinics/[clinicId]/voice` permite usar sem sessão, selecionar uma
sessão existente ou criar uma nova (paciente + modo). Sem sessão,
voz/3D/RAG funcionam, mas marcadores são recusados. O viewer tenta
`/models/face_anatomy.glb` e `/models/dental_arch.glb`; se ausentes
ou ilegíveis, usa fallback anatômico próprio. Com `.glb`, aplica
rotação/zoom, highlight por nome de nó/material, morph targets de
expressão/timeline quando os nomes prováveis existirem e marcadores
da sessão como esferas. Nenhum modelo de terceiro foi baixado.

### DELETE de clínica e Storage

`DELETE /clinics/{clinic_id}` é somente do owner, com papel relido
direto do banco. Não-membro recebe 404; membro não-owner, 403. A
auditoria `clinic.delete` é gravada antes da cascata N7; depois, os
objetos sob `clinic_id/` nos buckets privados `clinical-docs`,
`clinic-assets` e `patient-models` são removidos somente pela
Storage API, em listagem recursiva paginada e
lotes de 100. Nunca há delete direto em `storage.objects`. Falha de
Storage não desfaz o delete da clínica e volta em
`storage_cleanup: "failed"`; logs não incluem nomes de arquivo.

### Como testar e limitações

1. Preencha `GEMINI_API_KEY` em `backend/.env` e, se necessário,
   `GEMINI_LIVE_MODEL`.
2. Suba backend e frontend, faça login, abra **Voz ao vivo** numa
   clínica, selecione/crie uma sessão e permita o microfone.
3. Peça, por exemplo, para girar o modelo, destacar uma estrutura,
   mudar a expressão/linha do tempo, registrar um marcador e
   consultar um protocolo.

Verificação local da Parte 3: `pytest` **169 passed** (141 + 28
novos, Gemini mockado; nenhuma chamada real), `py_compile` OK,
`npm run lint` e `npm run build` OK, smoke `/health` e `/health/db`
200, `/patients` sem token 401 e `/ws/voice` com token inválido
fechando 4401. Ainda falta confirmar no PC do usuário a primeira
sessão real com a chave dele (modelo disponível, áudio pt-BR,
Function Calling e envio logo após `ready`), a Storage API contra o
Supabase real e os nomes internos dos futuros `.glb`.

## Parte 4 — TCLE/PDF, orçamento e logo da clínica (06/12/2026)

### Endpoints (`backend/routers/documents.py`)

Todos autenticados, aninhados na clínica; não-membro ou clínica
inexistente recebe o mesmo 404 genérico (A3). Gerar documento exige
owner/admin/professional (assistant 403); listar/baixar é de qualquer
membro; logo só owner/admin escreve.

- `POST /clinics/{clinic_id}/documents/tcle` — gera o TCLE em PDF
  (reportlab 5.1.3, A4, fontes padrão): clínica + logo, paciente e
  nascimento (**nunca CPF** — o sistema não guarda CPF em texto claro,
  só o HMAC), procedimento/benefícios/riscos/alternativas escritos
  pelo profissional (limites validados), snapshot 3D opcional com
  legenda, aviso legal exato, assinaturas (paciente e profissional;
  CRO padrão é o `cro_responsavel` da clínica), local/data por extenso
  (America/Fortaleza). Paciente anonimizado → 409; sessão de outro
  paciente → 422.
- `GET /clinics/{clinic_id}/documents` e
  `GET .../documents/{id}/download` — lista paginada e download por
  **proxy do backend** (nunca URL pública/assinada): a auditoria
  `document.download` é gravada antes de entregar os bytes; se ela
  falhar, 503 sem entregar. Filename sem nome de paciente.
- `POST /clinics/{clinic_id}/budgets` — orçamento com itens digitados
  (sem catálogo de preços nesta parte), desconto percentual ou em
  valor, validade em dias; o total é calculado **no backend** com
  `Decimal` (ROUND_HALF_UP) e devolvido como string de 2 casas junto
  do JSON estruturado; o PDF vai para o mesmo bucket. Lista e
  download idem TCLE (`budget.download`).
- `POST/GET/DELETE /clinics/{clinic_id}/logo` — logo PNG/JPEG até
  2 MiB no bucket privado novo `clinic-assets`
  (`{clinic_id}/logo.png|jpg`); sem logo, o PDF usa só o nome da
  clínica (fallback limpo).

Armazenamento: PDF no bucket privado `clinical-docs`, caminho
`{clinic_id}/{session_id}/{uuid}.pdf` (ou `{clinic_id}/sem-sessao/...`
sem sessão) — segmentos só com UUIDs reais, nunca string do cliente.
Snapshot/logo: base64 estrito, magic bytes PNG/JPEG conferidos (nunca
o content-type declarado), abertura com PIL, tetos de tamanho e de
dimensões/pixels. Compensação: upload → insert → auditoria; falha no
insert remove o objeto, falha na auditoria remove linha + objeto.
Auditoria só com identificadores; conteúdo do PDF/formulário nunca é
logado.

Tool de voz nova: `generate_budget` (exige sessão ativa, paciente vem
da sessão, papel relido sem cache, reusa o mesmo serviço do endpoint).
`generate_tcle` por voz **não** foi criada de propósito: os textos de
risco e o snapshot precisam de revisão na tela antes de virar
documento — fica como próximo passo se fizer sentido.

### Frontend

Rota `/clinics/[clinicId]/documents` na identidade visual do redesign:
abas TCLE (com captura do snapshot do viewer 3D embutido, só em
memória), Orçamento (itens dinâmicos, valor pt-BR, prévia rotulada —
o total oficial vem do servidor) e Logo da clínica (owner/admin);
documentos recentes com download autenticado; aviso legal visível.
Links "Documentos" em `/clinics` e na tela de voz. O Canvas do viewer
passou a usar `preserveDrawingBuffer` para a captura funcionar.

### SQL — delta 015 + teste 016 (aplicado ao vivo em 06/12/2026)

`015_part4_documents.sql`: `clinics.logo_storage_path`,
`consent_documents.patient_id` (FK RESTRICT + coerência estendida —
o 015 vira a versão canônica dessa função; não re-rodar 005/007/009),
tabela `treatment_budgets` (RLS, `clinic_id` imutável, coerência
paciente/sessão, GRANTs explícitos, nada para anon) e bucket privado
`clinic-assets` (2 MiB, PNG/JPEG, políticas por clínica/papel).
`016_test_part4_documents.sql`: 8 testes com ROLLBACK. Validação
local (Postgres 16 + pgvector, stubs de auth/storage): 015 idempotente
(rodado 2×), 016 8/8, regressões 002/008/010/012/014 sem quebra. O
stub local não replica os internos do Storage do Supabase. Ao vivo:
**015 aplicado em 06/12/2026 04:12 -03** ("Success. No rows
returned"), **016 8/8 PASS** (04:13 -03) e **regressão 002 9/9 PASS**
(04:14 -03).

Verificação local da Parte 4: `pytest` **222 passed** (169 + 53 novos,
Storage/Supabase fakes, nenhuma chamada real), `py_compile` OK,
`npm run lint` e `npm run build` OK (rota de documentos 11,1 kB /
192 kB), smoke `/health` 200 e rotas de documentos sem token 401.
Pendente de confirmação no PC do usuário: a primeira
geração/download real de TCLE/orçamento, logo e a tool
`generate_budget` contra o Supabase real.

## Tela de pacientes (06/12/2026)

`/clinics/[clinicId]/patients` (`lib/patients.ts` +
`components/patients/PatientsPanel.tsx`): lista paginada
(limit/offset + `X-Total-Count`, 25/página; busca por nome no
servidor em todas as páginas, sem diferenciar acentos — ver
"Melhorias pós-teste com modelo real"), criar/editar
(nome, nascimento, consentimento LGPD — sem campo de CPF, nunca) e
anonimizar com confirmação explícita de irreversibilidade. Matriz
refletida na UI: assistant só lê; owner/admin/professional escreve;
anonimizar só owner/admin. Links "Pacientes" na lista de clínicas,
na voz e nos documentos. Backend inalterado nesta tela.

## Modernização — modelos reais, viewer manipulável e WebXR (06/12/2026)

Autorizada pelo Marcone ("Atualize! De forma funcional para
diferentes opções modernizando e deixando de fácil manipulação").

- **Importação de modelos reais** na tela de voz (painel Modelos,
  arrastar-e-soltar ou selecionar): STL/PLY/GLB/OBJ de scanner
  intraoral (arcada) ou escaneamento facial de celular (rosto),
  até **30 MiB** por arquivo e **100 modelos por clínica**.
  Backend `routers/models.py`: upload de corpo bruto (sem
  multipart/dependência nova), validação pelo CONTEÚDO (magic/
  assinatura de cada formato; extensão divergente = 422), nome
  sanitizado, bucket privado novo `patient-models`, path só com
  UUIDs, download só por proxy autenticado e auditado antes da
  entrega (nunca URL pública/assinada), papéis: importar
  owner/admin/professional, remover owner/admin, assistant só
  lê/baixa/exibe; não-membro = 404 genérico. Vínculo opcional a
  paciente e/ou sessão com a mesma coerência dos documentos
  (anonimizado = 409, sessão de outro paciente = 422). Modelo de
  paciente é dado pessoal: não inclua nome do paciente no nome do
  arquivo.
- **Viewer fácil de manipular**: loaders STL/PLY/OBJ/GLB do
  three/addons com centralização/escala automáticas e material
  clínico quando o arquivo não traz material/textura;
  OrbitControls (arrastar gira, roda/pinça zoom, toque), botões
  de vista Frente/Lateral/Superior/Inferior/Recentrar e zoom
  −/+; alternância clara Rosto/Arcada (ilustrativo ou .glb) x
  modelo importado. Comandos de voz (girar, destacar, expressão,
  linha do tempo) e marcadores continuam sobre o modelo exibido.
- **WebXR**: botão "Entrar em VR/AR" só aparece quando o
  navegador do headset suporta (immersive-ar preferido, senão
  immersive-vr); é visualização imersiva do modelo, sem promessa
  de navegação cirúrgica. Sem suporte, o botão some e nada quebra.
- SQL `019_patient_models.sql` + `020_test_patient_models.sql`
  (9 testes, ROLLBACK): tabela `patient_models` com RLS/coerência
  e bucket `patient-models`. **Aplicado ao vivo em 06/12/2026
  05:21 -03** (depois do 017, aplicado 04:52 -03); **020 9/9
  PASS**. Verificação local: pytest **320 passed** (273 + 47 novos da varredura nº 3),
  lint/build OK (voz 11,4 kB / 193 kB), parsers STL/PLY/OBJ
  testados com arquivos sintéticos mínimos e upload/listagem/
  download de um STL sintético exercitados contra a API real
  (clínica de demonstração removida depois). Pendente: primeiro
  upload real (scanner/celular) e primeiro headset VR/AR no PC
  do usuário.

## Melhorias pós-teste com modelo real (06/12/2026)

Teste com a arcada real do NIH (3DPX-003002, domínio público:
95.131.484 bytes, 1.902.628 triângulos) mostrou arquivo de scanner
acima do teto de 30 MiB e render granulado após decimação. Correções:

- **STL grande sem recusar**: STL de até 128 MiB é reduzido NO
  CLIENTE antes do upload (`lib/model-decimate.ts`, agrupamento de
  vértices em grade com centróide; alvo ≤450 mil triângulos e
  ≤24 MiB), com aviso, progresso e cancelar; o original nunca é
  enviado e o backend continua validando estruturalmente o arquivo
  final (teto 30 MiB intacto). PLY/GLB/OBJ acima de 30 MiB são
  recusados com orientação (exportar STL ou reduzir na origem).
  Redução no cliente evita subir ~91 MB pelo backend/Storage e não
  exige dependência nova (sem numpy no backend).
- **Sombra suave**: STL/PLY/OBJ importados fundem vértices
  duplicados e recalculam normais suaves quando planas/ausentes;
  GLB (materiais/morphs) intocado.
- **Paciente anonimizado**: download/exibição de modelo vinculado
  (direto ou via sessão, qualquer tipo) bloqueado com 409; listagem
  mantém metadados com `patient_anonymized: true` e remoção
  owner/admin continua possível.
- **TCLE com modelo importado**: a tela de documentos permite
  exibir um modelo importado, enquadrar e capturar a imagem dele
  para ilustrar o TCLE (mesmo fluxo/validações do snapshot).
- **Busca de pacientes**: `GET /patients?q=` busca por nome no
  servidor, case/accent-insensitive, com paginação/total do filtro
  (delta `023_patient_name_search.sql` + teste `024`, coluna
  normalizada mantida por trigger; backend tem fallback pré-delta).
  **Delta 023 aplicado ao vivo em 06/12/2026 06:22 -03 e teste
  024 5/5 PASS** (o fallback pré-delta no backend fica como
  compatibilidade, não é mais o caminho normal).
- Verificação das melhorias + varredura nº 4: pytest **352 passed**
  na consolidação (delta 025 aplicado ao vivo 06:44 -03, teste
  026 3/3 PASS; políticas de Storage removidas e `cpf_hash` ilegível
  via PostgREST direto).

## Comercialização — assinatura por clínica (06/12/2026)

Módulo aprovado pelo Marcone para vender o sistema: cada clínica
tem assinatura própria (`clinic_subscriptions`, delta
`027_clinic_subscriptions.sql` + teste `028_test_delta027.sql`,
**aplicado ao vivo em 06/12/2026 08:13 -03, 028 6/6 PASS**; não
re-rodar o 001 depois do 027). Clínica nova nasce em **teste
de 30 dias** com uso completo e sem cartão; vencido o prazo, há
**7 dias de carência** com uso completo e aviso forte; depois a
clínica fica **suspensa em somente leitura** (consulta e baixa o
que já existe, mas não cria/edita paciente, sessão, protocolo ou
modelo, não usa voz, não gera TCLE/orçamento e não altera logo —
escrita recusada com HTTP 402). Nada é apagado: reativar é
imediato. Os estados são derivados das datas, sem tarefa agendada.

- **Minutos de voz por mês** por clínica (protege o custo da
  chave Gemini): padrão 300 (`VOICE_MONTHLY_MINUTES`), ajustável
  por clínica; ao atingir, novas sessões de voz são recusadas e o
  restante do sistema segue.
- **Tela do dono**: `/admin` (sem link nas telas do cliente;
  acesso pela URL, logado com e-mail listado em
  `PLATFORM_ADMIN_EMAILS` no backend — vazio = ninguém). Lista
  clínicas com estado, vencimento e uso de voz; ativa/renova por
  N dias, suspende manualmente e ajusta o limite de voz. Cliente
  comum recebe 404.
- **Avisos ao cliente**: banner nas telas da clínica nos últimos
  7 dias do teste/vencimento, durante a carência e na suspensão
  (com `SUPPORT_CONTACT`, se configurado).
- **Cobrança**: manual por enquanto (Pix + ativar na tela).
  Caminho futuro: Asaas/Stripe com webhook renovando o vencimento
  automaticamente. A eliminação de dados de clínica encerrada não
  é automática; o prazo deve constar nos termos de uso.
- Verificação: pytest **379 passed** (26 novos do módulo),
  frontend lint/typecheck/build OK (rota `/admin`). Varredura nº 5:
  **393 passed** (+14) e delta `029_subscription_hardening.sql` +
  teste `030_test_delta029.sql` **aplicados ao vivo** em
  06/12/2026 09:04 -03 (030 9/9 PASS) — fecha o bypass de escrita direta via PostgREST
  (`clinic_is_writable` nas políticas RLS: clínica suspensa não
  escreve nem fora da API). Não re-rodar o 027 depois do 029.

## Publicação de demonstração (06/12/2026, preparada; sem deploy)

Demo em planos grátis para um cliente testar 1 mês com dados
fictícios: frontend na Vercel Hobby (`frontend/vercel.json`, Root
Directory `frontend`), backend no Render free (`render.yaml` na
raiz: uvicorn sem `--reload`, `0.0.0.0:$PORT`, 1 worker,
`--proxy-headers` sem trust-all, `--ws-max-size 1048576`, health
check `/health`, `ENV=prod`, segredos só via `sync: false`,
`PYTHON_VERSION=3.12.7`). Passo a passo e limitações em
`DEPLOY-DEMO.md` (ordem: GitHub privado → Render → Vercel → voltar
e ajustar `FRONTEND_URL` → callback no Supabase Auth).
`_allowed_hosts()` libera automaticamente
`RENDER_EXTERNAL_HOSTNAME`/`RENDER_EXTERNAL_URL`. Ressalvas:
backend free dorme (~15 min, acordar ~1 min; 512 MB/0,1 CPU),
Supabase free pausa sem uso (keep-alive 48 h agendado), e-mail de
cadastro 2/hora, cadastro público ainda sem CAPTCHA, Vercel Hobby
é não-comercial. Portões de lançamento (CAPTCHA/MFA/SMTP/planos
pagos) continuam valendo antes de dados reais/comercialização.
Débitos conhecidos do deploy: `requirements.txt` inclui `pytest`
(o build de produção instala a suíte junto — separar
requirements-dev antes da produção paga) e o rate limit por IP
atrás do proxy do Render pode virar balde compartilhado (ver
comentário no `render.yaml`).
