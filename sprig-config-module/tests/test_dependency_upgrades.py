import pytest
from packaging.version import Version

from scripts import check_dependency_upgrades as upgrades


@pytest.mark.parametrize(
    ("constraint", "allowed", "rejected"),
    [
        ("^1.2.3", "1.9", "2.0"),
        ("^0.14.0", "0.14.9", "0.15"),
        ("^0.0.3", "0.0.3", "0.0.4"),
        (">=26.2,<27", "26.5", "27"),
    ],
)
def test_poetry_constraint(constraint, allowed, rejected):
    parsed = upgrades.parse_constraint(constraint)
    assert Version(allowed) in parsed
    assert Version(rejected) not in parsed


def test_read_dependencies_includes_groups_and_extras(tmp_path):
    project = tmp_path / "pyproject.toml"
    project.write_text(
        '[tool.poetry.dependencies]\npython = ">=3.11"\nPyYAML = ">=6.0"\n'
        '[tool.poetry.group.dev.dependencies]\n'
        'bandit = { extras = ["toml"], version = "^1.8.0" }\n'
        '[tool.poetry.group.docs.dependencies]\nmkdocs = "^1.6"\n',
        encoding="utf-8",
    )
    assert upgrades.read_dependencies(project) == [
        upgrades.Dependency("PyYAML", "main", ">=6.0"),
        upgrades.Dependency("bandit", "dev", "^1.8.0"),
        upgrades.Dependency("mkdocs", "docs", "^1.6"),
    ]


def test_vulnerable_and_incompatible_releases_are_not_recommended(monkeypatch):
    project = {
        "releases": {
            "1.0": [{"requires_python": ">=3.11"}],
            "1.1": [{"requires_python": ">=3.11"}],
            "1.2": [{"requires_python": ">=3.11"}],
            "1.3": [{"yanked": True}],
            "2.0": [{"requires_python": ">=3.11"}],
            "2.1": [{"requires_python": ">=99"}],
            "3.0rc1": [{}],
        }
    }
    queried = []

    def fetch(url):
        if url.endswith("/demo/json"):
            return project
        version = url.split("/")[-2]
        queried.append(version)
        return {"vulnerabilities": [{"id": "PYSEC-123"}] if version == "1.2" else []}

    monkeypatch.setattr(upgrades, "fetch_json", fetch)
    result = upgrades.check_dependency(
        upgrades.Dependency("demo", "dev", "^1.0"), [Version("1.0")]
    )
    assert "compatible: 1.1; newest: 2.0" in str(result)
    assert "known vulnerable: 1.2 (PYSEC-123)" in str(result)
    assert queried == ["2.0", "1.2", "1.1"]


def test_unknown_vulnerability_status_fails(monkeypatch):
    def fetch(url):
        if url.endswith("/demo/json"):
            return {"releases": {"2.0": [{}]}}
        raise OSError("network unavailable")

    monkeypatch.setattr(upgrades, "fetch_json", fetch)
    with pytest.raises(OSError, match="network unavailable"):
        upgrades.check_dependency(upgrades.Dependency("demo", "main", "*"), [Version("1.0")])


def test_vulnerable_latest_uses_older_safe_release(monkeypatch):
    def fetch(url):
        if url.endswith("/demo/json"):
            return {"releases": {"1.1": [{}], "2.0": [{}], "3.0": [{}]}}
        version = url.split("/")[-2]
        return {"vulnerabilities": [{"id": "PYSEC-456"}] if version == "3.0" else []}

    monkeypatch.setattr(upgrades, "fetch_json", fetch)
    result = upgrades.check_dependency(
        upgrades.Dependency("demo", "main", "^1.0"), [Version("1.0")]
    )
    assert "compatible: 1.1; newest: 2.0" in str(result)
    assert "known vulnerable: 3.0 (PYSEC-456)" in str(result)


def test_main_reports_lookup_failure(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.poetry.dependencies]\npython = ">=3.11"\ndemo = "*"\n', encoding="utf-8"
    )
    (tmp_path / "poetry.lock").write_text(
        '[[package]]\nname = "demo"\nversion = "1.0"\n', encoding="utf-8"
    )
    monkeypatch.setattr(upgrades, "PROJECT_DIR", tmp_path)

    def fail(_url):
        raise OSError("network unavailable")

    monkeypatch.setattr(upgrades, "fetch_json", fail)
    assert upgrades.main([]) == 1
    assert "lookup failed: network unavailable" in capsys.readouterr().err


def test_markdown_output_contains_upgrade_and_vulnerability_details(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.poetry.dependencies]\npython = ">=3.11"\ndemo = ">=1.0,<2.0"\n',
        encoding="utf-8",
    )
    (tmp_path / "poetry.lock").write_text(
        '[[package]]\nname = "demo"\nversion = "1.0"\n', encoding="utf-8"
    )
    monkeypatch.setattr(upgrades, "PROJECT_DIR", tmp_path)

    def fetch(url):
        if url.endswith("/demo/json"):
            return {"releases": {"1.1": [{}], "1.2": [{}], "2.0": [{}]}}
        version = url.split("/")[-2]
        return {"vulnerabilities": [{"id": "PYSEC-123"}] if version == "1.2" else []}

    monkeypatch.setattr(upgrades, "fetch_json", fetch)
    output = tmp_path / "report.md"
    assert upgrades.main(["-o", str(output)]) == 0
    report = output.read_text(encoding="utf-8")
    assert "# PyPI dependency upgrade report" in report
    assert "**Status:** complete." in report
    assert "| demo | main | 1.0 | &gt;=1.0,&lt;2.0 | 1.1 | 2.0 | 1.2 (PYSEC-123) |" in report
    assert "not a security guarantee" in report
    assert "Markdown report written" in capsys.readouterr().out


def test_markdown_output_records_failures(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.poetry.dependencies]\npython = ">=3.11"\ndemo = "*"\n', encoding="utf-8"
    )
    (tmp_path / "poetry.lock").write_text(
        '[[package]]\nname = "demo"\nversion = "1.0"\n', encoding="utf-8"
    )
    monkeypatch.setattr(upgrades, "PROJECT_DIR", tmp_path)

    def fail(_url):
        raise OSError("network unavailable")

    monkeypatch.setattr(upgrades, "fetch_json", fail)
    output = tmp_path / "report.md"
    assert upgrades.main(["--output", str(output)]) == 1
    report = output.read_text(encoding="utf-8")
    assert "**Incomplete:**" in report
    assert "demo [main]: lookup failed: network unavailable" in report


def test_markdown_output_write_failure_is_reported(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.poetry.dependencies]\npython = ">=3.11"\n', encoding="utf-8"
    )
    (tmp_path / "poetry.lock").write_text("package = []\n", encoding="utf-8")
    monkeypatch.setattr(upgrades, "PROJECT_DIR", tmp_path)
    assert upgrades.main(["-o", str(tmp_path)]) == 1
    assert "Error writing report" in capsys.readouterr().err


def test_markdown_report_separates_runtime_and_non_runtime_groups():
    def result(name, group):
        return upgrades.UpgradeResult(
            upgrades.Dependency(name, group, "*"), "1.0", "1.1", "2.0", []
        )

    report = upgrades.markdown_report(
        [result("dev-package", "dev"), result("runtime-package", "main"),
         result("docs-package", "docs"), result("other-package", "other")],
        [],
    )
    runtime = report.split("## Runtime dependencies (release required to publish changes)")[1]
    runtime_section, non_runtime_section = runtime.split(
        "## Non-runtime dependencies (no release required)"
    )
    assert "| runtime-package | main |" in runtime_section
    assert "| dev-package |" not in runtime_section
    assert "| runtime-package |" not in non_runtime_section
    for name in ("dev-package", "docs-package", "other-package"):
        assert f"| {name} |" in non_runtime_section
