"""Guard test: every hard-coded version string in the repo must agree.

The root VERSION must agree with application manifests, deployment image
tags, Helm, CI, the public site and the license header.

This test reuses scripts/bump_version.py's own location list — the same
patterns the bump script writes with — so the test and the script can never
disagree about what "the version locations" are. If it fails, either a file
drifted (fix it with `scripts/bump_version.py <version>`, or by hand for
just the outlier) or the bump script's pattern for a file is stale (fix the
pattern in scripts/bump_version.py).

This is pure file-reading -- no database or async required.
"""

import importlib.util
import re
import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_bump_version():
    spec = importlib.util.spec_from_file_location(
        "bump_version", REPO_ROOT / "scripts" / "bump_version.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_version_matches_everywhere():
    bump_version = _load_bump_version()
    expected = bump_version.LOCATIONS[0].current()  # VERSION file
    problems = bump_version.check(expected)
    assert not problems, "Version drift found:\n" + "\n".join(problems)


def test_version_guard_detects_stale_uv_project_version(tmp_path):
    bump_version = _load_bump_version()
    expected = bump_version.LOCATIONS[0].current()
    # Isolate the real version-reference files; never mutate the checkout.
    for loc in bump_version.LOCATIONS:
        relative = loc.path.relative_to(REPO_ROOT)
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(loc.path, target)
        loc.path = target
    bump_version.REPO_ROOT = tmp_path
    lock = tmp_path / "backend/uv.lock"
    lock.write_text(
        re.sub(
            r'(name = "the-other-dude-backend"\nversion = ")[^"]+',
            r"\g<1>0.0.0",
            lock.read_text(),
            count=1,
        )
    )
    problems = bump_version.check(expected)
    assert len(problems) == 1
    assert "backend/uv.lock" in problems[0] and "0.0.0" in problems[0]


def test_release_instructions_follow_patch_without_rewriting_upgrade_sources(tmp_path):
    module = _load_bump_version()
    for loc in module.LOCATIONS:
        relative = loc.path.relative_to(REPO_ROOT)
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(loc.path, target)
        loc.path = target
    module.REPO_ROOT = tmp_path
    before = (tmp_path / "docs/website/docs.html").read_text()
    for loc in module.LOCATIONS:
        loc.bump("99.99.99")
    assert not module.check("99.99.99")
    manual = (tmp_path / "docs/website/docs.html").read_text()
    assert "git clone --branch v99.99.99" in manual
    assert "TOD_VERSION=99.99.99" in manual
    assert "blob/v99.99.99/" in manual
    assert re.findall(r"<strong>From [^<]+", manual) == re.findall(r"<strong>From [^<]+", before)
