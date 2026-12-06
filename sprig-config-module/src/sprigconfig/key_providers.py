"""
Master-key providers for SprigConfig.

A provider returns the Fernet master key as a *wipeable* ``bytearray``. The
caller (``LazySecret``) fetches the key for each decryption and overwrites it
immediately afterwards, so the key is not kept in a module global.

Shipped providers:

- ``EnvKeyProvider``     environment variable, optionally scrubbed from ``os.environ``
- ``FileKeyProvider``    key file; owner-only permissions enforced on POSIX
- ``KeyringKeyProvider`` OS keyring (optional ``keyring`` dependency)

Implement ``KeyProvider`` to integrate a KMS or vault.

Limits (Python): a provider backed by an immutable ``str`` source (environment,
keyring API) leaves a copy this library cannot erase. A keyring entry is
protected by the OS login/keychain, not by Python: any code running in the same
process or as the same user can ask for it. Python offers no in-process access
control between classes.
"""

from __future__ import annotations

import os
import stat
import threading
from abc import ABC, abstractmethod
from importlib import import_module
from pathlib import Path
from typing import Optional, Union

from .exceptions import ConfigLoadError
from .secure_memory import SecretBuffer, wipe


class KeyProvider(ABC):
    """Supplies the Fernet master key."""

    @abstractmethod
    def get_key(self) -> Optional[bytearray]:
        """
        Return the key in a fresh ``bytearray`` the caller may wipe, or ``None``
        if this provider has no key. Never return a shared buffer.
        """

    def close(self) -> None:
        """Release/wipe any key material the provider itself retains."""


class SecretDecryptor(ABC):
    """
    Decrypts ciphertext without exposing its master key to ``LazySecret``.

    Implementations may delegate to a KMS, HSM, or isolated helper process.
    They must return a fresh ``SecretBuffer`` owned by the caller and must not
    include secret material in raised exceptions.
    """

    @abstractmethod
    def decrypt(self, ciphertext: str) -> SecretBuffer:
        """Return the decrypted value in a fresh, wipeable buffer."""

    def close(self) -> None:
        """Release provider resources."""


def _strip(buf: bytearray) -> bytearray:
    while buf and buf[-1] in b" \t\r\n":
        buf[-1] = 0
        del buf[-1]
    while buf and buf[0] in b" \t\r\n":
        del buf[0]
    return buf


class EnvKeyProvider(KeyProvider):
    """
    Reads the key from an environment variable (default ``APP_SECRET_KEY``).

    With ``scrub=True`` the variable is removed from ``os.environ`` on first
    read and held in a private wipeable buffer until ``close()``; child
    processes started afterwards no longer inherit it.
    """

    def __init__(self, name: str = "APP_SECRET_KEY", *, scrub: bool = False):
        self._name = name
        self._scrub = scrub
        self._held: Optional[bytearray] = None
        self._lock = threading.Lock()

    def get_key(self) -> Optional[bytearray]:
        if not self._scrub:
            value = os.environ.get(self._name)
            return bytearray(value.encode()) if value else None
        with self._lock:
            if self._held is None:
                value = os.environ.pop(self._name, None)
                if not value:
                    return None
                self._held = bytearray(value.encode())
            return bytearray(self._held)

    def close(self) -> None:
        with self._lock:
            wipe(self._held)
            self._held = None


class FileKeyProvider(KeyProvider):
    """
    Reads the key from a file. On POSIX the file must be a regular file (not a
    symlink), owned by the current user, with no group/other permissions
    (e.g. ``chmod 600``). On other platforms the permission check is skipped.
    """

    def __init__(self, path: Union[str, Path]):
        self._path = Path(path)

    def get_key(self) -> Optional[bytearray]:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(self._path, flags)
        except FileNotFoundError:
            return None
        except OSError:
            raise ConfigLoadError("Unable to open key file") from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise ConfigLoadError("Key file must be a regular file")
            if os.name == "posix":
                if info.st_mode & 0o077:
                    raise ConfigLoadError(
                        "Key file permissions are too open; use owner-only access (chmod 600)"
                    )
                if info.st_uid != os.getuid():
                    raise ConfigLoadError("Key file must be owned by the current user")
            buf = bytearray(info.st_size)
            with os.fdopen(fd, "rb", buffering=0, closefd=False) as handle:
                read = handle.readinto(buf)
            del buf[read:]
            return _strip(buf) or None
        finally:
            os.close(fd)


class KeyringKeyProvider(KeyProvider):
    """
    Reads the key from the OS keyring (Keychain, Credential Locker, Secret
    Service/KWallet). Requires the optional ``keyring`` package
    (``pip install sprig-config[keyring]``).

    Store the key once, outside the application::

        python -m keyring set sprigconfig master-key
    """

    def __init__(self, service: str = "sprigconfig", username: str = "master-key"):
        self._service = service
        self._username = username

    def get_key(self) -> Optional[bytearray]:
        try:
            keyring = import_module("keyring")
        except ImportError:
            raise ConfigLoadError(
                "KeyringKeyProvider requires the 'keyring' package "
                "(pip install sprig-config[keyring])"
            ) from None
        try:
            value = keyring.get_password(self._service, self._username)
        except Exception:
            raise ConfigLoadError("Unable to read key from the OS keyring") from None
        return bytearray(value.encode()) if value else None


class CallableKeyProvider(KeyProvider):
    """Adapter for legacy ``() -> Optional[str | bytes]`` key callables."""

    def __init__(self, func):
        self._func = func

    def get_key(self) -> Optional[bytearray]:
        value = self._func()
        if not value:
            return None
        if isinstance(value, str):
            value = value.encode()
        return bytearray(value)


class CallableSecretDecryptor(SecretDecryptor):
    """
    Adapter for a callable that accepts ciphertext and returns secret bytes.

    This is an integration hook, not a security boundary. Applications needing
    to keep the master key out of the process should implement this interface
    with an external KMS, HSM, or helper process.
    """

    def __init__(self, func):
        self._func = func

    def decrypt(self, ciphertext: str) -> SecretBuffer:
        value = self._func(ciphertext)
        if isinstance(value, SecretBuffer):
            return value
        if isinstance(value, str):
            value = value.encode()
        if not isinstance(value, (bytes, bytearray, memoryview)):
            raise ConfigLoadError(
                "Secret decryptor returned an invalid value"
            )
        return SecretBuffer(value)
