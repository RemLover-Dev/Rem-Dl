"""Static pins for installer/setup.iss + CI manifest check.

The installer must fail loudly -- at compile time in CI, and at install
time on the user's machine -- instead of silently shipping/running
without the VC++ runtime, bundling whatever is in dist\\, or leaving
stale PyInstaller files behind on upgrade.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ISS = (ROOT / "installer" / "setup.iss").read_text(encoding="utf-8-sig")
BUILD = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")


def test_vc_redist_bundle_is_required_not_optional():
    # A missing bundle must fail the ISCC compile, not be skipped.
    assert "skipifsourcedoesntexist" not in ISS.replace(
        "; No skipifsourcedoesntexist:", ""
    )
    assert '#error "dependencies\\vc_redist.x64.exe missing' in ISS


def test_compile_time_manifest_guards():
    assert '#error "dist\\Rems_Dl\\Rems_Dl.exe missing' in ISS
    assert '#error "dist\\Rems_Dl\\_internal\\icon\\icon.ico missing' in ISS
    # Redistributable must not be bundled into the app folder from dist\.
    assert 'Excludes: "vc_redist.x64.exe' in ISS


def test_upgrade_deletes_stale_internal_tree():
    assert "[InstallDelete]" in ISS
    assert 'Type: filesandordirs; Name: "{app}\\_internal"' in ISS


def test_vc_redist_exit_code_is_checked():
    # Installed from [Code], not a [Run] entry that ignores failure.
    assert "function PrepareToInstall" in ISS
    assert "ewWaitUntilTerminated" in ISS
    for code in ("1638", "3010"):
        assert code in ISS
    run_section = re.search(r"^\[Run\]$(.*?)^\[Code\]$", ISS, re.M | re.S).group(1)
    assert "vc_redist" not in run_section
    # 3010 (restart required) must also suppress the postinstall launch
    assert "RestartPending := True" in ISS
    assert "Check: CanLaunchAfterInstall" in run_section


def test_ci_verifies_inputs_and_iscc_exit_code():
    assert "Verify installer inputs (manifest check)" in BUILD
    assert "Get-AuthenticodeSignature" in BUILD
    assert 'throw "Missing installer input:' in BUILD
    assert "if ($LASTEXITCODE -ne 0)" in BUILD
