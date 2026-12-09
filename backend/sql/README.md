# DermaVoice 3D/4D — SQL do SGBD (Partes 1–4 + modelos 3D + comercialização)

## Arquivos e ordem de execução

| Ordem | Arquivo | O quê |
|---|---|---|
| 1 | `001_init_dermavoice.sql` | Extensões, 8 tabelas, índices, RLS, funções, Storage |
| 2 | `003_seed_example.sql` | 2 protocolos globais + 4 chunks (embedding NULL) |
| 3 | `backend/scripts/embed_seed.py` | Gera os embeddings dos chunks (Gemini `gemini-embedding-001`, 768 dims) |
| 4 | `002_test_rls_isolation.sql` | Teste de isolamento RLS + bootstrap + RAG (9 testes, com ROLLBACK) |
| 5 | `004_anonymize_patient.sql` | Função `anonymize_patient()` (LGPD, Parte 2) |
| 6 | `005_audit_retention.sql` | Função `purge_audit_logs()` — retenção de 180 dias (Parte 2) |
| 7 | `006_create_clinic.sql` | Função `create_clinic_with_owner()` — criação atômica de clínica + owner (auditoria de gargalos, Parte 2) |
| 8 | `007_security_fixes.sql` | Delta da revisão cirúrgica (C1, C2, A1, M3, M4, M8) — ver abaixo |
| 9 | `008_test_part2_functions.sql` | Teste das funções da Parte 2 + correções do 007 (13 testes, com ROLLBACK) |
| 10 | `009_security_fixes_2.sql` | Delta da revisão de segurança (S1–S5, F6–F11) — aplicado ao vivo em 05/12/2026 (3 partes) |
| 11 | `010_test_delta009.sql` | Teste do delta 009 (19 testes, com ROLLBACK) — rodar após o 009 |
| 12 | `011_db_bottlenecks.sql` | Delta da auditoria de gargalos (6 índices, DROP de 2 redundantes, purge em lotes de 5.000, early-return nos triggers de coerência, distância 1× no match, RPC com trava canônica) — **aplicado ao vivo em 05/12/2026 20:48 -03** |
| 13 | `012_test_delta011.sql` | Teste do delta 011 (8 testes, com ROLLBACK) — rodar após o 011 |
| 14 | `013_sql_audit_fixes.sql` | Delta da auditoria SQL 06/12/2026 (N1: guarda fail-closed com papel NULL no match e no anonymize; N2: clinic_id imutável em protocolos/chunks/consentimentos; N3: trava consultiva no invariante de último owner; N4: reset da flag de anonimização; N5: purga com SKIP LOCKED) — **aplicado ao vivo 06/12/2026 03:14–03:17 -03 (3 partes, "Success. No rows returned" ×3)** |
| 15 | `014_test_delta013.sql` | Teste do delta 013 (7 testes, com ROLLBACK) — **rodado ao vivo 06/12/2026 03:19 -03: 7/7 PASS** (Success, ROLLBACK, nada ficou) |
| 16 | `015_part4_documents.sql` | Delta da Parte 4 (TCLE/orçamento/logo): `clinics.logo_storage_path`, `consent_documents.patient_id` + coerência estendida (015 vira canônico dessa função — não re-rodar 009 depois), tabela `treatment_budgets` (RLS, clinic_id imutável, coerência, GRANTs), bucket privado `clinic-assets` (2 MiB, PNG/JPEG, políticas owner/admin) — **aplicado ao vivo em 06/12/2026 04:12 -03** |
| 17 | `016_test_part4_documents.sql` | Teste do delta 015 (8 testes, com ROLLBACK): RLS de orçamento, clinic_id imutável, coerência patient/session cruzados (budget e consent), bucket clinic-assets, coluna logo_storage_path — **rodado ao vivo em 06/12/2026 04:13 -03: 8/8 PASS** |
| 18 | `017_part4_integrity_fixes.sql` | Delta da auditoria SQL da Parte 4 (P1: sessão tem que ser do paciente do documento; P2: documento novo p/ paciente anonimizado barrado no banco; P3: DELETE de orçamento só owner/admin; P4: created_by não forjável/imutável; P5: CHECKs de totais/desconto/items; P6: índices compostos das listagens + FK created_by) — **aplicado ao vivo em 06/12/2026 04:52 -03** |
| 19 | `018_test_delta017.sql` | Teste do delta 017 (6 testes, com ROLLBACK): sessão de outro paciente, anonimizado no INSERT, CHECKs, DELETE só owner/admin, created_by, índices — **rodado ao vivo em 06/12/2026: 6/6 PASS** (com regressões 002 9/9 e 016 8/8) |
| 20 | `019_patient_models.sql` | Delta da importação de modelos 3D reais: tabela `patient_models` (kind/format/size/display_name com CHECKs, RLS, clinic_id/created_by imutáveis, coerência paciente/sessão/anonimizado, GRANTs), bucket privado `patient-models` (30 MiB, mimes model/stl, model/ply, model/gltf-binary, model/obj, 4 políticas) — **aplicado ao vivo em 06/12/2026 05:21 -03** |
| 21 | `020_test_patient_models.sql` | Teste do delta 019 (9 testes, com ROLLBACK): isolamento RLS, assistant sem INSERT, created_by forjado/imutável, coerência cruzada, anonimizado, DELETE só owner/admin, bucket/políticas, clinic_id imutável, CHECKs/índices — **rodado ao vivo em 06/12/2026: 9/9 PASS** |
| 22 | `021_patient_models_hardening.sql` | Varredura nº 3: `content_sha256` + CHECK, CHECK de `storage_path` exato, quota 100/clínica no banco (trigger + advisory lock), campos substantivos imutáveis p/ authenticated, FK patient_id RESTRICT→NO ACTION — **aplicado ao vivo em 06/12/2026 05:45 -03** |
| 23 | `022_test_delta021.sql` | Teste do delta 021 (5 testes, com ROLLBACK): quota 100/101, CHECK de path, imutabilidade, FK NO ACTION, CHECK do hash — **rodado ao vivo em 06/12/2026: 5/5 PASS** |
| 24 | `023_patient_name_search.sql` | Busca de pacientes sem acento: coluna `patients.full_name_normalized` NOT NULL + backfill, função `normalize_patient_name`, trigger BEFORE INSERT OR UPDATE OF full_name, REVOKE após CREATE, índice `(clinic_id, full_name_normalized)` — **aplicado ao vivo em 06/12/2026 06:22 -03** |
| 25 | `024_test_delta023.sql` | Teste do delta 023 (5 testes, com ROLLBACK): coluna/índice/trigger/REVOKE/backfill, normalização no INSERT/UPDATE/anonimização, semântica da busca — **rodado ao vivo em 06/12/2026: 5/5 PASS** |
| 26 | `025_direct_access_hardening.sql` | Varredura nº 4: remove as 12 políticas de `storage.objects` (clinical-docs/clinic-assets/patient-models — acesso direto contornava bloqueio de anonimizado/auditoria/validação; backend service_role não é afetado), SELECT por coluna em `patients` sem `cpf_hash`/`cpf_hash_version` p/ authenticated e sem SELECT p/ anon, trigger de INSERT barrando cpf_hash/versão/deleted_at forjados por authenticated — **aplicado ao vivo em 06/12/2026 06:44 -03** |
| 27 | `026_test_delta025.sql` | Teste do delta 025 (3 testes, com ROLLBACK): 0 políticas de Storage + buckets privados, cpf_hash ilegível p/ authenticated/anon e legível p/ service_role, INSERT direto forjado barrado — **rodado ao vivo em 06/12/2026: 3/3 PASS** |
| 28 | `027_clinic_subscriptions.sql` | Comercialização: `clinic_subscriptions` (1:1 por clínica, trial 30d via trigger + backfill idempotente, RLS SELECT só membro, escrita só service_role) + `voice_usage_monthly` (minutos de voz/mês) + RPC atômica `record_voice_usage` (EXECUTE só service_role) — **aplicado ao vivo em 06/12/2026 08:13 -03** |
| 29 | `028_test_delta027.sql` | Teste do delta 027 (6 testes, com ROLLBACK): trigger trial, backfill idempotente, RLS membro/não-membro, authenticated não escreve, RPC soma/só service_role, cascade — **rodado ao vivo em 06/12/2026: 6/6 PASS** (meses dinâmicos desde a varredura nº 5) |
| 30 | `029_subscription_hardening.sql` | Varredura nº 5: reasserção de políticas (só SELECT de membro) e GRANTs das tabelas de assinatura/uso, CHECK plano×período (`active` exige período, `trial` exige período NULL), índice `idx_clinics_created_at` p/ o `/admin`, tetos no `record_voice_usage` (1–86.400 s, mês corrente/anterior de America/Fortaleza) e **gate de assinatura no RLS** (`clinic_is_writable` nas 25 políticas de escrita — clínica suspensa não escreve nem direto via PostgREST; INSERT/DELETE de clínica sem gate, N7) — **NÃO aplicado ao vivo ainda** |
| 31 | `030_test_delta029.sql` | Teste do delta 029 (9 testes, com ROLLBACK): extremos da RPC rejeitados e uso legítimo somando, CHECK plano×período, índice/políticas/privilégios, authenticated sem escrita nem via upsert, gate RLS (suspensa não escreve direto e SELECT segue, trial/grace escrevem, service_role intacto, clínica nova nasce e suspensa apaga sem gate) — **rodar após aplicar o 029** |

Status em 06/12/2026: 001 e 003 rodados com sucesso no projeto
`dermavoice-3d` (ref `fszxetxlmvfelkbqniyd`, us-east-1); embeddings
gerados; **002 passou nos 9 testes** ("Success. No rows returned").
004, 005 e 006 já foram aplicados no Supabase ("Success. No rows
returned"). **007 e 008 já foram aplicados ao vivo em 05/12/2026
(008: 13/13 PASS). 009 aplicado ao vivo em 05/12/2026 (3 partes) e
010 passou 19/19 ao vivo (ROLLBACK). 011 aplicado ao vivo em
05/12/2026 20:48 (1 parte) e 012 passou 8/8 ao vivo (ROLLBACK).**
**013 aplicado ao vivo em 06/12/2026 03:14–03:17 -03 (3 partes) e
014 passou 7/7 ao vivo (ROLLBACK). 002 regressão re-rodado ao vivo
03:20 -03: 9/9 PASS.** **015 aplicado ao vivo em
06/12/2026 04:12 -03 ("Success. No rows returned") e 016 passou
8/8 ao vivo (ROLLBACK); regressão 002 re-rodada ao vivo 04:14 -03:
9/9 PASS.** **Não re-rodar
005/009 depois do 011** — o 011 é a
versão canônica de `match_clinical_protocols`, `purge_audit_logs` e
`create_clinic_with_owner`. **Não re-rodar o 007 depois do 009/011/013**
(auditoria SQL 06/12/2026): o 007 recria o match SEM piso/teto/guarda de
vetor zero, o anonymize SEM a flag do trigger, o trigger de sessão SÓ
para INSERT e a RPC de clínica SEM trava consultiva — re-rodá-lo
regride F7/F8/S3/S4. O 013 é a versão canônica das funções que ele
toca (match, anonymize, guarda de membros, purga). **Não re-rodar
001/004/006/011/015 depois dos deltas que os sucedem** (auditoria
SQL da Parte 4, 06/12/2026): o 001 recria políticas/GRANTs antigos
(inclusive SELECT p/ anon nas tabelas novas), o 004 recria o
anonymize pré-013 (sem N1/N4), o 006 recria a RPC pré-011, o 011
recria match/purge/RPC pré-013 e a coerência de consentimentos SEM
patient_id, e o 015 (depois do 017) recria a coerência sem o
cruzamento sessão×paciente e as políticas de orçamento antigas.
**Não re-rodar o 019 depois do 021** (o 021 é a versão canônica da
quota/CHECKs/imutabilidade de `patient_models`) **nem o 021 depois
do 023 sem análise** (objetos diferentes, mas a ordem da tabela é a
única validada). **Não re-rodar o 001 depois do 025/027**: os GRANTs
genéricos dele devolvem GRANT de escrita p/ `authenticated` nas
tabelas de assinatura/uso (o RLS sem política de escrita ainda barra
a escrita direta, mas cai a defesa em profundidade), SELECT em
`cpf_hash` e as políticas de `storage.objects`. **Não re-rodar o 027
depois do 029** (recria `record_voice_usage` sem os tetos e roda o
backfill de novo) **nem 001/007/015/017/019 depois do 029**
(recriam políticas de escrita sem o gate `clinic_is_writable` —
clínica suspensa voltaria a escrever direto via PostgREST).
Regra geral: delta antigo nunca é re-rodado depois
de um delta mais novo que toca os mesmos objetos — só os arquivos
de TESTE (002/008/010/012/014/016/018/020/022/024/026/028/030, todos
com ROLLBACK) são re-executáveis.

**013/014, 015/016, 017/018 e 019/020 já foram aplicados ao
vivo** (013 em 06/12/2026 03:14–03:17 -03, 014 7/7; 015 em
04:12 -03, 016 8/8, regressão 002 9/9; **017 em 04:52 -03
(2 partes), 018 6/6, regressões 002 9/9 e 016 8/8**; **019 em
05:21 -03, 020 9/9**). Instalação limpa: rodar na ordem da tabela
(001 → 030, com embed_seed.py no passo 3); os arquivos de teste
são re-executáveis (ROLLBACK). Validação local prévia do 017
(Postgres 16 + pgvector, instalação limpa 001→015 com stubs de
auth/storage): 017 idempotente, 018 6/6 e regressões sem quebra;
stub local não replica os internos do Storage do Supabase — o 017
não toca Storage. O 019 cria o bucket `patient-models`; sem ele,
os endpoints `/clinics/{id}/models` responderiam 503. **021 aplicado ao vivo em 06/12/2026 05:45 -03 e 022 5/5 PASS.
023 aplicado ao vivo em 06/12/2026 06:22 -03 e 024 5/5 PASS** —
a busca de pacientes sem acento usa a coluna normalizada (o
fallback pré-delta no backend é só compatibilidade).
**025 aplicado ao vivo em 06/12/2026 06:44 -03 e 026 3/3 PASS**
(varredura nº 4). Depois do 025, NÃO re-rodar 001/015/019 (recriam
políticas de Storage/GRANTs) e as asserções "4 políticas" de 016
TESTE 7 / 020 TESTE 8 ficam superadas (agora são 0 políticas; o 026
cobre). 008/024 foram ajustados p/ não ler/gravar `cpf_hash` como
authenticated e seguem re-executáveis. **027 aplicado ao vivo em
06/12/2026 08:13 -03 e 028 6/6 PASS** (comercialização). **029/030
(varredura nº 5) ainda NÃO aplicados ao vivo** — aplicar o 029 e
rodar o 030 na entrega; o backend tolera o pré-delta sem mudança de
código.

## Fluxo de bootstrap (1ª clínica)

O RLS bloquearia a criação da primeira clínica se o INSERT em `clinics`
exigisse ser membro de uma clínica. Por isso:

1. Qualquer usuário logado pode criar uma clínica:
   `INSERT em clinics TO authenticated WITH CHECK (true)`.
2. O criador se insere como `owner` da clínica que acabou de criar:
   `INSERT em clinic_members TO authenticated WITH CHECK (user_id = (SELECT auth.uid()) AND role = 'owner' AND is_clinic_creator(clinic_id))`.
3. `DELETE` em `clinics` só para `owner`.
4. `INSERT` de outros membros só por `owner`/`admin`.

**v1.6 — por que o `is_clinic_creator()`:** a forma antiga do passo 2
(só `user_id = auth.uid() AND role = 'owner'`) permitia a QUALQUER
usuário logado se inserir como `owner` de QUALQUER clínica — inclusive
de uma clínica de outro profissional. Agora `clinics.created_by`
(registrado pelo trigger `trg_clinics_created_by` no INSERT) prova
quem criou a clínica, e só o criador pode se inserir `owner` dela.
Coberto pelo TESTE 8 do 002 (usuário B tentando virar owner da
clínica A falha com `insufficient_privilege`).

Esse fluxo é coberto pelo TESTE 6 do 002 (usuário C, sem clínica, cria
uma clínica, vira `owner` e consegue apagá-la).

## Matriz RLS (por papel)

| Tabela / ação | owner | admin | professional | assistant | anon |
|---|---|---|---|---|---|
| SELECT (própria clínica) | sim | sim | sim | sim | não |
| INSERT/UPDATE patients, clinical_sessions, clinical_protocols (própria clínica) | sim | sim | sim | só INSERT em clinical_sessions | não |
| DELETE patients (físico) | não — sem política (A1); só `anonymize_patient()` via service_role | | | | não |
| DELETE clinical_sessions | sim | sim | não | não | não |
| DELETE clinics, clinic_members | sim | não | não | não | não |
| SELECT clinical_protocols / protocol_chunks globais (`clinic_id IS NULL`) | sim (todas as clínicas) | | | | não |
| audit_logs | só SELECT (v1.6: INSERT só via backend service_role) | | | | não (sem UPDATE/DELETE por RLS) |
| treatment_budgets (015+017) | SELECT membro da clínica; INSERT/UPDATE owner/admin/professional; DELETE só owner/admin (017) (RLS) — fluxo normal é o backend service_role | | | assistant só SELECT | não |
| patient_models (019) | SELECT membro da clínica; INSERT/UPDATE owner/admin/professional (created_by NULL ou próprio no INSERT); DELETE owner/admin (RLS) — fluxo normal é o backend service_role | | | assistant só SELECT | não |
| clinic_subscriptions / voice_usage_monthly (027+029) | SELECT membro da clínica (qualquer papel); nenhuma escrita p/ authenticated (sem GRANT nem política — nem owner altera a própria assinatura/uso); escrita só backend service_role (`/admin` e RPC `record_voice_usage`) | | | | não |

Gate de assinatura (029 §5): toda política INSERT/UPDATE/DELETE das
tabelas de tenant acima (e `clinics` UPDATE) exige também
`clinic_is_writable(clinic_id)` — clínica suspensa (manual ou após
vencimento + 7 dias de graça) fica somente leitura também no acesso
direto via PostgREST, espelhando o 402 da API. Sem linha de
assinatura = liberado (fallback pré-delta). INSERT/DELETE de
`clinics` sem gate (criar/apagar tenant, N7). `service_role` ignora
RLS (backend/ingestão intactos). `anonymize_patient()` é SECURITY
DEFINER e também ignora o gate — anonimizar em clínica suspensa via
RPC direta continua possível p/ owner/admin (decisão LGPD pendente
do Marcone; a API recusa com 402).

Regras de implementação: toda política usa `(SELECT auth.uid())` (não
`auth.uid()` direto, que o Postgres reavalia por linha) e declara o papel
(`FOR SELECT TO authenticated USING (...)`, `FOR INSERT TO authenticated
WITH CHECK (...)`). `anon` não escreve em nenhuma tabela de tenant.

## Função RAG — `match_clinical_protocols`

Busca em `protocol_chunks` (não no protocolo inteiro), similaridade
`1 - (c.embedding <=> p_query_embedding)`, filtro `c.embedding IS NOT NULL`,
threshold padrão 0,70, no máximo 2 chunks por protocolo (deduplicação via
`ROW_NUMBER() ... rn <= 2`), `LIMIT p_match_count`. É `SECURITY DEFINER`
com `search_path = public, extensions, pg_temp` — ela ignora o RLS, então
o filtro por clínica dentro dela é a única proteção:

```sql
(p.clinic_id IS NULL OR p.clinic_id = p_clinic_id)
(c.clinic_id IS NULL OR c.clinic_id = p_clinic_id)
```

**NUNCA** escrever `(p_clinic_id IS NULL OR ...)` — com `p_clinic_id` NULL
esse termo é TRUE para todas as linhas e protocolos de outra clínica
vazam na busca global (vazamento corrigido na v1.5, coberto pelo TESTE 7).

**C2 (revisão cirúrgica 05/12/2026):** a função é `SECURITY DEFINER`,
então o RLS não a protege — e o `EXECUTE` estava aberto a `PUBLIC`,
ou seja, um chamador ANÔNIMO podia passar o UUID de qualquer clínica
e ler chunks de protocolos PRIVADOS (confirmado ao vivo; dados de
teste apagados, banco limpo). Correção (v1.7, 001 seção 11 + 007):
guarda no início da função — se `p_clinic_id IS NOT NULL` e o
chamador não é `service_role` nem membro da clínica, `RAISE
EXCEPTION 'permissão negada'` (fail closed: não retorna só os
globais); e `REVOKE EXECUTE ... FROM public` + `GRANT EXECUTE` só
para `authenticated` e `service_role` (o mesmo REVOKE por higiene
vale para as demais funções do 001). O teste ao vivo é o 008 (T6/T7).

## Storage — bucket `clinical-docs` (privado)

Path obrigatório: `<clinic_id>/<session_id>/<arquivo>.pdf`.
Limite de 50 MB por arquivo, só PDF (009; o backend da Parte 4 gera
os PDFs e faz download por proxy autenticado). **Varredura nº 4
(delta 025, aplicado ao vivo em 06/12/2026 06:44 -03): as políticas de `storage.objects`
dos 3 buckets são removidas** — acesso direto com JWT de usuário
contornava bloqueio de anonimizado/auditoria/validação; só o
backend (service_role) acessa objetos. Antes do 025, valiam
as políticas históricas filtrando `bucket_id` +
`storage_clinic_id(name)` (CASE com regex: path malformado retorna
NULL/negado em vez de erro 500).
Parte 4: TCLE/orçamento sem sessão usam
`<clinic_id>/sem-sessao/<documento>.pdf`; a logo da clínica fica no
bucket privado `clinic-assets` (015, 2 MiB, PNG/JPEG) em
`<clinic_id>/logo.png|logo.jpg`, com escrita só owner/admin e
`clinics.logo_storage_path` apontando para o objeto (`logo_url` é
legado e não guarda path). Limpeza de Storage (backend, via Storage
API — nunca trigger/delete direto em `storage.objects`, lição do
009): DELETE de clínica limpa `clinical-docs`, `clinic-assets`
(logo) E `patient-models`; DELETE de sessão limpa o prefixo
`{clinic_id}/{session_id}/` de `clinical-docs` E de
`patient-models` (as linhas somem pelo CASCADE de `session_id`).
Modelos 3D reais do paciente (019) ficam no bucket privado
`patient-models` (30 MiB, mimes model/stl, model/ply,
model/gltf-binary, model/obj) em
`<clinic_id>/<session_id|sem-sessao>/<model_id>.<ext>` — path só
com UUIDs, download só por proxy autenticado e auditado; o nome
original do arquivo vira só `display_name` sanitizado (não inclua
nome do paciente no filename).

## Anonimização LGPD — `anonymize_patient()` (004, Parte 2)

`004_anonymize_patient.sql` cria `public.anonymize_patient(p_patient_id uuid)
RETURNS boolean`, `SECURITY DEFINER` com `search_path = public, pg_temp`
(ignora o RLS; a checagem de papel é dentro da função):

```sql
select public.anonymize_patient('<patient-uuid>');  -- true | false
-- via PostgREST RPC: POST /rest/v1/rpc/anonymize_patient
--   { "p_patient_id": "<uuid>" }
```

- **Quem pode chamar:** só `owner` ou `admin` da clínica do paciente
  (`GRANT EXECUTE` para `authenticated` e `service_role`; revogado de
  `PUBLIC`/`anon`). `professional` e `assistant` recebem
  `RAISE EXCEPTION 'permissão negada'` — coerente com a matriz RLS,
  onde `DELETE` em `patients` é só owner/admin.
- **C1 (revisão cirúrgica 05/12/2026):** o backend chama a função com
  `service_role` — e `auth.role() = 'service_role'` NÃO é membro de
  nenhuma clínica, então a checagem de pertinência negava sempre e
  todo `DELETE /patients` voltava 503 (confirmado ao vivo). Correção
  (v1.7: 004 + delta 007): no início da função,
  se `auth.role() = 'service_role'`, pular as checagens 2–3 e ir
  direto ao UPDATE idempotente. O backend já verificou pertinência +
  papel em `routers/patients.py` antes de chamar a RPC; a função
  continua checando para chamadores `authenticated`.
- **Ordem das checagens (não trocar):** (1) paciente existe, senão
  `RAISE EXCEPTION 'paciente não encontrado'`; (2) pertinência via
  `is_clinic_member()` — não-membro recebe `'permissão negada'`
  genérica, sem revelar papel, clínica ou estado do paciente;
  (3) papel via `clinic_role() IN ('owner','admin')`.
- **O que faz:** `UPDATE patients SET deleted_at = now(),
  full_name = 'ANONIMIZADO', cpf_hash = NULL, cpf_hash_version = 1,
  birth_date = NULL, lgpd_consent_at = NULL WHERE id = ... AND
  deleted_at IS NULL`. As sessões clínicas são preservadas (o
  `patient_id` passa a apontar para um registro anonimizado).
- **Idempotência:** retorna `true` se anonimizou agora, `false` se o
  paciente já estava anonimizado (2ª chamada ou corrida simultânea —
  o `WHERE deleted_at IS NULL` faz só uma chamada atualizar a linha).
  É irreversível: os dados apagados não voltam.
- **Endpoint:** o `DELETE /patients/{id}` do backend (Parte 2) chama
  esta função via RPC com `service_role`, depois de verificar
  pertinência + papel (C1; não é `DELETE` físico na tabela) e registra a ação em `audit_logs` via
  `backend/utils/audit.py::log_action` (action `"patient.anonymize"`).
  O teste de verificação comentado está no fim do arquivo 004
  (paciente de teste + `ROLLBACK` — nunca testar com paciente real).

## Retenção de auditoria — `purge_audit_logs()` (005, Parte 2)

`005_audit_retention.sql` cria `public.purge_audit_logs(p_retention_days
int DEFAULT 180) RETURNS int`, `SECURITY DEFINER` com
`search_path = public, pg_temp`:

```sql
select public.purge_audit_logs();       -- retém 180 dias (padrão)
select public.purge_audit_logs(90);     -- retém 90 dias
```

- Apaga `audit_logs WHERE created_at < now() - make_interval(days =>
  p_retention_days)` e retorna o nº de linhas apagadas (`0` se nada
  vencido). `p_retention_days` NULL ou negativo dá `RAISE EXCEPTION`
  (sem esse guarda, dias negativos colocariam o corte no futuro e
  apagariam linhas recentes).
- **Quem pode chamar:** só `service_role` e o `postgres` do SQL Editor.
  Não há `GRANT EXECUTE` para `authenticated` (revogado de `PUBLIC`):
  nenhum usuário logado apaga a trilha de auditoria da própria
  clínica. O backend só deve expor a purga num endpoint de admin
  protegido — nunca num endpoint aberto a qualquer autenticado.
- **pg_cron indisponível no Free:** o Supabase Free não tem pg_cron,
  então não há job agendado no banco. As Partes 3/4 não criaram
  endpoint de purga: o agendamento continua sendo execução manual
  mensal no SQL Editor com `select public.purge_audit_logs();`
  (ou um job externo futuro / upgrade para Pro com pg_cron).
- A purga ARQUIVA antes de apagar (revisão de segurança 05/12/2026,
  delta 009): as linhas vencidas são copiadas para
  `audit_logs_archive` (mesma estrutura + `archived_at`, RLS ativo
  sem política de SELECT — só service_role/SQL Editor) e a própria
  purga é registrada em `audit_logs` (action `audit.purge`, sem
  clinic_id). Sem isso, a purga destruía evidência sem deixar rastro.

## Regra `deleted_at IS NULL` (LGPD)

`patients.deleted_at` é o soft-delete. Nunca fazer `DELETE` físico de
paciente em produção — anonimizar via `anonymize_patient()` (004,
Parte 2 — a função agora existe; o débito da Parte 1 está resolvido).
O filtro `deleted_at IS NULL` **não** é garantido pelo RLS: toda query
de paciente (backend e frontend) deve filtrá-lo, e existe o índice
parcial único:

```sql
CREATE UNIQUE INDEX idx_patients_cpf_hash_active
  ON patients(clinic_id, cpf_hash)
  WHERE deleted_at IS NULL AND cpf_hash IS NOT NULL;
```

Sem isso, paciente anonimizado reaparece nas listagens e o mesmo CPF
pode ser cadastrado 2 vezes.

## GRANTs — desvio documentado (05/12/2026)

O `001` inclui GRANTs em `public` para `anon`/`authenticated`/
`service_role` (tabelas, sequências, funções). Sem eles o PostgREST
retornava 403 até para o `service_role` — o RLS sozinho não dá
privilégio de tabela, só filtra o que o privilégio permite.

## Seed 003 — sem FK falsa

`clinic_members.user_id` referencia `auth.users(id)`: o seed **não**
insere `clinic_members`/`patients` com UUIDs inventados. O 003 só
insere protocolos globais + chunks (`clinic_id NULL`). Clínicas,
membros e pacientes de exemplo só entram com UUIDs reais de usuários
criados no Auth.

## Teste 002 — resultado esperado

Se nenhum `RAISE EXCEPTION` disparar, **todos os 9 testes passaram**:

1. Usuário A vê 1 paciente, 1 sessão e 1 chunk da clínica A.
2. Usuário B vê 0 linhas da clínica A.
3. `anon` vê 0 pacientes.
4. `assistant` tentando `DELETE` em `patients` apaga 0 linhas.
5. Protocolo global visível para A e B.
6. Bootstrap: usuário C cria clínica, vira `owner`, apaga a própria clínica.
7. RAG v1.5: busca global retorna 0 linhas do protocolo específico da
   clínica A e retorna o protocolo global; busca com o UUID da clínica A
   retorna o protocolo específico dela.
8. v1.6: usuário B NÃO consegue se inserir como `owner` da clínica A
   (escalonamento bloqueado — `insufficient_privilege`).
9. v1.6: usuário B NÃO consegue editar protocolo global (0 linhas
   alteradas, título intacto).

O teste roda dentro de uma transação com `ROLLBACK` no fim — nenhum
dado de teste fica no banco. Antes de rodar, substituir os 4 UUIDs
pelos UUIDs reais dos usuários criados no Auth (os UUIDs dos usuários
de teste criados em 05/12/2026 já estão substituídos no arquivo).

**Detalhe do TESTE 7:** o embedding sintético é um vetor de **uns**
(`array_fill(1.0, ...)`), não de zeros. Vetor zero dá NaN na distância
cosseno do pgvector e no Postgres `NaN >= 0.70` é TRUE — os chunks reais
do seed passavam no threshold e o `LIMIT 5` cortava o chunk da clínica A.

## Validação de sintaxe — 004 e 005 (05/12/2026)

Os arquivos 004 e 005 foram validados num PostgreSQL 16 local (banco
vazio, com stubs mínimos das tabelas/funções do 001 — `patients`,
`clinic_members`, `is_clinic_member()`, `clinic_role()`,
`audit_logs`), **não** no Supabase real:

- `psql -f 004_anonymize_patient.sql` e `psql -f 005_audit_retention.sql`:
  `CREATE FUNCTION` + `REVOKE` + `GRANT` sem erro; reaplicação
  idempotente (rodar de novo não dá erro).
- `anonymize_patient()`: owner → `true` (e `false` na 2ª chamada,
  linha com `full_name='ANONIMIZADO'`, `cpf_hash`/`birth_date`/
  `lgpd_consent_at` NULL, `deleted_at` preenchido); admin → `true`;
  professional/assistant → `permissão negada`; não-membro e sem
  login → `permissão negada` (genérica); UUID inexistente e NULL →
  `paciente não encontrado`.
- `purge_audit_logs()`: com 2 linhas de 190–200 dias e 2 recentes,
  a 1ª chamada retornou `2`, a 2ª `0`, `purge_audit_logs(365)` → `0`;
  `-1` e `NULL` dão `RAISE EXCEPTION` sem apagar nada; como
  `authenticated`, a chamada falha com `permission denied for
  function purge_audit_logs` (comportamento esperado).
- Antes de aplicar no Supabase, conferir no SQL Editor que 001 já
  rodou (as funções dependem dele) e seguir a ordem 001 → 003 →
  embed → 002 → 004 → 005.

## Validação do 007 + teste 008 — revisão cirúrgica (05/12/2026)

O 007 (delta de segurança) e o 008 (13 testes) foram validados num
PostgreSQL 16 local com `pgvector`, em duas passadas:

- **Instalação limpa (ordem 001 → 003 → 004 → 005 → 006 → 007):**
  todos os arquivos aplicam com exit 0; ACLs exatamente como
  desenhado (`is_clinic_member`/`match_clinical_protocols`/
  `anonymize_patient` = postgres+authenticated+service_role;
  `purge_audit_logs`/`create_clinic_with_owner` =
  postgres+service_role; `anon` NÃO executa `match_clinical_protocols`).
- **002 re-rodado com o 001 v1.7: 9/9 PASS** (sem regressão).
- **008: 13/13 PASS** — T1 owner anonimiza (idempotente), T2
  professional negado, T3 assistant negado, T4 outra clínica negado,
  T5 `service_role` anonimiza (bypass C1), T6 usuário de outra
  clínica passando UUID alheio recebe `permissão negada` e o membro
  recebe o protocolo próprio (guarda C2), T7 `anon` não executa
  `match_clinical_protocols`, T8 `authenticated` não executa
  `purge_audit_logs`, T9 quota: 5ª clínica ok, 6ª negada (M8), T10
  `DELETE` físico em `patients` afeta 0 linhas (A1), T11
  `professional_id` de outra clínica negado na sessão e o próprio
  permitido (M4), T12 sessão para paciente anonimizado bloqueada
  pelo trigger (M3), T13 `set_updated_at` continua funcionando após
  o REVOKE do 007.
- **Armadilha encontrada e corrigida:** `REVOKE EXECUTE ... FROM
  public` sozinho NÃO remove um `GRANT` direto ao `anon`. Numa
  primeira passada local, o 001 v1.6 (seção 7b) concedia EXECUTE a
  `anon` diretamente, e o REVOKE do 004/005/006 não o removia —
  `anon` continuava executando `anonymize_patient`. Correção: 001
  seção 7b agora concede EXECUTE só a `authenticated, service_role`
  (nunca `anon`), e os REVOKEs de 004/005/006/007 citam
  `anon, authenticated, service_role, public` explicitamente. No
  Supabase real a ordem foi 001 primeiro, então a anomalia
  provavelmente não existe ao vivo — mas o 007 é autocorretivo.
- O ROLLBACK do 008 deixa o banco limpo: 0 clínicas, 0 pacientes,
  2 protocolos globais, 4 chunks, `audit_logs` 0.

## Validação do 009 + teste 010 — revisão de segurança (05/12/2026)

O 009 (delta de segurança) e o 010 (19 testes) foram validados num
PostgreSQL 16 local com `pgvector`, instalação limpa
(001 → 003 → 004 → 005 → 006 → 007 → 009, todos exit 0):

- **002 re-rodado com o 001 v1.8 + 009: 9/9 PASS** (sem regressão).
- **008 re-rodado: 13/13 PASS** (sem regressão).
- **010: 19/19 PASS** — S1 (admin não se promove nem cria owner;
  guarda nega com 42501, igual a política RLS), S3 (quota de 5 no
  INSERT direto + `created_by` forjado virando `auth.uid()`),
  S4 (professional não muda `deleted_at`/`cpf_hash`), C1
  (service_role anonimiza; o trigger não barra a função), F6
  (`created_by` imutável), F7 (professional/patient/clinic da sessão
  imutáveis no UPDATE; sessão para paciente anonimizado barrada só
  quando o vínculo muda — UPDATE de `notes` continua funcionando;
  sessão/chunk/consentimento com clínica divergente barrados), F8
  (piso 0,70, vetor zero rejeitado, teto 50), F9 (bucket 50 MB, só
  PDF), F10 (purge arquiva e registra `audit.purge`), S2 (DELETE de
  clínica preserva `audit_logs` com `clinic_id` NULL), S5 (EXECUTEs
  conferidos), S1 bootstrap (criador se insere owner da própria
  clínica — regressão do 002 TESTE 6).
- **Armadilhas encontradas e corrigidas:**
  - O `GRANT ... ON ALL TABLES` da seção 7b do 001 só cobre tabelas
    existentes naquele ponto — a tabela nova `audit_logs_archive`
    nasceu sem GRANT e nem `service_role` a lia. O 009 concede
    `select, insert, delete` explicitamente; e a seção 7b do 001
    perdeu o GRANT genérico de funções (S5).
  - `INSERT ... RETURNING` como `authenticated` também passa pela
    política de SELECT — clínica recém-criada falha no RETURNING
    porque o criador ainda não é membro. Testes que inserem clínica
    como `authenticated` devem usar UUID fixo + inserir a
    membership antes de ler.
  - O trigger de membros bloqueava o DELETE em cascata da clínica
    (002 TESTE 6): no DELETE, se a clínica já não existe (cascata),
    o trigger retorna OLD sem checar.
- **Espelhamento:** as mudanças do 009 já foram incorporadas aos
  arquivos-fonte — 001 (sem GRANT genérico de funções, pisos de
  match, trigger de sessão estendido), 004 (`set_config` da flag
  local antes do UPDATE), 005 (purge com arquivo + `audit.purge`),
  006 (trava consultiva na quota). Triggers de guarda, coerência e
  limpeza de Storage, a tabela de arquivo e o `SET NULL` da FK
  vivem SÓ no 009: uma instalação limpa PRECISA rodar o 009
  depois do 008.
