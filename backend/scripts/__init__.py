"""DermaVoice 3D/4D — scripts de ingestão/embedding/keep-alive (pacote).

Permite importar os scripts como pacote a partir de backend/
(ex.: `from scripts.gemini_embed import gemini_embed`), usado pelos
routers FastAPI. Os scripts continuam executáveis diretamente
(`python backend/scripts/<script>.py`); o keepalive.py é standalone
de propósito (o cron o executa direto) e o run_embed.py é helper
só do workspace (não vai no zip — M12).
"""
