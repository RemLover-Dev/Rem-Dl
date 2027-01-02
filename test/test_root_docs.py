"""Cycle 11 (root/docs): pin docs against code so drift fails in CI.

Version lived in five places with no constant, the User-Agent was two
majors behind, CHANGELOG named a non-existent endpoint, and the coverage
checklist silently missed a newly added test file. Each pin below turns
one of those silent drifts into a loud test failure.
"""
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def _version():
    m = re.search(r'#define MyAppVersion "([\d.]+)"', _read("installer/setup.iss"))
    assert m, "MyAppVersion not found in installer/setup.iss"
    return m.group(1)


def test_version_consistent_across_root_docs():
    v = _version()
    for rel in ("README.md", "README_fa.md"):
        assert f"Version-{v}-" in _read(rel), f"{rel} badge != {v}"
    changelog = _read("CHANGELOG.md")
    first_release = re.search(r"^## \[([\d.]+)\]", changelog, re.M)
    assert first_release and first_release.group(1) == v
    assert f"v{v}" in _read("docs/RELEASE_NOTES.md")


def test_user_agent_matches_shipped_version():
    major_minor = ".".join(_version().split(".")[:2])
    offenders = []
    for path in list(ROOT.glob("*.py")) + list((ROOT / "core").rglob("*.py")):
        for ua in re.findall(r"Rems_Dl/([\d.]+)", path.read_text(encoding="utf-8")):
            if ua != major_minor:
                offenders.append(f"{path.relative_to(ROOT)}: Rems_Dl/{ua}")
    assert not offenders, f"stale User-Agent (want {major_minor}): {offenders}"


def test_changelog_endpoints_exist_in_code():
    entry = (ROOT / "Rems_Dl.py").read_text(encoding="utf-8")
    for endpoint in set(re.findall(r"`(?:GET|POST) (/api/[\w-]+)`", _read("CHANGELOG.md"))):
        assert endpoint in entry, f"CHANGELOG names missing route {endpoint}"


def test_coverage_checklist_matches_tracked_files():
    try:
        tracked = subprocess.run(
            ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("git unavailable")
    if tracked.returncode != 0:
        pytest.skip("not a git checkout")
    listed = re.findall(r"^- \[.\] `([^`]+)`", _read("docs/COVERAGE_CHECKLIST.md"), re.M)
    assert len(listed) == len(set(listed)), "duplicate checklist entries"
    assert set(listed) == set(tracked.stdout.split()), (
        f"checklist drift: missing {sorted(set(tracked.stdout.split()) - set(listed))}, "
        f"stale {sorted(set(listed) - set(tracked.stdout.split()))}"
    )


def test_release_assets_match_build_workflow():
    build = _read(".github/workflows/build.yml")
    notes = _read("docs/RELEASE_NOTES.md")
    for asset in ("Rems-Dl-Windows-x64-Setup.exe", "Rems-Dl-Windows-x64-Portable.zip",
                  "Rems-Dl-Linux-x86_64.tar.gz"):
        assert asset in build and asset in notes, asset
    # Docker base python must stay inside the tested CI matrix.
    docker_py = re.search(r"FROM python:([\d.]+)", _read("Dockerfile")).group(1)
    assert f"'{docker_py}'" in _read(".github/workflows/tests.yml")


def test_repo_url_and_structure_listings_match_tree():
    # setup.iss pointed support/update links at a non-existent repo name
    # (Rems-Dl vs Rem-Dl); every root doc must name the same repository.
    for rel in ("README.md", "README_fa.md", "installer/setup.iss"):
        assert "RemLover-Dev/Rems-Dl" not in _read(rel), rel
    assert "github.com/RemLover-Dev/Rem-Dl" in _read("installer/setup.iss")
    for css in (ROOT / "web" / "css").glob("*.css"):
        for rel in ("README.md", "README_fa.md"):
            assert css.name in _read(rel), f"{rel} structure omits {css.name}"


def test_docker_image_name_matches_ci_and_icon_paths_frozen():
    # CI pushes ghcr.io/${{ github.repository }}; docs hardcoded a
    # different image name, so documented pulls targeted a stale image.
    for rel in ("README.md", "README_fa.md", "Dockerfile", "docs/RELEASE_NOTES.md"):
        assert "ghcr.io/remlover-dev/rems-dl" not in _read(rel), rel
        assert "ghcr.io/remlover-dev/rem-dl" in _read(rel), rel
    # PyInstaller onedir datas land under _internal/
    assert r"{app}\_internal\icon\icon.ico" in _read("installer/setup.iss")
    assert "_internal/icon/icon.png" in _read("install-desktop.sh")
    build = _read(".github/workflows/build.yml")
    assert build.count("if-no-files-found: error") == 2
    assert "fail_on_unmatched_files: true" in build
    assert "needs: [build-windows, build-linux]" in build.split("docker:")[1]
