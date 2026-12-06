# sprigconfig/config.py
"""
The Config class wraps deeply nested dictionaries into an immutable-ish
mapping structure with:

- dict-like API (keys, items, iteration, __contains__)
- dotted-key access via ["a.b.c"] and get("a.b.c")
- automatic recursive wrapping of nested dicts as Config instances
- safe .to_dict() conversion (deep copy, LazySecret redacted)
- .dump() to write YAML safely
"""

from collections.abc import Mapping
from pathlib import Path
import yaml

from .lazy_secret import LazySecret
from .exceptions import ConfigLoadError
from .graph_limits import MAX_CONFIG_GRAPH_DEPTH, MAX_CONFIG_GRAPH_NODES


class Config(Mapping):
    """
    Mapping wrapper around a dict, providing:

    - attribute-style nested access through Config[...] returning Config
    - dotted-key access: cfg["a.b.c"] and cfg.get("a.b.c")
    - safe serialization (.to_dict())
    - secure YAML dump (.dump(path, safe=True/False))

    Immutable-ish:
        underlying dict is private and should not be mutated directly.
        Users may mutate Config only through explicit methods if we add
        them in future versions (not supported currently).
    """

    def __init__(self, data):
        if not isinstance(data, dict):
            raise TypeError("Config must wrap a dict")

        # Deep wrap the root dict
        self._data = self._wrap(data)

    # ------------------------------------------------------------------
    # INTERNAL WRAPPING
    # ------------------------------------------------------------------
    def _wrap(
        self,
        obj,
        *,
        _memo=None,
        _active=None,
        _nodes=None,
        _depth=0,
    ):
        """Recursively wrap dictionaries while preserving safe alias graphs."""
        if _depth > MAX_CONFIG_GRAPH_DEPTH:
            raise ConfigLoadError("Configuration nesting exceeds the supported limit")
        if _memo is None:
            _memo = {}
        if _active is None:
            _active = set()
        if _nodes is None:
            _nodes = [0]
        if isinstance(obj, Config):
            return obj
        if isinstance(obj, dict):
            object_id = id(obj)
            if object_id in _active:
                raise ConfigLoadError("Cyclic configuration structure detected")
            if object_id in _memo:
                return _memo[object_id]
            _nodes[0] += 1
            if _nodes[0] > MAX_CONFIG_GRAPH_NODES:
                raise ConfigLoadError("Configuration graph exceeds the supported limit")
            result = {}
            _memo[object_id] = result
            _active.add(object_id)
            try:
                for key, value in obj.items():
                    result[key] = self._wrap(
                        value,
                        _memo=_memo,
                        _active=_active,
                        _nodes=_nodes,
                        _depth=_depth + 1,
                    )
            finally:
                _active.remove(object_id)
            return result
        if isinstance(obj, list):
            object_id = id(obj)
            if object_id in _active:
                raise ConfigLoadError("Cyclic configuration structure detected")
            if object_id in _memo:
                return _memo[object_id]
            _nodes[0] += 1
            if _nodes[0] > MAX_CONFIG_GRAPH_NODES:
                raise ConfigLoadError("Configuration graph exceeds the supported limit")
            result = []
            _memo[object_id] = result
            _active.add(object_id)
            try:
                for value in obj:
                    result.append(
                        self._wrap(
                            value,
                            _memo=_memo,
                            _active=_active,
                            _nodes=_nodes,
                            _depth=_depth + 1,
                        )
                    )
            finally:
                _active.remove(object_id)
            return result
        return obj

    # ------------------------------------------------------------------
    # MAPPING INTERFACE WITH DOTTED-KEY LOOKUP
    # ------------------------------------------------------------------
    def __getitem__(self, key):
        """
        Support:
            cfg["a.b.c"]
            ``cfg["a"]["b"]["c"]``
        Strict: raises KeyError if any part is missing.
        """
        if isinstance(key, str) and "." in key:
            parts = key.split(".")
            node = self._data

            for part in parts:
                if not isinstance(node, dict) or part not in node:
                    raise KeyError(key)
                node = node[part]

            # Wrap nested dicts as Config
            if isinstance(node, dict):
                return Config(node)
            return node

        # Non-dotted access
        value = self._data[key]
        if isinstance(value, dict):
            return Config(value)
        return value

    def __iter__(self):
        return iter(self._data)

    def __len__(self):
        return len(self._data)

    def __contains__(self, key):
        """
        Both literal keys and dotted keys return True if resolvable.
        """
        try:
            self[key]
            return True
        except KeyError:
            return False

    # ------------------------------------------------------------------
    # DOTTED-KEY ACCESS VIA get()
    # ------------------------------------------------------------------
    def get(self, key, default=None):
        """
        cfg.get("a.b.c") resolves nested keys and returns default if missing.
        """
        if "." not in key:
            return self._resolve_leaf(key, default)

        parts = key.split(".")
        node = self._data

        for part in parts:
            if isinstance(node, dict):
                if part not in node:
                    return default
                node = node[part]
            else:
                return default

        if isinstance(node, dict):
            return Config(node)
        return node

    def _resolve_leaf(self, key, default):
        if key not in self._data:
            return default
        value = self._data[key]
        if isinstance(value, dict):
            return Config(value)
        return value

    # ------------------------------------------------------------------
    # SAFE TO_DICT
    # ------------------------------------------------------------------
    def to_dict(self, *, reveal_secrets=False):
        """
        Convert to a deep plain dict.

        reveal_secrets=False:
            LazySecret → "<LazySecret>"

        reveal_secrets=True:
            LazySecret → actual decrypted value or raise ConfigLoadError
        """
        return self._to_plain(
            self._data,
            reveal_secrets=reveal_secrets,
            _memo={},
            _active=set(),
            _nodes=[0],
        )

    def _to_plain(
        self,
        obj,
        *,
        reveal_secrets=False,
        _memo=None,
        _active=None,
        _nodes=None,
        _depth=0,
    ):
        if _depth > MAX_CONFIG_GRAPH_DEPTH:
            raise ConfigLoadError("Configuration nesting exceeds the supported limit")
        if _memo is None:
            _memo = {}
        if _active is None:
            _active = set()
        if _nodes is None:
            _nodes = [0]
        if isinstance(obj, LazySecret):
            if reveal_secrets:
                try:
                    return obj._reveal_str()
                except Exception as e:
                    raise ConfigLoadError(
                        f"Failed to decrypt LazySecret during to_dict(): {e}"
                    )
            return "<LazySecret>"

        if isinstance(obj, Config):
            obj = obj._data

        if isinstance(obj, dict):
            object_id = id(obj)
            if object_id in _active:
                raise ConfigLoadError("Cyclic configuration structure detected")
            if object_id in _memo:
                return _memo[object_id]
            _nodes[0] += 1
            if _nodes[0] > MAX_CONFIG_GRAPH_NODES:
                raise ConfigLoadError("Configuration graph exceeds the supported limit")
            result = {}
            _memo[object_id] = result
            _active.add(object_id)
            try:
                for key, value in obj.items():
                    result[key] = self._to_plain(
                        value,
                        reveal_secrets=reveal_secrets,
                        _memo=_memo,
                        _active=_active,
                        _nodes=_nodes,
                        _depth=_depth + 1,
                    )
            finally:
                _active.remove(object_id)
            return result

        if isinstance(obj, list):
            object_id = id(obj)
            if object_id in _active:
                raise ConfigLoadError("Cyclic configuration structure detected")
            if object_id in _memo:
                return _memo[object_id]
            _nodes[0] += 1
            if _nodes[0] > MAX_CONFIG_GRAPH_NODES:
                raise ConfigLoadError("Configuration graph exceeds the supported limit")
            result = []
            _memo[object_id] = result
            _active.add(object_id)
            try:
                for value in obj:
                    result.append(
                        self._to_plain(
                            value,
                            reveal_secrets=reveal_secrets,
                            _memo=_memo,
                            _active=_active,
                            _nodes=_nodes,
                            _depth=_depth + 1,
                        )
                    )
            finally:
                _active.remove(object_id)
            return result

        return obj

    # ------------------------------------------------------------------
    # DUMP TO YAML
    # ------------------------------------------------------------------
    def dump(
        self,
        path: Path | None = None,
        *,
        safe: bool = True,
        pretty: bool = True,
        sprigconfig_first: bool = False,
    ) -> str:
        """
        Dump config to YAML and optionally return it as a string.

        Args:
            path: Optional filesystem path. If provided, YAML is written there.
                  If None, the YAML string is returned instead.
            safe: If True, LazySecret values are redacted. If False, secrets
                  are decrypted (if decryptable) or raise ConfigLoadError.
            pretty: If True, output human-friendly block-style YAML.
            sprigconfig_first: If True, reorder 'sprigconfig:' to appear first
                               in the YAML output (does not modify the internal
                               config structure).

        Returns:
            The YAML string (always returned, even if written to a file).
        """
        data = self.to_dict(reveal_secrets=not safe)

        if sprigconfig_first and "sprigconfig" in data:
            reordered = {"sprigconfig": data["sprigconfig"]}
            for key, value in data.items():
                if key != "sprigconfig":
                    reordered[key] = value
            data = reordered

        yaml_dump = yaml.safe_dump(
            data,
            sort_keys=False,
            default_flow_style=not pretty,
            indent=2,
            allow_unicode=True,
        )

        if path is not None:
            try:
                with open(path, "w") as f:
                    f.write(yaml_dump)
            except Exception as e:
                raise ConfigLoadError(f"Failed to write YAML dump to {path}: {e}")

        return yaml_dump

    # ------------------------------------------------------------------
    # REPRESENTATION
    # ------------------------------------------------------------------
    def __repr__(self):
        return f"Config({self._data!r})"
