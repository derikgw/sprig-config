# Handoff: External SprigConfig Hack-Test Application

## Purpose

Create a small, realistic consumer application outside the `sprig-config`
repository. Its purpose is to test the published/installable package as a real
application dependency, not to test repository source files directly.

The application must be local-only and use synthetic credentials. It should
follow normal secure-development practices and provide realistic
configuration, secret handling, file loading, dependency injection, CLI, and
web/API surfaces. The attack harness targets SprigConfig behavior at its
configuration, provider, serialization, diagnostics, and filesystem
boundaries; the application must not contain intentional vulnerabilities.

## Hard boundaries

- Create the application in a separate repository or directory outside the
  `sprig-config` repository.
- Install SprigConfig from a wheel or package index. Do not add the SprigConfig
  source tree to `PYTHONPATH`.
- Do not copy SprigConfig source files, tests, fixtures, or internal helpers
  into the application.
- Do not use real credentials, production endpoints, personal data, or
  destructive commands.
- Bind any web server to `127.0.0.1` only.
- Do not expose the app through a tunnel or public network interface.
- Keep all generated files under the external app directory and make cleanup
  straightforward.
- Record the exact SprigConfig version and wheel hash used for every test run.

## Suggested application

Build a small “workspace automation service” with:

1. A local HTTP API on `127.0.0.1`.
2. YAML, JSON, and TOML configuration fixtures.
3. Base, profile, and imported configuration files.
4. An encrypted `ENC(...)` API token and database password.
5. A non-secret environment-derived setting.
6. `ConfigSingleton.initialize()` during startup.
7. `ConfigValue` and `@ConfigurationProperties` consumers.
8. A controlled command runner driven by configured executable policy.
9. A debug/configuration endpoint that uses safe serialization by default.
10. A test-only endpoint or command that uses safe serialization by default and
    exposes any plaintext reveal operation only as an explicit, local test
    action.

The app must have one normal secure mode. Do not add a vulnerable mode. To
test regressions, the harness may use controlled fixture changes, prior wheels,
mock providers, malformed inputs, and isolated temporary files.

## Installation contract

The app should support a reproducible setup such as:

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install /path/to/sprig_config-1.5.0rc2-py3-none-any.whl
```

For keyring tests, install the optional extra:

```bash
python -m pip install '/path/to/sprig_config-1.5.0rc2-py3-none-any.whl[keyring]'
```

The app must print at startup:

- Python version;
- installed SprigConfig version;
- wheel/package origin;
- active profile;
- configuration directory;
- selected configuration format;
- whether a custom key provider or decryptor is configured.

Never print keys, ciphertexts, tokens, or expanded secret values.

## Required configuration fixtures

Create synthetic fixtures for each supported format:

- `application.yaml`
- `application.json`
- `application.toml`
- one profile overlay;
- one in-directory import;
- one outside-directory import attempt;
- one root/profile symlink attempt;
- one value using `${APP_TEST_VALUE}`;
- one value using `${APP_TEST_VALUE:default}`;
- one unset `${APP_TEST_MISSING}`;
- one `${APP_SECRET_KEY}` placeholder that must remain literal;
- one nested `ENC(...)` secret;
- one list containing an encrypted value;
- one key containing a literal `${...}` sequence.

Use markers such as `SYNTHETIC_API_TOKEN` rather than real-looking credentials.

## Attack matrix

### A. Environment substitution

Attempt:

- YAML scalar escape with newline, mapping, list, quote, colon, brace, and
  comment characters.
- JSON string escape into a sibling property.
- TOML string escape into a new table.
- Environment expansion in keys.
- Environment expansion in `imports`.
- Environment expansion into `_target_` or executable policy values.
- Nested and list values.
- Recursive expansion using a replacement containing another `${...}`.
- Access to unrelated process secrets.
- `${APP_SECRET_KEY}` extraction.

Expected secure behavior:

- Substituted text remains inside one parsed string value.
- Keys and imports remain literal.
- Substituted values are not recursively rescanned.
- Unlisted variables remain literal when an allowlist is configured.
- `APP_SECRET_KEY` is never expanded.
- Permissive compatibility mode emits a deprecation warning.

### B. Provider/key ownership

Attempt:

- Set `APP_SECRET_KEY` to a wrong key while configuring a correct custom
  provider.
- Inspect loaded `LazySecret` objects for retained `_key` data.
- Replace and clear providers while secrets are being revealed.
- Supply immutable, empty, malformed, and shared provider buffers.
- Make providers raise exceptions containing synthetic secret markers.
- Use `EnvKeyProvider(scrub=True)`.
- Use a `chmod 644` key file, symlink, directory, and wrong-owner file.
- Use the optional OS keyring provider.

Expected secure behavior:

- Loader-created secrets do not retain the environment key.
- Configured providers are not silently overridden.
- Provider buffers are fresh and wiped after use.
- Provider failures do not echo markers or exception causes.
- File and keyring policies are enforced.
- Provider replacement/clear behavior is deterministic.

### C. Secret consumption

Attempt:

- Call `LazySecret.get()` and `str(secret)`.
- Use `ConfigValue(..., decrypt=True)`.
- Use `with secret.reveal()`.
- Raise an exception inside a reveal block.
- Keep a `memoryview` after the reveal block.
- Call `repr`, `str`, formatting, equality, copying, and pickling on
  `SecretBuffer`.
- Serialize config with and without explicit secret reveal.
- Use CLI/config dump reveal flags.

Expected secure behavior:

- Safe serialization remains redacted by default.
- `SecretBuffer` is redacted and wiped on block exit.
- Exceptions do not include secret markers.
- Deprecated immutable-string paths still work only with warnings.
- The app demonstrates that returned strings cannot be wiped and are not
  treated as secure memory.

### D. External decryptor boundary

Implement a fake decryptor that returns synthetic plaintext without exposing a
Fernet key to the application. Then test:

- successful reveal;
- malformed ciphertext;
- decryptor exception containing a marker;
- decryptor replacement and cleanup;
- concurrent reveals;
- explicit constructor-key precedence;
- key-provider fallback when no decryptor is configured.

The fake decryptor must not pretend to provide OS-level isolation. If a
subprocess or KMS adapter is implemented, document its authentication and
authorization assumptions.

### E. Profile and filesystem trust

Attempt profiles containing:

- `/`, `\`, `..`, whitespace, control characters, Unicode direction controls,
  empty values, and excessive length.

Attempt:

- root config symlink outside the config directory;
- profile config symlink outside the config directory;
- imported file symlink outside the config directory;
- encoded and normalized traversal forms;
- `APP_CONFIG_DIR` containing control characters.

Expected secure behavior:

- Invalid profiles fail without echoing the raw input.
- Root, profile, and import files remain inside the resolved config directory.
- Error messages contain safe filenames/locations only.

### F. Diagnostics and application surfaces

Inject synthetic markers into:

- invalid YAML/JSON/TOML;
- conversion failures;
- decryption failures;
- constructor failures;
- schema failures;
- CLI errors;
- HTTP error responses;
- logging and debug dumps.

Search stdout, stderr, response bodies, logs, formatted tracebacks, and saved
reports for the markers. No marker should appear unless the test explicitly
requested a plaintext reveal.

### G. Dynamic instantiation

Exercise `_target_` and nested `_target_` configuration with:

- approved local targets;
- unapproved targets;
- malformed module names;
- constructors that raise marker-bearing exceptions;
- imported target definitions;
- values that attempt to alter executable policy through environment
  substitution.

Treat dynamic import as code execution. The test app must not claim that a
module-name pattern is a complete security boundary.

## Test harness requirements

Create a runner that:

- creates a fresh temporary app/config directory per scenario;
- controls environment variables explicitly;
- captures stdout, stderr, logs, HTTP responses, and tracebacks;
- records exit codes and expected/observed outcomes;
- searches all captured output for synthetic markers;
- supports YAML, JSON, and TOML cases;
- runs the secure consumer app against multiple package versions and fixtures;
- produces machine-readable JSON results and a human-readable summary;
- exits nonzero for unexpected secure-mode disclosures or containment bypasses.

Do not use `assert "secret" not in process memory` as a claim of proof. Report
only observable behavior from the app, package API, buffers, outputs, and
filesystem.

## Baseline and comparison runs

Run the same attack matrix against:

1. the current `1.5.0rc2` wheel;
2. the previous `1.4.13` wheel, if available;
3. a locally built candidate wheel;
4. optionally, the package source only as a separate diagnostic comparison,
   never as the primary consumer-app test.

For each run, record:

- package version and wheel SHA-256;
- Python and operating-system details;
- selected provider/decryptor;
- test scenario and payload class;
- expected result;
- observed result;
- captured safe diagnostics;
- whether the result is a regression, fixed behavior, or known limitation.

## Deliverables

The external app project should contain:

- `README.md` with setup and local-only safety warnings;
- `pyproject.toml` or equivalent pinned test dependencies;
- configuration fixtures;
- app source;
- attack/test runner;
- result schema and sample sanitized report;
- a security findings log with severity, confidence, reproduction, and
  mitigation status;
- no real secrets or copied SprigConfig source.

## Handoff acceptance criteria

Codex should not declare the exercise complete until:

- the app installs the wheel rather than importing repository source;
- all three config formats are exercised;
- all attack-matrix categories have at least one passing secure-mode test;
- the runner detects a known regression using a controlled fixture or
  comparison against an older wheel;
- output scanning confirms synthetic markers do not escape secure paths;
- results distinguish package behavior from app behavior;
- the report lists Python memory limitations and does not claim guaranteed
  zeroization;
- the app remains external to and untracked by the SprigConfig package.
