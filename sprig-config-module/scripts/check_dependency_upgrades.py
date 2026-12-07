#!/usr/bin/env python3
"""Report direct dependency upgrades and PyPI's known vulnerabilities."""

import argparse
import html
import json
import re
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version


PROJECT_DIR = Path(__file__).resolve().parent.parent
PYTHON_VERSION = ".".join(map(str, sys.version_info[:3]))


@dataclass(frozen=True)
class Dependency:
    name: str
    group: str
    constraint: str


@dataclass(frozen=True)
class UpgradeResult:
    dependency: Dependency
    locked: str
    compatible: str | None
    newest: str | None
    vulnerable: list[str]

    def __str__(self) -> str:
        result = (
            f"{self.dependency.name} [{self.dependency.group}] locked: {self.locked}; "
            f"constraint: {self.dependency.constraint}; "
            f"compatible: {self.compatible or 'none'}; newest: {self.newest or 'none'}"
        )
        if self.vulnerable:
            result += f"; known vulnerable: {', '.join(self.vulnerable)}"
        return result


def parse_constraint(constraint: str) -> SpecifierSet:
    """Translate the Poetry constraints used by this project to PEP 440."""
    parts = []
    for part in constraint.split(","):
        part = part.strip()
        if part == "*":
            continue
        if part.startswith("^"):
            version = part[1:]
            if not re.fullmatch(r"\d+(?:\.\d+)*", version):
                raise ValueError(f"Unsupported Poetry constraint: {constraint}")
            numbers = [int(number) for number in version.split(".")]
            index = next((i for i, number in enumerate(numbers) if number), len(numbers) - 1)
            upper = numbers[: index + 1]
            upper[index] += 1
            parts.extend((f">={version}", f"<{'.'.join(map(str, upper))}"))
        elif re.fullmatch(r"\d+(?:\.\d+)*", part):
            parts.append(f"=={part}")
        else:
            parts.append(part)
    try:
        return SpecifierSet(",".join(parts))
    except InvalidSpecifier as exc:
        raise ValueError(f"Unsupported Poetry constraint: {constraint}") from exc


def read_dependencies(path: Path) -> list[Dependency]:
    with path.open("rb") as file:
        poetry = tomllib.load(file)["tool"]["poetry"]
    groups = {"main": poetry["dependencies"]}
    groups.update(
        (name, group["dependencies"])
        for name, group in poetry.get("group", {}).items()
    )
    dependencies = []
    for group, entries in groups.items():
        for name, declaration in entries.items():
            if group == "main" and name.lower() == "python":
                continue
            if isinstance(declaration, str):
                constraint = declaration
            elif isinstance(declaration, dict) and set(declaration) <= {"version", "extras"}:
                constraint = declaration["version"]
            else:
                raise ValueError(f"Unsupported declaration for {name} in {group}: {declaration}")
            parse_constraint(constraint)
            dependencies.append(Dependency(name, group, constraint))
    return dependencies


def read_locked_versions(path: Path) -> dict[str, list[Version]]:
    with path.open("rb") as file:
        packages = tomllib.load(file)["package"]
    versions: dict[str, list[Version]] = {}
    for package in packages:
        versions.setdefault(canonicalize_name(package["name"]), []).append(
            Version(package["version"])
        )
    return versions


def fetch_json(url: str) -> dict:
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "sprig-config-upgrade-check"})
    with urlopen(request, timeout=20) as response:
        return json.load(response)


def usable_release(files: list[dict]) -> bool:
    for file in files:
        if file.get("yanked", False):
            continue
        requires_python = file.get("requires_python")
        try:
            if not requires_python or Version(PYTHON_VERSION) in SpecifierSet(requires_python):
                return True
        except InvalidSpecifier as exc:
            raise ValueError(f"Invalid Requires-Python: {requires_python}") from exc
    return False


def check_dependency(dependency: Dependency, locked: list[Version]) -> UpgradeResult:
    name = quote(dependency.name, safe="")
    data = fetch_json(f"https://pypi.org/pypi/{name}/json")
    candidates = []
    for text, files in data["releases"].items():
        try:
            version = Version(text)
        except InvalidVersion:
            continue
        if version > max(locked) and not version.is_prerelease and usable_release(files):
            candidates.append((version, text))

    constraint = parse_constraint(dependency.constraint)
    compatible = None
    newest = None
    rejected = []
    for version, text in sorted(candidates, reverse=True):
        if newest is not None and (compatible is not None or version not in constraint):
            continue
        release = fetch_json(f"https://pypi.org/pypi/{name}/{quote(text, safe='')}/json")
        vulnerabilities = release["vulnerabilities"]
        if vulnerabilities:
            rejected.append(f"{text} ({', '.join(item['id'] for item in vulnerabilities)})")
            continue
        if newest is None:
            newest = text
        if compatible is None and version in constraint:
            compatible = text
        if newest is not None and compatible is not None:
            break

    return UpgradeResult(
        dependency=dependency,
        locked=", ".join(str(version) for version in sorted(locked)),
        compatible=compatible,
        newest=newest,
        vulnerable=rejected,
    )


def markdown_report(results: list[UpgradeResult], errors: list[str]) -> str:
    def cell(value: str) -> str:
        return html.escape(value).replace("|", r"\|").replace("\n", " ")

    lines = [
        "# PyPI dependency upgrade report",
        "",
        f"Python: {PYTHON_VERSION}",
        "",
        "**Incomplete:** one or more lookups failed." if errors else "**Status:** complete.",
        "",
        "Candidates exclude prereleases, yanked files, and releases with "
        "PyPI-reported vulnerabilities. No reported vulnerabilities is not a security guarantee.",
        "Compatibility is checked only against this Python version, not other supported "
        "Python versions, platforms, or the complete dependency graph.",
    ]
    for runtime, heading in (
        (True, "Runtime dependencies (release required to publish changes)"),
        (False, "Non-runtime dependencies (no release required)"),
    ):
        lines.extend(
            (
                "",
                f"## {heading}",
                "",
                "| Dependency | Group | Locked | Constraint | Compatible upgrade | Newest upgrade | Known vulnerable |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            )
        )
        for result in results:
            if (result.dependency.group == "main") != runtime:
                continue
            values = (
                result.dependency.name,
                result.dependency.group,
                result.locked,
                result.dependency.constraint,
                result.compatible or "none",
                result.newest or "none",
                ", ".join(result.vulnerable) or "none found among checked releases",
            )
            lines.append("| " + " | ".join(cell(value) for value in values) + " |")
    if errors:
        lines.extend(("", "## Errors", ""))
        lines.extend(f"- {cell(error)}" for error in errors)
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--output", type=Path, help="write a Markdown report to this file")
    args = parser.parse_args(argv)
    try:
        dependencies = read_dependencies(PROJECT_DIR / "pyproject.toml")
        locked = read_locked_versions(PROJECT_DIR / "poetry.lock")
    except (OSError, KeyError, ValueError, tomllib.TOMLDecodeError) as exc:
        print(f"Error reading project dependencies: {exc}", file=sys.stderr)
        return 1

    print(f"PyPI direct-dependency upgrades (Python {PYTHON_VERSION})")
    print("Candidates exclude prereleases, yanked files, and releases with PyPI-reported vulnerabilities.")
    print("Compatibility is checked only against this Python version, not the complete dependency graph.")
    results = []
    errors = []
    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = []
        for dependency in dependencies:
            versions = locked.get(canonicalize_name(dependency.name))
            if not versions:
                error = f"{dependency.name} [{dependency.group}]: not found in poetry.lock"
                print(error, file=sys.stderr)
                errors.append(error)
                continue
            futures.append((dependency, executor.submit(check_dependency, dependency, versions)))
        for dependency, future in futures:
            try:
                result = future.result()
                results.append(result)
                print(result)
            except (OSError, URLError, ValueError, KeyError, TypeError) as exc:
                error = f"{dependency.name} [{dependency.group}]: lookup failed: {exc}"
                print(error, file=sys.stderr)
                errors.append(error)
    if args.output:
        if args.output.exists():
            print(f"Warning: {args.output} already exists and will be overwritten.", file=sys.stderr)
        else:
            print(f"Creating new report file at {args.output}", file=sys.stderr)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            print(f"Report file {args.output} is ready for writing.", file=sys.stderr)
            
        try:
            args.output.write_text(markdown_report(results, errors), encoding="utf-8")
        except OSError as exc:
            print(f"Error writing report to {args.output}: {exc}", file=sys.stderr)
            return 1
        print(f"Markdown report written to {args.output}")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
