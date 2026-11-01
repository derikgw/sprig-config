"""
Best-effort secure memory helpers for secrets.

Python cannot guarantee that secret material is erased: interpreters, the
allocator, swap, and core dumps can all keep copies. These helpers shrink the
exposure window by keeping secrets in mutable buffers that are overwritten as
soon as they are no longer needed, and by wiping immutable ``bytes`` objects
that this library itself created (CPython only).
"""

from __future__ import annotations

import ctypes
import hmac
import sys
from typing import Union

BytesLike = Union[bytes, bytearray, memoryview]


def wipe(buffer: Union[bytearray, memoryview, None]) -> None:
    """Overwrite a mutable buffer with zeros in place."""
    if buffer is None:
        return
    if isinstance(buffer, memoryview):
        if buffer.readonly:
            return
        buffer[:] = b"\0" * len(buffer)
        return
    for i in range(len(buffer)):
        buffer[i] = 0


def wipe_bytes(value: object) -> None:
    """
    Best-effort overwrite of an immutable ``bytes`` object's contents.

    CPython only; silently does nothing elsewhere. Objects of length < 2 are
    skipped because CPython shares them as singletons. Only call this on
    objects this library created and no longer references.
    """
    if sys.implementation.name != "cpython" or type(value) is not bytes:
        return
    if len(value) < 2:
        return
    try:
        offset = bytes.__basicsize__ - 1  # start of ob_sval
        ctypes.memset(id(value) + offset, 0, len(value))
    except Exception:  # pragma: no cover - defensive
        pass


class SecretBuffer:
    """
    A zeroable container for decrypted secret bytes.

    - Never renders its contents in ``repr``/``str``/formatting.
    - Cannot be pickled or copied implicitly.
    - Wiped on ``wipe()``, on leaving a ``with`` block, and on garbage collection.

    ``view()`` exposes the live buffer without copying. ``decode()`` and
    ``to_bytes()`` create immutable copies that this class can no longer wipe;
    avoid them where possible.
    """

    __slots__ = ("_buf", "__weakref__")

    def __init__(self, data: Union[bytearray, bytes, memoryview]):
        # Adopt a bytearray without copying so the caller's reference is the
        # same wipeable memory; copy anything else.
        self._buf = data if isinstance(data, bytearray) else bytearray(data)

    def view(self) -> memoryview:
        """Zero-copy view of the secret. Do not keep it past ``wipe()``."""
        if self._buf is None:
            raise ValueError("SecretBuffer has been wiped")
        return memoryview(self._buf)

    def decode(self, encoding: str = "utf-8") -> str:
        """Return the secret as an immutable ``str`` (cannot be wiped)."""
        if self._buf is None:
            raise ValueError("SecretBuffer has been wiped")
        return self._buf.decode(encoding)

    def to_bytes(self) -> bytes:
        """Return an immutable ``bytes`` copy (cannot be wiped by this class)."""
        if self._buf is None:
            raise ValueError("SecretBuffer has been wiped")
        return bytes(self._buf)

    def wipe(self) -> None:
        """Overwrite the secret with zeros and release the buffer."""
        if self._buf is not None:
            wipe(self._buf)
            self._buf = None

    @property
    def wiped(self) -> bool:
        return self._buf is None

    def __len__(self) -> int:
        return 0 if self._buf is None else len(self._buf)

    def __bool__(self) -> bool:
        return self._buf is not None and len(self._buf) > 0

    def __eq__(self, other: object) -> bool:
        if self._buf is None:
            return False
        if isinstance(other, SecretBuffer):
            other = other._buf
        if isinstance(other, (bytes, bytearray)):
            return hmac.compare_digest(bytes(self._buf), bytes(other))
        return NotImplemented

    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        return "<SecretBuffer redacted>"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return "<SecretBuffer redacted>"

    def __reduce__(self):
        raise TypeError("SecretBuffer cannot be pickled")

    def __copy__(self):
        raise TypeError("SecretBuffer cannot be copied")

    def __deepcopy__(self, memo):
        raise TypeError("SecretBuffer cannot be copied")

    def __enter__(self) -> "SecretBuffer":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.wipe()

    def __del__(self):
        try:
            self.wipe()
        except Exception:  # pragma: no cover - interpreter shutdown
            pass
