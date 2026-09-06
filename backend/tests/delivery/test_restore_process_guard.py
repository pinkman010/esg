from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[3]
POWERSHELLS = ("powershell.exe", "pwsh.exe")


@pytest.fixture(params=POWERSHELLS)
def powershell(request):
    executable = shutil.which(request.param)
    if os.name != "nt" or executable is None:
        pytest.skip(f"Windows {request.param} is required for the restore guard")
    return executable


@pytest.fixture
def unrelated_process(tmp_path):
    outside_root = tmp_path / "other-checkout"
    outside_root.mkdir()
    process = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"],
        cwd=outside_root,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        yield process
        assert process.poll() is None, "restore must leave the unrelated process running"
    finally:
        # Only the test owns this child; production restore must never stop processes.
        process.communicate(timeout=10)


def _run_restore(tmp_path, powershell, setup, *, live_pid=None):
    root = tmp_path / "release"
    scripts = root / "scripts/delivery"
    scripts.mkdir(parents=True)
    for name in ("Delivery.Common.ps1", "Restore-EsgAgentBackup.ps1"):
        shutil.copy2(PROJECT_ROOT / "scripts/delivery" / name, scripts / name)
    environment = os.environ.copy()
    environment["ESG_RESTORE_GUARD_ROOT"] = str(root)
    if live_pid is not None:
        environment["ESG_RESTORE_GUARD_LIVE_PID"] = str(live_pid)
    command = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
# Isolate external command boundaries; the real guard and common helpers execute below.
function docker { throw 'TEST_EXTERNAL_COMMAND_REACHED: docker' }
function uv { throw 'TEST_EXTERNAL_COMMAND_REACHED: uv' }
$root = $env:ESG_RESTORE_GUARD_ROOT
$scripts = Join-Path $root 'scripts/delivery'
. (Join-Path $scripts 'Delivery.Common.ps1')
$manifestPath = Get-EsgProcessManifestPath
$livePid = $PID
if ($env:ESG_RESTORE_GUARD_LIVE_PID) { $livePid = [int]$env:ESG_RESTORE_GUARD_LIVE_PID }
$liveStart = (Get-Process -Id $livePid).StartTime.ToUniversalTime()
$manifest = [ordered]@{
  schema_version = 1
  root_hash = Get-EsgRootHash
  project_root = Get-EsgProjectRoot
  started_at_utc = $liveStart.ToString('o')
  browser_opened = $false
  backend = [ordered]@{
    pid = 2147483647
    process_started_at_utc = '2020-01-01T00:00:00.0000000Z'
    working_directory = Join-Path $root 'backend'
    port = 18000
    command_signature = 'uv run --frozen --no-sync uvicorn src.main:app'
    stdout_log = Join-Path $root 'backend.out.log'
    stderr_log = Join-Path $root 'backend.err.log'
  }
  frontend = [ordered]@{
    pid = 2147483647
    process_started_at_utc = '2020-01-01T00:00:00.0000000Z'
    working_directory = Join-Path $root 'frontend'
    port = 13000
    command_signature = 'corepack pnpm start'
    stdout_log = Join-Path $root 'frontend.out.log'
    stderr_log = Join-Path $root 'frontend.err.log'
  }
}
""" + setup + r"""
$originalManifest = $null
if (Test-Path -LiteralPath $manifestPath -PathType Leaf) {
  $originalManifest = [System.IO.File]::ReadAllText($manifestPath)
}
try {
  & (Join-Path $scripts 'Restore-EsgAgentBackup.ps1') `
    -ArchivePath (Join-Path $root 'absent-backup.zip') `
    -TargetDatabase 'esg_agent_restore_guard_test' `
    -ConfirmDatabase 'esg_agent_restore_guard_test'
  throw 'TEST_UNEXPECTED_SUCCESS'
} catch {
  Write-Output ('RESTORE_RESULT=' + $_.Exception.Message)
  if ($null -ne $originalManifest -and
      $originalManifest -ne [System.IO.File]::ReadAllText($manifestPath)) {
    throw 'TEST_MANIFEST_MODIFIED'
  }
  exit 17
}
"""
    completed = subprocess.run(
        [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert completed.returncode == 17, completed.stdout + completed.stderr
    assert completed.stderr == "", completed.stderr
    return completed.stdout.strip()


@pytest.mark.parametrize("service", ("backend", "frontend"))
@pytest.mark.parametrize("timestamp_format", ("utc", "offset"))
def test_restore_rejects_current_running_service(tmp_path, powershell, service, timestamp_format):
    timestamp = "$liveStart.ToString('o')"
    if timestamp_format == "offset":
        timestamp = "([datetimeoffset]$liveStart).ToOffset([timespan]::FromHours(8)).ToString('o')"
    result = _run_restore(
        tmp_path,
        powershell,
        f"""
$manifest.{service}.pid = $livePid
$manifest.{service}.process_started_at_utc = {timestamp}
Write-EsgJsonFile -Path $manifestPath -Value $manifest
""",
    )
    assert result.startswith("RESTORE_RESULT=APPLICATION_STILL_RUNNING:"), result


@pytest.mark.parametrize("record_state", ("absent", "exited", "reused", "empty_services"))
def test_restore_reaches_archive_validation_after_stopped_records(
    tmp_path, powershell, unrelated_process, record_state
):
    setup = ""
    if record_state == "exited":
        exited = subprocess.Popen([sys.executable, "-c", "pass"])
        assert exited.wait(timeout=10) == 0
        setup = f"$manifest.backend.pid = {exited.pid}\n"
    elif record_state == "reused":
        # A different creation time identifies PID reuse, even within one second.
        setup = """
$manifest.backend.pid = $livePid
$manifest.backend.process_started_at_utc = $liveStart.AddMilliseconds(-500).ToString('o')
"""
    elif record_state == "empty_services":
        setup = "$manifest.backend = $null; $manifest.frontend = $null\n"
    if record_state != "absent":
        setup += "Write-EsgJsonFile -Path $manifestPath -Value $manifest\n"
    result = _run_restore(tmp_path, powershell, setup, live_pid=unrelated_process.pid)
    assert result.startswith("RESTORE_RESULT=BACKUP_ARCHIVE_MISSING:"), result


@pytest.mark.parametrize("default_codepage", (936, 1252))
@pytest.mark.parametrize("service_state", ("stopped", "running"))
def test_restore_reads_utf8_manifest_under_non_utf8_default_encoding(
    tmp_path, powershell, default_codepage, service_state
):
    setup = ""
    if service_state == "running":
        setup = """
$manifest.backend.pid = $livePid
$manifest.backend.process_started_at_utc = $liveStart.ToString('o')
"""
    setup += rf"""
Write-EsgJsonFile -Path $manifestPath -Value $manifest
# Simulate the PS5 system code page only at the default file-decoding boundary.
# Explicit encodings still go through the native reader; the guard stays real.
function Get-Content {{
  [CmdletBinding()]
  param([string]$LiteralPath, [switch]$Raw, [string]$Encoding)
  if ($LiteralPath -eq $manifestPath -and -not $PSBoundParameters.ContainsKey('Encoding')) {{
    return [System.IO.File]::ReadAllText(
      $LiteralPath, [System.Text.Encoding]::GetEncoding({default_codepage})
    )
  }}
  return Microsoft.PowerShell.Management\Get-Content @PSBoundParameters
}}
"""
    result = _run_restore(tmp_path / "中文交付", powershell, setup)
    expected = "APPLICATION_STILL_RUNNING" if service_state == "running" else "BACKUP_ARCHIVE_MISSING"
    assert result.startswith(f"RESTORE_RESULT={expected}:"), result


@pytest.mark.parametrize(
    "change",
    (
        "$manifest.root_hash = 'A' * 64",
        "$manifest.project_root = Split-Path -Parent $root",
        "$manifest.backend.working_directory = Split-Path -Parent $root",
    ),
)
def test_restore_rejects_other_checkout_records(tmp_path, powershell, unrelated_process, change):
    result = _run_restore(
        tmp_path,
        powershell,
        f"""
$manifest.backend.pid = $livePid
$manifest.backend.process_started_at_utc = $liveStart.ToString('o')
{change}
Write-EsgJsonFile -Path $manifestPath -Value $manifest
""",
        live_pid=unrelated_process.pid,
    )
    assert result.startswith("RESTORE_RESULT=PROCESS_MANIFEST_ROOT_MISMATCH:"), result


@pytest.mark.parametrize(
    "change",
    (
        "$manifest.backend.pid = 0",
        "$manifest.backend.pid = -1",
        "$manifest.backend.pid = 1.5",
        "$manifest.backend.pid = '123'",
        "$manifest.backend.pid = 2147483648",
        "$manifest.backend.Remove('pid')",
        "$manifest.backend.process_started_at_utc = 'not-a-date'",
        "$manifest.backend.process_started_at_utc = '2020-01-01T00:00:00'",
        "$manifest.backend.Remove('process_started_at_utc')",
        "$manifest.backend = 'broken'",
        "$manifest.Remove('frontend')",
        "$manifest.schema_version = 99",
        "$manifest.schema_version = '1'",
        "$manifest.schema_version = $true",
        "$manifest.Remove('root_hash')",
        "$manifest.project_root = 'relative-root'",
        "$manifest.backend.Remove('working_directory')",
        "$manifest.frontend = @()",
    ),
)
def test_restore_fails_closed_on_invalid_manifest_fields(tmp_path, powershell, change):
    result = _run_restore(
        tmp_path,
        powershell,
        change + "\nWrite-EsgJsonFile -Path $manifestPath -Value $manifest\n",
    )
    assert result.startswith("RESTORE_RESULT=PROCESS_MANIFEST_INVALID:"), result


@pytest.mark.parametrize("content", ("{broken", "null", "[]", "{}"))
def test_restore_fails_closed_on_damaged_manifest(tmp_path, powershell, content):
    result = _run_restore(
        tmp_path,
        powershell,
        f"[System.IO.File]::WriteAllText($manifestPath, '{content}')\n",
    )
    assert result.startswith("RESTORE_RESULT=PROCESS_MANIFEST_INVALID:"), result


def test_restore_ignores_obsolete_pid_files(tmp_path, powershell, unrelated_process):
    result = _run_restore(
        tmp_path,
        powershell,
        r"""
$oldState = Join-Path $root 'tmp/run'
New-Item -ItemType Directory -Path $oldState -Force | Out-Null
[System.IO.File]::WriteAllText((Join-Path $oldState 'backend.pid'), [string]$livePid)
""",
        live_pid=unrelated_process.pid,
    )
    assert result.startswith("RESTORE_RESULT=BACKUP_ARCHIVE_MISSING:"), result


def test_restore_fails_closed_when_manifest_path_is_a_directory(tmp_path, powershell):
    result = _run_restore(
        tmp_path,
        powershell,
        "New-Item -ItemType Directory -Path $manifestPath | Out-Null\n",
    )
    assert result.startswith("RESTORE_RESULT=PROCESS_MANIFEST_INVALID:"), result


@pytest.mark.parametrize("duplicate_key", ("backend", "BACKEND", r"\u0062ackend"))
def test_restore_rejects_duplicate_service_keys(tmp_path, powershell, duplicate_key):
    result = _run_restore(
        tmp_path,
        powershell,
        rf"""
$manifest.backend.pid = $livePid
$manifest.backend.process_started_at_utc = $liveStart.ToString('o')
$json = $manifest | ConvertTo-Json -Depth 8 -Compress
$json = $json.Substring(0, $json.Length - 1) + ',"{duplicate_key}":null}}'
[System.IO.File]::WriteAllText($manifestPath, $json)
""",
    )
    assert result.startswith("RESTORE_RESULT=PROCESS_MANIFEST_INVALID:"), result


@pytest.mark.parametrize("duplicate_key", ("pid", "PID", r"\u0070id"))
def test_restore_rejects_duplicate_process_identity_keys(tmp_path, powershell, duplicate_key):
    result = _run_restore(
        tmp_path,
        powershell,
        rf"""
$manifest.backend.pid = $livePid
$manifest.backend.process_started_at_utc = $liveStart.ToString('o')
$backendJson = $manifest.backend | ConvertTo-Json -Compress
$backendJson = $backendJson.Substring(0, $backendJson.Length - 1) + ',"{duplicate_key}":2147483647}}'
$manifest.backend = $null
$json = ($manifest | ConvertTo-Json -Depth 8 -Compress).Replace('"backend":null', '"backend":' + $backendJson)
[System.IO.File]::WriteAllText($manifestPath, $json)
""",
    )
    assert result.startswith("RESTORE_RESULT=PROCESS_MANIFEST_INVALID:"), result


def test_restore_rejects_duplicate_escaped_keys_inside_array_objects(tmp_path, powershell):
    result = _run_restore(
        tmp_path,
        powershell,
        r"""
$json = $manifest | ConvertTo-Json -Depth 8 -Compress
$json = $json.Substring(0, $json.Length - 1) + ',"metadata":[{"a b":1,"a\u0020b":2}]}'
[System.IO.File]::WriteAllText($manifestPath, $json)
""",
    )
    assert result.startswith("RESTORE_RESULT=PROCESS_MANIFEST_INVALID:"), result


def test_restore_accepts_key_like_text_and_repeated_keys_in_distinct_objects(tmp_path, powershell):
    result = _run_restore(
        tmp_path,
        powershell,
        r"""
$json = $manifest | ConvertTo-Json -Depth 8 -Compress
$json = $json.Substring(0, $json.Length - 1) + ',"metadata":[{"item":"} , \"backend\":null, \"backend\":{}","a b":"pid","\u0061":"\\u0061"},{"item":"{", "a b":"\u4e2d\u6587","\u0061":"\u0000"}]}'
[System.IO.File]::WriteAllText($manifestPath, $json)
""",
    )
    assert result.startswith("RESTORE_RESULT=BACKUP_ARCHIVE_MISSING:"), result


@pytest.mark.parametrize(
    "metadata",
    (
        '{"__type":"A","__type":"B"}',
        r'{"__type":"A","\u005f_type":"B"}',
        '{"__type":"A","__TYPE":"B"}',
    ),
)
def test_restore_rejects_duplicate_type_metadata_keys(tmp_path, powershell, metadata):
    result = _run_restore(
        tmp_path,
        powershell,
        rf"""
$json = $manifest | ConvertTo-Json -Depth 8 -Compress
$json = $json.Substring(0, $json.Length - 1) + ',"metadata":{metadata}}}'
[System.IO.File]::WriteAllText($manifestPath, $json)
""",
    )
    assert result.startswith("RESTORE_RESULT=PROCESS_MANIFEST_INVALID:"), result


@pytest.mark.parametrize("value", ("123", "false", "null", '"A"'))
def test_restore_accepts_type_metadata_as_an_ordinary_json_key(tmp_path, powershell, value):
    result = _run_restore(
        tmp_path,
        powershell,
        rf"""
$json = $manifest | ConvertTo-Json -Depth 8 -Compress
$json = $json.Substring(0, $json.Length - 1) + ',"metadata":{{"__type":{value}}}}}'
[System.IO.File]::WriteAllText($manifestPath, $json)
""",
    )
    assert result.startswith("RESTORE_RESULT=BACKUP_ARCHIVE_MISSING:"), result


@pytest.mark.parametrize("value", ("{}", "[]"))
def test_restore_preserves_native_parser_handling_of_type_containers(tmp_path, powershell, value):
    result = _run_restore(
        tmp_path,
        powershell,
        rf"""
$json = $manifest | ConvertTo-Json -Depth 8 -Compress
$json = $json.Substring(0, $json.Length - 1) + ',"metadata":{{"__type":{value}}}}}'
[System.IO.File]::WriteAllText($manifestPath, $json)
""",
    )
    # Windows PowerShell's native ConvertFrom-Json rejects these value types.
    expected = (
        "PROCESS_MANIFEST_INVALID"
        if Path(powershell).name.casefold() == "powershell.exe"
        else "BACKUP_ARCHIVE_MISSING"
    )
    assert result.startswith(f"RESTORE_RESULT={expected}:"), result


def test_restore_keeps_date_shaped_json_keys_as_distinct_strings(tmp_path, powershell):
    result = _run_restore(
        tmp_path,
        powershell,
        r"""
$json = $manifest | ConvertTo-Json -Depth 8 -Compress
$json = $json.Substring(0, $json.Length - 1) + ',"metadata":{"2020-01-01T00:00:00Z":1,"2019-12-31T19:00:00-05:00":2}}'
[System.IO.File]::WriteAllText($manifestPath, $json)
""",
    )
    assert result.startswith("RESTORE_RESULT=BACKUP_ARCHIVE_MISSING:"), result


@pytest.mark.parametrize("key", ("true", "false", "null", "123"))
def test_restore_rejects_unquoted_keys_that_look_like_json_values(tmp_path, powershell, key):
    result = _run_restore(
        tmp_path,
        powershell,
        rf"""
$json = $manifest | ConvertTo-Json -Depth 8 -Compress
$json = $json.Substring(0, $json.Length - 1) + ',"metadata":{{{key}:1,"{key}":2}}}}'
[System.IO.File]::WriteAllText($manifestPath, $json)
""",
    )
    assert result.startswith("RESTORE_RESULT=PROCESS_MANIFEST_INVALID:"), result
