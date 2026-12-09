# DermaVoice 3D/4D — Publicação de demonstração (planos grátis)

Guia para colocar o sistema no ar para um cliente **testar por um mês
com dados fictícios**, sem pagar planos ainda:

- **Tela (frontend)** na **Vercel** (plano Hobby, grátis);
- **Backend (API + voz)** no **Render** (plano free);
- **Banco** no **Supabase** que já existe (plano free, já configurado).

> **Avisos antes de começar**
>
> - **Só dados fictícios no teste.** Sem plano pago não há backup
>   automático do banco, e os fechamentos de produção (CAPTCHA, MFA,
>   e-mail próprio) ainda não foram feitos. Paciente real só depois
>   de vender e subir os planos.
> - O plano grátis da Vercel é para uso **não comercial**: serve para
>   demonstração/teste; ao comercializar, migrar para o Pro.
> - Nenhuma chave vai escrita em arquivo do projeto. As chaves são
>   coladas só nas telas do Render/Vercel/Supabase.
> - **Cadastro aberto:** a tela de sign up fica pública na internet
>   e ainda não há CAPTCHA (portão de lançamento pendente). Na demo
>   isso significa que qualquer pessoa com o link pode criar conta
>   e clínica de teste (consome sua chave do Gemini dentro do limite
>   de voz). Não divulgue o link publicamente; se virar problema,
>   desative o cadastro em Supabase → Authentication → Sign In /
>   Providers (você continua criando usuários pelo painel) ou
>   antecipe o CAPTCHA.

## Passo 0 — Subir o código para o GitHub (uma vez)

Render e Vercel publicam a partir de um repositório Git.

1. Crie uma conta no GitHub (se ainda não tiver) e um repositório
   **privado** chamado `dermavoice-3d` (sem README, vazio).
2. Na pasta do projeto no seu PC (`C:\dermavoice-3d`), no PowerShell.
   Primeiro diga ao Git quem você é (uma vez só por PC) — sem isso o
   commit para com "Author identity unknown":

   ```powershell
   git config --global user.email "SEU-EMAIL-DA-CONTA-GITHUB"
   git config --global user.name "Marcone"
   ```

   Vale o mesmo e-mail da sua conta do GitHub, para o commit aparecer
   como seu. Se preferir não expor o e-mail, use o endereço privado
   do GitHub (`<seu-usuario>@users.noreply.github.com`, em
   github.com → Settings → Emails). Depois:

   ```powershell
   git init
   git add .
   git status
   git commit -m "DermaVoice demo"
   git branch -M main
   git remote add origin https://github.com/SEU-USUARIO/dermavoice-3d.git
   git push -u origin main
   ```

3. **Confira o `git status` antes do commit**: os arquivos `.env` e
   `.env.local` reais **não** podem aparecer na lista (o `.gitignore`
   já os exclui; só os `.example` entram). Se aparecerem, pare e não
   faça o push.
4. Depois disso, **todo push na branch `main` redeploya** Render e
   Vercel automaticamente. Não suba código quebrado para a `main`
   durante o teste do cliente.

## Passo 1 — Backend no Render (primeiro, para pegar a URL)

1. Crie a conta no Render entrando com o GitHub.
2. **New +** → **Blueprint** → conecte o repositório `dermavoice-3d`.
   O Render lê o `render.yaml` da raiz e cria o serviço
   `dermavoice-backend` já configurado (build, start, health check).
3. Na tela de variáveis, preencha as que forem pedidas:

   | Variável | Onde pegar |
   |---|---|
   | `SUPABASE_URL` | Supabase → projeto `dermavoice-3d` → Settings → API → Project URL (só `https://<ref>.supabase.co`) |
   | `SUPABASE_ANON_KEY` | Mesma tela, chave `anon` (a mesma do seu `backend/.env`; não troque pelo formato novo de chave sem testar) |
   | `SUPABASE_SERVICE_ROLE_KEY` | Mesma tela, chave `service_role` (segredo; só aqui) |
   | `GEMINI_API_KEY` | A chave que você criou no Google AI Studio |
   | `CPF_HMAC_KEY` | **Copie o mesmo valor** do `backend/.env` do seu PC (não gere outra: trocar quebra a detecção de CPF duplicado; a versão já vem `1` no `render.yaml`, igual à local) |
   | `FRONTEND_URL` | Ainda não existe: coloque `https://placeholder.invalid` por enquanto (corrige no Passo 3) |
   | `ALLOWED_HOSTS` | Deixe em branco (o host do Render é liberado automaticamente) |
   | `PLATFORM_ADMIN_EMAILS` | **Seu** e-mail de login no sistema (o dono): é quem acessa a tela `/admin` de assinaturas. Precisa ser exatamente o e-mail da conta que você criar no sistema; em branco = ninguém é admin |
   | `SUPPORT_CONTACT` | Contato exibido ao cliente suspenso (ex.: seu WhatsApp/e-mail; opcional, pode deixar em branco) |

   `ENV=prod`, `GEMINI_LIVE_MODEL`, `PYTHON_VERSION`,
   `CPF_HMAC_KEY_VERSION=1` e `VOICE_MONTHLY_MINUTES=300` (limite
   padrão de minutos de voz/mês por clínica) já vêm preenchidos do
   `render.yaml` — não são pedidos na tela.

4. Confirme e aguarde o deploy terminar ("Live"). Anote a URL do
   serviço, algo como `https://dermavoice-backend.onrender.com`.
5. Teste no navegador: abrir `https://SUA-URL.onrender.com/health`
   deve responder `{"status":"ok",...}`. (A primeira abertura pode
   demorar: o plano free acorda o serviço.)

## Passo 2 — Frontend na Vercel

1. Crie a conta na Vercel entrando com o GitHub.
2. **Add New** → **Project** → importe o repositório `dermavoice-3d`.
3. Em **Root Directory**, escolha a pasta **`frontend`** (importante:
   sem isso o build falha). O framework Next.js é detectado sozinho.
4. Em **Environment Variables**, adicione:

   | Variável | Valor |
   |---|---|
   | `NEXT_PUBLIC_SUPABASE_URL` | Mesmo `SUPABASE_URL` do Passo 1 |
   | `NEXT_PUBLIC_SUPABASE_ANON_KEY` | Chave `anon` do Supabase (nunca a `service_role` aqui) |
   | `NEXT_PUBLIC_BACKEND_URL` | URL do Render do Passo 1, sem barra no final (ex.: `https://dermavoice-backend.onrender.com`) |

5. **Deploy** e aguarde. Anote o domínio final, algo como
   `https://dermavoice-demo.vercel.app` (use esse domínio de
   produção, não os links de preview que mudam a cada deploy).
6. Confira em Settings → General se a **Node.js Version** está em
   22.x ou maior (o projeto exige Node ≥ 22).

## Passo 3 — Ligar os dois (voltar ao Render)

1. No Render, abra o serviço → **Environment** → edite
   `FRONTEND_URL` para o domínio real da Vercel, **sem barra no
   final**: `https://dermavoice-demo.vercel.app`.
2. Salve (o Render redeploya sozinho; se não, **Manual Deploy** →
   **Deploy latest commit**).
3. Sem esse passo, o navegador bloqueia as chamadas (CORS) e a voz
   recusa a origem. Se um dia trocar o domínio da Vercel, repita
   este passo.

## Passo 4 — Liberar o login no Supabase

1. Supabase → projeto `dermavoice-3d` → **Authentication** →
   **URL Configuration**.
2. **Site URL**: `https://dermavoice-demo.vercel.app`
3. **Redirect URLs**: adicione
   `https://dermavoice-demo.vercel.app/auth/callback`
   (mantenha também o `http://localhost:3000/auth/callback` que já
   existe, para continuar testando no seu PC).
4. Sem isso, o link de confirmação de cadastro não volta para a
   tela certa.

## Assinatura do cliente de demonstração

A clínica que o cliente criar nasce em **teste de 30 dias** (o
mês de demonstração), com 7 dias de carência depois e somente
leitura em seguida. Você acompanha e renova em **`/admin`** no
endereço da demonstração, logado com o e-mail de
`PLATFORM_ADMIN_EMAILS` (a tela não tem link nas telas do
cliente). O delta SQL `027` já foi aplicado no Supabase em
06/12/2026 (teste 028 6/6); o delta `029` + teste `030`
(hardening de assinatura) também já foram aplicados ao vivo em
06/12/2026 09:04 -03 (030 9/9 PASS) — para você, nada a rodar.

## Passo 5 — Testar como o cliente

1. Abra o domínio da Vercel. **A primeira abertura do dia pode
   demorar** (backend dormindo): abra o link alguns minutos antes
   de apresentar ao cliente para "acordar" o serviço.
2. Crie a conta, confirme o e-mail, entre, crie a clínica.
   - Atenção: o remetente grátis do Supabase manda só **2 e-mails
     por hora**. Se travar, crie o usuário do cliente você mesmo em
     Supabase → Authentication → Users → **Add user** (com
     confirmação automática) e passe a senha para ele trocar depois.
3. Cadastre um paciente **fictício**, abra a voz (o navegador pede
   permissão de microfone), gere um TCLE/orçamento de teste e
   importe um modelo 3D de exemplo.

## Limitações do grátis (avisar o cliente)

- **Backend dorme** após ~15 min sem uso: a primeira tela/voz depois
  disso pode demorar **cerca de 1 minuto** para acordar. Não é
  defeito — abra o link antes de apresentar.
- **Backend fraco** (512 MB de RAM, 0,1 CPU, 750 h/mês): voz +
  upload de modelo 3D grande + geração de PDF ao mesmo tempo podem
  ficar lentos ou falhar na demo. Um cliente por vez, sem pressa.
- **Banco pausa** após 1 semana sem uso. Já existe um vigia
  automático (keep-alive a cada 48 h) mantendo o projeto acordado;
  se mesmo assim pausar, reative no painel do Supabase.
- **E-mail de cadastro**: 2 por hora (ver Passo 5).
- **Voz consome a sua chave do Gemini**: custo baixo por conversa,
  mas é a sua conta. Acompanhe o uso no AI Studio durante o teste.
- **Sem backup automático** e sem os fechamentos de produção:
  reforçando, só dados fictícios.

## Protocolos reais do cliente (opcional, melhora a demonstração)

Hoje a busca por voz responde a partir de 2 protocolos de exemplo.
Para cadastrar protocolos reais (texto fornecido/validado pelo
profissional — não invente conteúdo clínico), use o script de
ingestão a partir do seu PC, com o `backend/.env` preenchido:

```powershell
# 1) Descubra o UUID da clínica do cliente em
#    Supabase -> Table Editor -> clinics (coluna id).
# 2) Teste sem gravar nada:
python backend/scripts/ingest_protocol.py --clinic-id <uuid-da-clinica> --title "Nome do protocolo" --area odonto --file protocolo.txt --dry-run
# 3) Sem --dry-run, grava e gera os embeddings:
python backend/scripts/ingest_protocol.py --clinic-id <uuid-da-clinica> --title "Nome do protocolo" --area odonto --file protocolo.txt
```

`--area` aceita `odonto` ou `hof`. A primeira ingestão real também
confirma o lote de embeddings (`batchEmbedContents`) ao vivo.
Atenção: o script roda com a `service_role` direto no banco, fora
da API — ele **não** passa pelo controle de assinatura (grava até
para clínica suspensa) e não gera auditoria. É ferramenta sua, de
operador; nunca passe a chave ao cliente.

## Se algo der errado

| Sintoma | Causa provável |
|---|---|
| Backend responde 400 a tudo | `FRONTEND_URL` errada ou domínio novo não liberado (Passo 3) |
| Tela abre, mas chamadas falham / "Backend: offline" | `NEXT_PUBLIC_BACKEND_URL` errada ou alterada sem novo deploy na Vercel (variável `NEXT_PUBLIC_*` entra no build: mudou, redeploy) |
| Voz recusa ("origem não permitida") | `FRONTEND_URL` no Render diferente do domínio aberto no navegador (use o domínio de produção da Vercel, sem barra final) |
| Link do e-mail de cadastro não volta | Redirect URL não liberada no Supabase (Passo 4) |
| Cadastro sem e-mail de confirmação | Limite de 2 e-mails/hora: aguarde ou crie o usuário pelo painel (Passo 5) |
| `/docs` do backend dá 404 | Esperado: documentação fechada fora de desenvolvimento |
| `/admin` dá 404 logado | `PLATFORM_ADMIN_EMAILS` no Render diferente do e-mail da sua conta no sistema (ou em branco): corrija e aguarde o redeploy |
| Deploy nunca fica "Live" / health check falhando | Veja os logs do Render: variável obrigatória faltando faz o backend recusar subir de propósito (erro claro no log); 400 no `/health` indica host não liberado — confira `FRONTEND_URL`/`ALLOWED_HOSTS` |
| Muitos erros 429 com pouca gente usando | Rate limit por IP atrás do proxy do Render pode virar balde compartilhado (ver comentário no `render.yaml`): avise o agente antes de afrouxar limite |

## Quando vender os primeiros projetos

Subir os planos (Vercel Pro, Render pago, Supabase Pro com backup) e
fechar os portões de lançamento registrados no `GUIA-ENTREGA.md`:
CAPTCHA no cadastro, senha mínima/MFA, e-mail próprio (SMTP),
domínio próprio e cobrança das clínicas. Só então dados reais de
pacientes.
