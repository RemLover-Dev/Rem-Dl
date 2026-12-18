import importlib
import json
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / ".specify" / "scripts" / "python"
sys.path.insert(0, str(SCRIPTS_DIR))

common = importlib.import_module("common")
create_new_feature = importlib.import_module("create_new_feature")


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _preset_manifest(
    strategy: str, file_name: str = "templates/spec-template.md"
) -> str:
    return (
        "provides:\n"
        "  templates:\n"
        "    - type: template\n"
        "      name: spec-template\n"
        f"      file: {file_name}\n"
        f"      strategy: {strategy}\n"
    )


def test_int64_from_digits_bounds() -> None:
    assert create_new_feature._int64_from_digits("9223372036854775807") == 2**63 - 1
    assert create_new_feature._int64_from_digits("9223372036854775808") is None
    assert create_new_feature._int64_from_digits("0007") == 7


def test_fit_branch_name_truncates_suffix() -> None:
    name = create_new_feature._fit_branch_name("001", "a" * 400)
    assert len(name) == 244
    assert name.startswith("001-")
    assert not name.endswith("-")


def test_generate_branch_name_drops_stop_words() -> None:
    assert (
        create_new_feature._generate_branch_name("Add user authentication system")
        == "user-authentication-system"
    )


def test_generate_branch_name_keeps_uppercase_acronym() -> None:
    assert create_new_feature._generate_branch_name("Add UI to the app") == "ui-app"


def test_get_highest_from_specs_ignores_timestamps(tmp_path: Path) -> None:
    specs = tmp_path / "specs"
    for name in ("001-a", "007-b", "20260928-174937-c"):
        (specs / name).mkdir(parents=True)
    assert create_new_feature._get_highest_from_specs(specs) == 7


def test_persist_feature_json_strips_root_and_leaves_no_temp(tmp_path: Path) -> None:
    feature_dir = tmp_path / "specs" / "001-user-auth"
    common.persist_feature_json(tmp_path, str(feature_dir))
    specify_dir = tmp_path / ".specify"
    data = json.loads((specify_dir / "feature.json").read_text(encoding="utf-8"))
    assert data == {"feature_directory": "specs/001-user-auth"}
    assert [p.name for p in specify_dir.iterdir()] == ["feature.json"]


def test_sorted_preset_ids_falls_back_on_malformed_registry(tmp_path: Path) -> None:
    presets = tmp_path / "presets"
    for name in ("beta", "alpha"):
        (presets / name).mkdir(parents=True)
    (presets / ".registry").write_text("{not json", encoding="utf-8")
    assert common._sorted_preset_ids(presets) == ["alpha", "beta"]


def test_sorted_preset_ids_respects_registry_priority(tmp_path: Path) -> None:
    presets = tmp_path / "presets"
    for name in ("alpha", "beta", "disabled"):
        (presets / name).mkdir(parents=True)
    (presets / ".registry").write_text(
        json.dumps(
            {
                "presets": {
                    "alpha": {"priority": 20},
                    "beta": {"priority": 5},
                    "disabled": {"priority": 1, "enabled": False},
                }
            }
        ),
        encoding="utf-8",
    )
    assert common._sorted_preset_ids(presets) == ["beta", "alpha"]


def test_resolve_template_prefers_override(tmp_path: Path) -> None:
    _write(tmp_path / ".specify/templates/spec-template.md", "CORE")
    _write(tmp_path / ".specify/templates/overrides/spec-template.md", "OVERRIDE")
    assert common.resolve_template_content("spec-template", tmp_path) == "OVERRIDE"


def test_resolve_template_prepends_preset_layer(tmp_path: Path) -> None:
    _write(tmp_path / ".specify/templates/spec-template.md", "CORE")
    preset = tmp_path / ".specify/presets/p1"
    _write(preset / "preset.yml", _preset_manifest("prepend"))
    _write(preset / "templates/spec-template.md", "PRE")
    assert common.resolve_template_content("spec-template", tmp_path) == "PRE\n\nCORE"


def test_resolve_template_rejects_manifest_path_escape(tmp_path: Path) -> None:
    _write(tmp_path / ".specify/templates/spec-template.md", "CORE")
    _write(
        tmp_path / ".specify/presets/p1/preset.yml",
        _preset_manifest("replace", "../spec-template.md"),
    )
    assert common.resolve_template_content("spec-template", tmp_path) == "CORE"


@pytest.mark.skipif(sys.platform == "win32", reason="symlink privileges vary")
def test_resolve_template_rejects_symlinked_manifest_file(tmp_path: Path) -> None:
    outside = _write(tmp_path / "outside.md", "SECRET")
    preset = tmp_path / ".specify/presets/p1"
    _write(preset / "preset.yml", _preset_manifest("replace"))
    symlink = preset / "templates/spec-template.md"
    symlink.parent.mkdir(parents=True)
    symlink.symlink_to(outside)
    _write(tmp_path / ".specify/templates/spec-template.md", "CORE")
    assert common.resolve_template_content("spec-template", tmp_path) == "CORE"


def test_resolve_template_rejects_malformed_manifest_section(tmp_path: Path) -> None:
    _write(tmp_path / ".specify/templates/spec-template.md", "CORE")
    _write(
        tmp_path / ".specify/presets/p1/preset.yml",
        "provides:\n  templates: nope\n",
    )
    with pytest.raises(common.TemplateResolutionError):
        common.resolve_template_content("spec-template", tmp_path)


def test_create_new_feature_dry_run_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path / ".specify/templates/spec-template.md", "SPEC")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SPECIFY_INIT_DIR", raising=False)
    monkeypatch.delenv("SPECIFY_FEATURE", raising=False)

    rc = create_new_feature.main(
        ["--json", "--dry-run", "Add user authentication system"]
    )

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "BRANCH_NAME": "001-user-authentication-system",
        "SPEC_FILE": str(tmp_path / "specs/001-user-authentication-system/spec.md"),
        "FEATURE_NUM": "001",
        "DRY_RUN": True,
    }
    assert not (tmp_path / "specs").exists()


def test_create_new_feature_writes_spec_and_feature_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path / ".specify/templates/spec-template.md", "SPEC")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SPECIFY_INIT_DIR", raising=False)
    monkeypatch.delenv("SPECIFY_FEATURE", raising=False)

    rc = create_new_feature.main(["--short-name", "user-auth", "Add user auth"])

    assert rc == 0
    spec = tmp_path / "specs/001-user-auth/spec.md"
    assert spec.read_text(encoding="utf-8") == "SPEC"
    feature_json = json.loads(
        (tmp_path / ".specify/feature.json").read_text(encoding="utf-8")
    )
    assert feature_json == {"feature_directory": "specs/001-user-auth"}
