"""DermaVoice 3D/4D — Parte 1: privacidade / LGPD.

CPF nunca em texto claro: só HMAC-SHA256 com a chave secreta separada
CPF_HMAC_KEY, calculado no backend (service_role). O frontend NUNCA
envia CPF; a busca de paciente é sempre pelo UUID interno patients.id.

Gargalo 3 (v1.2): NÃO usar SHA-256 simples com salt — CPF tem só
1 bilhão de combinações e é quebrável por força bruta. Usar HMAC-SHA256
com chave secreta separada (mín. 32 bytes aleatórios, nunca commitada,
nunca igual a outras chaves). Rotação: incrementar CPF_HMAC_KEY_VERSION
e re-hashear em job (a versão registrada evita hashes órfãos).

Nunca logar CPF (nem com máscara) nestas funções.
"""

from __future__ import annotations

import hashlib
import hmac
import re

from config import get_settings

_MIN_KEY_BYTES = 32

_NON_DIGITS = re.compile(r"\D")


def _has_valid_check_digits(digits: str) -> bool:
    """Valida os dois dígitos verificadores do CPF (módulo 11).

    M1 (revisão cirúrgica 05/12/2026): antes, qualquer sequência de
    11 dígitos não-repetidos gerava um hash "válido" — inclusive CPFs
    com dígitos verificadores errados (ex.: 12345678900). CPF com
    dígito errado é erro de digitação e deve ser rejeitado na
    entrada, não hasheado.
    """
    for base in (9, 10):
        total = sum(int(digits[i]) * (base + 1 - i) for i in range(base))
        remainder = total % 11
        check = 0 if remainder < 2 else 11 - remainder
        if check != int(digits[base]):
            return False
    return True


def hash_cpf(cpf: str, version: int | None = None) -> tuple[str, int]:
    """Calcula o HMAC-SHA256 do CPF normalizado (só dígitos).

    Args:
        cpf: CPF com ou sem máscara (ex.: "529.982.247-25" ou "52998224725").
        version: versão da chave usada. Default: CPF_HMAC_KEY_VERSION (1).

    Returns:
        Tupla (cpf_hash_hex, version), pronta para gravar em
        patients.cpf_hash / patients.cpf_hash_version.

    Raises:
        ValueError: se CPF_HMAC_KEY estiver ausente ou tiver menos de
            32 caracteres, ou se o CPF não tiver 11 dígitos após a
            normalização (vazio, curto ou com dígitos repetidos), ou
            se os dígitos verificadores não conferem.
            Em dev, essa falha acontece só aqui (na chamada),
            não na importação/inicialização do app.
    """
    settings = get_settings()
    key = settings.cpf_hmac_key
    if not key:
        raise ValueError(
            "CPF_HMAC_KEY não definida. Defina uma chave aleatória com no "
            "mínimo 32 caracteres em backend/.env (nunca a commite)."
        )
    if len(key.encode("utf-8")) < _MIN_KEY_BYTES:
        raise ValueError(
            "CPF_HMAC_KEY deve ter no mínimo 32 caracteres."
        )
    digits = _NON_DIGITS.sub("", cpf)
    if len(digits) != 11:
        raise ValueError(
            "CPF inválido: esperado 11 dígitos após normalização "
            f"(recebido {len(digits)})."
        )
    if len(set(digits)) == 1:
        raise ValueError("CPF inválido: dígitos repetidos.")
    if not _has_valid_check_digits(digits):
        raise ValueError(
            "CPF inválido: dígitos verificadores não conferem."
        )
    digest = hmac.new(
        key.encode("utf-8"), digits.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return digest, version if version is not None else settings.cpf_hmac_key_version
