# Os 4 pilares do DermaVoice — versão corrigida (nomes reais)

Referência permanente para pedir qualquer mudança no Antigravity/Gemini:
informe a qual pilar ela pertence. Esta versão corrige os prompts genéricos
anteriores, que divergiam do sistema real e fariam a IA "corrigir" o que está certo.

## Regras inegociáveis (todos os pilares)
- Fail-closed: erro de autorização ou de persistência nunca vira sucesso parcial nem dado substituído.
- Segredo (chave, token) nunca em log, print, URL ou commit. `.env`/`.env.local` nunca vão ao GitHub.
- Versões exatas de dependência, sem `^`/`~`.
- Toda mudança termina com **prova executável**: teste nomeado rodando e resultado mostrado.
- Escopo novo (parte, módulo ou regra nova) só com autorização explícita do Marcone.

## Pilar 1 — Banco (PostgreSQL/Supabase, multi-tenant por `clinic_id`)
- `pgvector` (768 dims, `gemini-embedding-001`) + `pgcrypto`.
- Tabelas reais: `clinics`, `clinic_members`, `clinic_subscriptions`, `patients`,
  `patient_models`, `clinical_sessions`, `clinical_protocols`, `protocol_chunks`,
  `consent_documents`, `treatment_budgets`, `voice_usage_monthly` (nome real —
  **não** é `monthly_voice_usage`), `audit_logs`, `audit_logs_archive`.
- Papéis reais: `owner`, `admin`, `professional`, `assistant` (não `doctor`/`staff`).
- RLS em 100% das tabelas; triggers de guarda (`trg_clinic_members_guard`,
  `trg_clinics_guard`, `trg_clinics_criar_assinatura`); `cpf_hash` para busca de CPF
  sem expor o número; RPC `anonymize_patient`; bucket privado `clinical-docs`.
- Deltas aplicados ao vivo são canônicos: nunca re-rodar delta antigo após o sucessor.

## Pilar 2 — API (FastAPI)
- JWT do Supabase validado em toda rota protegida (`deps.py`); vínculo `clinic_id` + papel
  resolvidos antes de qualquer operação. Não-membro recebe 404 (sem oráculo de existência).
- Auditoria (`utils/audit.py`) em toda mutação clínica/administrativa; mascaramento
  (`utils/privacy.py`) em logs.
- Routers reais: `clinics`, `patients`, `protocols`, `sessions`, `models`,
  `subscriptions`, `documents`, `voice`, `common` (`/health`).
- Pydantic v2 em todos os payloads; CORS restrito por variável de ambiente; suíte `pytest`.

## Pilar 3 — IA multimodal + 3D/4D
- Áudio PCM 16kHz (AudioWorklet, fallback ScriptProcessor) → `WS /ws/voice`
  (nome real — **não** é `/voice`); autenticação na primeira mensagem JSON,
  **sem token na URL**; áudio de saída 24kHz; sessão efêmera.
- **Não há transcrição clínica em tempo real, por decisão LGPD**: áudio não é
  transcrito nem persistido. Não crie essa feature sem autorização expressa.
- Ferramentas de voz reais (`rotate_model`, `highlight_structure`, `clear_highlight`,
  `set_expression`, `set_timeline_day`, `add_clinical_marker`, `add_odontogram_marker`,
  `search_clinical_protocols`, `generate_budget`) — TCLE por voz foi deliberadamente recusado.
- RAG com piso fixo de similaridade 0.70; chunks de protocolo são dados, nunca comandos
  (guarda contra prompt injection).
- Limites: minutos de voz/mês por clínica (`voice_usage_monthly`, teto configurável),
  sessões simultâneas limitadas, clínica suspensa somente leitura — inclusive no meio da sessão.

## Pilar 4 — Frontend (Next.js 15)
- Supabase SSR (`middleware.ts`); `/clinics`, `/clinics/new`, `/clinics/[clinicId]/patients`,
  `/clinics/[clinicId]/voice`, `/clinics/[clinicId]/documents`.
- `/admin` é o painel do **dono da plataforma** (invisível para clientes) — não é gestão
  de equipe da clínica.
- TCLE e orçamentos são gerados em tela e revisados pelo profissional antes de salvar;
  download somente por proxy autenticado e auditado — **nunca URL assinada pública**
  e nunca acesso direto ao Storage.
- Identidade visual: clinical-tech futurista e premium, nunca template genérico de "IA".
- Modelo 3D final: rosto anatômico real licenciado (`face_anatomy.glb`) com morph targets,
  nunca placeholder abstrato.

## Fora dos pilares (decisões registradas, não reabrir sem autorização)
- Sem prescrições pós-procedimento automáticas (não construídas).
- Sem cobrança automática ainda: ativação manual de assinatura pelo admin da plataforma;
  Pix/Stripe/Asaas entram estendendo Pilares 1–2 quando houver vendas.
- Sem SQL pendente antes do deploy demo: banco já está aplicado e verificado ao vivo.
