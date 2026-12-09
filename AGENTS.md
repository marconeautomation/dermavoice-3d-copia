# DermaVoice 3D/4D — Regras do projeto

Copiloto clínico por voz em tempo real com visualização anatômica 3D/4D para
Odontologia e Harmonização Orofacial / Estética.

## Stack fixa (não trocar)

- Frontend: Next.js 15 (App Router, TypeScript strict, Tailwind CSS), React Three
  Fiber (`@react-three/fiber` v9, `three`). Node >= 22
  (`@supabase/supabase-js` 2.120.0 exige; `engines` do package.json).
- Backend: FastAPI, Python 3.11+, Pydantic v2, `google-genai==3.7.0`
  (voltou na Parte 3 para o Gemini Live; chave só no backend).
- Banco: Supabase (PostgreSQL, Auth, RLS, `pgvector`, Storage privado)
- Embeddings: Gemini `gemini-embedding-001` com `outputDimensionality: 768`
  = `vector(768)` — não mudar a dimensão sem migrar a coluna.
  (O `text-embedding-004` citado nas primeiras versões do prompt foi
  aposentado pelo Google; o script canônico `backend/scripts/embed_seed.py`
  já usa o `gemini-embedding-001`.)
- Version pinning: versões EXATAS, sem `^`/`~`/`.*`, em `package.json` e
  `requirements.txt`, com `package-lock.json` gerado. Import direto
  exige pin direto (pillow/starlette pinados em 06/12/2026).
- Tailwind v4 exige `frontend/postcss.config.mjs` (plugin
  `@tailwindcss/postcss`): sem ele build/lint passam mas NENHUMA
  utilidade é gerada e a UI renderiza sem estilo (bug real
  06/12/2026). Mudança visual exige verificação por screenshot.

## Latência & Voz (Parte 3)

- Exclusivamente WebSockets bidirecionais com Gemini Multimodal Live API
  (áudio nativo + Function Calling).
- Proibido pipeline em cascata (Whisper + TTS) ou Web Speech API.

## 3D & 4D (Parte 3)

- Arquivos `.glb` otimizados em `frontend/public/models/`
  (`face_anatomy.glb`, `dental_arch.glb`), com morph targets e fallback
  limpo se o arquivo não existir. Nenhum modelo de terceiro foi
  baixado; os nomes internos reais ainda precisam ser confirmados
  quando os arquivos existirem.

## LGPD & Segurança

- Isolamento multi-tenant obrigatório via `clinic_id` com RLS ativo em
  TODAS as tabelas.
- Buckets privados. Nunca persistir áudio/vídeo bruto (processamento
  efêmero em memória).
- Aviso legal em toda tela clínica: "Apoio visual/documental. Não substitui
  a avaliação do profissional habilitado."
- CPF nunca em texto claro: só HMAC-SHA256 com `CPF_HMAC_KEY` separada,
  calculado no backend (service_role). O frontend NUNCA envia CPF e
  não há busca por CPF na API (o hash só detecta duplicidade); a
  busca de paciente é pelo UUID interno `patients.id` ou por nome
  (`GET /patients?q=`, sem acento — delta 023).
- `patients.deleted_at`: soft-delete. Nunca `DELETE` físico de paciente em
  produção — anonimizar via `anonymize_patient()` (Parte 2). Toda query de
  paciente filtra `deleted_at IS NULL`.
- Nunca commitar chaves. `.env` e `.env.local` reais ficam fora do git.

## Desvios documentados (05/12/2026, execução do SGBD)

- GRANTs em `public` para `anon`/`authenticated`/`service_role` adicionados
  ao `001_init_dermavoice.sql`: sem eles o PostgREST retornava 403 até
  para o `service_role`. O RLS continua sendo a proteção.
- `backend/.env` real existe no workspace (foi necessário para rodar os
  embeddings e o `/health/db`); o prompt pedia só `.example`, mas a
  exceção está registrada no README. Nunca commitar.
- Teste `002_test_rls_isolation.sql` usa vetor sintético de uns (não de
  zeros): vetor zero dá NaN na distância cosseno do pgvector e no Postgres
  `NaN >= 0.70` é TRUE, o que quebrava o TESTE 7.
- Revisão v1.6 (05/12/2026): `clinics.created_by` + `is_clinic_creator()`
  travam o bootstrap (só o criador vira owner); protocolos/chunks globais
  só via `service_role`; `audit_logs` sem INSERT para `authenticated`;
  Storage UPDATE/DELETE só owner/admin/professional + `storage_clinic_id()`
  com CASE; frontend usa `NEXT_PUBLIC_BACKEND_URL`. Teste 002 tem 9 testes.

## Parte 2 (05/12/2026, concluída e verificada)

- 17 rotas em `backend/routers/` (clínicas, pacientes, sessões,
  protocolos + RAG search), todas com `Depends(get_current_user)`;
  pertinência verificada no backend via `clinic_members`
  (service_role); RLS é a segunda camada.
- Matriz de papéis: escrita owner/admin/professional; DELETE de
  paciente/sessão owner/admin; assistant só cria sessões e lê.
  Global (clinic_id NULL) NUNCA via API (POST 400, PATCH/DELETE 403).
- `DELETE /patients/{id}` chama a RPC `anonymize_patient` (nunca
  DELETE físico). Toda mutação registra `audit_logs`; se a auditoria
  falhar, o endpoint responde 503.
- Frontend: `@supabase/ssr` 0.12.7; páginas `/login`, `/signup`,
  `/clinics`, `/clinics/new`; signup passa `emailRedirectTo` para
  `/auth/callback` (o domínio precisa estar liberado em Supabase >
  Authentication > URL Configuration).
- SQL: `004_anonymize_patient.sql`, `005_audit_retention.sql`
  (`purge_audit_logs`, 180 dias, manual — sem pg_cron no Free),
  `006_create_clinic.sql` (RPC atômica `create_clinic_with_owner`).
- `pytest` 63 passed (16 Parte 1 + 47 Parte 2).

## Auditoria de gargalos da Parte 2 (05/12/2026)

- Criação de clínica atômica via `006_create_clinic.sql`.
- Paginação em todas as listas (limit 50 padrão/máx. 200 + offset),
  incluindo `GET /clinics`.
- Cache de embedding RAG (SHA-256, TTL 1 h) e de papel de membro
  (TTL 120 s).
- PATCH `null` limpa campos nullable (400 em NOT NULL).
- CNPJ/CPF duplicado → 409.
- Ingestão pula chunks já embutidos antes de chamar o Gemini.
- `audit_or_cleanup()` apaga a linha criada se a auditoria falhar.

## Revisão cirúrgica (05/12/2026) — regras que valem daqui em diante

- **C1:** função chamada com `service_role` NÃO é membro de clínica
  nenhuma — checagem de pertinência dentro de função SECURITY
  DEFINER precisa de bypass explícito para `service_role` quando o
  backend já verificou pertinência+papel (ver `004`).
- **C2:** função SECURITY DEFINER ignora o RLS — a guarda de
  pertinência tem que estar DENTRO da função, e o EXECUTE tem que
  ser revogado de `public`/`anon` (só `authenticated`/`service_role`).
  `REVOKE ... FROM public` sozinho NÃO remove GRANT direto ao `anon`.
- **A1:** sem política `patients_delete` — DELETE físico de paciente
  não existe; só `anonymize_patient()`.
- **A2:** mudar `content` de protocolo invalida os chunks — apagar
  e sinalizar `reingest_required: true`.
- **A3:** rota por id, não-membro → **404** (não 403).
- **A4:** toda operação PostgREST com try/except → 503 genérico.
- **M1:** `hash_cpf()` valida os dois dígitos verificadores.
- **M2:** limites de payload (notes ≤ 5000, content ≤ 200000,
  `q` ≤ 500, markers_3d ≤ 200, odontogram_data ≤ 500 chaves).
- **M8:** quota de 5 clínicas por usuário (RPC + HTTP 409).
- **M9:** busca é SÓ vetorial; full-text/híbrida fica para Partes 3/4.
- **M10:** signup com `emailRedirectTo` (ver Parte 2 acima).
- **M12:** `backend/scripts/run_embed.py` é helper do workspace e
  NÃO vai no zip.
- SQLs: `007_security_fixes.sql` (delta ao vivo, ordem após 006) e
  `008_test_part2_functions.sql` (13 testes, ROLLBACK). Teste 002:
  9/9. RAG ao vivo: 0,827 e 0,761 (limite 0,70).
- Tensão de especificação (C2) — **DECIDIDO 06/12/2026: manter o
  `RAISE 'permissão negada'` (fail closed).** Fundamento: OWASP
  fail-securely (ASVS V16.5.3, CWE-636) — uma checagem de autorização
  que falha não pode resultar em 200 com dados substituídos ("retornar
  só os globais" trataria a falha como sucesso silencioso); não há
  oráculo de existência (o raise é idêntico para UUID inexistente e
  para UUID de outra clínica, pois `is_clinic_member` é falso nos dois
  casos); segurança clínica (nunca substituir silenciosamente o
  protocolo da clínica pelo global); e a API já devolve 404 para
  não-membro nas rotas por id (A3) e checa pertinência antes da RPC —
  a guarda da RPC é segunda camada. Testado ao vivo (008 T6, 010, 012
  TESTE 5). Nenhuma mudança de código.
- **Endurecimento (feito no delta 013):** a guarda do match usava
  `auth.role() <> 'service_role'` — com papel NULL a guarda era
  pulada; o 013 trocou para fail-closed com papel NULL (N1) no
  match e no anonymize.
- **Teste ao vivo obrigatório:** toda função SQL nova ganha arquivo de
  teste executável (troca de papel + JWT + ROLLBACK, moldes do
  002/008) — mock sem semântica de RLS/`auth.uid()` NÃO prova segurança.
- **Ordem em delta SQL:** REVOKE de função nova vem DEPOIS da criação
  dela (antes dá ERROR 42883 e o SQL Editor aborta o script inteiro e
  desfaz tudo — o script roda numa transação só).
- Prompt na v1.7 com todas as regras da revisão cirúrgica.

## Auditoria de comunicação (05/12/2026)

Auditoria de toda a comunicação (frontend↔backend, backend↔Supabase,
frontend↔Supabase, backend↔Gemini) contra as diretrizes v1.7. 11
defeitos corrigidos, nenhum com delta SQL (sem 009):
- **ALTO:** open redirect no `/auth/callback` — `next=//evil.com`
  passava no `startsWith("/")`; agora `//` também é rejeitado.
- **MÉDIO:** threshold do RAG podia ser abaixado pelo cliente
  (`?threshold=0.5`); agora piso fixo `ge=0.70`.
- **MÉDIO:** `run_embed.py` sem paginação (M11) e sem retry (M6);
  agora pagina em lotes de 1000 e retenta 429/5xx.
- **MÉDIO:** falha de configuração (env ausente) virava 500 (A4);
  `service()` e `get_current_user()` convertem em 503.
- **MÉDIO:** nome/título só de espaços virava 503; agora aparado e
  rejeitado com 422 (`_strip_field()` nos schemas).
- **BAIXO:** ingestão sem teto de conteúdo (M2) — agora 200000 chars.
- **BAIXO:** fallback de `/clinics` sem paginação (M11) — `.range(0, 199)`.
- **BAIXO:** Server Action sem branch 503; home com URL inline
  (agora usa `backendBaseUrl()`); tipo `Clinic` sem `role`.
- Verificado: pytest 68 passed (63 + 5 novos), py_compile OK,
  lint/build OK, `/health` e `/health/db` 200, `/patients` sem token 401.

## Revisão de segurança (05/12/2026)

Revisão de TODO o sistema (4 auditores só-leitura + 2 implementadores).
Corrigido em código: open redirect contornável por `\`/TAB/LF/CR
(normalização + comparação de origem após parse); senha de teste
publicada removida da documentação (e as senhas trocadas ao vivo —
ver abaixo); falha de auditoria em
DELETE/PATCH com dead-letter + DELETE idempotente + `reingest_required`
a partir dos chunks reais; rate limiting em memória (60/min search,
120/min escritas, 600/min global/IP, 429 + Retry-After); cookie de
sessão `httpOnly` + `secure` em prod; headers de segurança em
`next.config.ts` (CSP etc.); fallback direto ao Supabase removido de
`clinics/page.tsx`; tetos de payload serializado (≤ 100 KB) e
profundidade (≤ 10); checagem de `exp` do JWT antes do cache; handler
global de exceções → 503; normalização de ENV (prod/production/prd);
docs desligados em prod + TrustedHost; ingestão com validação de UUID,
quoting de URL e pré-check de tamanho; embedding validado como
números finitos; `cpf_hash` fora das respostas; parser `.env` via
python-dotenv; erro bruto nunca renderizado (mapeamento pt-BR);
middleware impõe auth em `/clinics*`; Server Action valida
name/cnpj/cro. Verificado: pytest **83 passed**, py_compile OK,
lint/build OK, `/health` e `/health/db` 200, `/patients` sem token 401.
Senha de teste publicada removida da documentação; as 4 senhas foram
**trocadas ao vivo em 05/12/2026 20:26 -03** (valores aleatórios, não
registrados — redefinir no Dashboard > Authentication > Users se
precisar entrar como um usuário de teste).

**Delta 009 APLICADO ao vivo em 05/12/2026 20:27–20:29 -03 (3 partes,
"Success. No rows returned" ×3)** (`backend/sql/009_security_fixes_2.sql`,
teste `010_test_delta009.sql` — 19/19 PASS ao vivo 20:36 -03, com
002 9/9 sem regressão 20:37 -03): guarda de papel em `clinic_members`
(só owner cria/altera owner, nega com 42501; invariante de último owner);
`audit_logs.clinic_id` `ON DELETE SET NULL` (DELETE de clínica não
apaga a auditoria); quota com trava consultiva + `created_by`
forçado a `auth.uid()` no INSERT direto; guarda de identidade em
`patients` (só `anonymize_patient()` muda `deleted_at`/`cpf_hash`,
via flag transacional); `created_by` imutável; sessão estendida
(INSERT OR UPDATE, `FOR UPDATE`, coerência de clínica) + coerência
em chunks/consentimentos; match com piso 0,70, teto 50 e rejeição de
vetor zero; bucket 50 MB + só PDF, INSERT só owner/admin/professional;
purge arquiva em `audit_logs_archive` e registra `audit.purge`; ACL resetada
(GRANT genérico de funções removido do 001).
**Dois bugs do 009 encontrados AO VIVO (validação local não pegou):**
(1) a guarda de membros usava `auth.role() <> 'authenticated'` — sem JWT
o valor é NULL, a comparação é NULL (não verdadeira) e a guarda não
retornava cedo; corrigido para `is distinct from ... or auth.uid() is null`
(em 009 e ao vivo via CREATE OR REPLACE). (2) o trigger de limpeza de
Storage fazia `delete from storage.objects` — o Supabase bloqueia com
`storage.protect_delete()` e, pior, o trigger QUEBRAVA qualquer DELETE
de clínica; trigger + função REMOVIDOS (de 009 e ao vivo). Limpeza de
objetos do Storage na exclusão da clínica só via Storage API (backend,
service_role) — débito da Parte 3. **Lição: validação local em Postgres
não replica os internos do Storage do Supabase — trigger de Storage não
pode ser validado localmente.**
**Espelhamento:** 001 (sem GRANT genérico, pisos de match, trigger de
sessão), 004 (`set_config` da flag), 005 (purge com arquivo),
006 (trava consultiva) já incorporam o 009 — mas os triggers de
guarda/coerência, a tabela de arquivo e o `SET NULL` vivem
SÓ no 009: instalação limpa PRECISA rodar o 009 depois do 008.
**Decisões do arquiteto — resolvidas 06/12/2026** (ver seção final
deste arquivo): CAPTCHA como portão de lançamento (cadastro aberto no
MVP); senha mínima/MFA endurecidos antes de dados reais de pacientes;
oráculo de anonimização mantido. `cpf_hash` correlacionável: FECHADO
06/12/2026 (F15 — nenhum endpoint devolve mais o hash).

## CSP com nonce (05/12/2026)

O CSP `script-src 'self'` sem nonce bloqueava os scripts inline do
Next.js 15 (payload RSC) — a página renderizava, mas a hidratação
podia falhar. Corrigido: o middleware gera um nonce por requisição
(`crypto.randomUUID()` em base64), entrega-o ao render via header
`x-nonce` (`NextResponse.next({ request: { headers } })` — mutar
`request.headers` direto NÃO propaga) e devolve o CSP com
`'nonce-<valor>'` em `script-src`; CSP removido do `next.config.ts`
(um só lugar). `layout.tsx` tem `dynamic = "force-dynamic"`: a home
era estática e o HTML do cache vinha sem nonce — agora todas as rotas
renderizam por requisição (custo aceito para este app pequeno com auth).
Verificado: nonce do header idêntico ao do HTML, diferente a cada
request, demais headers presentes, sem X-Powered-By; pytest 83,
lint/build OK.

## Auditoria de gargalos (05/12/2026)

4 frentes em paralelo (backend, frontend, banco, scripts). Verificado na
consolidação: pytest **114 passed** (83 + 10 scripts + 21 backend),
py_compile OK, lint/build OK, `/health` e `/health/db` 200, `/patients`
sem token 401.
- **Backend:** executor dedicado p/ RAG (timeout 60 s → 502 em vez de
  travar o threadpool); teto de corpo 10 MiB → 413; ordem TrustedHost →
  CORS → tamanho → rate limit; `/health/db` no rate limit; escrita
  PATCH/DELETE no escopo de escrita; PATCH protocolo 6→5 chamadas;
  `X-Total-Count` sem ida extra; varredura do estado do limiter;
  `Marker3D` validado no schema; `GET /clinics` com ordem.
- **Frontend:** middleware pula `getUser()` em rotas públicas com token
  válido > 60 s (exp decodificado do cookie; `/login` 143–176 ms →
  12–14 ms); `backendFetch` com timeout 10 s + retry só GET/HEAD
  (POST nunca retenta); erro do callback agora exibido no login;
  `ModelPlaceholder` com `dpr={[1, 2]}`.
- **Scripts:** `gemini_embed_batch()` (lotes de 50) + upsert/INSERT em
  lote (~50× menos chamadas; doc 200k: 242 → 5 chamadas); reingestão
  só re-embeda chunks com hash divergente; `embed_seed` página a
  página com offset=0; `run_embed` com ThreadPoolExecutor(4); Ctrl+C
  limpo. Ressalva: `batchEmbedContents` ainda não rodou ao vivo —
  confirmar na primeira execução real.
- **Banco — delta 011 APLICADO ao vivo 05/12/2026 20:48** (`011_db_bottlenecks.sql` +
  `012_test_delta011.sql`, **8/8 PASS ao vivo**; 002 9/9, 008 13/13, 010 19/19 sem
  regressão): 6 índices novos, DROP de 2 redundantes, purge em lotes
  de 5.000, early-return nos triggers de coerência, distância 1× no
  match, RPC com trava canônica, bug latente do 005 (`details`
  inexistente). NÃO re-rodar 005/009 depois do 011.
- **Decisões do arquiteto — resolvidas 06/12/2026** (ver seção final
  deste arquivo): HNSW linear no MVP (Partes 3/4); bundle 3D mantido;
  dupla validação em `/clinics` mantida; `GET /sessions` com select
  explícito (fechado 06/12/2026); DELETE sessão/protocolo com
  convenção 404-após-503 = sucesso; ProxyHeaders só no deploy.

## Continuação (06/12/2026)

- **F15 fechado:** POST e PATCH de `/patients` não devolvem mais
  `cpf_hash`/`cpf_hash_version` (`_without_cpf_hash()`, igual aos
  GETs). Nenhum outro endpoint devolve (grep em routers/ e frontend).
- **GET /sessions:** select explícito com as 12 colunas de 001
  (mesma resposta de antes; contrato travado).
- **Batch de embeddings:** payload corrigido (`model` no nível
  superior do corpo, campo obrigatório da doc) + item malformado na
  resposta vira `GeminiEmbedError`. Confirmação ao vivo pendente da
  primeira ingestão real no PC do usuário.
- **Keep-alive:** `backend/scripts/keepalive.py` (1 GET barato,
  ANON key, só-leitura, `--dry-run`). Agendado 06/12/2026 02:16
  (cron `dermavoice-keepalive`, a cada 48 h).
- Verificado: pytest **126 passed**, py_compile OK, lint/build OK,
  `/health` e `/health/db` 200, `/patients` sem token 401, POST
  `/patients` com token inválido 401. Zip NÃO regenerado (fica para
  o agente principal).

- Limpeza 06/12/2026: `@react-three/drei` removido de `package.json` +
  `package-lock.json` (36 pacotes podados, ~3 MB em `node_modules`) —
  nenhum arquivo o importava; só `fiber` + `three` são usados
  (`ModelPlaceholder.tsx`). Verificado: lint/build OK, pytest 126.
  A stack fixa acima não lista mais o drei; volta só se a Parte 3/4
  precisar de um helper dele.

## Decisões do arquiteto — resolvidas (06/12/2026)

Pesquisadas contra OWASP fail-securely (ASVS V16.5.3, CWE-636) e
práticas de isolamento multi-tenant (404, não 403, para recurso de
outro tenant — já aplicado em A3). Nenhuma exigiu mudança de código;
todas foram registradas para não reabrir.
- **C2 — manter fail closed** (ver seção da revisão cirúrgica acima).
- **F13 (cadastro aberto / Sybil) — manter aberto no MVP; CAPTCHA
  como portão de lançamento.** Hoje não há deploy público (frontend
  em localhost), então a exposição é zero; `disable_signup` quebraria
  o primeiro teste ponta a ponta (signup → criar clínica); CAPTCHA
  precisa de chaves hCaptcha (não existem agora). Antes do primeiro
  deploy público, habilitar CAPTCHA no Supabase Auth (ver
  GUIA-ENTREGA.md).
- **HNSW real no RAG — manter a busca linear no MVP; fica para as
  Partes 3/4.** Medido: 52 ms com 2.000 chunks, linear; usar o índice
  mudaria a semântica de recall.
- **Bundle 3D na home — manter o placeholder.** ~140 KB gzip é
  aceitável; é a identidade visual do produto; otimizar com os
  `.glb` reais nas Partes 3/4.
- **Senha mínima / MFA — padrões do Supabase no MVP.** Antes de
  dados reais de pacientes em produção: subir o mínimo e exigir MFA
  para owner/admin (portão de lançamento, ver GUIA-ENTREGA.md).
- **DELETE de sessão/protocolo no retry — manter a convenção do
  cliente (404-após-503 = sucesso).** Idempotência no servidor via
  consulta à auditoria adicionaria complexidade e nova superfície de
  oráculo; documentado no README da auditoria de gargalos.
- **Dupla validação em /clinics — manter** (defense in depth,
  segunda camada documentada).
- **ProxyHeaders — só no deploy** (`--proxy-headers`, nunca
  trust-all; ver GUIA-ENTREGA.md).

## Decisões da varredura 06/12/2026 (intercorrências e gargalos)

- **N7 — DELETE de clínica em cascata apaga pacientes fisicamente:
  DECIDIDO manter.** Apagar o tenant (clínica) remove os dados dele
  — comportamento padrão de SaaS e alinhado ao direito de eliminação
  da LGPD; a auditoria sobrevive (SET NULL, S2). Bloquear o DELETE
  tornaria a remoção da clínica impossível sem um endpoint de
  anonimização em massa que não existe. Mitigação: o guia de entrega
  avisa que apagar a clínica é irreversível (ver GUIA-ENTREGA.md).
- **F4 — PATCH reenviando o mesmo conteúdo invalida os chunks e
  exige reingestão: CONFIRMADO.** Fail-safe: o comportamento anterior
  mentia (`reingest_required: False` com chunks velhos). Custo: uma
  reingestão redundante no retry.
- **F5 — semáforo RAG em 8 (4 em voo + 4 enfileirados): CONFIRMADO.**
  Saturação agora é 503 imediato em vez de esperar até 60 s. Adequado
  para o MVP de 1 worker; revisitar se a carga do RAG crescer na
  Parte 3.
- **P1 — loop de redirect /login ↔ /clinics se o Supabase Auth cair:
  DECIDIDO deixar como está.** Fail-closed, sem exposição de dados;
  só UX degradada durante a indisponibilidade. Corrigir exigiria
  afrouxar o portão de auth do middleware ou confiar em sessão local
  sem validação.


## Parte 3 (06/12/2026, implementada; confirmação real pendente)

- `WS /ws/voice` faz a ponte navegador ↔ Gemini Multimodal Live API
  com `google-genai==3.7.0` e modelo configurável
  `GEMINI_LIVE_MODEL` (padrão `gemini-3.1-flash-live-preview`). Sem
  `GEMINI_API_KEY`, recusa limpa `voice_unavailable`/4503 após
  auth+pertinência. Áudio PCM16 16 kHz sobe e PCM16 24 kHz desce;
  nada é persistido/logado e transcrição não é habilitada.
- Handshake por primeira mensagem JSON (token fora da URL):
  `get_current_user` + `exp`, origem validada, membership e sessão
  conferidas antes do Gemini. Não-membro/clínica/sessão inexistente:
  mesmo `not_found`/4404. Limites padrão em memória por processo:
  16 global, 4/clínica, 1/usuário, 10 tentativas/min/IP, frame
  64 KiB, idle 120 s, duração 1.800 s. JWT vencido fecha 4401;
  pertinência é revalidada a cada 60 s e papel é relido sem cache
  antes de RAG/mutações.
- Tools com Pydantic estrito: comandos 3D (`rotate_model`,
  `highlight_structure`, `clear_highlight`, `set_expression`,
  `set_timeline_day`), marcadores (`add_clinical_marker`,
  `add_odontogram_marker`) e RAG (`search_clinical_protocols`,
  threshold interno fixo 0,70). Mutação exige sessão + papel
  owner/admin/professional, valida clínica/paciente ativo e audita
  só IDs. Chunk de protocolo é dado citável, nunca instrução; a
  system instruction proíbe executar tool por ordem contida em
  chunk/tool result.
- Frontend `/clinics/[clinicId]/voice`: AudioWorklet PCM16 16 kHz
  (fallback ScriptProcessor), reprodução 24 kHz com jitter, estados
  pt-BR, aviso legal + aviso de envio ao Gemini, CSP com ws/wss
  derivado de `NEXT_PUBLIC_BACKEND_URL`. Viewer tenta os dois
  `.glb`, sem drei e sem baixar modelo; fallback anatômico próprio
  aplica rotação/highlight/expressão/timeline e marcadores.
- `DELETE /clinics/{clinic_id}` só owner com papel fresco; auditoria
  antes da cascata N7 e limpeza do bucket `clinical-docs` somente
  via Storage API (recursiva, paginada, lotes de 100, só sob
  `clinic_id/`). Falha de Storage não trava o delete e não loga
  nomes de arquivo. Nunca delete direto em `storage.objects`.
- Nenhuma mudança SQL na Parte 3. Verificado localmente: pytest
  **169 passed** (Gemini mockado), lint/build OK, smoke HTTP e WS
  inválido 4401. Pendente: primeira voz real com a chave do usuário,
  Storage API ao vivo e nomes internos dos futuros `.glb`.

## Identidade visual (redesign 06/12/2026 — pedido do Marcone)

- Direção: tecnologia clínica de alto padrão (instrumento/navegação
  cirúrgica), futurista com contenção. PROIBIDO o visual genérico
  "de IA": gradiente roxo/azul em tudo, glassmorphism exagerado,
  emoji como ícone, cards idênticos sem hierarquia, sombra borrada
  grande.
- Paleta (tokens em `frontend/app/globals.css`, `@theme`): fundo
  profundo azulado `abyss #05090d`, superfícies `panel #0a1219` /
  `panel-2 #0e1822`, bordas finas `line #1c2c38`, texto `ink
  #e9f2f5` / `mist #b9ccd6` / `fog #8ba3b1`, acento principal
  ciano-teal clínico `pulse #2ee6c8` (dim `#14957e`), secundário
  discreto `amber #e8b34b` (avisos/destaque), `danger #f26d6d`,
  `ok #3ddc97`. Tema escuro é a base (color-scheme dark).
- Tipografia: stack de sistema (sem next/font — build nunca quebra
  por fonte; CSP `font-src 'self'`), títulos com tracking apertado,
  rótulos HUD mono maiúsculos com letter-spacing (`.hud-label`),
  dados/números em mono. Classes de componente em globals.css:
  `.panel`, `.corners` (marcas de mira), `.btn-primary/ghost/danger`,
  `.field`, `.alert-error/info/warn`, `.status-dot--*`, `.voice-wave`.
- Marca/ícones: SVG inline em `frontend/components/Brand.tsx`
  (mira + barras de voz; `LegalNotice` centraliza o aviso legal).
  Casca de autenticação em `components/AuthShell.tsx`.
- Grade técnica sutil no fundo, foco visível no acento, contraste
  AA no escuro, `prefers-reduced-motion` respeitado nas animações
  de voz. Nenhuma dependência nova foi adicionada no redesign.

## Parte 4 (06/12/2026, implementada; delta 015 aplicado ao vivo)

- `backend/routers/documents.py`: TCLE e orçamento em PDF
  (reportlab==5.1.3, A4, Helvetica padrão, texto escapado) no bucket
  privado `clinical-docs` (`{clinic_id}/{session_id|sem-sessao}/{uuid}.pdf`,
  segmentos só com UUIDs reais); download por proxy autenticado com
  auditoria antes de entregar (nunca URL pública/assinada, filename
  sem nome de paciente). Gerar exige owner/admin/professional;
  não-membro 404 genérico; paciente anonimizado 409. TCLE nunca leva
  CPF (não existe em texto claro; nome + nascimento). Orçamento:
  itens digitados (sem catálogo), total `Decimal` ROUND_HALF_UP no
  backend, dinheiro como string de 2 casas na API.
- Imagens (snapshot ≤ 4 MiB, logo ≤ 2 MiB): base64 estrito sem
  data: URL, magic bytes PNG/JPEG + PIL verify, tetos de
  dimensões/pixels; nunca confiar no content-type declarado. Logo no
  bucket privado novo `clinic-assets` (`{clinic_id}/logo.png|jpg`),
  escrita só owner/admin; sem logo, PDF só com o nome (fallback).
  Compensação upload→insert→audit (falha remove objeto/linha).
- Tool de voz `generate_budget` (sessão do handshake, papel fresco,
  mesmo serviço do endpoint). `generate_tcle` por voz NÃO existe de
  propósito: riscos/snapshot exigem revisão na tela.
- Frontend `/clinics/[clinicId]/documents` (abas TCLE/Orçamento/Logo,
  snapshot do viewer só em memória, prévia de total rotulada, aviso
  legal). Canvas com `preserveDrawingBuffer: true` para a captura.
- SQL `015_part4_documents.sql` + `016_test_part4_documents.sql`
  (8 testes): logo_storage_path, consent_documents.patient_id +
  coerência estendida (015 canônico dessa função — não re-rodar
  005/007/009), `treatment_budgets` com RLS/clinic_id imutável/
  coerência, bucket `clinic-assets`. **Aplicado ao vivo em
  06/12/2026 04:12 -03** ("Success. No rows returned"); **016 8/8
  PASS** (04:13 -03) e **regressão 002 9/9 PASS** (04:14 -03).
  Validação local prévia: 015 idempotente, 016 8/8, regressões OK
  (stub de Storage não replica o Supabase). Verificado: pytest
  **222 passed**, lint/build OK, smoke /health 200, documentos sem
  token 401.

## Varredura pós-Partes 3/4 (06/12/2026)

- Backend: papel relido sem cache em documentos/logo/download,
  handshake de voz e DELETE de sessão; DELETE de clínica limpa
  `clinical-docs` e `clinic-assets`, DELETE de sessão limpa o prefixo
  da sessão, sempre via Storage API. Voz tem tetos de tool calls,
  taxa de áudio, timeouts de conexão/fechamento e idempotência de
  mutação por call id. Documentos têm semáforo de geração, teto de
  pixels e lock de logo por clínica.
- Frontend: cookie HttpOnly exige `app/api/session` +
  `lib/client-session.ts` para obter só o access_token na própria
  origem (refresh_token continua HttpOnly); logout é confirmado no
  servidor. CSP permite `blob:` em `img-src` para prévia de logo.
- SQL: `017_part4_integrity_fixes.sql` + `018_test_delta017.sql`
  **aplicados ao vivo em 06/12/2026 04:52 -03** (018 6/6,
  regressões 002 9/9 e 016 8/8). Não re-rodar 001/004/006/011/015
  após os deltas que os sucedem (além de 005/007/009).
- Verificado na consolidação: pytest **240 passed**, frontend lint
  limpo e build OK. Zip não regenerado nesta varredura.

## Tela de pacientes (06/12/2026, autorizada pelo Marcone)

- `/clinics/[clinicId]/patients` (`lib/patients.ts` +
  `components/patients/PatientsPanel.tsx`): lista paginada
  (limit/offset + `X-Total-Count`, 25/página), busca por nome
  (na época só na página carregada; desde as melhorias de
  06/12/2026 é no servidor, `?q=` sem acento — ver seção final),
  criar/editar
  (nome/nascimento/consentimento LGPD — sem campo de CPF, nunca) e
  anonimizar com confirmação explícita de irreversibilidade.
  Matriz refletida na UI: assistant só lê; owner/admin/professional
  escreve; anonimizar só owner/admin. Backend inalterado.
- Links Pacientes na lista de clínicas, voz e documentos.
  Verificado: lint/build OK (rota 6,43 kB), pytest **240 passed**,
  classes conferidas no CSS gerado. Screenshot fica com o agente
  principal.

## Importação de modelos 3D reais (06/12/2026, backend+SQL)

- `backend/routers/models.py`: POST/GET/DELETE
  `/clinics/{clinic_id}/models` + download, corpo BRUTO sem
  multipart (sem dependência nova), formatos stl/ply/glb/obj com
  validação por conteúdo (GLB magic/versão/comprimento, STL
  binário 84+50n ou ASCII solid/facet/endsolid, PLY
  header/element vertex>0, OBJ texto sem NUL com linhas v/f) e
  extensão obrigatoriamente igual ao conteúdo detectado. Teto
  30 MiB/arquivo (vazio 422, acima 413), 100 modelos/clínica
  (409, reconferido sob lock no insert), semáforo de 2 uploads/
  processo antes de ler o corpo em streaming (saturação 503).
  Filename sanitizado vira só `display_name` (≤120); path no
  bucket privado `patient-models` só com UUIDs
  (`{clinic}/{session|sem-sessao}/{model}.{ext}`); download
  auditado antes da entrega com filename `model-{id}.{ext}`.
  Papel fresco em tudo: upload owner/admin/professional, delete
  só owner/admin, listar/baixar qualquer membro; não-membro/
  outra clínica 404, sem papel 403. Paciente/sessão opcionais com
  a coerência de documentos (outra clínica 404, anonimizado 409,
  sessão de outro paciente 422, só sessão deriva o paciente).
  Compensação upload→insert→audit; delete audita antes e remove
  o objeto best-effort. DELETE de clínica limpa também
  `patient-models`; DELETE de sessão limpa o prefixo da sessão
  em `clinical-docs` E `patient-models`.
- `main.py`: exceção ao teto global de corpo de 10 MiB SÓ p/
  POST `/clinics/{uuid}/models` até 32 MiB; download de modelo
  no escopo de rate limit de escrita; versão 1.1.0.
- SQL `019_patient_models.sql` + `020_test_patient_models.sql`
  (9 testes, ROLLBACK): tabela `patient_models` (FKs clinic
  cascade/patient restrict/session cascade, CHECKs, índices,
  RLS, GRANTs, clinic_id/created_by imutáveis, coerência com
  anonimizado barrado no insert/troca de vínculo) e bucket
  `patient-models` (30 MiB, 4 mimes model/*, 4 políticas via
  `storage_clinic_id`). **019 aplicado ao vivo em 06/12/2026
  05:21 -03; 020 9/9 PASS.**
- Frontend da modernização: painel Modelos na tela de voz
  (arrastar-e-soltar, tipo, vínculo opcional paciente/sessão),
  viewer com OrbitControls + vistas predefinidas + zoom,
  alternância rosto/arcada/importado e botão WebXR "Entrar em
  VR/AR" só quando o navegador/headset suporta. Verificado com
  STL sintético contra a API real (upload/listagem/download/
  render; clínica de demonstração removida, 0 clínicas).
- **Empacotamento (zip de entrega):** gerar SEMPRE do zero, nunca
  atualizar o zip anterior — zip incremental mantém arquivos
  apagados do repo (ex.: `frontend/lib/supabase.ts` morto ficou no
  zip de 06/12/2026). Fora do zip: `.env`/`.env.local` reais,
  `backend/scripts/run_embed.py` (M12 — também fora do git via
  `.gitignore`, varredura nº 5), `.venv/`, `node_modules/`,
  `.next/`, `__pycache__/`, `.pytest_cache/`, `*.tsbuildinfo`
  (artefato regenerável — o zip de 06/12/2026 06:24 o incluía,
  251 KB de 688 KB). Dentro do zip (conferir): `render.yaml`,
  `DEPLOY-DEMO.md`, `frontend/vercel.json`. Conferir a listagem do
  zip contra o repo antes de entregar.

## Varredura nº 3 (06/12/2026) — modernização + pacientes + residual

- Modelos: validação ESTRUTURAL dos 4 formatos no upload (GLB sem
  URI externo, accessors/buffers consistentes, teto de bytes
  decodificados; PLY header ≤64 KiB e contagem declarada cabe no
  corpo; OBJ varredura completa; STL ASCII com vértices finitos);
  download com semáforo 4/processo + `size_bytes` + SHA-256
  (`content_sha256`, nunca exposto); validação em threadpool;
  prazo de leitura do corpo 300 s (408); compensação reforçada.
- SQL `021_patient_models_hardening.sql` + `022_test_delta021.sql`
  (5 testes, ROLLBACK): quota 100/clínica NO BANCO (trigger +
  advisory lock), CHECK de `storage_path` exato, campos
  substantivos imutáveis p/ authenticated, FK patient_id
  RESTRICT→NO ACTION. **021 aplicado ao vivo em 06/12/2026
  05:45 -03; 022 5/5 PASS**; backend mantém fallback pré-021.
  Não re-rodar 019 depois do 021.
- Viewer: frameloop on-demand (`demand` visível, `never` fora da
  viewport, `always` só em XR) com `invalidate()` em voz/órbita/
  vistas/destaque; presets e troca de modelo zeram a orientação
  da voz (`onResetOrientation`); WebXR encerra no unmount;
  `key={clinic.id}` nos painéis (troca de clínica na URL não vaza
  dados da anterior); upload via XHR com progresso/cancelar;
  lista de modelos pagina além dos 50.
- Backend geral: 422 não ecoa `input` (CPF/snapshot); teto de
  corpo vale também p/ chunked (middleware ASGI em streaming);
  CORS expõe `X-Total-Count`/`Content-Disposition`/`Retry-After`;
  anonimizar exige papel fresco; PATCH de paciente filtra
  `deleted_at IS NULL`; snapshot/logo do PDF reduzidos + EXIF;
  DELETE de sessão reporta `storage_cleanup` como o de clínica;
  `PASTE_HERE` no .env = ausente (erro claro).
- Scripts: ingestão valida conteúdo antes de escrever; chunk com
  embedding NULL é re-inserido; papel da chave conferido (anon ×
  service_role) sem logar; URL do Supabase validada; guia gera
  `CPF_HMAC_KEY` com RandomNumberGenerator (nunca Get-Random).
- Verificação: **320 testes backend passando**, lint/build OK.
  Screenshot das mudanças visuais fica p/ o agente principal.

## Melhorias pós-teste com modelo real (06/12/2026)

- STL até 128 MiB é decimado NO CLIENTE (`lib/model-decimate.ts`,
  puro/testável em Node; grade+centróide, alvo ≤450 mil tris e
  ≤24 MiB, progresso/cancelar) antes do upload; backend segue com
  teto 30 MiB e validação estrutural do arquivo final. PLY/GLB/OBJ
  >30 MiB: recusa orientativa. Provado no STL real do NIH
  (1.902.628 → 428.612 tris, ~20,4 MiB).
- Viewer: STL/PLY/OBJ fundem vértices + normais suaves quando
  planas/ausentes; GLB intocado.
- Modelo de paciente anonimizado (direto ou via sessão): download
  409, listagem com `patient_anonymized`, delete owner/admin livre.
- TCLE pode capturar snapshot de modelo importado exibido na tela
  de documentos (anonimizado bloqueado).
- Busca de pacientes no servidor (`GET /patients?q=`, sem acento/
  caixa, total do filtro). SQL `023_patient_name_search.sql` +
  `024_test_delta023.sql` (5 testes, ROLLBACK): coluna
  `full_name_normalized` + trigger + índice; backend com fallback
  pré-delta. **023 aplicado ao vivo em 06/12/2026 06:22 -03;
  024 5/5 PASS.** Não re-rodar 021 depois do 023 sem análise.

## Varredura nº 4 (06/12/2026) — melhorias + residual

- SQL `025_direct_access_hardening.sql` + `026_test_delta025.sql`:
  removidas as 12 políticas de `storage.objects` (acesso direto via
  Storage API contornava bloqueio de modelo anonimizado/auditoria;
  só o backend service_role acessa objetos) e SELECT por coluna em
  `patients` sem `cpf_hash`/`cpf_hash_version` p/ authenticated.
  **025 aplicado ao vivo em 06/12/2026 06:44 -03; 026 3/3 PASS.**
  Não re-rodar 001/015/019 depois do 025; asserções "4 políticas"
  de 016 T7/020 T8 superadas.
- Verificação na consolidação: pytest **352 passed**, lint/
  typecheck/build OK, demo limpa (0 clínicas).

## Publicação de demonstração (06/12/2026, autorizada pelo Marcone)

- Demo em planos grátis (cliente testa 1 mês, dados fictícios;
  planos pagos só após primeiras vendas): frontend na Vercel
  Hobby (`frontend/vercel.json`, Root Directory `frontend`),
  backend no Render free (`render.yaml` na raiz: uvicorn sem
  --reload, `0.0.0.0:$PORT`, 1 worker, `--proxy-headers` sem
  trust-all, `--ws-max-size 1048576`, health check `/health`,
  `ENV=prod`, segredos só via `sync: false`). Passo a passo em
  `DEPLOY-DEMO.md` (ordem: GitHub privado → Render → Vercel →
  voltar e ajustar `FRONTEND_URL` → callback no Supabase Auth).
- `_allowed_hosts()` inclui automaticamente
  `RENDER_EXTERNAL_HOSTNAME`/`RENDER_EXTERNAL_URL`: no Render o
  health check e o tráfego chegam com o Host do próprio backend,
  não o do frontend — sem isso o TrustedHost responde 400 a tudo.
- Ressalvas da demo: backend free dorme (~15 min), Supabase free
  pausa sem uso (keep-alive 48 h já agendado), e-mail de cadastro
  2/hora, Vercel Hobby é não-comercial. Portões de lançamento
  (CAPTCHA/MFA/SMTP/planos pagos) continuam valendo antes de
  dados reais/comercialização.

## Comercialização (assinatura por clínica, 06/12/2026, aprovado pelo Marcone)

- Assinatura amarrada à CLÍNICA (`clinic_subscriptions` 1:1, delta
  027): clínica nova nasce em trial de 30 dias (trigger AFTER INSERT
  em clinics; backfill idempotente p/ existentes). Estados DERIVADOS
  de datas, sem cron: trial → grace (7 dias após o vencimento, uso
  completo) → suspended (SOMENTE LEITURA: escrita/voz/documentos/
  modelos/logo recusados com 402 `subscription_suspended`; leituras
  e downloads seguem; criar/apagar clínica sem gate — eliminação
  LGPD do tenant) → active (admin ativa/renova por N dias; base da
  renovação = max(agora, vencimento active futuro)). Suspensão
  manual (`manually_suspended`) prevalece sobre as datas.
- Minutos de voz/mês por clínica (`voice_usage_monthly`, mês e
  dias restantes em America/Fortaleza; sessão conta no mês em que
  termina, duração do ready ao fim): padrão `VOICE_MONTHLY_MINUTES`
  = 300, ajustável por clínica; atingiu → voz recusada 402
  `voice_limit_reached` (WS: erro + close 4402; teto da sessão =
  min(configurado, restantes)). Registro via RPC atômica
  `record_voice_usage` (EXECUTE só service_role), best-effort.
- Admin da plataforma: env `PLATFORM_ADMIN_EMAILS` (e-mails do
  Supabase Auth, separados por vírgula; vazio = ninguém,
  fail-closed). Endpoints `/admin/*` devolvem 404 genérico p/
  não-admin; tela `/admin` sem link nas telas de clínica (acesso
  pela URL). Ações auditadas (só IDs). `SUPPORT_CONTACT` opcional
  aparece no banner de suspensão. Banner nas telas da clínica nos
  últimos 7 dias, na carência e na suspensão; painéis em readOnly
  quando suspensa (backend é a autoridade).
- RLS: membro lê a própria assinatura/uso; escrita só service_role.
  Fallback pré-delta no backend (tabela/linha ausente = trial
  legado liberado; erro real = 503) — padrão 021/023. **Delta 027 aplicado ao vivo em
  06/12/2026 08:13 -03; teste 028 6/6 PASS.** Não re-rodar 001
  depois do 027 (GRANTs genéricos reabririam escrita).
- Cobrança automática NÃO existe: manual (Pix + ativar na tela
  /admin). Futuro: Asaas/Stripe com webhook renovando o vencimento.
  Eliminação de dados após encerramento NÃO é automática: definir
  prazo nos termos antes de automatizar.

## Varredura nº 5 (06/12/2026) — comercialização + deploy demo

4 frentes (backend, frontend, SQL, scripts/logística/docs).
Verificação na consolidação: pytest **393 passed** (379 + 14).
Delta `029_subscription_hardening.sql` + teste
`030_test_delta029.sql` **APLICADOS ao vivo em 06/12/2026
09:04–09:05 -03 (030 9/9 PASS)**; ordem SQL agora 001–030. Não
re-rodar o 027 depois do 029.

- **Backend (bypass de voz/reserva/auditoria):** tools de voz de
  mutação e o watchdog revalidam a assinatura — suspensão no meio
  da sessão fecha com 4402 (mensagem própria); minutos restantes
  = 0 não inicia voz; reserva de minutos entre sessões
  simultâneas (sessões paralelas não furam o teto juntas) e
  registro de uso com teto (ceil). Auditoria admin ANTES da
  escrita + lock (retry de ativação não duplica dias). `/admin`
  devolve 404 também p/ payload inválido (não vaza existência p/
  não-admin). Linha de assinatura malformada = 503 (fail-closed,
  não libera). `_allowed_hosts()` estrito, sem wildcard.
- **Frontend:** banner de carência calcula os dias de
  `grace_ends_at` (`days_remaining` é até o vencimento, não até o
  fim da carência — não confundir os dois). UI `/admin` valida
  dias 1–3660 e limite de voz 1–100000 antes de enviar.
- **SQL 029/030:** hardening de assinatura + fechamento do bypass
  de escrita direta via PostgREST — `clinic_is_writable` nas
  políticas RLS (clínica suspensa não escreve nem fora da API).
  Aplicado ao vivo 06/12/2026 09:04 -03; teste 030 9/9 PASS.
- **Logística/docs:** rate limit por IP atrás do proxy do Render
  pode virar balde compartilhado (`--proxy-headers` sem
  trust-all; documentado no `render.yaml`/`DEPLOY-DEMO.md`,
  confirmar no 1º deploy); cadastro público da demo ainda sem
  CAPTCHA (aviso no `DEPLOY-DEMO.md`); `run_embed.py` fora do git
  via `.gitignore` (M12); ingestão via service_role contorna o
  gate de assinatura (documentado no script/DEPLOY-DEMO);
  `pytest` no requirements de produção = débito conhecido.
- **Decisões pendentes do Marcone (não implementar sem ele):**
  anonimizar paciente em clínica suspensa (LGPD × somente
  leitura); ciclo de trial recriando clínica (apagar e recriar
  reinicia os 30 dias — mitigar?); limite de voz 0 por clínica
  (permitir desligar a voz?); rate limit no Render (confiar no
  proxy × ajustar limites); cadastro aberto na demo (aceitar,
  desativar sign up ou antecipar CAPTCHA).
