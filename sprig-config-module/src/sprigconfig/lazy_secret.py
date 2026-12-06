"""
SprigConfig LazySecret - secure secret wrapper with pluggable master-key providers.

Secrets stay encrypted (``ENC(...)``) until explicitly revealed. Plaintext is
never cached on the ``LazySecret``: every reveal decrypts again, and the
preferred API, ``reveal()``, hands out a ``SecretBuffer`` that is overwritten
when the ``with`` block ends. The master key is fetched from a ``KeyProvider``
for each decryption and wiped afterwards; it is not kept in a module global
unless the deprecated ``set_global_key()`` is used.

All of this is best effort: see ``secure_memory`` for what Python cannot erase.
"""

import os
import threading
import warnings
from contextlib import contextmanager
from typing import Callable, Generator, Optional, Union

from cryptography.fernet import Fernet, InvalidToken

from .exceptions import ConfigLoadError
from .key_providers import (
    CallableKeyProvider,
    CallableSecretDecryptor,
    EnvKeyProvider,
    KeyProvider,
    SecretDecryptor,
)
from .secure_memory import SecretBuffer, wipe, wipe_bytes

_GLOBAL_KEY: Optional[str] = None  # deprecated, see set_global_key()
_KEY_PROVIDER: Optional[KeyProvider] = None
_DECRYPTOR: Optional[SecretDecryptor] = None
_ENV_PROVIDER = EnvKeyProvider()
_state = threading.local()
_provider_lock = threading.RLock()
_env_fallback_warned = False


def set_global_key(key: str) -> None:
    """
    DEPRECATED. Keeps the key in an immutable ``str`` for the process lifetime.
    Prefer ``set_key_provider()`` (e.g. ``KeyringKeyProvider``).
    """
    global _GLOBAL_KEY
    warnings.warn(
        "set_global_key() keeps the master key in memory for the process lifetime; "
        "use set_key_provider() instead",
        DeprecationWarning,
        stacklevel=2,
    )
    if not key:
        raise ConfigLoadError("Cannot set empty Fernet key")
    try:
        Fernet(key)
    except Exception:
        raise ConfigLoadError("Invalid Fernet key format") from None
    with _provider_lock:
        _GLOBAL_KEY = key


def get_global_key() -> Optional[str]:
    """DEPRECATED: return the process-global key (for diagnostics only)."""
    warnings.warn(
        "get_global_key() exposes the master key; use a provider instead",
        DeprecationWarning,
        stacklevel=2,
    )
    with _provider_lock:
        return _GLOBAL_KEY


def clear_global_key() -> None:
    """Forget the deprecated global key."""
    global _GLOBAL_KEY
    with _provider_lock:
        _GLOBAL_KEY = None


def set_key_provider(provider: Union[KeyProvider, Callable[[], Optional[str]]]) -> None:
    """
    Register the master-key source. Accepts a ``KeyProvider`` or, for
    compatibility, a callable returning the key (``str``/``bytes``) or None.
    The key is fetched for each decryption and wiped afterwards.
    """
    global _KEY_PROVIDER
    with _provider_lock:
        if isinstance(provider, KeyProvider):
            replacement = provider
        elif callable(provider):
            replacement = CallableKeyProvider(provider)
        else:
            raise ConfigLoadError("Key provider must be a KeyProvider or callable")
        previous, _KEY_PROVIDER = _KEY_PROVIDER, replacement
        if previous is not None and previous is not replacement:
            try:
                previous.close()
            except Exception:
                raise ConfigLoadError("Previous key provider could not close") from None


def set_secret_decryptor(
    decryptor: Union[SecretDecryptor, Callable[[str], object]],
) -> None:
    """
    Register a decryptor that can keep the master key outside this process.

    A configured decryptor is preferred over key providers unless a
    ``LazySecret`` has an explicit compatibility key.
    """
    global _DECRYPTOR
    with _provider_lock:
        if isinstance(decryptor, SecretDecryptor):
            replacement = decryptor
        elif callable(decryptor):
            replacement = CallableSecretDecryptor(decryptor)
        else:
            raise ConfigLoadError(
                "Secret decryptor must be a SecretDecryptor or callable"
            )
        previous, _DECRYPTOR = _DECRYPTOR, replacement
        if previous is not None and previous is not replacement:
            try:
                previous.close()
            except Exception:
                raise ConfigLoadError(
                    "Previous secret decryptor could not close"
                ) from None


def clear_secret_decryptor() -> None:
    """Unregister the decryptor and release its resources."""
    global _DECRYPTOR
    with _provider_lock:
        decryptor, _DECRYPTOR = _DECRYPTOR, None
        if decryptor is not None:
            try:
                decryptor.close()
            except Exception:
                raise ConfigLoadError("Secret decryptor could not close") from None


def clear_key_provider() -> None:
    """Unregister the key provider and let it wipe anything it retains."""
    global _KEY_PROVIDER
    with _provider_lock:
        provider, _KEY_PROVIDER = _KEY_PROVIDER, None
        if provider is not None:
            try:
                provider.close()
            except Exception:
                raise ConfigLoadError("Key provider could not close") from None


def ensure_key_from_env() -> None:
    """DEPRECATED. The environment is now the default key source; no call is needed."""
    global _GLOBAL_KEY
    warnings.warn(
        "ensure_key_from_env() is deprecated; APP_SECRET_KEY is read on demand",
        DeprecationWarning,
        stacklevel=2,
    )
    with _provider_lock:
        if not _GLOBAL_KEY:
            key = os.getenv("APP_SECRET_KEY")
            if key:
                try:
                    Fernet(key)
                except Exception:
                    raise ConfigLoadError("Invalid Fernet key format") from None
                _GLOBAL_KEY = key


def _resolve_key(explicit_key: Union[str, bytes, bytearray, None] = None) -> bytearray:
    """
    Return the master key in a fresh ``bytearray`` that the caller must wipe.

    Priority for key-based decryption: explicit key, deprecated global key,
    registered provider, ``APP_SECRET_KEY``. Guards against recursive
    resolution in the same thread.
    """
    if getattr(_state, "resolving", False):
        raise ConfigLoadError("Recursive key resolution detected")
    _state.resolving = True
    try:
        if explicit_key is not None:
            if isinstance(explicit_key, str):
                explicit_key = explicit_key.encode()
            if not isinstance(explicit_key, (bytes, bytearray)):
                raise ConfigLoadError("Invalid Fernet key format")
            if not explicit_key:
                raise ConfigLoadError("Invalid Fernet key format")
            return bytearray(explicit_key)
        with _provider_lock:
            global_key = _GLOBAL_KEY
            provider = _KEY_PROVIDER
            if global_key:
                return bytearray(global_key.encode())
            if provider is not None:
                try:
                    key = provider.get_key()
                except Exception:
                    raise ConfigLoadError("Secret key provider failed") from None
                if key is not None:
                    if not isinstance(key, bytearray):
                        raise ConfigLoadError(
                            "Secret key provider returned an invalid key"
                        )
                    if not key:
                        raise ConfigLoadError(
                            "Secret key provider returned an empty key"
                        )
                    return key
        global _env_fallback_warned
        if not _env_fallback_warned:
            warnings.warn(
                "Implicit APP_SECRET_KEY fallback is deprecated; configure a "
                "KeyProvider or SecretDecryptor",
                DeprecationWarning,
                stacklevel=3,
            )
            _env_fallback_warned = True
        key = _ENV_PROVIDER.get_key()
        if key:
            return key
        raise ConfigLoadError("No key provided to LazySecret.")
    finally:
        _state.resolving = False


def _wipe_fernet(fernet: Fernet) -> None:
    for name in ("_signing_key", "_encryption_key"):
        wipe_bytes(getattr(fernet, name, None))


class LazySecret:
    """
    Represents a value encrypted with ENC(...).

    Preferred use::

        with secret.reveal() as buf:      # SecretBuffer, wiped on exit
            connect(buf.view())

    ``get()`` and ``str()`` still return an immutable ``str`` that cannot be
    wiped; they are deprecated. Nothing is cached between calls.
    """

    __slots__ = ("_encrypted_value", "_key")

    def __init__(self, enc_value: str, key: Union[str, bytes, bytearray, None] = None):
        if isinstance(enc_value, str) and enc_value.startswith("ENC(") and enc_value.endswith(")"):
            self._encrypted_value = enc_value[4:-1]
        else:
            self._encrypted_value = enc_value
        if key is None:
            self._key = None
        else:
            self._key = bytearray(key.encode() if isinstance(key, str) else key)

    def _decrypt_buffer(self) -> SecretBuffer:
        """Decrypt into a new SecretBuffer. The master key is wiped before returning."""
        with _provider_lock:
            decryptor = _DECRYPTOR
            if self._key is None and decryptor is not None:
                try:
                    buffer = decryptor.decrypt(self._encrypted_value)
                except Exception:
                    raise ConfigLoadError("Secret decryptor failed") from None
            else:
                buffer = None
        if buffer is not None:
            if not isinstance(buffer, SecretBuffer):
                raise ConfigLoadError(
                    "Secret decryptor returned an invalid buffer"
                )
            return buffer

        key = _resolve_key(self._key)
        fernet = None
        plain = None
        try:
            try:
                fernet = Fernet(key)
            except Exception:
                raise ConfigLoadError("Invalid Fernet key format") from None
            try:
                plain = fernet.decrypt(self._encrypted_value.encode())
            except InvalidToken:
                raise ConfigLoadError("Invalid Fernet key or ciphertext") from None
            buffer = SecretBuffer(bytearray(plain))
            return buffer
        finally:
            wipe_bytes(plain)
            if fernet is not None:
                _wipe_fernet(fernet)
            wipe(key)

    @contextmanager
    def reveal(self) -> Generator[SecretBuffer, None, None]:
        """Decrypt into a ``SecretBuffer`` that is overwritten when the block exits."""
        buffer = self._decrypt_buffer()
        try:
            yield buffer
        finally:
            buffer.wipe()

    def _reveal_str(self) -> str:
        """Internal: decrypt to ``str`` without a deprecation warning."""
        with self.reveal() as buf:
            return buf.decode()

    def get(self) -> str:
        """DEPRECATED: returns an immutable ``str`` copy; prefer ``reveal()``."""
        warnings.warn(
            "LazySecret.get() returns an un-wipeable str; use 'with secret.reveal()'",
            DeprecationWarning,
            stacklevel=2,
        )
        return self._reveal_str()

    def __str__(self) -> str:
        warnings.warn(
            "str(LazySecret) returns an un-wipeable str; use 'with secret.reveal()'",
            DeprecationWarning,
            stacklevel=2,
        )
        return self._reveal_str()

    def __repr__(self) -> str:
        return "<LazySecret>"

    def zeroize(self) -> None:
        """Wipe the retained explicit key, if any. Plaintext is never retained."""
        if self._key is not None:
            wipe(self._key)
            self._key = None

    def __del__(self):
        try:
            self.zeroize()
        except Exception:  # pragma: no cover
            pass
