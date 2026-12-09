# DermaVoice 3D/4D — Guia de entrega (Partes 1–4)

Entrega das Partes 1–4, com todas as revisões aplicadas
(v1.6, revisão cirúrgica v1.7, auditoria de comunicação, Parte 3 e Parte 4).
Data: 06/12/2026.

## O que está pronto

- **Parte 1** — Infraestrutura, banco multi-tenant (LGPD) e base RAG.
- **Parte 2** — Login e criação da primeira clínica, endpoints autenticados
  com auditoria, ingestão de protocolos com chunking e embeddings,
  anonimização de pacientes e retenção de auditoria.
- **Parte 3** — Voz ao vivo via WebSocket com Gemini Multimodal Live API,
  Function Calling para comandos 3D/marcadores/odontograma/RAG, tela
  clínica com viewer 3D e fallback sem `.glb`, e limpeza de Storage ao
  apagar clínica. A primeira sessão real ainda precisa ser confirmada
  no seu PC com a sua chave.
- **Parte 4** — TCLE em PDF ilustrado com a imagem 3D marcada e a logo
  da clínica, orçamento automático (total calculado no servidor) e
  upload de logo, na tela **Documentos** de cada clínica. O delta
  SQL 015 já foi aplicado no Supabase (06/12/2026 04:12 -03, teste
  016 8/8) — gerar/baixar documentos funciona contra o banco real;
  falta só a sua primeira geração/download de confirmação.
- **Segurança revisada ao vivo** — as duas falhas críticas encontradas na
  revisão cirúrgica foram corrigidas e comprovadas no banco real:
  anonimização de paciente funciona via sistema, e visitante anônimo não
  lê mais protocolos de nenhuma clínica.
- **Modernização (06/12/2026)** — importação de modelos reais
  (STL/PLY/GLB/OBJ de scanner intraoral ou escaneamento facial de
  celular, até 30 MiB por arquivo armazenado e 100 modelos por
  clínica; STL maior, até 128 MiB, é reduzido automaticamente no
  seu dispositivo antes do envio) no painel
  **Modelos** da tela de voz, viewer manipulável com mouse/toque e
  vistas predefinidas, e botão **Entrar em VR/AR** quando o
  headset/navegador suporta WebXR. O delta SQL 019 já foi aplicado
  ao vivo (06/12/2026 05:21 -03, teste 020 9/9) — importar modelo
  funciona contra o banco real; falta só o seu primeiro upload.
- **Tela de Pacientes** — lista paginada com busca por nome em
  todos os pacientes (sem diferenciar acentos), cadastro/edição (nome,
  nascimento, consentimento LGPD; nunca CPF) e anonimização com
  confirmação, na tela **Pacientes** de cada clínica.
- **Comercialização** — assinatura por clínica (teste de 30 dias,
  7 dias de carência, depois somente leitura), limite de minutos de
  voz/mês e tela `/admin` do dono (ver seção própria abaixo).
  Cobrança ainda manual (Pix + ativar na tela).
- **Publicação de demonstração preparada** — `render.yaml`,
  `frontend/vercel.json` e o passo a passo `DEPLOY-DEMO.md`
  (planos grátis, dados fictícios). Nenhum deploy foi feito ainda.
- **Diretrizes v1.7** — `PROMPT-1-MELHORADO.md`, `AGENTS.md` e
  `.cursor/rules/dermavoice_rules.mdc` com todas as lições registradas.

## Verificado antes de entregar (06/12/2026)

- Backend: **393 testes passando** (pytest; Gemini/Storage mockados
  nos testes, sem chamada real).
- Frontend: lint sem erros, build OK (rotas de voz e documentos) e
  telas verificadas visualmente após a criação do
  `frontend/postcss.config.mjs` (sem ele, o Tailwind v4 não gera as
  classes utilitárias e a UI fica sem estilo, mesmo com build OK).
- Smoke local: `/health` e `/health/db` 200, `/patients` sem token 401
  e `/ws/voice` com token inválido fechando 4401.
- Banco ao vivo: tabelas com RLS (incl. `treatment_budgets` e
  `audit_logs_archive`), 2 protocolos globais, 4 trechos com
  embeddings, 0 clínicas, 0 pacientes.
- Testes de isolamento (002): 9/9. Testes das funções da Parte 2 (008): 13/13.
  Delta 009 (010): 19/19. Delta 011 (012): 8/8. Delta 013 (014): 7/7.
  Delta 015 (016): 8/8, com regressão 002 9/9 após o 015.
  Delta 017 aplicado ao vivo (06/12/2026 04:52 -03; 018 6/6, 002 9/9,
  016 8/8), delta 019 aplicado ao vivo (05:21 -03; 020 9/9),
  delta 021 aplicado ao vivo (05:45 -03; 022 5/5), delta 023
  aplicado ao vivo (06:22 -03; 024 5/5), delta 025 aplicado ao vivo
  (06:44 -03; 026 3/3) e delta 027 (assinaturas) aplicado ao vivo
  (08:13 -03; 028 6/6).
  O delta 029 + teste 030 (hardening de assinatura, varredura nº 5)
  foram aplicados ao vivo em 06/12/2026 09:04 -03 (030 9/9 PASS).
  Você não precisa rodar SQL nenhum. E nunca re-rode delta antigo
  depois de um mais novo (em especial o 001 depois do 025/027 e o
  027 depois do 029: reabriria políticas/GRANTs já fechados).
- Busca RAG ao vivo: 2 resultados acima do limite 0,70.
- Redirect URL do cadastro liberado no Supabase
  (`http://localhost:3000/auth/callback`).
- Keep-alive do Supabase Free agendado (cron `dermavoice-keepalive`,
  a cada 48 h, silencioso quando ok — ver "Se o projeto pausar" abaixo).

## Como rodar no seu PC

Pré-requisitos: Node.js 22+, Python 3.11+, Git (opcional). Confira antes
de começar (o backend exige Python 3.11+ e o frontend, Node 22+ —
o `@supabase/supabase-js` atual não suporta Node 20):

```powershell
python --version   # tem que ser 3.11 ou maior
node --version     # tem que ser 22 ou maior
```

> Se `python` abrir a Microsoft Store em vez de mostrar a versão, o
> Python não está no PATH: reinstale marcando "Add Python to PATH"
> ou use o caminho completo do `python.exe`.

### 1. Extrair

Extraia este zip em `C:\dermavoice-3d` (por cima da versão anterior,
se houver). O zip não contém `.env`/`.env.local` reais, então os seus
arquivos preenchidos são preservados — e os comandos abaixo só copiam
o `.example` se o arquivo ainda não existir. Atenção: extrair por
cima NÃO remove arquivos que foram apagados do projeto em versões
novas (ex.: um `frontend\lib\supabase.ts` antigo pode ficar para
trás — ele não é mais usado e pode ser apagado).

### 2. Backend — variáveis de ambiente

```powershell
cd C:\dermavoice-3d\backend
if (-not (Test-Path .env)) { copy .env.example .env }
notepad .env
```

Preencha no `.env`:

| Variável | Onde pegar |
|---|---|
| `SUPABASE_URL` | Supabase → Project Settings → API → Project URL |
| `SUPABASE_ANON_KEY` | Idem → anon public key |
| `SUPABASE_SERVICE_ROLE_KEY` | Idem → service_role key (nunca exponha no frontend) |
| `GEMINI_API_KEY` | Google AI Studio (mesma chave já usada nos embeddings; obrigatória para voz/RAG, só no backend) |
| `GEMINI_LIVE_MODEL` | Opcional; padrão `gemini-3.1-flash-live-preview` |
| `CPF_HMAC_KEY` | Se já existir um `.env` preenchido, **mantenha a mesma chave** (trocá-la quebra a detecção de duplicidade dos hashes de CPF já gravados). Para gerar uma nova no PowerShell: `$b = New-Object byte[] 32; [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); [Convert]::ToBase64String($b)` (gerador criptográfico — NÃO use `Get-Random`, que não é seguro para chave) — nunca use senha memorizável ou reutilizada |
| `PLATFORM_ADMIN_EMAILS` | Seu e-mail de login no sistema, para acessar a tela `/admin` de assinaturas (vazio = ninguém é admin). Ver "Comercialização" abaixo |
| `VOICE_MONTHLY_MINUTES` | Opcional; limite padrão de minutos de voz/mês por clínica (padrão 300) |
| `SUPPORT_CONTACT` | Opcional; contato exibido à clínica suspensa |

### 3. Backend — instalar e rodar

```powershell
cd C:\dermavoice-3d\backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest tests -q
uvicorn main:app --reload --port 8000
```

Confira: http://localhost:8000/health e /health/db devem responder 200.
Deixe esta janela aberta (o backend fica rodando nela) e abra uma
**segunda janela do PowerShell** para os passos do frontend.

> Ativação no PowerShell: use `Activate.ps1` (acima). O comando
> `.venv\Scripts\activate` (sem extensão) executa o `activate.bat`,
> que só ativa o venv dentro de um `cmd.exe` filho — no PowerShell
> ele NÃO ativa nada, e o `pip`/`uvicorn` seguintes usariam o Python
> do sistema. Se o `Activate.ps1` for bloqueado pela política de
> execução, rode antes (só nesta janela, sem mudar o sistema):
> `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`.
> Alternativa sem ativar: troque `uvicorn ...` por
> `.\.venv\Scripts\python.exe -m uvicorn main:app --reload --port 8000`.

### 4. Frontend — variáveis de ambiente

```powershell
cd C:\dermavoice-3d\frontend
if (-not (Test-Path .env.local)) { copy .env.local.example .env.local }
notepad .env.local
```

Preencha `NEXT_PUBLIC_SUPABASE_URL` e `NEXT_PUBLIC_SUPABASE_ANON_KEY`
(com os mesmos valores do Supabase). `NEXT_PUBLIC_BACKEND_URL` já vem
como `http://localhost:8000`.

### 5. Frontend — instalar e rodar

```powershell
cd C:\dermavoice-3d\frontend
npm ci
npm run dev
```

Abra http://localhost:3000.

> `npm ci` (não `npm install`) instala exatamente as versões do
> `package-lock.json` e falha se ele divergir do `package.json` —
> é o comportamento certo num setup: se ele falhar, não contorne
> com `npm install` sem avisar, pois o lockfile estaria divergente.

### 6. Primeiro teste (ponta a ponta)

1. Crie uma conta em **Sign up** e confirme pelo e-mail
   (o link volta para `/auth/callback`).
2. Faça login e crie sua primeira clínica — você vira o `owner`.
3. Cadastre um paciente na tela **Pacientes** da clínica (nome,
   nascimento e consentimento LGPD; a tela nunca pede CPF).
4. Crie uma sessão e consulte a busca de protocolos (RAG).
5. Teste a voz: confira `GEMINI_API_KEY` no `backend/.env`, abra
   **Voz ao vivo** na clínica, selecione a sessão (ou crie uma nova
   na própria tela), clique **Iniciar voz** e permita o microfone.
6. Fale comandos como “gire o modelo 30 graus”, “destaque a região
   dos lábios”, “mostre um sorriso”, “avance para o dia 7”,
   “registre um marcador…” e “consulte o protocolo de profilaxia”.
   Marcadores/odontograma só são salvos com sessão selecionada e
   papel owner/admin/professional; sem sessão, voz/3D/RAG funcionam.
7. Teste os documentos: abra **Documentos** na clínica, envie a logo
   (PNG/JPEG até 2 MB, aba Logo — só owner/admin), gere um TCLE
   (capture a imagem 3D — inclusive de um modelo importado exibido
   na tela — se quiser ilustrar) e um orçamento, e baixe
   os PDFs. O total oficial do orçamento é o que o servidor devolve.
   O delta `backend/sql/015_part4_documents.sql` já está aplicado
   no Supabase e o teste `016_test_part4_documents.sql` já passou
   8/8 — você não precisa rodar SQL nenhum.
8. Teste os modelos reais: na tela **Voz ao vivo**, painel
   **Modelos**, arraste um STL/PLY/GLB/OBJ exportado do scanner
   intraoral ou do app de escaneamento facial (STL de até 128 MiB é
   reduzido automaticamente antes do envio; PLY/GLB/OBJ até
   30 MiB), escolha
   o tipo (arcada/rosto/outro) e o paciente (opcional), importe e
   clique **Exibir no viewer**. Gire com o mouse/dedo, use as
   vistas Frente/Lateral/Superior/Inferior e o zoom. Num headset
   com navegador WebXR (ex.: Quest), aparece o botão **Entrar em
   VR/AR**. Não inclua nome do paciente no nome do arquivo.
   O delta `backend/sql/019_patient_models.sql` já está aplicado
   no Supabase (teste 020 9/9) — você não precisa rodar SQL.
9. Sem `GEMINI_API_KEY`, a tela deve mostrar voz indisponível sem
   derrubar o restante. Sem microfone/permissão, deve mostrar o
   aviso correspondente. Sem `.glb`, o viewer usa o modelo
   anatômico de fallback — isso é esperado nesta entrega.

> E-mail de confirmação (limite do Supabase): o remetente embutido
> do Supabase envia no máximo **2 e-mails por hora por projeto** e
> só entrega para endereços da equipe do projeto — o 3º cadastro
> (ou redefinição de senha) dentro da mesma hora não recebe e-mail,
> e um endereço fora da equipe é recusado (`email_address_not_authorized`).
> Se o e-mail de confirmação não chegar: crie o usuário direto no
> Supabase → Authentication → Users (com confirmação automática) em
> vez de insistir no Sign up, e espere a hora virar antes de pedir
> outro e-mail. Para produção, configure um SMTP próprio
> (Authentication → Sign In / Providers → SMTP) — o limite sobe e
> a entrega passa a funcionar para qualquer endereço.

Crie usuários de teste pelo Supabase → Authentication → Users, com senhas individuais e fortes; nunca publique credenciais válidas.

## Estrutura do projeto

```
dermavoice-3d/
├── PROMPT-1-MELHORADO.md      # diretrizes do projeto (v1.7)
├── AGENTS.md                  # regras e lições registradas
├── README.md                  # documentação completa
├── GUIA-ENTREGA.md            # este arquivo
├── DEPLOY-DEMO.md             # publicação de demonstração (Vercel + Render)
├── render.yaml                # backend no Render (Blueprint; sem segredos)
├── .cursor/rules/             # regras para o editor (Cursor)
├── backend/
│   ├── main.py, config.py, deps.py, supabase_client.py, subscription.py
│   ├── routers/               # clinics, patients, sessions, protocols, voice, documents, models, subscriptions
│   ├── utils/                 # privacy (CPF), audit
│   ├── scripts/               # embed_seed.py, ingest_protocol.py,
│   │                          # gemini_embed.py, keepalive.py
│   ├── sql/                   # 001–030 (banco + testes; deltas aplicados
│   │                          # ao vivo até o 029; 030 9/9 PASS)
│   └── tests/                 # 393 testes
└── frontend/
    ├── app/                   # login, signup, clinics, pacientes, voz, documentos, admin, auth/callback
    ├── components/            # Brand, AuthShell, ModelPlaceholder, SubscriptionBanner, voice/ (incl. ModelsPanel), documents/, patients/, admin/
    ├── lib/                   # backend.ts, voice.ts, documents.ts, patients.ts, models.ts, model-decimate.ts, client-session.ts, subscription*.ts, supabase (...)
    ├── vercel.json            # frontend na Vercel (Root Directory: frontend)
    ├── postcss.config.mjs     # obrigatório p/ Tailwind v4 gerar o CSS
    └── public/                # models/ (.glb) + worklets/ (microfone)
```

## Comercialização (assinatura por clínica)

- Toda clínica nova nasce em **teste de 30 dias** com uso completo.
  Depois há **7 dias de carência** e, então, a clínica fica em
  **somente leitura** (vê e baixa o que existe; não cria nada, não
  usa voz, não gera documentos) até você reativar. Nada é apagado.
- Para se declarar dono do sistema, coloque seu e-mail de login em
  `PLATFORM_ADMIN_EMAILS` no `backend/.env` (e no Render, no
  deploy) e reinicie o backend. Depois acesse **`/admin`** pela
  URL, logado com essa conta: lá você ativa/renova clínicas por N
  dias (cobrança manual via Pix, por enquanto), suspende e ajusta
  o limite de minutos de voz por mês (padrão 300,
  `VOICE_MONTHLY_MINUTES`). Cliente comum não vê essa tela (404).
- `SUPPORT_CONTACT` (opcional) é o contato exibido ao cliente
  quando a clínica está suspensa.
- O delta SQL `027` (assinaturas) já foi aplicado no Supabase em
  06/12/2026 08:13 -03 (teste 028 6/6) — o controle já vale. O
  delta `029` (hardening: clínica suspensa não escreve nem direto
  via PostgREST) + teste `030` já aplicados ao vivo em
  06/12/2026 09:04 -03 (030 9/9 PASS).
- Para publicar a demonstração para um cliente testar (planos
  grátis, dados fictícios), siga o `DEPLOY-DEMO.md`.

## O que NÃO está nesta entrega

- Modelos `.glb` anatômicos genéricos em `frontend/public/models/`
  (o viewer carrega se existirem; sem eles usa fallback ilustrativo).
  Modelos REAIS do paciente entram pela importação STL/PLY/GLB/OBJ
  do painel Modelos (delta 019 já aplicado ao vivo).
- Catálogo de preços do orçamento (itens digitados pelo profissional)
  e TCLE gerado por voz (os textos de risco são revisados na tela;
  por voz existe o `generate_budget`).

## Avisos importantes

- O `.env` real **não** vem no zip — você preenche como acima.
- O Supabase gratuito pausa após 1 semana sem uso; antes de produção,
  migrar para o plano Pro e colocar o banco em São Paulo.
- **Portões de lançamento (decididos 06/12/2026 — fazer ANTES de
  dados reais de pacientes/comercialização; a demonstração pública
  com dados fictícios do `DEPLOY-DEMO.md` é a exceção consciente):**
  1. Habilitar CAPTCHA no Supabase Auth (Dashboard > Authentication >
     Sign In / Providers > Captcha) — hoje o cadastro é aberto; na
     demo pública, qualquer pessoa com o link pode criar conta
     (ver aviso no `DEPLOY-DEMO.md`).
  2. Subir a senha mínima e exigir MFA para owner/admin (Dashboard >
     Authentication > Policies).
  3. Subir o backend com `--proxy-headers` (nunca trust-all) atrás do
     proxy/reverso do deploy.
  4. Confirmar o `batchEmbedContents` na primeira ingestão real
     (o lote de embeddings ainda não rodou ao vivo).
  5. No deploy, confira o `FRONTEND_URL` sem barra no final
     (`https://app.exemplo.com`, nunca `.../`) — com barra, o CORS
     rejeita as chamadas do frontend. Se a API ficar num host
     próprio (ex.: `api.exemplo.com`) diferente do host do
     frontend, libere-o em `ALLOWED_HOSTS` no `backend/.env`
     (senão o backend responde 400 a tudo).
- **Modelo 3D importado é dado pessoal:** fica no bucket privado
  `patient-models`, download só autenticado e auditado; apagar a
  clínica ou a sessão remove também os arquivos. Não inclua nome
  do paciente no nome do arquivo importado. Modelo de paciente
  anonimizado não pode mais ser baixado/exibido (409) — só removido
  por owner/admin.
- **PDF de TCLE/orçamento é dado pessoal:** fica em bucket privado,
  download só autenticado e auditado. O TCLE não leva CPF (o sistema
  não guarda CPF em texto claro — só o hash). Não compartilhe o PDF
  fora do fluxo de atendimento.
- Nunca persista áudio/vídeo bruto de consulta (processamento efêmero).
  Na voz ao vivo, o áudio é enviado em tempo real ao Gemini para
  processamento e não é gravado nem armazenado pelo DermaVoice.
- **Apagar uma clínica é irreversível:** o DELETE em cascata apaga
  pacientes, sessões, protocolos e consentimentos da clínica
  fisicamente (a auditoria sobrevive, mas sem o vínculo da clínica)
  e remove os arquivos dela dos buckets `clinical-docs`,
  `clinic-assets` e `patient-models` pela Storage API. Só apague
  uma clínica quando tiver certeza; não há lixeira
  nem restauração no plano gratuito.
- Toda tela clínica carrega o aviso: "Apoio visual/documental. Não
  substitui a avaliação do profissional habilitado."

## Se o projeto pausar (Supabase Free)

O plano Free pausa o projeto após 1 semana sem atividade no banco.
Um keep-alive automático já existe (cron `dermavoice-keepalive`, a
cada 48 h, 1 leitura só-leitura com a anon key) — o agendamento roda
no workspace do agente, NÃO no seu PC (o script
`backend/scripts/keepalive.py` vem no zip, mas nada o agenda aí);
se o cron for desativado, o projeto volta a pausar após 1 semana
parado.

- **Aviso antes:** o Supabase envia um e-mail ao dono do projeto
  cerca de 1 semana antes da pausa e outro quando ela acontece.
  Se esse e-mail chegar, abra o projeto no Dashboard (isso por si
  só já conta como atividade) e avise o agente.
- **Para retomar:** Supabase Dashboard → projeto pausado →
  **Restore/Resume** (leva 1–3 min para subir). Nada é apagado na
  pausa; o prazo para restaurar é de 1 ano.
- **Depois de restaurar:** confira as chaves em Project Settings →
  API — projetos restaurados podem receber chaves novas; se
  `SUPABASE_URL`, `SUPABASE_ANON_KEY` ou `SUPABASE_SERVICE_ROLE_KEY`
  mudaram, atualize o `backend/.env` e o `frontend/.env.local`
  (senão o backend responde 503 no `/health/db` e o login falha).
- **Sem backup automático no Free:** exporte o banco de tempos em
  tempos (Dashboard → Database → Backups, ou `pg_dump`) — se o
  projeto for excluído, os dados não voltam.
- **Chave do Gemini:** chaves de API não expiram sozinhas; se a
  `GEMINI_API_KEY` for revogada ou gerada de novo no Google AI
  Studio, atualize o `backend/.env` (ingestão e embeddings passam
  a falhar com 401/403 até lá).
