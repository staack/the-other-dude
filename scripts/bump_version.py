#!/usr/bin/env python3
"""Bump TOD's version string everywhere it's written down.

The root VERSION file is authoritative. Check application manifests, the
public site, deployment tags, Helm, CI and the license together. Historical
blog posts and release notes retain their original versions.

    scripts/bump_version.py 9.10.0          # bump every location
    scripts/bump_version.py --check         # verify all locations agree

`--check` does not need a target version — it reads VERSION and confirms
every other location matches it, without writing anything. This is the same
check `backend/tests/unit/test_version_consistency.py` runs in CI; run it
here for a fast manual check without spinning up pytest.

After bumping, `git diff` and commit as part of the normal release process
(see the "Release Process" note in the vault).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Semantic version, no pre-release/build suffixes — nothing in the repo uses
# them today, so we don't pretend to support what we can't verify.
VERSION_RE = re.compile(r"\d+\.\d+\.\d+")


class Location:
    """One place in the repo that hard-codes the version string."""

    def __init__(self, path: str, pattern: str, description: str):
        self.path = REPO_ROOT / path
        # `pattern` must contain exactly one capture group around the version.
        self.regex = re.compile(pattern)
        self.description = description

    def current(self) -> str:
        text = self.path.read_text()
        matches = self.regex.findall(text)
        if len(matches) != 1:
            raise SystemExit(
                f"{self.path.relative_to(REPO_ROOT)}: expected exactly 1 match for "
                f"{self.description!r}, found {len(matches)} — the file format may "
                f"have changed; update the pattern in scripts/bump_version.py"
            )
        return matches[0]

    def bump(self, new_version: str) -> tuple[str, str]:
        text = self.path.read_text()
        old = self.current()
        new_text, count = self.regex.subn(
            lambda m: m.group(0).replace(old, new_version), text
        )
        if count != 1:
            raise SystemExit(
                f"{self.path.relative_to(REPO_ROOT)}: expected exactly 1 substitution for "
                f"{self.description!r}, made {count}"
            )
        self.path.write_text(new_text)
        return old, new_version


LOCATIONS = [
    Location("VERSION", r"\d+\.\d+\.\d+", "the version file itself"),
    Location(
        "frontend/package.json",
        r'"version":\s*"(\d+\.\d+\.\d+)"',
        "npm package version",
    ),
    Location(
        "frontend/package-lock.json",
        r'\A\{\n  "name": "frontend",\n  "version": "(\d+\.\d+\.\d+)"',
        "npm lockfile top-level version",
    ),
    Location(
        "frontend/package-lock.json",
        r'"packages": \{\n    "": \{\n      "name": "frontend",\n      "version": "(\d+\.\d+\.\d+)"',
        "npm lockfile root-package version (packages[''])",
    ),
    Location(
        "backend/pyproject.toml",
        r'version\s*=\s*"(\d+\.\d+\.\d+)"',
        "hatchling project version",
    ),
    Location(
        "backend/app/config.py",
        r'APP_VERSION:\s*str\s*=\s*"(\d+\.\d+\.\d+)"',
        "Pydantic Settings APP_VERSION default",
    ),
    Location(
        "docs/CONFIGURATION.md",
        r"\| `APP_VERSION` \| `(\d+\.\d+\.\d+)` \|",
        "APP_VERSION row in the config reference table",
    ),
    Location(
        "docs/website/index.html",
        r'"softwareVersion":\s*"(\d+\.\d+\.\d+)"',
        "JSON-LD softwareVersion on the marketing site",
    ),
    Location(
        "infrastructure/helm/Chart.yaml",
        r'appVersion:\s*"(\d+\.\d+\.\d+)"',
        "Helm chart appVersion (NOT the chart's own `version:` field, which is independent)",
    ),
    Location(
        "LICENSE",
        r"Licensed Work:\s+The Other Dude v(\d+\.\d+\.\d+)",
        "BSL license header",
    ),
]

# Check the status table independently of the JSON-LD version.
LOCATIONS.append(
    Location(
        "docs/website/index.html",
        r"<tr><td>Version</td><td>(\d+\.\d+\.\d+)</td></tr>",
        "Version row in the marketing site's status table",
    )
)


LOCATIONS.append(
    Location(
        "docs/website/docs.html",
        r"<tr><td><code>APP_VERSION</code></td><td><code>(\d+\.\d+\.\d+)</code></td>",
        "APP_VERSION row in the public documentation table",
    )
)


LOCATIONS.append(
    Location(
        "backend/uv.lock",
        r'name = "the-other-dude-backend"\nversion = "(\d+\.\d+\.\d+)"',
        "uv lockfile root project version",
    )
)


# These files repeat the release tag. Match the syntax, so vendor versions
# and independently versioned container tags stay unchanged.
class RepeatedVersion(Location):
    def current(self) -> str:
        tags = self.regex.findall(self.path.read_text())
        if not tags or len(set(tags)) != 1:
            raise SystemExit(f"Missing or inconsistent release versions in {self.path}")
        return tags[0]

    def bump(self, new_version: str) -> tuple[str, str]:
        old = self.current()
        self.path.write_text(
            self.regex.sub(
                lambda m: m[0].replace(old, new_version), self.path.read_text()
            )
        )
        return old, new_version


for file in (
    "docker-compose.yml",
    "docker-compose.observability.yml",
    ".github/workflows/ci.yml",
    ".github/workflows/release.yml",
):
    LOCATIONS.append(
        RepeatedVersion(
            file,
            r"tod-local/[\w$-]+:(\d+\.\d+\.\d+)(?![\w.-])",
            "dependency image tags",
        )
    )
LOCATIONS.extend(
    [
        RepeatedVersion(
            "docker-compose.prod.yml",
            r"TOD_VERSION:-(\d+\.\d+\.\d+)\}",
            "application image defaults",
        ),
        RepeatedVersion(
            "infrastructure/helm/values.yaml",
            r'\btag: "(\d+\.\d+\.\d+)"',
            "chart release tags",
        ),
    ]
)


# Match release instructions by their context. Earlier upgrade sources,
# historical posts, dependency versions and screenshot filenames stay intact.
for file in (
    "README.md",
    "QUICKSTART.md",
    "docs/README.md",
    "docs/DEPLOYMENT.md",
    "docs/ARCHITECTURE.md",
    "docs/USER-GUIDE.md",
    "infrastructure/helm/README.md",
    "docs/website/index.html",
    "docs/website/docs.html",
    "docs/website/docs/self-hosted-network-management.html",
):
    LOCATIONS.append(
        RepeatedVersion(
            file,
            r"(?m)(?:git clone --branch v|the-other-dude/(?:blob|tree)/v|TOD_VERSION="
            r"|tod-local/[\w$-]+:|<span>|Explore the |stated change date for version "
            r"|Updating TOD \(|^## |Upgrading to |Use the `v|source and matching `"
            r"|application tags `)(\d+\.\d+\.\d+)\b",
            "current installation and website release references",
        )
    )


def check(expected: str) -> list[str]:
    """Return a list of human-readable mismatches; empty means all consistent."""
    problems = []
    for loc in LOCATIONS:
        found = loc.current()
        if found != expected:
            problems.append(
                f"  {loc.path.relative_to(REPO_ROOT)}: has {found!r}, expected {expected!r} ({loc.description})"
            )
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("new_version", nargs="?", help="new version, e.g. 9.10.0")
    group.add_argument(
        "--check", action="store_true", help="verify consistency, don't write"
    )
    args = parser.parse_args()

    if args.check:
        version_loc = LOCATIONS[0]
        expected = version_loc.current()
        problems = check(expected)
        if problems:
            print(f"Version mismatch — VERSION says {expected!r}:", file=sys.stderr)
            print("\n".join(problems), file=sys.stderr)
            return 1
        print(f"All {len(LOCATIONS)} locations agree: {expected}")
        return 0

    if not args.new_version:
        parser.error("new_version is required unless --check is given")
    if not VERSION_RE.fullmatch(args.new_version):
        parser.error(
            f"'{args.new_version}' doesn't look like a semantic version (X.Y.Z)"
        )

    print(f"Bumping to {args.new_version}:")
    for loc in LOCATIONS:
        old, new = loc.bump(args.new_version)
        rel = loc.path.relative_to(REPO_ROOT)
        if old == new:
            print(f"  {rel}: already {new} ({loc.description})")
        else:
            print(f"  {rel}: {old} -> {new} ({loc.description})")

    print(
        "\nReview the diff, then commit. Remember to update the vault's Release Process note if the file list changes."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
