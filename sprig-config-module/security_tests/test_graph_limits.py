"""Regression tests for bounded configuration graph traversal.

YAML aliases can create a small input with an exponentially large apparent
tree, or a cyclic object graph. These tests verify that shared aliases are
visited once and cycles/depth are rejected instead of consuming unbounded CPU
or memory.
"""

from pathlib import Path

import pytest

from sprigconfig import Config, ConfigLoadError, ConfigLoader


def _alias_chain(levels: int) -> str:
    lines = ["a0: &a0 [value]"]
    for level in range(1, levels + 1):
        previous = f"*a{level - 1}"
        lines.append(f"a{level}: &a{level} [{previous}, {previous}]")
    lines.append(f"root: *a{levels}")
    return "\n".join(lines) + "\n"


def test_yaml_alias_chain_is_traversed_once(tmp_path: Path):
    (tmp_path / "application.yaml").write_text(_alias_chain(80))

    config = ConfigLoader(tmp_path, "test", env_allowlist=[]).load()
    plain = config.to_dict()

    assert plain["root"][0] is plain["root"][1]
    assert plain["root"][0][0] is plain["root"][0][1]


def test_recursive_yaml_alias_is_rejected(tmp_path: Path):
    (tmp_path / "application.yaml").write_text("root: &root [*root]\n")

    with pytest.raises(ConfigLoadError, match="Cyclic configuration structure"):
        ConfigLoader(tmp_path, "test", env_allowlist=[]).load()


def test_excessive_nesting_is_rejected(tmp_path: Path):
    text = "root: value\n"
    for _ in range(130):
        text = "nested:\n  " + text.replace("\n", "\n  ")
    (tmp_path / "application.yaml").write_text(text)

    with pytest.raises(ConfigLoadError, match="nesting"):
        ConfigLoader(tmp_path, "test", env_allowlist=[]).load()


def test_config_rejects_recursive_python_graph():
    data = {}
    data["self"] = data

    with pytest.raises(ConfigLoadError, match="Cyclic configuration structure"):
        Config(data)
