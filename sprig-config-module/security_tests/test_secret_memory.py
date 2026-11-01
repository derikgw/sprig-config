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
from sprigconfig import lazy_secret as ls
from sprigconfig.key_providers import (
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


def test_env_default_source_works_without_registration(secret, key, monkeypatch):
    monkeypatch.setenv("APP_SECRET_KEY", key.decode())
    assert secret._reveal_str() == PLAINTEXT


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
