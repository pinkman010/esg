from __future__ import annotations

import hashlib
import importlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
HARNESS = ROOT / "scripts/delivery/Invoke-CleanAcceptance.ps1"
POWERSHELL = Path(os.environ["WINDIR"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
AUTHORIZED_ASSET_SKIPS = (
    (
        "tests.api.test_phase17_product_closure_e2e",
        "test_goldwind_digital_pdf_product_closure[asyncio]",
        "authorized Goldwind regression asset is not installed",
    ),
    (
        "tests.services.test_ai_evaluation_service",
        "test_final_adjudication_overlays_manual_baseline_without_mutating_workbook",
        "authorized Envision manual review workbook is not installed",
    ),
    (
        "tests.tools.test_build_requirement_structure_v2",
        "test_real_v3_structure_has_frozen_577_scope",
        "authorized Envision manual review workbook is not installed",
    ),
)


def run_script(code: str, **values: str) -> subprocess.CompletedProcess[str]:
    assert HARNESS.is_file(), "Task 11 acceptance harness is missing"
    environment = os.environ.copy()
    # Windows PowerShell must discover its own modules, not the host's PowerShell 7 modules.
    environment = {key: value for key, value in environment.items() if key.upper() != "PSMODULEPATH"}
    environment["ACCEPTANCE_SCRIPT"] = str(HARNESS)
    environment.update(values)
    return subprocess.run(
        [str(POWERSHELL), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
         ". $env:ACCEPTANCE_SCRIPT; " + code],
        env=environment, capture_output=True, text=True, timeout=30,
    )


def make_zip(tmp_path: Path, names: list[str]) -> tuple[Path, Path]:
    archive = tmp_path / "candidate.zip"
    with zipfile.ZipFile(archive, "w") as package:
        for name in names:
            package.writestr(name, b"synthetic acceptance fixture")
    checksum = tmp_path / "SHA256SUMS.txt"
    checksum.write_text(
        hashlib.sha256(archive.read_bytes()).hexdigest() + "  candidate.zip\n",
        encoding="utf-8",
    )
    return archive, checksum


def expand_archive(tmp_path: Path, archive: Path, checksum: Path):
    return run_script(
        "Expand-EsgAcceptanceArchive -ArchivePath $env:TEST_ARCHIVE "
        "-ChecksumPath $env:TEST_CHECKSUM -TargetRoot $env:TEST_TARGET "
        "-AllowedRoot $env:TEST_BOUNDARY",
        TEST_ARCHIVE=str(archive), TEST_CHECKSUM=str(checksum),
        TEST_TARGET=str(tmp_path / "isolated/source"), TEST_BOUNDARY=str(tmp_path / "isolated"),
    )


def test_acceptance_extracts_verified_archive_into_new_target(tmp_path):
    archive, checksum = make_zip(tmp_path, ["README.md", "docs/example.md"])
    result = expand_archive(tmp_path, archive, checksum)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "isolated/source/docs/example.md").read_bytes() == b"synthetic acceptance fixture"
    repeated = expand_archive(tmp_path, archive, checksum)
    assert repeated.returncode != 0
    assert "ACCEPTANCE_TARGET_EXISTS" in repeated.stderr


@pytest.mark.parametrize("names", [
    ["../outside.txt"], ["/absolute.txt"], ["folder/file.txt:stream"],
    ["README.md", "readme.md"], ["folder/../file.txt"],
])
def test_acceptance_rejects_unsafe_archive_before_extraction(tmp_path, names):
    archive, checksum = make_zip(tmp_path, names)
    result = expand_archive(tmp_path, archive, checksum)
    assert result.returncode != 0
    assert "ACCEPTANCE_ZIP_ENTRY_INVALID" in result.stderr
    assert not (tmp_path / "isolated/source").exists()
    assert not (tmp_path / "outside.txt").exists()


def test_acceptance_rejects_outer_checksum_mismatch_before_writes(tmp_path):
    archive, checksum = make_zip(tmp_path, ["README.md"])
    checksum.write_text("0" * 64 + "  candidate.zip\n", encoding="utf-8")
    result = expand_archive(tmp_path, archive, checksum)
    assert result.returncode != 0
    assert "ACCEPTANCE_CHECKSUM_MISMATCH" in result.stderr
    assert not (tmp_path / "isolated").exists()


def test_acceptance_manifest_checks_content_and_unlisted_files(tmp_path):
    payload = tmp_path / "README.md"
    payload.write_text("synthetic fixture", encoding="utf-8")
    manifest = {
        "public_version": "1.5", "package_version": "1.5.0", "git_commit": "a" * 40,
        "files": [{"path": "README.md", "size_bytes": payload.stat().st_size,
                   "sha256": hashlib.sha256(payload.read_bytes()).hexdigest()}],
    }
    (tmp_path / "release-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    code = "Test-EsgAcceptanceManifest -TargetRoot $env:TEST_TARGET | Out-Null"
    good = run_script(code, TEST_TARGET=str(tmp_path))
    assert good.returncode == 0, good.stderr
    payload.write_text("corrupt", encoding="utf-8")
    corrupt = run_script(code, TEST_TARGET=str(tmp_path))
    assert corrupt.returncode != 0
    assert "ACCEPTANCE_PAYLOAD_MISMATCH" in corrupt.stderr
    payload.write_text("synthetic fixture", encoding="utf-8")
    (tmp_path / "unlisted.txt").write_text("not in manifest", encoding="utf-8")
    unlisted = run_script(code, TEST_TARGET=str(tmp_path))
    assert unlisted.returncode != 0
    assert "ACCEPTANCE_UNLISTED_PAYLOAD" in unlisted.stderr


def test_acceptance_redacts_passwords_connection_urls_and_keys():
    result = run_script(
        "Protect-EsgAcceptanceLog -Text $env:TEST_LOG -Secrets @($env:TEST_SECRET)",
        TEST_SECRET="synthetic-db-password",
        TEST_LOG="password synthetic-db-password postgresql+psycopg://user:secret@localhost/db sk-synthetic-private-token",
    )
    assert result.returncode == 0, result.stderr
    assert "synthetic-db-password" not in result.stdout
    assert "user:secret" not in result.stdout
    assert "sk-synthetic-private-token" not in result.stdout


def test_acceptance_rejects_path_escape_and_colliding_ports(tmp_path):
    escaped = run_script(
        "Assert-EsgAcceptanceTarget -Path $env:TEST_PATH -Root $env:TEST_ROOT",
        TEST_PATH=str(tmp_path / "outside"), TEST_ROOT=str(tmp_path / "approved"),
    )
    assert escaped.returncode != 0
    assert "ACCEPTANCE_PATH_INVALID" in escaped.stderr
    collision = run_script("Assert-EsgAcceptancePorts -Ports @(15432,15432,18000)")
    assert collision.returncode != 0
    assert "ACCEPTANCE_PORT_INVALID" in collision.stderr


def test_acceptance_child_isolates_environment_and_redacts_log(tmp_path):
    child = tmp_path / "child.py"
    child.write_text(
        "import os\n"
        "assert os.environ.get('OPENAI_COMPATIBLE_API_KEY') is None\n"
        "assert os.environ.get('APP_ENV') == 'test'\n"
        "assert os.environ.get('COMPOSE_FILE') is None\n"
        "assert os.environ.get('UV_PROJECT_ENVIRONMENT') is None\n"
        "print('synthetic-child-secret')\n",
        encoding="utf-8",
    )
    log = tmp_path / "child.log"
    result = run_script(
        "Invoke-EsgAcceptanceCommand -FilePath $env:TEST_PYTHON "
        "-ArgumentList @($env:TEST_CHILD) -WorkingDirectory $env:TEST_ROOT "
        "-LogPath $env:TEST_LOGFILE -Environment @{APP_ENV='test'} "
        "-Secrets @('synthetic-child-secret') | Out-Null",
        TEST_PYTHON=sys.executable, TEST_CHILD=str(child), TEST_ROOT=str(tmp_path),
        TEST_LOGFILE=str(log), OPENAI_COMPATIBLE_API_KEY="inherited-key-must-not-reach-child", APP_ENV="demo",
        COMPOSE_FILE="outside-compose.yml", UV_PROJECT_ENVIRONMENT="outside-venv",
    )
    assert result.returncode == 0, result.stderr
    assert "synthetic-child-secret" not in log.read_text(encoding="utf-8-sig")
    assert "[REDACTED]" in log.read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("body,error", [
    ("raise SystemExit(9)", "ACCEPTANCE_COMMAND_FAILED:9"),
    ("import time; time.sleep(15)", "ACCEPTANCE_COMMAND_TIMEOUT"),
])
def test_acceptance_child_failure_never_reports_success(tmp_path, body, error):
    child = tmp_path / "child.py"
    child.write_text(body, encoding="utf-8")
    result = run_script(
        "Invoke-EsgAcceptanceCommand -FilePath $env:TEST_PYTHON "
        "-ArgumentList @($env:TEST_CHILD) -WorkingDirectory $env:TEST_ROOT "
        "-LogPath $env:TEST_LOGFILE -TimeoutSeconds 1 | Out-Null",
        TEST_PYTHON=sys.executable, TEST_CHILD=str(child), TEST_ROOT=str(tmp_path),
        TEST_LOGFILE=str(tmp_path / "child.log"),
    )
    assert result.returncode != 0
    assert error in result.stderr


def test_acceptance_config_is_new_local_and_external_features_disabled(tmp_path):
    (tmp_path / ".env.example").write_bytes((ROOT / ".env.example").read_bytes())
    result = run_script(
        "New-EsgAcceptanceConfig -TargetRoot $env:TEST_TARGET -ProjectName 'esg-acceptance-test' "
        "-PgPort 15432 -ApiPort 18000 -WebPort 13000 -Password 'synthetic-password'",
        TEST_TARGET=str(tmp_path),
    )
    assert result.returncode == 0, result.stderr
    contents = (tmp_path / ".env").read_text(encoding="utf-8-sig")
    config = dict(line.split("=", 1) for line in contents.splitlines() if line and not line.startswith("#"))
    assert config["POSTGRES_PORT"] == "15432"
    assert config["BACKEND_PORT"] == "18000"
    assert config["FRONTEND_PORT"] == "13000"
    assert config["NEXT_PUBLIC_API_BASE_URL"] == "http://localhost:18000"
    assert config["APP_ENV"] == "demo"
    assert config["OPENAI_COMPATIBLE_API_KEY"] == config["EMBEDDING_API_KEY"] == ""
    assert config["OCR_ENABLED"] == config["EMBEDDING_ENABLED"] == "false"


def test_acceptance_promotes_only_hash_verified_runtime_into_empty_target(tmp_path):
    source = tmp_path / "source"
    restored = tmp_path / "restored"
    source.mkdir()
    restored.mkdir()
    (source / "uploads").mkdir()
    (restored / "uploads").mkdir()
    (source / "uploads/report.pdf").write_bytes(b"synthetic PDF")
    (restored / "uploads/report.pdf").write_bytes(b"corrupt PDF")
    code = (
        "$snapshot = Get-EsgAcceptanceFileSnapshot -Root $env:TEST_SOURCE; "
        "Copy-EsgAcceptanceRuntime -RestoredRoot $env:TEST_RESTORED "
        "-TargetRoot $env:TEST_TARGET -Expected $snapshot"
    )
    values = dict(TEST_SOURCE=str(source), TEST_RESTORED=str(restored), TEST_TARGET=str(tmp_path / "demo"))
    bad = run_script(code, **values)
    assert bad.returncode != 0
    assert "ACCEPTANCE_RUNTIME_MISMATCH" in bad.stderr
    assert not (tmp_path / "demo").exists()
    (restored / "uploads/report.pdf").write_bytes(b"synthetic PDF")
    good = run_script(code, **values)
    assert good.returncode == 0, good.stderr
    assert (tmp_path / "demo/uploads/report.pdf").read_bytes() == b"synthetic PDF"
    repeated = run_script(code, **values)
    assert repeated.returncode != 0
    assert "ACCEPTANCE_RUNTIME_TARGET_NOT_EMPTY" in repeated.stderr


def test_acceptance_entry_requires_explicit_archive_before_mutation():
    result = run_script("Invoke-EsgCleanAcceptance -ArchivePath '' -ChecksumPath ''")
    assert result.returncode != 0
    assert "ACCEPTANCE_ARCHIVE_REQUIRED" in result.stderr


def test_acceptance_junit_rejects_unregistered_skip_and_requires_migration(tmp_path):
    path = tmp_path / "pytest.xml"
    migration = '<testcase classname="tests.db.test_migration_roundtrip" name="test_empty_database_upgrade_downgrade_upgrade_roundtrip"/>'
    path.write_text('<testsuites><testsuite>' + migration + '</testsuite></testsuites>', encoding="utf-8")
    code = 'Test-EsgAcceptanceJUnit -Path $env:TEST_JUNIT -AllowAuthorizedAssetSkips | ConvertTo-Json'
    result = run_script(code, TEST_JUNIT=str(path))
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["passed"] == 1
    path.write_text('<testsuites><testsuite>' + migration + '<testcase name="other"><skipped message="no pwsh"/></testcase></testsuite></testsuites>', encoding="utf-8")
    bad = run_script(code, TEST_JUNIT=str(path))
    assert bad.returncode != 0
    assert "ACCEPTANCE_TEST_SKIP_INVALID" in bad.stderr
    path.write_text('<testsuites><testsuite><testcase name="other"/></testsuite></testsuites>', encoding="utf-8")
    missing = run_script(code, TEST_JUNIT=str(path))
    assert missing.returncode != 0
    assert "ACCEPTANCE_MIGRATION_TEST_MISSING" in missing.stderr


def _asset_skip_junit(tmp_path, skipped):
    from xml.etree import ElementTree

    suites = ElementTree.Element("testsuites")
    suite = ElementTree.SubElement(suites, "testsuite")
    ElementTree.SubElement(
        suite, "testcase", classname="tests.db.test_migration_roundtrip",
        name="test_empty_database_upgrade_downgrade_upgrade_roundtrip",
    )
    for classname, name, reason in skipped:
        case = ElementTree.SubElement(suite, "testcase", classname=classname, name=name)
        ElementTree.SubElement(case, "skipped", message=reason)
    path = tmp_path / "asset-skips.xml"
    ElementTree.ElementTree(suites).write(path, encoding="utf-8", xml_declaration=True)
    return path


def test_acceptance_junit_allows_only_registered_missing_assets_in_delivery(tmp_path):
    path = _asset_skip_junit(tmp_path, AUTHORIZED_ASSET_SKIPS)
    result = run_script(
        "Test-EsgAcceptanceJUnit -Path $env:TEST_JUNIT -AllowAuthorizedAssetSkips | ConvertTo-Json",
        TEST_JUNIT=str(path),
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "total": 4, "passed": 1, "skipped": 3, "migration_roundtrip": "passed",
    }


@pytest.mark.parametrize("asset_skip", AUTHORIZED_ASSET_SKIPS)
def test_acceptance_junit_maintainer_rejects_each_missing_asset(tmp_path, asset_skip):
    path = _asset_skip_junit(tmp_path, [asset_skip])
    result = run_script(
        "Test-EsgAcceptanceJUnit -Path $env:TEST_JUNIT -AllowAuthorizedAssetSkips:$false",
        TEST_JUNIT=str(path),
    )
    assert result.returncode != 0
    assert "ACCEPTANCE_TEST_SKIP_INVALID" in result.stderr


@pytest.mark.parametrize("asset_skip", AUTHORIZED_ASSET_SKIPS)
@pytest.mark.parametrize("mutation", ["classname", "name", "reason", "case", "duplicate"])
def test_acceptance_junit_rejects_spoofed_or_duplicate_asset_skips(tmp_path, asset_skip, mutation):
    classname, name, reason = asset_skip
    changed = {
        "classname": (classname + ".other", name, reason),
        "name": (classname, name + "_other", reason),
        "reason": (classname, name, reason + " (other failure)"),
        "case": (classname.upper(), name, reason),
        "duplicate": asset_skip,
    }[mutation]
    skipped = [asset_skip, asset_skip] if mutation == "duplicate" else [changed]
    path = _asset_skip_junit(tmp_path, skipped)
    result = run_script(
        "Test-EsgAcceptanceJUnit -Path $env:TEST_JUNIT -AllowAuthorizedAssetSkips",
        TEST_JUNIT=str(path),
    )
    assert result.returncode != 0
    assert "ACCEPTANCE_TEST_SKIP_INVALID" in result.stderr


@pytest.mark.parametrize("delivery", [False, True])
def test_acceptance_junit_accepts_executed_migration_without_skips(tmp_path, delivery):
    path = _asset_skip_junit(tmp_path, ())
    result = run_script(
        "Test-EsgAcceptanceJUnit -Path $env:TEST_JUNIT "
        + ("-AllowAuthorizedAssetSkips " if delivery else "")
        + "| ConvertTo-Json",
        TEST_JUNIT=str(path),
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "total": 1, "passed": 1, "skipped": 0, "migration_roundtrip": "passed",
    }


@pytest.mark.parametrize("delivery", [False, True])
@pytest.mark.parametrize("migration_state", ["missing", "skipped", "duplicate"])
def test_acceptance_junit_requires_one_executed_migration_in_both_modes(tmp_path, delivery, migration_state):
    migration = (
        '<testcase classname="tests.db.test_migration_roundtrip" '
        'name="test_empty_database_upgrade_downgrade_upgrade_roundtrip">'
    )
    cases = {
        "missing": '<testcase name="other"/>',
        "skipped": migration + '<skipped message="database unavailable"/></testcase>',
        "duplicate": (migration + '</testcase>') * 2,
    }[migration_state]
    path = tmp_path / "migration.xml"
    path.write_text(
        '<testsuites><testsuite>' + cases + '</testsuite></testsuites>',
        encoding="utf-8",
    )
    result = run_script(
        "Test-EsgAcceptanceJUnit -Path $env:TEST_JUNIT "
        + ("-AllowAuthorizedAssetSkips" if delivery else ""),
        TEST_JUNIT=str(path),
    )
    assert result.returncode != 0
    error = "ACCEPTANCE_TEST_SKIP_INVALID" if migration_state == "skipped" else "ACCEPTANCE_MIGRATION_TEST_MISSING"
    assert error in result.stderr


@pytest.mark.parametrize("asset_skip", AUTHORIZED_ASSET_SKIPS[1:])
@pytest.mark.parametrize("workbook_present", [False, True])
def test_envision_asset_tests_skip_only_absent_workbook(tmp_path, monkeypatch, asset_skip, workbook_present):
    classname, name, reason = asset_skip
    module = importlib.import_module(classname)
    monkeypatch.setattr(module, "__file__", str(tmp_path / Path(*classname.split(".")).with_suffix(".py")))
    if workbook_present:
        workbook = tmp_path / "data/review_inputs/envision_2024/manual/envision_2024_577_manual_review_second_review_Pro_20260719.xlsx"
        workbook.parent.mkdir(parents=True)
        workbook.write_bytes(b"invalid workbook must fail, never skip")
        for filename in ("gri_requirement_checklist.json", "gri_requirement_checklist_v3.json"):
            target = tmp_path / "data/manifests" / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((ROOT / "backend/data/manifests" / filename).read_bytes())
    error = pytest.skip.Exception
    match = "^" + reason + "$"
    if workbook_present:
        if classname == "tests.tools.test_build_requirement_structure_v2":
            error, match = ValueError, "review workbook SHA256 mismatch"
        else:
            error, match = zipfile.BadZipFile, "File is not a zip file"
    with pytest.raises(error, match=match):
        if classname == "tests.tools.test_build_requirement_structure_v2":
            getattr(module, name)(tmp_path)
        else:
            getattr(module, name)()


def test_acceptance_restore_paths_must_be_relative_to_new_runtime(tmp_path):
    code = 'Assert-EsgAcceptanceRuntimePath -Value $env:TEST_VALUE -TargetRoot $env:TEST_TARGET'
    valid = run_script(code, TEST_TARGET=str(tmp_path), TEST_VALUE='backend/data/runtime/demo/uploads/synthetic.pdf')
    assert valid.returncode == 0, valid.stderr
    for value in ('C:/outside/report.pdf', 'backend/data/runtime/demo/../report.pdf', 'backend/data/reports/report.pdf'):
        invalid = run_script(code, TEST_TARGET=str(tmp_path), TEST_VALUE=value)
        assert invalid.returncode != 0
        assert "ACCEPTANCE_RUNTIME_PATH_INVALID" in invalid.stderr


def test_acceptance_port_probe_failure_is_not_treated_as_free():
    result = run_script(
        "function Get-NetTCPConnection {}; function netsh { $global:LASTEXITCODE=9; '' }; "
        "Assert-EsgAcceptancePorts -Ports @(15432)"
    )
    assert result.returncode != 0
    assert "ACCEPTANCE_PORT_PROBE_FAILED" in result.stderr


def test_acceptance_listener_query_failure_is_not_treated_as_free():
    result = run_script(
        "function Get-NetTCPConnection { throw 'Access is denied' }; "
        "Assert-EsgAcceptancePorts -Ports @(15432)"
    )
    assert result.returncode != 0
    assert "ACCEPTANCE_PORT_PROBE_FAILED" in result.stderr


def test_acceptance_rejects_existing_compose_project_without_volume():
    result = run_script(
        "Assert-EsgAcceptanceNewProject -ProjectName 'esg-accept-existing' "
        "-ExistingProjects @('esg-accept-existing') -ExistingVolumes @()"
    )
    assert result.returncode != 0
    assert "ACCEPTANCE_PROJECT_EXISTS" in result.stderr
