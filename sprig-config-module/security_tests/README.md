# SprigConfig Security Tests

Security-focused tests are kept in this directory rather than mixed into the
functional API suites under `tests/`. They check explicit confidentiality,
integrity, and filesystem-boundary properties. A passing test is evidence for
the exercised input and output path, not a guarantee against every possible
failure mode.

## Test modules

| Module | Scope |
|---|---|
| [`test_secret_memory.py`](./test_secret_memory.py) | Best-effort memory hygiene: `SecretBuffer`/key buffers are wiped, plaintext is not cached, loader-created secrets do not retain `APP_SECRET_KEY`, external decryptors are supported, and key providers enforce their rules. Does not show that no other copy of a secret exists in the process. |
| [`test_graph_limits.py`](./test_graph_limits.py) | Regression coverage for YAML alias amplification, recursive configuration graphs, and excessive nesting. Verifies bounded package traversal; it does not establish a universal resource limit for every parser/runtime. |
| [`test_guarantees.py`](./test_guarantees.py) | Property-based checks for secret serialization/reveal behavior, singleton secret preservation, and import path boundaries, including symlink escapes and encoded lookalikes. |
| [`test_known_findings.py`](./test_known_findings.py) | Issue #41 regressions, including synthetic-marker checks for parser, CLI, binding, and instantiation diagnostics. |
| [`test_runner.py`](./test_runner.py) | Tests that scanner and dependency-audit gates distinguish clean results, findings, and incomplete or failed scans. |

## Run

From `sprig-config-module/`:

```bash
poetry run pytest security_tests
poetry run python scripts/security_check.py --only tests
```

`security_tests/` is intentionally outside pytest's default `testpaths`, so
ordinary `poetry run pytest` does not collect it. The security check runs it
explicitly. `--strict-known` remains available for future expected findings:

```bash
poetry run python scripts/security_check.py --only tests --strict-known
```

Do not use real credentials in security test data or include sensitive values
in diagnostics or test output.
