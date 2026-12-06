# Security hardening checklist

Tracking issue: [#41 — Harden configuration diagnostics, substitution, and file trust boundaries](https://github.com/derikgw/sprig-config/issues/41)

Branch: `fix/security-hardening`

This checklist records the repository review findings and remaining verification work. No critical or high-severity vulnerability was established. Checked items below record review conclusions; unchecked items are outstanding work.

## 1. Sensitive values in exceptions — Medium

**Status:** diagnostic leaks reproduced with synthetic markers and fixed. Actual credential exposure was not investigated.

Environment expansion precedes YAML parsing, so raw parser errors could include expanded source excerpts. Conversion and constructor diagnostics could likewise contain configuration values or decrypted secrets. The loader, dependency-injection wrappers, and `instantiate()` now omit raw values and exception causes while retaining safe field/type and parser location context. Regression tests assert synthetic markers are absent from exception strings, formatted tracebacks, and CLI stderr. Exposure required access to diagnostics; no remote disclosure endpoint was established.

Evidence:

- `sprig-config-module/src/sprigconfig/config_loader.py`: `_load_file()`, lines 253–278; `_expand_env()`, lines 272–277.
- `sprig-config-module/src/sprigconfig/parsers/yaml_parser.py`: `YamlParser.parse()`, lines 3–13.
- `sprig-config-module/src/sprigconfig/cli.py`: `run_dump()`, lines 59–61.
- `sprig-config-module/src/sprigconfig/injection.py`: `ConfigValue.__get__()`, lines 83–145; `ConfigValue._convert_type()`, lines 209–270; `ConfigurationProperties()`, lines 275–400.
- `sprig-config-module/src/sprigconfig/instantiate.py`: `instantiate()`, lines 45–225; `_convert_type()`, lines 226–287.

Checklist:

- [x] Remove sensitive values and expanded source excerpts from library-generated diagnostics.
- [x] Ensure formatted exception chains cannot disclose the original values or parser excerpts.
- [x] Review equivalent diagnostics in `instantiate()` and `ConfigurationProperties`.
- [x] Add regression checks using synthetic markers, including decryption followed by conversion failure and CLI stderr.
- [x] Preserve useful field names, expected types, and source positions in errors.

Validation: 89 focused CLI, dependency-injection, instantiation, and TOML tests
passed; the five in-scope security diagnostic regressions passed; Ruff passed
for the changed source and test files.

## 2. Environment substitution can inject structure — Conditional Medium

**Status:** structure injection reproduced with synthetic data. A lower-trust environment input in a deployed consumer was not established.

`_expand_env()` replaces text before parsing. A replacement intended for one scalar can introduce additional YAML keys or mappings. Security impact depends on whether a consumer allows a lower-trust party to supply such a replacement while trusting the surrounding configuration.

Evidence: `sprig-config-module/src/sprigconfig/config_loader.py`, `_load_file()` at lines 261–263 and `_expand_env()` at lines 268–273.

Checklist:

- [x] Define substitution semantics and the trust required for replacement values.
- [x] Prefer substitution within parsed scalar values so replacements cannot introduce document structure.
- [x] Verify replacements cannot introduce keys, imports, or `_target_` entries.
- [x] Test and document YAML, JSON, and TOML behavior, including quoting, newlines, defaults, missing variables, and resulting types.
- [x] Assess compatibility with existing substitution usage before changing behavior.

## 3. Root/profile file containment — Conditional Low

**Status:** missing containment check confirmed by source inspection. A profile escape was demonstrated with a mocked filesystem; a real filesystem reproduction remains outstanding.

Root/profile selection does not apply the resolved-path containment check used for imports. A profile such as `dev/../../outside` can select an outside file if the required intermediate directory exists. Root-file symlinks also lack this containment enforcement. Security impact requires lower-trust profile input or relevant filesystem control; neither was established in a deployed consumer.

Evidence: `sprig-config-module/src/sprigconfig/config_loader.py`, `load()` at lines 151–154 and `_resolve_root_file()` at lines 194–204. Compare `_resolve_import()` at lines 226–240.

Checklist:

- [x] Define the directory-confinement contract for root, profile, and imported files.
- [x] Validate profile names against the supported profile syntax.
- [x] Apply resolved-path containment to root/profile files if confinement is the intended contract.
- [x] Policy: root/profile symlinks must resolve inside the config directory.
- [x] Add real filesystem regression tests for profile traversal and symlinks using synthetic files (strict expected failures until hardening).
- [x] Verify normal profiles, extension aliases, and in-directory imports continue working.

Resolved: expansion now runs after parsing on string values only (keys and `imports` excluded), with an optional `env_allowlist`, `APP_SECRET_KEY` never expandable, strict profile validation, and containment checks for root/profile files. See `security_tests/test_env_expansion.py`.

## 4. Dynamic instantiation trust boundary — Architectural concern

**Status:** dynamic import and invocation confirmed. A deployment vulnerability crossing an established trust boundary was not demonstrated.

Configuration passed to `instantiate()` selects an importable target and constructor parameters. Importing a module and invoking its target can execute code. Callers must trust this configuration as code. Loading configuration alone does not invoke `instantiate()`.

Evidence: `sprig-config-module/src/sprigconfig/instantiate.py`, `instantiate()` at lines 95–116 and 208–224; recursive instantiation at lines 155–172.

Checklist:

- [ ] Document code-level trust requirements for targets, parameters, nested targets, and imported modules.
- [ ] Decide whether restricted configuration sources are supported.
- [ ] If supported, evaluate a caller-supplied registry that enforces restrictions before importing targets and applies to nested targets.
- [ ] Avoid presenting module-name regex validation as an execution security boundary.

## 5. Example application hardening — Low-priority concern

**Status:** fallback signing-key pattern confirmed; an exploitable session/authorization path was not demonstrated.

The Flask example has a predictable fallback for `SECRET_KEY`. It also calls `load_config()` without the required `profile` argument and currently fails before reaching that assignment. These observations do not establish an exploitable deployed application.

Evidence: `sprig-config-module/examples/web-app/app.py`, `create_app()` at lines 21 and 33, and `main()` at line 121. Required argument: `sprig-config-module/src/sprigconfig/__init__.py`, `load_config()` at line 47.

Checklist:

- [ ] Correct the example's configuration-loading calls.
- [ ] Require an explicitly configured signing key when the example uses security-sensitive signing behavior.
- [ ] Document development-only behavior and verify the example's startup flow.

## Review conclusions that do not establish vulnerabilities

- [x] No bypass of the import `resolve()` followed by `relative_to(base)` check was demonstrated by the proposed encoded-path or ordinary symlink examples. Missing tests alone do not establish a vulnerability.
- [x] Explicit `reveal_secrets=True` and CLI `--secrets` are intentional operations; default redaction was not shown to be bypassed through these flags.
- [x] Deferred rejection of invalid Fernet ciphertext does not independently establish a confidentiality or integrity failure.
- [x] Excluding tests from Bandit is a scanning-scope choice, not a vulnerability by itself.
- [x] Best-effort Python memory cleanup is a documented limitation, not a newly demonstrated vulnerability.
- [x] Clarify that default serialization redacts `LazySecret` wrappers, rather than detecting every sensitive plaintext configuration value.

## 6. Conditional dependency advisory — Critical advisory severity

**Status:** GitHub Dependabot alert [#99](https://github.com/derikgw/sprig-config/security/dependabot/99)
identified `brotlicffi==1.2.0.1` in `sprig-config-module/poetry.lock` as affected
by `GHSA-9v8h-qqgm-4m35` / `PYSEC-2026-4323`. This is a confirmed vulnerable
dependency pin, not a demonstrated critical exploit in SprigConfig. The
dependency is conditional and absent from the audited CPython environment.

- [x] Reproduce the advisory by auditing every lockfile pin, independent of the installed environment.
- [x] Update the lock entry to patched `brotlicffi==1.2.1.0` without changing other locked versions.
- [x] Add local/CI lockfile auditing that includes inactive platforms and dependency groups without installing them.
- [x] Verify the updated complete lockfile audit reports no known vulnerabilities.
- [ ] Merge the patch and verify GitHub closes the default-branch alert.

## 7. Secret memory and key-provider hardening plan

**Status:** the `1.5.0rc3` implementation is a best-effort baseline, not a
final security boundary. The follow-up correction removes direct
`APP_SECRET_KEY` injection from `ConfigLoader._inject_secrets()`, prevents
per-secret key retention, and adds a separate `SecretDecryptor` boundary.
Remaining unchecked items below are required before promoting the release.

### Phase 0 — Establish the security contract

- [ ] Define the threat model: accidental logging, diagnostics, same-process
  hostile code, same-user hostile processes, memory inspection, swap, core
  dumps, and compromised host.
- [ ] State explicitly that pure Python provides best-effort exposure reduction,
  not guaranteed zeroization or in-process access control.
- [ ] Define which APIs may return immutable `str`/`bytes` and label them as
  non-zeroizable compatibility paths.
- [ ] Define the supported security tiers: compatibility, wipeable in-process
  buffers, and external/KMS/HSM decryption.
- [ ] Ensure README, API docs, changelog, and examples use the same guarantees
  and limitations.

### Phase 1 — Correct key ownership and provider resolution

- [x] Change `_inject_secrets()` to construct `LazySecret(value)` without
  reading `APP_SECRET_KEY` or retaining an explicit key.
- [x] Verify configured providers are used even when `APP_SECRET_KEY` is set.
- [x] Add an integration test proving loaded secrets do not retain a per-secret
  `_key` buffer.
- [x] Preserve explicit constructor keys only for compatibility, document that
  they remain resident until `zeroize()`, and test that `zeroize()` clears them.
- [x] Define provider precedence and make it deterministic:
  explicit key, intentionally configured provider, then compatibility
  environment fallback.
- [x] Deprecate the implicit environment fallback and document a migration to
  explicit provider/decryptor configuration.
- [x] Deprecate permissive environment expansion and validate allowlist entries;
  plan an explicit-allowlist default for the next major release.
- [x] Ensure provider failures are converted to safe `ConfigLoadError` messages
  without exception causes, key material, ciphertext, or backend details.
- [ ] Make provider lifecycle and concurrent access rules explicit; test
  registration, replacement, clearing, and simultaneous decryptions.

### Phase 2 — Strengthen the provider contract

- [x] Require every `KeyProvider` to return a fresh, caller-owned mutable
  buffer, or `None`; reject shared, immutable, malformed, and unexpected
  values safely.
- [ ] Validate Fernet key format without including the key in an error.
- [ ] Keep `EnvKeyProvider(scrub=True)` opt-in unless removing the environment
  variable is explicitly part of the application contract.
- [ ] Document that ordinary environment and keyring APIs return immutable
  strings that the library cannot erase.
- [ ] Keep `FileKeyProvider` checks for owner-only permissions, regular files,
  non-symlinks, and current-user ownership; test platform-specific behavior.
- [ ] Keep `KeyringKeyProvider` optional and test missing packages, unavailable
  backends, empty entries, and sanitized failures.
- [ ] Document that an OS keyring protects storage and user boundaries, not
  code running inside the same Python process.
- [x] Add a documented adapter contract for KMS/Vault/HSM providers without
  requiring the core package to know backend-specific credentials.

### Phase 3 — Make secret consumption safer

- [x] Keep `LazySecret.reveal()` as the preferred API and ensure its
  `SecretBuffer` is wiped on normal exit and every exception path.
- [x] Test that plaintext is never cached on `LazySecret` and that each reveal
  refetches or reuses only the explicitly documented key source.
- [x] Prevent `SecretBuffer` contents from appearing in `repr`, `str`, format
  operations, logs, pickles, copies, tracebacks, and equality diagnostics.
- [ ] Audit `decode()`, `to_bytes()`, `get()`, `str(secret)`, config dumping,
  CLI reveal, dependency injection, and constructor binding for immutable
  plaintext copies.
- [x] Keep legacy string-returning APIs deprecated and document that warnings
  do not make returned strings wipeable.
- [ ] Decide whether string-typed dependency injection remains supported, is
  explicitly opt-in, or requires a major-version redesign.
- [ ] Ensure default serialization and metadata never decrypt secrets; test
  nested mappings, lists, imports, and profile overlays.

### Phase 4 — Review the memory implementation

- [ ] Audit every temporary key, token, plaintext, base64, UTF-8, and Fernet
  intermediate buffer created during decryption.
- [ ] Decide whether the CPython-specific `ctypes` overwrite of immutable
  `bytes` is acceptable; isolate it behind a clearly documented best-effort
  implementation or remove it in favor of mutable/native secure memory.
- [ ] Test supported interpreters and platforms separately; never present a
  CPython-only behavior as a package-wide guarantee.
- [ ] Document that Python allocators, garbage collection, swap, core dumps,
  debugger access, and third-party libraries may retain copies.
- [ ] Add operational guidance for disabling core dumps, protecting swap,
  limiting debugger access, and avoiding secret-bearing crash reports.

### Phase 5 — Design the stronger security boundary

- [x] Define a `SecretDecryptor`/external-decryptor abstraction separate from
  `KeyProvider`, so applications can request plaintext without receiving the
  Fernet master key.
- [ ] Evaluate KMS, HSM, OS credential APIs, or a short-lived helper process
  that performs decryption outside the application process.
- [ ] Specify the IPC/API boundary, authentication, authorization, replay
  protection, audit logging, timeout behavior, and plaintext lifetime.
- [ ] Verify that the stronger provider never places the master key in
  application memory, environment variables, config objects, logs, or
  exception messages.
- [ ] Do not claim that packaging a provider with SprigConfig creates an
  authorization boundary; the deployment controls the real boundary.

### Phase 6 — Verification and release gates

- [ ] Add regression tests for the loader/provider integration defect before
  changing the release version.
- [ ] Add property tests for redaction, buffer wiping, provider failures,
  concurrent reveals, malformed keys, and exception formatting.
- [ ] Run the complete functional and security suites with warnings visible.
- [ ] Run Ruff, type/syntax checks, dependency and lockfile audits, secret
  scanning, and the configured security-analysis runner.
- [ ] Review the built wheel contents and verify the optional keyring extra
  does not become a mandatory runtime dependency.
- [ ] Update migration notes for post-parse substitution, string-returning
  APIs, provider setup, and keyring/file permissions.
- [ ] Build and inspect a new release candidate only after all blocking items
  above are complete.
- [ ] Promote to a final release only after a fresh security review confirms
  the documented guarantees match the implementation.

## 8. Configuration graph resource exhaustion

**Status:** confirmed in the package and fixed in the working tree. A few
hundred-byte YAML alias chain caused exponential post-parse traversal:
approximately 4.7 seconds at level 20, and the process was killed while
testing level 25. The issue was not detected by the external app's initial
312 deterministic probes.

The root cause was repeated recursive traversal of shared YAML alias objects
in environment expansion, import walking, secret injection, and `Config`
wrapping/serialization. Recursive YAML structures could also recurse without
termination.

- [x] Reproduce alias amplification with a synthetic YAML chain.
- [x] Preserve shared aliases while traversing each object once.
- [x] Reject cyclic configuration structures with `ConfigLoadError`.
- [x] Bound configuration graph depth and node count.
- [x] Make import walking and secret injection alias-aware.
- [x] Make deep merge and `Config` serialization graph-aware.
- [x] Add security regressions for alias chains, cycles, and excessive nesting.
- [ ] Run the external consumer app's resource-exhaustion probes against the
  rebuilt wheel on Python 3.14.
- [ ] Set and document an application-appropriate memory/CPU budget for
  configuration loading; graph limits do not replace process-level resource
  isolation.

## Verification and completion

The review used source inspection and isolated extracted-function checks with synthetic values and mocked filesystem/environment access. The complete package test suite could not run with the available compatible dependencies. No dependencies were installed, credential stores inspected, or repository secrets decrypted during verification. Git history secret scanning and a current dependency vulnerability audit were outside the completed review.

- [x] Reproduce relevant cases through the complete package on a supported Python environment (Python 3.14; see `security_tests/test_known_findings.py`).
- [ ] Run focused regression tests and required repository checks after implementation.
- [ ] Record final behavior, validation results, compatibility decisions, and any remaining limitations here or in the linked issue.

## Security check infrastructure

Local and GitHub scanning setup is documented in [Security checks](../../../security-testing.md).
Semgrep and generated security tests supplement the existing Bandit, pip-audit,
and Gitleaks workflow. The issue #41 cases are normal regression tests; future
expected failures must be listed explicitly and must not be described as
security guarantees.
Infrastructure setup does not mark the hardening fixes above complete.

Validation after adding the lockfile audit: 16 tests passed and five documented
issue cases remained expected failures under the deep generated-test profile.
Strict-known mode previously reproduced all five failures. Semgrep's four custom
rule tests passed; scanning found five diagnostic-value warnings and no ERROR
findings. Bandit and the installed-environment audit passed, and the expanded
lockfile audit passed after the conditional dependency patch. Ruff, actionlint,
and Poetry lock validation passed. The initial draft PR's GitHub checks passed;
the lockfile audit is included in the follow-up revision.
