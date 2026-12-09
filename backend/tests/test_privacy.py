"""DermaVoice 3D/4D — Parte 1: testes de utils/privacy.py (hash_cpf).

Os testes setam CPF_HMAC_KEY de teste (32+ caracteres) via monkeypatch
ANTES de chamar hash_cpf() — NÃO dependem do .env real (que tem a chave
de produção/dev e nunca deve ser usada em testes).
"""

from __future__ import annotations

import pytest

from utils.privacy import hash_cpf

TEST_KEY = "chave-de-teste-com-32-caracteres!"  # 33 caracteres
TEST_KEY_2 = "outra-chave-de-teste-32-chars!!"  # 32 caracteres


@pytest.fixture(autouse=True)
def _test_hmac_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CPF_HMAC_KEY", TEST_KEY)
    monkeypatch.setenv("CPF_HMAC_KEY_VERSION", "1")


def test_same_cpf_same_hash() -> None:
    """Mesmo CPF gera o mesmo hash (determinístico)."""
    digest_1, version_1 = hash_cpf("52998224725")
    digest_2, version_2 = hash_cpf("52998224725")
    assert digest_1 == digest_2
    assert version_1 == version_2 == 1


def test_masked_cpf_same_hash_as_digits() -> None:
    """CPF com máscara gera o mesmo hash que só dígitos."""
    digest_masked, _ = hash_cpf("529.982.247-25")
    digest_digits, _ = hash_cpf("52998224725")
    assert digest_masked == digest_digits


def test_different_cpf_different_hash() -> None:
    """CPFs diferentes geram hashes diferentes."""
    digest_1, _ = hash_cpf("52998224725")
    digest_2, _ = hash_cpf("98765432100")
    assert digest_1 != digest_2


def test_version_parameter_is_returned() -> None:
    """A versão informada é registrada junto com o hash."""
    _, version = hash_cpf("52998224725", version=2)
    assert version == 2


def test_missing_key_raises_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sem CPF_HMAC_KEY, hash_cpf() falha com erro claro (só na chamada)."""
    monkeypatch.delenv("CPF_HMAC_KEY", raising=False)
    with pytest.raises(ValueError, match="CPF_HMAC_KEY"):
        hash_cpf("52998224725")


def test_short_key_raises_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Chave com menos de 32 caracteres é recusada."""
    monkeypatch.setenv("CPF_HMAC_KEY", "curta-demais")
    with pytest.raises(ValueError, match="32"):
        hash_cpf("52998224725")


def test_invalid_cpf_length_raises() -> None:
    """CPF vazio, curto ou longo não gera hash válido (gargalo corrigido)."""
    for bad_cpf in ("", "123", "1234567890", "123456789012", "abc"):
        with pytest.raises(ValueError, match="11 dígitos"):
            hash_cpf(bad_cpf)


def test_repeated_digits_cpf_raises() -> None:
    """CPF com dígitos repetidos (000..., 111...) é recusado."""
    with pytest.raises(ValueError, match="repetidos"):
        hash_cpf("11111111111")


def test_invalid_check_digits_raises() -> None:
    """M1 (revisão cirúrgica 05/12/2026): CPF com 11 dígitos mas
    dígitos verificadores errados é recusado — antes, gerava um hash
    "válido" e poluía patients.cpf_hash."""
    # 52998224725 é válido; trocar o último dígito quebra o 2º dígito.
    with pytest.raises(ValueError, match="dígitos verificadores"):
        hash_cpf("52998224726")
    # 12345678900 tem formato ok (11 dígitos, não repetidos), mas o
    # 2º dígito verificador não confere (deveria ser 9, é 0).
    with pytest.raises(ValueError, match="dígitos verificadores"):
        hash_cpf("12345678900")
