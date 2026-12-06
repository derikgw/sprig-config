# `LazySecret`

`LazySecret` stores an `ENC(...)` ciphertext and delays decryption until the
application explicitly requests it. Default configuration serialization keeps
the wrapper redacted and does not decrypt it.

## Preferred API

Use the context manager whenever the consumer can accept a bytes-like value:

```python
with secret.reveal() as buffer:
    client.login(buffer.view())
```

`SecretBuffer`:

- owns a mutable byte buffer;
- is redacted by `repr`, `str`, and formatting;
- cannot be copied or pickled;
- is wiped on normal context exit, exception exit, explicit `wipe()`, and
  garbage collection.

Plaintext is not cached on `LazySecret`; each reveal decrypts again.
`buffer.view()` is zero-copy. `buffer.decode()` and `buffer.to_bytes()` create
immutable copies that this library cannot wipe, so avoid them when the
consumer accepts a buffer.

## Legacy compatibility APIs

These APIs remain functional but return or retain material that cannot be
reliably wiped and emit `DeprecationWarning`:

- `LazySecret.get()` and `str(secret)` return immutable plaintext strings.
- `ConfigValue(..., decrypt=True)` returns immutable plaintext values.
- `set_global_key()` and `ensure_key_from_env()` retain a process-global key.
- `get_global_key()` exposes the process-global key.
- Implicit `APP_SECRET_KEY` fallback is used when no provider is configured.

They are planned for removal in 2.0.0, no earlier than six months after the
1.5.0 release and after at least two minor releases with migration guidance.

## Key resolution

Resolution order is:

1. explicit `key=` passed to `LazySecret` (legacy compatibility);
2. deprecated process-global key;
3. configured `SecretDecryptor`;
4. configured `KeyProvider`;
5. deprecated implicit `APP_SECRET_KEY` fallback.

Loader-created secrets do not receive or retain `APP_SECRET_KEY`. They resolve
the configured provider only when revealed.

## Key providers

`KeyProvider.get_key()` must return a fresh, caller-owned `bytearray`, or
`None`. SprigConfig wipes the returned buffer after each Fernet operation.

Built-in providers:

| Provider | Behavior |
| --- | --- |
| `EnvKeyProvider(name, scrub=False)` | Reads an environment variable. `scrub=True` removes it from `os.environ` on first read and retains a wipeable internal copy until `close()`. |
| `FileKeyProvider(path)` | POSIX requires a regular, non-symlink file owned by the current user with no group/other permissions, such as `chmod 600`. |
| `KeyringKeyProvider(service, username)` | Uses the optional OS keyring extra: `pip install sprig-config[keyring]`. |

Example:

```python
from sprigconfig import KeyringKeyProvider, set_key_provider

set_key_provider(KeyringKeyProvider())
```

An OS keyring protects the key at rest and from other users. It cannot stop
code in the same Python process, or code running as the same user, from
requesting the key.

## External decryptor boundary

`SecretDecryptor` is separate from `KeyProvider`. It returns a `SecretBuffer`
without giving the application process the Fernet master key:

```python
from sprigconfig import set_secret_decryptor

set_secret_decryptor(decrypt_with_kms_or_helper_process)
```

The callable must accept the ciphertext and return a `SecretBuffer`, `bytes`,
`bytearray`, or `memoryview`. For a real security boundary, the implementation
should delegate to a KMS, HSM, or authenticated isolated helper process.
SprigConfig cannot create an authorization boundary merely by packaging a
provider.

## Memory limitations

Python cannot guarantee secret erasure. Environment and keyring APIs return
immutable strings, cryptographic libraries create internal temporaries, and
the interpreter, allocator, swap, core dumps, debuggers, and application
dependencies may retain copies. The CPython-specific overwrite of library-owned
immutable byte buffers is best effort only and is not a package-wide guarantee.

Applications should disable core dumps, protect swap, limit debugger access,
avoid secret-bearing crash reports, and prefer an external decryptor when the
master key must never enter application memory.
