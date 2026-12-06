"""Regression tests for environment expansion and profile validation (issue #41).

Synthetic values only. These tests assert that substituted values stay inside
one string scalar, that expansion can be restricted, and that profile names
are validated. They do not assert anything about the contents of the
environment of the process that loads the configuration.
"""
import json

import pytest
from cryptography.fernet import Fernet

from sprigconfig import ConfigLoader, ConfigLoadError, load_config

MARKER = "SYNTHETIC_SECURITY_MARKER"
VAR = "SPRIG_SECURITY_TEST_VALUE"


def _load(tmp_path, name, text, profile="test", **kwargs):
    (tmp_path / name).write_text(text)
    fmt = name.rsplit(".", 1)[1]
    return ConfigLoader(
        tmp_path, profile, config_format=fmt, **kwargs
    ).load()


# ---------------------------------------------------------------- finding 1

@pytest.mark.parametrize("value", [
    "https://x\n  extra: injected",
    "https://x\r\nextra: injected",
    'x"\nextra: "injected',
    "x\n- injected",
    "x: y",
    "{a: b}",
    "x # y",
])
def test_yaml_value_stays_one_string(tmp_path, monkeypatch, value):
    monkeypatch.setenv(VAR, value)
    cfg = _load(tmp_path, "application.yaml", f"sprig:\n  gateway:\n    url: ${{{VAR}}}\n")
    assert list(cfg["sprig"]) == ["gateway"]
    assert list(cfg["sprig"]["gateway"]) == ["url"]
    assert cfg["sprig"]["gateway"]["url"] == value
    assert "extra" not in cfg


def test_yaml_quoted_scalar_cannot_be_broken_out_of(tmp_path, monkeypatch):
    monkeypatch.setenv(VAR, 'x"\ninjected: true\nz: "y')
    cfg = _load(tmp_path, "application.yaml", f'a: "${{{VAR}}}"\n')
    assert "injected" not in cfg
    assert cfg["a"] == 'x"\ninjected: true\nz: "y'


def test_json_value_stays_one_string(tmp_path, monkeypatch):
    value = 'x", "extra": "injected'
    monkeypatch.setenv(VAR, value)
    cfg = _load(tmp_path, "application.json", json.dumps({"a": f"${{{VAR}}}"}))
    assert "extra" not in cfg
    assert cfg["a"] == value


def test_toml_value_stays_one_string(tmp_path, monkeypatch):
    value = 'x"\n[evil]\nkey = "v'
    monkeypatch.setenv(VAR, value)
    cfg = _load(tmp_path, "application.toml", f'a = "${{{VAR}}}"\n')
    assert "evil" not in cfg
    assert cfg["a"] == value


def test_expansion_inside_nested_values_and_lists(tmp_path, monkeypatch):
    monkeypatch.setenv(VAR, "v")
    cfg = _load(
        tmp_path, "application.yaml",
        f"a:\n  b: pre-${{{VAR}}}-post\nl:\n  - ${{{VAR}}}\n  - 3\n",
    )
    assert cfg["a"]["b"] == "pre-v-post"
    assert list(cfg["l"]) == ["v", 3]


def test_keys_are_not_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv(VAR, "expanded")
    cfg = _load(tmp_path, "application.yaml", f"${{{VAR}}}: value\n")
    assert f"${{{VAR}}}" in cfg
    assert "expanded" not in cfg


def test_substituted_text_is_not_rescanned(tmp_path, monkeypatch):
    monkeypatch.setenv(VAR, "${OTHER_SYNTHETIC_VAR:leak}")
    monkeypatch.setenv("OTHER_SYNTHETIC_VAR", "second")
    cfg = _load(tmp_path, "application.yaml", f"a: ${{{VAR}}}\n")
    assert cfg["a"] == "${OTHER_SYNTHETIC_VAR:leak}"


def test_unset_without_default_keeps_literal(tmp_path, monkeypatch):
    monkeypatch.delenv(VAR, raising=False)
    cfg = _load(tmp_path, "application.yaml", f"a: ${{{VAR}}}\n")
    assert cfg["a"] == f"${{{VAR}}}"


def test_unset_with_default_and_empty_default(tmp_path, monkeypatch):
    monkeypatch.delenv(VAR, raising=False)
    cfg = _load(tmp_path, "application.yaml", f"a: ${{{VAR}:dflt}}\nb: ${{{VAR}:}}\n")
    assert cfg["a"] == "dflt"
    assert cfg["b"] == ""


def test_invalid_environment_placeholder_is_left_literal(tmp_path, monkeypatch):
    monkeypatch.setenv("1INVALID", "unexpected")
    cfg = _load(tmp_path, "application.yaml", "a: ${1INVALID}\n")
    assert cfg["a"] == "${1INVALID}"


def test_imports_are_not_environment_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv(VAR, "../outside")
    (tmp_path / "application.yaml").write_text(f"imports:\n  - ${{{VAR}}}\n")
    with pytest.raises(ConfigLoadError) as error:
        ConfigLoader(tmp_path, "test").load()
    assert "../outside" not in str(error.value)


# ---------------------------------------------------------------- finding 2

def test_allowlist_blocks_unlisted_variables(tmp_path, monkeypatch):
    monkeypatch.setenv("SPRIG_SECURITY_OTHER", MARKER)
    monkeypatch.setenv("SPRIG_ALLOWED_VAR", "ok")
    cfg = _load(
        tmp_path, "application.yaml",
        "a: ${SPRIG_SECURITY_OTHER:-x}\nb: ${SPRIG_ALLOWED_VAR}\nc: ${SPRIG_SECURITY_OTHER:d}\n",
        env_allowlist=["SPRIG_ALLOWED_VAR"],
    )
    assert cfg["a"] == "${SPRIG_SECURITY_OTHER:-x}"
    assert cfg["c"] == "${SPRIG_SECURITY_OTHER:d}"
    assert cfg["b"] == "ok"
    assert MARKER not in str(cfg.to_dict() if hasattr(cfg, "to_dict") else dict(cfg))


def test_allowlist_prefix_entry(tmp_path, monkeypatch):
    monkeypatch.setenv("SPRIGAPP_X", "1")
    monkeypatch.setenv("OTHERAPP_X", "2")
    cfg = _load(
        tmp_path, "application.yaml",
        "a: ${SPRIGAPP_X}\nb: ${OTHERAPP_X}\n",
        env_allowlist=["SPRIGAPP_*"],
    )
    assert cfg["a"] == "1"
    assert cfg["b"] == "${OTHERAPP_X}"


def test_empty_allowlist_expands_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv(VAR, MARKER)
    cfg = _load(tmp_path, "application.yaml", f"a: ${{{VAR}}}\n", env_allowlist=[])
    assert cfg["a"] == f"${{{VAR}}}"


@pytest.mark.parametrize("allowlist", [["*"], ["A*B"], [""], [1]])
def test_invalid_allowlists_are_rejected(tmp_path, allowlist):
    (tmp_path / "application.yaml").write_text("a: 1\n")
    with pytest.raises(ConfigLoadError):
        ConfigLoader(tmp_path, "test", env_allowlist=allowlist)


@pytest.mark.parametrize("allowlist", [None, ["APP_SECRET_KEY"], ["APP_*"]])
def test_secret_key_is_never_expanded(tmp_path, monkeypatch, allowlist):
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("APP_SECRET_KEY", key)
    cfg = _load(
        tmp_path, "application.yaml",
        "a: ${APP_SECRET_KEY}\nb: ${APP_SECRET_KEY:fallback}\n",
        env_allowlist=allowlist,
    )
    assert cfg["a"] == "${APP_SECRET_KEY}"
    assert cfg["b"] == "${APP_SECRET_KEY:fallback}"
    assert key not in repr(dict(cfg))


def test_expanded_values_not_in_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv(VAR, MARKER)
    cfg = _load(tmp_path, "application.yaml", f"a: ${{{VAR}}}\n")
    assert cfg["a"] == MARKER
    assert MARKER not in repr(cfg["sprigconfig"]["_meta"])


def test_load_config_accepts_allowlist(tmp_path, monkeypatch):
    monkeypatch.setenv(VAR, MARKER)
    (tmp_path / "application.yaml").write_text(f"a: ${{{VAR}}}\n")
    cfg = load_config(profile="test", config_dir=tmp_path, env_allowlist=["NOPE"])
    assert cfg["a"] == f"${{{VAR}}}"


# ---------------------------------------------------------------- finding 3

@pytest.mark.parametrize("profile", [
    "a/../../x", "x\n", "../x", "a/b", "a\\b", "a b", " dev", "dev ", "",
    "a..b", ".hidden", "-x", "x\x00", "x" * 65, "dev\u202e",
])
def test_invalid_profiles_are_rejected_without_echo(tmp_path, profile):
    (tmp_path / "application.yaml").write_text("a: 1\n")
    with pytest.raises(ConfigLoadError) as error:
        ConfigLoader(tmp_path, profile)
    assert profile.strip() not in str(error.value) or profile.strip() == ""


@pytest.mark.parametrize("profile", ["dev", "test", "prod", "prod-eu", "qa_1", "v1.2", "A" * 64])
def test_valid_profiles_are_accepted(tmp_path, profile):
    (tmp_path / "application.yaml").write_text("a: 1\n")
    assert ConfigLoader(tmp_path, profile).load()["app"]["profile"] == profile


def test_non_string_profile_is_rejected(tmp_path):
    with pytest.raises(ConfigLoadError):
        ConfigLoader(tmp_path, None)


def test_profile_file_symlink_cannot_escape(tmp_path):
    base = tmp_path / "config"
    base.mkdir()
    (base / "application.yaml").write_text("a: 1\n")
    outside = tmp_path / "outside.yaml"
    outside.write_text("outside_loaded: true\n")
    (base / "application-dev.yaml").symlink_to(outside)
    with pytest.raises(ConfigLoadError):
        ConfigLoader(base, "dev").load()


def test_app_config_dir_with_control_characters_is_rejected(monkeypatch):
    monkeypatch.setenv("APP_CONFIG_DIR", "/tmp/x\ny")
    with pytest.raises(ConfigLoadError):
        ConfigLoader(None, "dev")
