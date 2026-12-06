"""
ConfigLoader with full import-trace support.

Responsibilities:
- Load application.<ext> (format-driven, extension-resolved)
- Load application-<profile>.<ext> overlay
- Expand ${ENV} and ${ENV:default}
- Perform deep merges
- Process recursive literal imports
- Detect circular imports
- Wrap ENC(...) values as LazySecret
- Inject metadata:
      sprigconfig._meta.profile
      sprigconfig._meta.sources
      sprigconfig._meta.import_trace
"""

import os
import re
import warnings
from pathlib import Path
from typing import Dict, Any, Iterable, List, Optional

from .config import Config
from .lazy_secret import LazySecret
from .exceptions import ConfigLoadError
from .deepmerge import deep_merge
from .parsers import YamlParser, JsonParser, TomlParser
from .validation import validate_schema
from .graph_limits import MAX_CONFIG_GRAPH_DEPTH, MAX_CONFIG_GRAPH_NODES

# ======================================================================
# CONSTANTS
# ======================================================================

ENV_PATTERN = re.compile(
    r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::([^}]*))?\}"
)

# Never expandable through ${...}, regardless of any allowlist.
NEVER_EXPAND_ENV = frozenset({"APP_SECRET_KEY"})

PROFILE_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
MAX_PROFILE_LENGTH = 64

SUPPORTED_FORMATS = {"yaml", "json", "toml"}

FORMAT_ALIASES = {
    "yml": "yaml",
}

FORMAT_EXTENSIONS = {
    "yaml": ("yaml", "yml"),
    "json": ("json",),
    "toml": ("toml",),
}

PARSERS = {
    "yaml": YamlParser(),
    "json": JsonParser(),
    "toml": TomlParser(),
}

# ======================================================================
# CONFIG LOADER
# ======================================================================

class ConfigLoader:
    """
    Loads config files from a directory with support for:
      - application.<ext> (base)
      - application-<profile>.<ext> (overlay)
      - recursive literal imports (format inheritance)
      - circular detection
      - LazySecret wrapping
      - metadata injection (profile, sources, import_trace)
    """

    # ------------------------------------------------------------------
    # FORMAT NORMALIZATION
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_format(config_format: str) -> str:
        normalized = FORMAT_ALIASES.get(config_format.lower(), config_format.lower())
        if normalized not in SUPPORTED_FORMATS:
            raise ConfigLoadError(f"Unsupported config format: {config_format}")
        return normalized

    @staticmethod
    def _validate_profile(profile: str) -> str:
        # The rejected value is deliberately not echoed in the message.
        if (
            not isinstance(profile, str)
            or len(profile) > MAX_PROFILE_LENGTH
            or PROFILE_PATTERN.fullmatch(profile) is None
            or ".." in profile
        ):
            raise ConfigLoadError(
                "Invalid profile: must start with a letter or digit, contain only "
                f"letters, digits, '_', '-' or '.' (no '..'), and be at most "
                f"{MAX_PROFILE_LENGTH} characters"
            )
        return profile

    # ------------------------------------------------------------------
    # INIT
    # ------------------------------------------------------------------

    def __init__(
        self,
        config_dir: Path,
        profile: str,
        *,
        config_format: Optional[str] = None,
        schema: Optional[type] = None,
        env_allowlist: Optional[Iterable[str]] = None,
    ):
        if config_dir is None:
            env_dir = os.getenv("APP_CONFIG_DIR")
            if not env_dir:
                raise ConfigLoadError(
                    "No config_dir provided and APP_CONFIG_DIR not set"
                )
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in env_dir):
                raise ConfigLoadError(
                    "APP_CONFIG_DIR contains control characters"
                )
            config_dir = Path(env_dir)

        self.config_dir = Path(config_dir)
        self.profile = self._validate_profile(profile)

        if isinstance(env_allowlist, str):
            env_allowlist = [env_allowlist]
        self._env_allowlist = (
            None if env_allowlist is None else tuple(env_allowlist)
        )
        if self._env_allowlist is not None:
            if any(
                not isinstance(entry, str)
                or not entry
                or entry == "*"
                or entry.count("*") > 1
                or ("*" in entry and not entry.endswith("*"))
                for entry in self._env_allowlist
            ):
                raise ConfigLoadError(
                    "env_allowlist entries must be non-empty names or trailing-prefix patterns"
                )
        self._permissive_env_warned = False

        raw_format = (
            config_format
            or os.getenv("SPRIGCONFIG_FORMAT")
            or "yaml"
        ).lstrip(".")

        self.format = self._normalize_format(raw_format)
        self.parser = PARSERS[self.format]
        self.schema = schema

        # Import + merge tracking
        self._merge_trace: List[str] = []
        self._import_trace: List[dict] = []
        self._seen_imports: set[str] = set()
        self._order = 0

    # ==================================================================
    # PUBLIC API
    # ==================================================================

    def load(self) -> Config:
        # --------------------------------------------------
        # 1. Load base config
        # --------------------------------------------------
        base_file = self._resolve_root_file("application")
        base_data = self._load_file(base_file)

        root_path = str(base_file.resolve())
        self._record_import(
            file=root_path,
            imported_by=None,
            import_key=None,
            depth=0,
        )

        suppress = base_data.get("suppress_config_merge_warnings", False)

        self._apply_imports_recursive(
            base_data,
            parent_file=root_path,
            depth=0,
            suppress=suppress,
        )

        # --------------------------------------------------
        # 2. Load profile overlay
        # --------------------------------------------------
        profile_data = {}
        profile_file = self._resolve_root_file(f"application-{self.profile}")

        if profile_file.exists():
            profile_data = self._load_file(profile_file)

            profile_path = str(profile_file.resolve())
            self._record_import(
                file=profile_path,
                imported_by=root_path,
                import_key=profile_file.name,
                depth=1,
            )

            suppress = suppress or profile_data.get(
                "suppress_config_merge_warnings", False
            )

            self._apply_imports_recursive(
                profile_data,
                parent_file=profile_path,
                depth=1,
                suppress=suppress,
            )

        # --------------------------------------------------
        # 3. Merge
        # --------------------------------------------------
        merged = deep_merge(base_data, profile_data, suppress=suppress)

        if self.schema is not None:
            validate_schema(merged, self.schema)

        merged.setdefault("app", {})["profile"] = self.profile

        self._inject_metadata(merged)
        self._inject_secrets(merged)

        return Config(merged)

    # ==================================================================
    # FILE RESOLUTION
    # ==================================================================

    def _resolve_root_file(self, stem: str) -> Path:
        """
        Resolve root config files using format-specific extension aliases.
        """
        base = self.config_dir.resolve()
        for ext in FORMAT_EXTENSIONS[self.format]:
            candidate = self.config_dir / f"{stem}.{ext}"
            if candidate.exists():
                try:
                    candidate.resolve().relative_to(base)
                except ValueError:
                    raise ConfigLoadError(
                        f"Path traversal detected: '{candidate.name}' escapes config directory"
                    ) from None
                return candidate

        # Default canonical path (for error reporting)
        return self.config_dir / f"{stem}.{self.format}"

    def _resolve_import(self, import_key: str) -> Path:
        """
        Resolve import paths.

        Imports inherit format and never specify extensions.
        If the canonical extension does not exist on disk,
        try format-specific alias extensions (e.g. .yml for yaml).
        """
        import_path = Path(import_key)

        candidates: list[Path] = []

        if "." in import_path.name:
            # Explicit extension provided (rare, but allow it)
            candidates.append(self.config_dir / import_key)
        else:
            # No extension: try canonical first, then aliases
            for ext in FORMAT_EXTENSIONS[self.format]:
                candidates.append(self.config_dir / f"{import_key}.{ext}")

        base = self.config_dir.resolve()

        for candidate in candidates:
            resolved = candidate.resolve()

            # Path traversal protection
            try:
                resolved.relative_to(base)
            except ValueError:
                raise ConfigLoadError(
                    f"Path traversal detected: import '{import_key}' escapes config directory"
                )

            if resolved.exists():
                return resolved

        # If we get here, nothing matched
        tried = ", ".join(str(p.name) for p in candidates)
        raise ConfigLoadError(
            f"Import '{import_key}' not found. Tried: {tried}"
        )


    # ==================================================================
    # FILE LOADING
    # ==================================================================

    def _load_file(self, path: Path) -> Dict[str, Any]:
        if not path.exists():
            return {}

        resolved = str(path.resolve())
        self._merge_trace.append(resolved)

        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            raise ConfigLoadError(f"Unable to read {self.format.upper()} config in {path}") from None

        try:
            data = self.parser.parse(text)
        except ValueError as e:
            raise ConfigLoadError(f"Invalid {self.format.upper()} in {path}: {e}") from None
        except Exception:
            raise ConfigLoadError(
                f"Unable to parse {self.format.upper()} config in {path}"
            ) from None

        return self._expand_env_value(data or {})

    def _env_allowed(self, name: str) -> bool:
        if name in NEVER_EXPAND_ENV:
            return False
        if self._env_allowlist is None:
            if not self._permissive_env_warned:
                warnings.warn(
                    "Permissive environment expansion is deprecated; "
                    "configure env_allowlist",
                    DeprecationWarning,
                    stacklevel=3,
                )
                self._permissive_env_warned = True
            return True
        return any(
            name.startswith(entry[:-1]) if entry.endswith("*") else name == entry
            for entry in self._env_allowlist
        )

    def _expand_env(self, text: str) -> str:
        """Expand ${VAR} / ${VAR:default} inside one string scalar (single pass)."""
        def replacer(match):
            var, default = match.groups()
            if not self._env_allowed(var):
                return match.group(0)
            return os.getenv(var, default if default is not None else match.group(0))

        return ENV_PATTERN.sub(replacer, text)

    def _expand_env_value(
        self,
        value: Any,
        *,
        _memo: Optional[dict[int, Any]] = None,
        _active: Optional[set[int]] = None,
        _nodes: Optional[list[int]] = None,
        _depth: int = 0,
        _expand_strings: bool = True,
    ) -> Any:
        """Expand string values without repeatedly traversing YAML aliases."""
        if _depth > MAX_CONFIG_GRAPH_DEPTH:
            raise ConfigLoadError("Configuration nesting exceeds the supported limit")
        if _memo is None:
            _memo = {}
        if _active is None:
            _active = set()
        if _nodes is None:
            _nodes = [0]

        if isinstance(value, str):
            return self._expand_env(value) if _expand_strings else value
        if isinstance(value, dict):
            object_id = id(value)
            if object_id in _active:
                raise ConfigLoadError("Cyclic configuration structure detected")
            if object_id in _memo:
                return _memo[object_id]
            _nodes[0] += 1
            if _nodes[0] > MAX_CONFIG_GRAPH_NODES:
                raise ConfigLoadError("Configuration graph exceeds the supported limit")
            result: dict[Any, Any] = {}
            _memo[object_id] = result
            _active.add(object_id)
            try:
                for key, child in value.items():
                    result[key] = self._expand_env_value(
                        child,
                        _memo=_memo,
                        _active=_active,
                        _nodes=_nodes,
                        _depth=_depth + 1,
                        _expand_strings=_expand_strings and key != "imports",
                    )
            finally:
                _active.remove(object_id)
            return result
        if isinstance(value, list):
            object_id = id(value)
            if object_id in _active:
                raise ConfigLoadError("Cyclic configuration structure detected")
            if object_id in _memo:
                return _memo[object_id]
            _nodes[0] += 1
            if _nodes[0] > MAX_CONFIG_GRAPH_NODES:
                raise ConfigLoadError("Configuration graph exceeds the supported limit")
            result: list[Any] = []
            _memo[object_id] = result
            _active.add(object_id)
            try:
                result.extend(
                    self._expand_env_value(
                        child,
                        _memo=_memo,
                        _active=_active,
                        _nodes=_nodes,
                        _depth=_depth + 1,
                        _expand_strings=_expand_strings,
                    )
                    for child in value
                )
            finally:
                _active.remove(object_id)
            return result
        return value

    # ==================================================================
    # IMPORT PROCESSING
    # ==================================================================

    def _record_import(
        self,
        *,
        file: str,
        imported_by: Optional[str],
        import_key: Optional[str],
        depth: int,
    ):
        self._import_trace.append(
            {
                "file": file,
                "imported_by": imported_by,
                "import_key": import_key,
                "depth": depth,
                "order": self._order,
            }
        )
        self._order += 1

    def _apply_imports_recursive(
        self,
        node: Dict[str, Any],
        *,
        parent_file: str,
        depth: int,
        suppress: bool,
        import_chain: Optional[List[str]] = None,
        _visited_nodes: Optional[set[int]] = None,
    ):
        if not isinstance(node, dict):
            return
        if _visited_nodes is None:
            _visited_nodes = set()
        node_id = id(node)
        if node_id in _visited_nodes:
            return
        _visited_nodes.add(node_id)

        # Initialize import chain if not provided
        if import_chain is None:
            import_chain = [parent_file]

        if "imports" in node:
            imports = node.get("imports", [])
            if not isinstance(imports, list):
                raise ConfigLoadError("imports must be a list")

            for import_key in imports:
                import_file = self._resolve_import(import_key)
                import_path = str(import_file)

                if import_path in self._seen_imports:
                    # Build the cycle path for a clear error message
                    cycle_start_idx = import_chain.index(import_path) if import_path in import_chain else -1
                    if cycle_start_idx >= 0:
                        cycle_path = import_chain[cycle_start_idx:] + [import_path]
                    else:
                        cycle_path = import_chain + [import_path]
                    cycle_display = " -> ".join(Path(p).name for p in cycle_path)
                    raise ConfigLoadError(
                        f"Circular import detected: {cycle_display}\n"
                        f"File '{Path(import_path).name}' was already imported earlier in the chain."
                    )
                self._seen_imports.add(import_path)

                self._record_import(
                    file=import_path,
                    imported_by=parent_file,
                    import_key=import_key,
                    depth=depth + 1,
                )

                imported_data = self._load_file(import_file)

                # Extend the import chain for the recursive call
                extended_chain = import_chain + [import_path]

                self._apply_imports_recursive(
                    imported_data,
                    parent_file=import_path,
                    depth=depth + 1,
                    suppress=suppress,
                    import_chain=extended_chain,
                    _visited_nodes=_visited_nodes,
                )

                deep_merge(node, imported_data, suppress=suppress)

            del node["imports"]

        for value in node.values():
            if isinstance(value, dict):
                self._apply_imports_recursive(
                    value,
                    parent_file=parent_file,
                    depth=depth,
                    suppress=suppress,
                    import_chain=import_chain,
                    _visited_nodes=_visited_nodes,
                )
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        self._apply_imports_recursive(
                            item,
                            parent_file=parent_file,
                            depth=depth,
                            suppress=suppress,
                            import_chain=import_chain,
                            _visited_nodes=_visited_nodes,
                        )

    # ==================================================================
    # SECRETS
    # ==================================================================

    def _inject_secrets(
        self, data: Dict[str, Any], _visited_nodes: Optional[set[int]] = None
    ):
        if _visited_nodes is None:
            _visited_nodes = set()
        data_id = id(data)
        if data_id in _visited_nodes:
            return
        _visited_nodes.add(data_id)
        for key, value in list(data.items()):
            if isinstance(value, str) and value.startswith("ENC(") and value.endswith(")"):
                data[key] = LazySecret(value)
            elif isinstance(value, dict):
                self._inject_secrets(value, _visited_nodes)
            elif isinstance(value, list):
                for i, item in enumerate(value):
                    if isinstance(item, str) and item.startswith("ENC(") and item.endswith(")"):
                        value[i] = LazySecret(item)
                    elif isinstance(item, dict):
                        self._inject_secrets(item, _visited_nodes)

    # ==================================================================
    # METADATA
    # ==================================================================

    def _inject_metadata(self, merged: dict):
        node = merged.setdefault("sprigconfig", {})
        meta = node.setdefault("_meta", {})

        meta.setdefault("profile", self.profile or "default")
        meta.setdefault("sources", list(self._merge_trace))
        meta.setdefault("import_trace", list(self._import_trace))
