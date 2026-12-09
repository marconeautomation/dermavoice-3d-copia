-- ============================================================================
-- DermaVoice 3D/4D — Parte 1
-- Arquivo: backend/sql/003_seed_example.sql
-- Prompt: PROMPT-1-MELHORADO.md v1.5 (5ª revisão, 05/12/2026)
--
-- Seed de exemplo: SÓ protocolos globais (clinic_id NULL) + chunks.
-- - embedding fica NULL aqui por desenho: rode
--   python backend/scripts/embed_seed.py (Gemini gemini-embedding-001)
--   para gerar os embeddings. Sem esse passo, match_clinical_protocols
--   retorna vazio — marcar o teste do RAG como "não verificado", não
--   como "passou".
-- - Idempotente: UUIDs fixos + ON CONFLICT DO NOTHING (pode rodar
--   mais de uma vez sem duplicar).
-- - NUNCA inventar UUIDs de auth.users: clinic_members.user_id
--   referencia auth.users(id) e o INSERT falha. Este seed NÃO insere
--   clinic_members nem patients com usuários falsos.
--
-- Clínicas, membros e pacientes de exemplo SÓ com UUIDs reais de
-- usuários criados no Auth — ver o bloco COMENTADO no fim do arquivo
-- (marcador SUBSTITUIR_PELO_UUID_REAL). Nenhum INSERT ativo abaixo
-- depende de usuário.
-- ============================================================================

-- ----------------------------------------------------------------------------
-- Protocolo global 1 — Profilaxia e aplicação tópica de flúor (odonto)
-- ----------------------------------------------------------------------------
insert into public.clinical_protocols (id, clinic_id, title, area, source_ref, content)
values (
  '50000000-0000-4000-8000-000000000001',
  null,
  'Profilaxia e aplicação tópica de flúor',
  'odonto',
  'Protocolo clínico de referência — profilaxia oral',
  'Protocolo de profilaxia oral e aplicação tópica de flúor: avaliação inicial da saúde gengival, remoção de placa e cálculo, polimento coronário e aplicação de flúor tópico conforme o risco de cárie do paciente. Registrar no odontograma as faces tratadas e orientar o paciente sobre higiene oral e retorno periódico.'
)
on conflict (id) do nothing;

insert into public.protocol_chunks (id, protocol_id, clinic_id, chunk_index, content, embedding)
values
  (
    '50000000-0000-4000-8000-000000000011',
    '50000000-0000-4000-8000-000000000001',
    null,
    0,
    'Profilaxia oral: iniciar com avaliação da saúde gengival e do índice de placa. Realizar remoção de placa bacteriana e cálculo supragengival com ultrassom e curetas, seguida de polimento coronário com pasta profilática. Em pacientes com sangramento gengival, registrar o índice de sangramento e orientar escovação com técnica adequada e uso de fio dental. O procedimento deve ser registrado no odontograma, com as faces tratadas e eventuais achados como retração gengival ou lesões de mucosa.',
    null
  ),
  (
    '50000000-0000-4000-8000-000000000012',
    '50000000-0000-4000-8000-000000000001',
    null,
    1,
    'Aplicação tópica de flúor: indicada conforme o risco de cárie do paciente — alto risco, aparelho ortodôntico, xerostomia ou histórico de lesões cariosas. Aplicar verniz fluoretado nas superfícies dentárias após a profilaxia, com o campo seco e isolado. Orientar o paciente a não comer, beber ou escovar os dentes por pelo menos 30 minutos após a aplicação. Registrar no prontuário o produto utilizado, a concentração e a data, e agendar o retorno periódico conforme o risco individual.',
    null
  )
on conflict (protocol_id, chunk_index) do nothing;

-- ----------------------------------------------------------------------------
-- Protocolo global 2 — Preenchimento labial com ácido hialurônico (hof)
-- ----------------------------------------------------------------------------
insert into public.clinical_protocols (id, clinic_id, title, area, source_ref, content)
values (
  '50000000-0000-4000-8000-000000000002',
  null,
  'Preenchimento labial com ácido hialurônico — protocolo de segurança',
  'hof',
  'Protocolo clínico de referência — harmonização orofacial',
  'Protocolo de segurança para preenchimento labial com ácido hialurônico: anamnese completa, avaliação da anatomia labial e das proporções faciais, registro fotográfico e consentimento informado (TCLE) antes do procedimento. Técnica asséptica, mapeamento vascular e acompanhamento pós-procedimento com orientações claras ao paciente.'
)
on conflict (id) do nothing;

insert into public.protocol_chunks (id, protocol_id, clinic_id, chunk_index, content, embedding)
values
  (
    '50000000-0000-4000-8000-000000000021',
    '50000000-0000-4000-8000-000000000002',
    null,
    0,
    'Preenchimento labial: iniciar com anamnese completa — alergias, uso de anticoagulantes, herpes labial prévia, gestação e expectativas do paciente. Avaliar a anatomia labial, a simetria, o contorno do arco do cupido e as proporções com o restante da face. Registrar fotografias padronizadas (frontal, perfil e três-quartos) e obter o consentimento informado (TCLE) assinado antes de qualquer intervenção. Definir o plano de volume por região e o produto a ser utilizado.',
    null
  ),
  (
    '50000000-0000-4000-8000-000000000022',
    '50000000-0000-4000-8000-000000000002',
    null,
    1,
    'Segurança no preenchimento labial: utilizar técnica asséptica rigorosa e conhecer o mapeamento vascular da região — a artéria labial superior e inferior e suas variações anatômicas — para reduzir o risco de oclusão vascular. Aspirar antes de cada injeção, injetar volumes pequenos por ponto e observar sinais de branqueamento ou dor desproporcional. Manter hialuronidase disponível na clínica para manejo imediato de intercorrência vascular. No pós-procedimento, orientar o paciente sobre edema esperado, compressas frias e sinais de alerta que exigem retorno imediato.',
    null
  )
on conflict (protocol_id, chunk_index) do nothing;

-- ============================================================================
-- EXEMPLOS COMENTADOS — NÃO DESCOMENTAR SEM SUBSTITUIR OS UUIDs
-- ----------------------------------------------------------------------------
-- Clínicas, membros e pacientes de exemplo SÓ entram com UUIDs REAIS de
-- usuários criados no Supabase Auth (Dashboard > Authentication > Users).
-- SUBSTITUIR_PELO_UUID_REAL em todos os placeholders abaixo. Um UUID
-- inventado falha no FK clinic_members.user_id -> auth.users(id).
--
-- -- Clínica de exemplo:
-- -- insert into public.clinics (id, name, cnpj, cro_responsavel, specialty_mode)
-- -- values ('60000000-0000-4000-8000-000000000001', 'Clínica Exemplo', '12345678000199', 'CRO-SP 12345', 'both');
--
-- -- Criador da clínica vira owner (bootstrap da v1.3):
-- -- insert into public.clinic_members (clinic_id, user_id, role)
-- -- values ('60000000-0000-4000-8000-000000000001', 'SUBSTITUIR_PELO_UUID_REAL', 'owner');
--
-- -- Paciente de exemplo (cpf_hash via backend hash_cpf() com CPF_HMAC_KEY;
-- -- NUNCA inserir CPF em texto claro nem hash calculado à mão no seed):
-- -- insert into public.patients (clinic_id, full_name, cpf_hash, cpf_hash_version, birth_date, lgpd_consent_at)
-- -- values ('60000000-0000-4000-8000-000000000001', 'Paciente Exemplo', 'SUBSTITUIR_PELO_HASH_HMAC', 1, '1990-01-01', now());
-- ============================================================================
