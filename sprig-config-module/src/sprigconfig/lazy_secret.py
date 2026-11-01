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

import base64
import os
import threading
import warnings
from contextlib import contextmanager
from typing import Callable, Iterator, Optional, Union

from cryptography.fernet import Fernet, InvalidToken

from .exceptions import ConfigLoadError
from .key_providers import CallableKeyProvider, EnvKeyProvider, KeyProvider
from .secure_memory import SecretBuffer, wipe, wipe_bytes

_GLOBAL_KEY: Optional[str] = None  # deprecated, see set_global_key()
_KEY_PROVIDER: Optional[KeyProvider] = None
_ENV_PROVIDER = EnvKeyProvider()
_state = threading.local()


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
    _GLOBAL_KEY = key


def get_global_key() -> Optional[str]:
    """Return the deprecated global key (for diagnostics only)."""
    return _GLOBAL_KEY


def clear_global_key() -> None:
    """Forget the deprecated global key."""
    global _GLOBAL_KEY
    _GLOBAL_KEY = None


def set_key_provider(provider: Union[KeyProvider, Callable[[], Optional[str]]]) -> None:
    """
    Register the master-key source. Accepts a ``KeyProvider`` or, for
    compatibility, a callable returning the key (``str``/``bytes``) or None.
    The key is fetched for each decryption and wiped afterwards.
    """
    global _KEY_PROVIDER
    if isinstance(provider, KeyProvider):
        _KEY_PROVIDER = provider
    elif callable(provider):
        _KEY_PROVIDER = CallableKeyProvider(provider)
    else:
        raise ConfigLoadError("Key provider must be a KeyProvider or callable")


def clear_key_provider() -> None:
    """Unregister the key provider and let it wipe anything it retains."""
    global _KEY_PROVIDER
    provider, _KEY_PROVIDER = _KEY_PROVIDER, None
    if provider is not None:
        provider.close()


def ensure_key_from_env() -> None:
    """DEPRECATED. The environment is now the default key source; no call is needed."""
    global _GLOBAL_KEY
    warnings.warn(
        "ensure_key_from_env() is deprecated; APP_SECRET_KEY is read on demand",
        DeprecationWarning,
        stacklevel=2,
    )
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

    Priority: explicit key, deprecated global key, registered provider,
    ``APP_SECRET_KEY``. Guards against recursive resolution in the same thread.
    """
    if getattr(_state, "resolving", False):
        raise ConfigLoadError("Recursive key resolution detected")
    _state.resolving = True
    try:
        if explicit_key:
            return bytearray(explicit_key.encode() if isinstance(explicit_key, str) else explicit_key)
        if _GLOBAL_KEY:
            return bytearray(_GLOBAL_KEY.encode())
        if _KEY_PROVIDER is not None:
            key = _KEY_PROVIDER.get_key()
            if key:
                return key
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
            connect(password=buf.view())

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
        key = _resolve_key(self._key)
        fernet = None
        try:
            try:
                fernet = Fernet(base64.urlsafe_b64encode(base64.urlsafe_b64decode(key)))
            except Exception:
                raise ConfigLoadError("Invalid Fernet key format") from None
            try:
                plain = fernet.decrypt(self._encrypted_value.encode())
            except InvalidToken:
                raise ConfigLoadError("Invalid Fernet key or ciphertext") from None
            buffer = SecretBuffer(bytearray(plain))
            wipe_bytes(plain)
            return buffer
        finally:
            if fernet is not None:
                _wipe_fernet(fernet)
            wipe(key)

    @contextmanager
    def reveal(self) -> Iterator[SecretBuffer]:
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
