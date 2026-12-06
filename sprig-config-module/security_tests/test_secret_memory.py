"""Tests for best-effort secret memory hygiene and master-key providers.

These assert observable behaviour of this library's own buffers: the buffers it
hands out or fetches are overwritten after use, plaintext is not cached on
LazySecret, and providers enforce their access rules. They do NOT prove that no
copy of a secret exists elsewhere in the process (immutable str copies,
interpreter internals, swap, core dumps).
"""
import os
import pickle
import sys
import types
import warnings

import pytest
from cryptography.fernet import Fernet

from sprigconfig import ConfigLoadError
from sprigconfig import ConfigLoader
from sprigconfig import lazy_secret as ls
from sprigconfig.key_providers import (
    CallableSecretDecryptor,
    EnvKeyProvider,
    FileKeyProvider,
    KeyProvider,
    KeyringKeyProvider,
)
from sprigconfig.lazy_secret import LazySecret
from sprigconfig.secure_memory import SecretBuffer, wipe, wipe_bytes

PLAINTEXT = "synthetic-secret-value"


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    monkeypatch.delenv("APP_SECRET_KEY", raising=False)
    monkeypatch.setattr(ls, "_GLOBAL_KEY", None)
    monkeypatch.setattr(ls, "_KEY_PROVIDER", None)
    monkeypatch.setattr(ls, "_DECRYPTOR", None)
    monkeypatch.setattr(ls, "_env_fallback_warned", False)


@pytest.fixture
def key():
    return Fernet.generate_key()


@pytest.fixture
def secret(key):
    token = Fernet(key).encrypt(PLAINTEXT.encode()).decode()
    return LazySecret(f"ENC({token})")


class RecordingProvider(KeyProvider):
    def __init__(self, key):
        self.key = key
        self.issued = []

    def get_key(self):
        buf = bytearray(self.key)
        self.issued.append(buf)
        return buf


class InvalidProvider(KeyProvider):
    def __init__(self, value):
        self.value = value

    def get_key(self):
        return self.value


def test_reveal_buffer_is_wiped_after_block(secret, key):
    ls.set_key_provider(RecordingProvider(key))
    with secret.reveal() as buf:
        raw = buf._buf
        assert bytes(buf.view()) == PLAINTEXT.encode()
    assert set(raw) == {0}
    assert buf.wiped
    with pytest.raises(ValueError):
        buf.view()


def test_reveal_buffer_is_wiped_when_block_raises(secret, key):
    ls.set_key_provider(RecordingProvider(key))
    with pytest.raises(RuntimeError):
        with secret.reveal() as buf:
            raw = buf._buf
            raise RuntimeError("boom")
    assert set(raw) == {0}


def test_master_key_buffer_is_wiped_after_each_decrypt(secret, key):
    provider = RecordingProvider(key)
    ls.set_key_provider(provider)
    with secret.reveal():
        pass
    with secret.reveal():
        pass
    assert len(provider.issued) == 2
    for issued in provider.issued:
        assert set(issued) == {0}


def test_master_key_buffer_is_wiped_on_wrong_key(secret):
    provider = RecordingProvider(Fernet.generate_key())
    ls.set_key_provider(provider)
    with pytest.raises(ConfigLoadError):
        with secret.reveal():
            pass
    assert set(provider.issued[0]) == {0}


@pytest.mark.parametrize("value", [b"immutable", bytearray(), "text"])
def test_invalid_provider_values_are_rejected(secret, value):
    ls.set_key_provider(InvalidProvider(value))
    with pytest.raises(ConfigLoadError):
        with secret.reveal():
            pass


def test_provider_failures_are_sanitized(secret):
    class FailingProvider(KeyProvider):
        def get_key(self):
            raise ConfigLoadError("provider-secret-value")

    ls.set_key_provider(FailingProvider())
    with pytest.raises(ConfigLoadError) as error:
        with secret.reveal():
            pass
    assert "provider-secret-value" not in str(error.value)


def test_plaintext_is_not_cached_and_key_is_refetched(secret, key):
    provider = RecordingProvider(key)
    ls.set_key_provider(provider)
    assert not hasattr(secret, "_decrypted_value")
    assert not hasattr(secret, "__dict__")
    with secret.reveal():
        pass
    with secret.reveal():
        pass
    assert len(provider.issued) == 2


def test_explicit_key_copy_is_wiped_by_zeroize(key):
    token = Fernet(key).encrypt(b"x-secret").decode()
    explicit = LazySecret(f"ENC({token})", key=key)
    held = explicit._key
    assert bytes(held) == key
    explicit.zeroize()
    assert set(held) == {0}
    assert explicit._key is None


def test_error_messages_do_not_contain_key_or_ciphertext(key):
    token = Fernet(Fernet.generate_key()).encrypt(b"x").decode()
    ls.set_key_provider(RecordingProvider(key))
    with pytest.raises(ConfigLoadError) as error:
        LazySecret(f"ENC({token})")._reveal_str()
    assert key.decode() not in str(error.value)
    assert token not in str(error.value)
    ls.set_key_provider(RecordingProvider(b"not-a-valid-key"))
    with pytest.raises(ConfigLoadError) as error:
        LazySecret(f"ENC({token})")._reveal_str()
    assert "not-a-valid-key" not in str(error.value)


def test_get_and_str_still_work_but_warn(secret, key):
    ls.set_key_provider(RecordingProvider(key))
    with pytest.warns(DeprecationWarning):
        assert secret.get() == PLAINTEXT
    with pytest.warns(DeprecationWarning):
        assert str(secret) == PLAINTEXT


def test_set_global_key_and_ensure_key_from_env_warn(key, monkeypatch):
    with pytest.warns(DeprecationWarning):
        ls.set_global_key(key.decode())
    monkeypatch.setattr(ls, "_GLOBAL_KEY", None)
    monkeypatch.setenv("APP_SECRET_KEY", key.decode())
    with pytest.warns(DeprecationWarning):
        ls.ensure_key_from_env()


def test_legacy_callable_provider_still_works(secret, key):
    ls.set_key_provider(lambda: key.decode())
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert secret._reveal_str() == PLAINTEXT


def test_external_decryptor_is_used_without_exposing_a_key(secret):
    seen = []

    def decrypt(ciphertext):
        seen.append(ciphertext)
        return PLAINTEXT.encode()

    ls.set_secret_decryptor(decrypt)
    with secret.reveal() as buffer:
        assert bytes(buffer.view()) == PLAINTEXT.encode()
    assert seen
    assert secret._key is None


def test_external_decryptor_precedes_key_provider(secret, key):
    provider = RecordingProvider(Fernet.generate_key())
    ls.set_key_provider(provider)
    ls.set_secret_decryptor(lambda ciphertext: PLAINTEXT.encode())
    assert secret._reveal_str() == PLAINTEXT
    assert not provider.issued


def test_external_decryptor_failures_are_sanitized(secret):
    ls.set_secret_decryptor(
        lambda ciphertext: (_ for _ in ()).throw(
            ConfigLoadError("decrypted-value-must-not-leak")
        )
    )
    with pytest.raises(ConfigLoadError) as error:
        with secret.reveal():
            pass
    assert "decrypted-value-must-not-leak" not in str(error.value)


def test_callable_secret_decryptor_returns_wipeable_buffer():
    decryptor = CallableSecretDecryptor(lambda ciphertext: PLAINTEXT)
    buffer = decryptor.decrypt("synthetic-ciphertext")
    assert isinstance(buffer, SecretBuffer)
    assert bytes(buffer.view()) == PLAINTEXT.encode()
    buffer.wipe()


def test_env_default_source_works_without_registration(secret, key, monkeypatch):
    monkeypatch.setenv("APP_SECRET_KEY", key.decode())
    assert secret._reveal_str() == PLAINTEXT


def test_config_loader_does_not_retain_environment_key(
    tmp_path, key, monkeypatch
):
    token = Fernet(key).encrypt(PLAINTEXT.encode()).decode()
    (tmp_path / "application.yaml").write_text(
        f"secret: ENC({token})\n"
    )
    monkeypatch.setenv("APP_SECRET_KEY", key.decode())

    loaded = ConfigLoader(tmp_path, "test").load()
    secret = loaded["secret"]

    assert isinstance(secret, LazySecret)
    assert secret._key is None
    with secret.reveal() as buffer:
        assert bytes(buffer.view()) == PLAINTEXT.encode()


def test_configured_provider_is_not_overridden_by_environment(
    tmp_path, key, monkeypatch
):
    provider_key = key
    environment_key = Fernet.generate_key()
    token = Fernet(provider_key).encrypt(PLAINTEXT.encode()).decode()
    (tmp_path / "application.yaml").write_text(
        f"secret: ENC({token})\n"
    )
    monkeypatch.setenv("APP_SECRET_KEY", environment_key.decode())
    provider = RecordingProvider(provider_key)
    ls.set_key_provider(provider)

    loaded = ConfigLoader(tmp_path, "test").load()
    with loaded["secret"].reveal() as buffer:
        assert bytes(buffer.view()) == PLAINTEXT.encode()
    assert provider.issued


def test_missing_key_raises(secret):
    with pytest.raises(ConfigLoadError):
        secret._reveal_str()


def test_clear_key_provider_closes_it(key, monkeypatch):
    provider = EnvKeyProvider("SPRIG_TEST_KEY_X", scrub=True)
    monkeypatch.setenv("SPRIG_TEST_KEY_X", key.decode())
    ls.set_key_provider(provider)
    assert provider.get_key() is not None
    held = provider._held
    ls.clear_key_provider()
    assert set(held) == {0}
    assert ls._KEY_PROVIDER is None


# ------------------------------------------------------------------ buffers

def test_secret_buffer_hides_contents():
    buf = SecretBuffer(bytearray(b"topsecret"))
    assert "topsecret" not in repr(buf)
    assert "topsecret" not in str(buf)
    assert "topsecret" not in f"{buf}"
    assert "topsecret" not in "%s" % buf
    with pytest.raises(TypeError):
        pickle.dumps(buf)
    with pytest.raises(TypeError):
        hash(buf)
    assert buf == b"topsecret"
    assert buf != b"other"
    buf.wipe()
    assert not buf
    assert buf != b"topsecret"


def test_wipe_helpers():
    ba = bytearray(b"abcdef")
    wipe(ba)
    assert set(ba) == {0}
    wipe(None)
    b = bytes(bytearray(b"abcdefghij"))
    wipe_bytes(b)
    assert set(b) == {0}
    wipe_bytes(b"")  # singleton must be left alone
    wipe_bytes("not bytes")


# ---------------------------------------------------------------- providers

def test_env_provider_scrubs_environment(key, monkeypatch):
    monkeypatch.setenv("SPRIG_TEST_KEY_X", key.decode())
    provider = EnvKeyProvider("SPRIG_TEST_KEY_X", scrub=True)
    first = provider.get_key()
    assert bytes(first) == key
    assert "SPRIG_TEST_KEY_X" not in os.environ
    wipe(first)
    assert bytes(provider.get_key()) == key  # held copy unaffected by caller wipe
    provider.close()
    assert provider.get_key() is None


def test_env_provider_without_scrub_leaves_environment(key, monkeypatch):
    monkeypatch.setenv("SPRIG_TEST_KEY_X", key.decode())
    provider = EnvKeyProvider("SPRIG_TEST_KEY_X")
    assert bytes(provider.get_key()) == key
    assert os.environ["SPRIG_TEST_KEY_X"] == key.decode()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
class TestFileProvider:
    def test_reads_owner_only_file_and_strips_newline(self, tmp_path, key):
        path = tmp_path / "key"
        path.write_bytes(key + b"\n")
        path.chmod(0o600)
        assert bytes(FileKeyProvider(path).get_key()) == key

    @pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o666])
    def test_rejects_open_permissions(self, tmp_path, key, mode):
        path = tmp_path / "key"
        path.write_bytes(key)
        path.chmod(mode)
        with pytest.raises(ConfigLoadError) as error:
            FileKeyProvider(path).get_key()
        assert key.decode() not in str(error.value)

    def test_rejects_symlink(self, tmp_path, key):
        real = tmp_path / "real"
        real.write_bytes(key)
        real.chmod(0o600)
        link = tmp_path / "link"
        link.symlink_to(real)
        with pytest.raises(ConfigLoadError):
            FileKeyProvider(link).get_key()

    def test_missing_file_returns_none(self, tmp_path):
        assert FileKeyProvider(tmp_path / "nope").get_key() is None

    def test_rejects_directory(self, tmp_path):
        tmp_path.chmod(0o700)
        with pytest.raises(ConfigLoadError):
            FileKeyProvider(tmp_path).get_key()

    def test_end_to_end(self, tmp_path, key, secret):
        path = tmp_path / "key"
        path.write_bytes(key)
        path.chmod(0o600)
        ls.set_key_provider(FileKeyProvider(path))
        assert secret._reveal_str() == PLAINTEXT


def test_keyring_provider_uses_keyring(monkeypatch, key, secret):
    calls = []
    fake = types.ModuleType("keyring")
    fake.get_password = lambda service, user: calls.append((service, user)) or key.decode()
    monkeypatch.setitem(sys.modules, "keyring", fake)
    ls.set_key_provider(KeyringKeyProvider("svc", "user"))
    assert secret._reveal_str() == PLAINTEXT
    assert calls == [("svc", "user")]


def test_keyring_provider_missing_package(monkeypatch):
    monkeypatch.setitem(sys.modules, "keyring", None)
    with pytest.raises(ConfigLoadError, match="keyring"):
        KeyringKeyProvider().get_key()


def test_keyring_backend_errors_are_not_echoed(monkeypatch):
    fake = types.ModuleType("keyring")

    def boom(service, user):
        raise RuntimeError("backend leaked-value")

    fake.get_password = boom
    monkeypatch.setitem(sys.modules, "keyring", fake)
    with pytest.raises(ConfigLoadError) as error:
        KeyringKeyProvider().get_key()
    assert "leaked-value" not in str(error.value)
