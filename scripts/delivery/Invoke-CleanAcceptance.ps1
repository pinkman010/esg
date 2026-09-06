[CmdletBinding()]
param(
  [string]$ArchivePath,
  [string]$ChecksumPath,
  [ValidateSet('Full', 'RecoveryOnly')][string]$Mode = 'Full',
  [string]$RunId = ('run-' + [Guid]::NewGuid().ToString('N').Substring(0, 12)),
  [int]$PostgresPort = 15432,
  [int]$BackendPort = 18000,
  [int]$FrontendPort = 13000,
  [int]$RestorePostgresPort = 15433,
  [int]$RestoreBackendPort = 18001,
  [int]$RestoreFrontendPort = 13001
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Delivery.Common.ps1')

function Assert-EsgAcceptanceTarget {
  param([string]$Path, [string]$Root)
  $target = [IO.Path]::GetFullPath($Path).TrimEnd('\', '/')
  $boundary = [IO.Path]::GetFullPath($Root).TrimEnd('\', '/')
  if (-not $target.StartsWith($boundary + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'ACCEPTANCE_PATH_INVALID'
  }
  $cursor = $target
  while ($cursor) {
    if (Test-Path -LiteralPath $cursor) {
      if ((Get-Item -LiteralPath $cursor -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'ACCEPTANCE_PATH_INVALID:REPARSE_POINT'
      }
    }
    $cursor = [IO.Path]::GetDirectoryName($cursor)
  }
}

function Assert-EsgAcceptancePorts {
  param([int[]]$Ports)
  if (@($Ports | Select-Object -Unique).Count -ne $Ports.Count -or @($Ports | Where-Object { $_ -lt 1024 -or $_ -gt 65535 }).Count) {
    throw 'ACCEPTANCE_PORT_INVALID'
  }
  try { $listeners = @(Get-NetTCPConnection -ErrorAction Stop | Where-Object { $_.State -eq 'Listen' }) }
  catch { throw 'ACCEPTANCE_PORT_PROBE_FAILED' }
  foreach ($port in $Ports) {
    if (@($listeners | Where-Object { $_.LocalPort -eq $port }).Count) {
      throw "ACCEPTANCE_PORT_IN_USE:$port"
    }
    foreach ($family in @('ipv4', 'ipv6')) {
      $excluded = @(& netsh interface $family show excludedportrange protocol=tcp)
      if ($LASTEXITCODE -ne 0) { throw 'ACCEPTANCE_PORT_PROBE_FAILED' }
      foreach ($line in $excluded) {
        if ($line -match '^\s*(\d+)\s+(\d+)') {
          if ($port -ge [int]$Matches[1] -and $port -le [int]$Matches[2]) { throw "ACCEPTANCE_PORT_RESERVED:$port" }
        }
      }
    }
  }
}

function Assert-EsgAcceptanceNewProject {
  param([string]$ProjectName, [string[]]$ExistingProjects, [string[]]$ExistingVolumes)
  if ($ExistingProjects -contains $ProjectName) { throw 'ACCEPTANCE_PROJECT_EXISTS' }
  if ($ExistingVolumes -contains "${ProjectName}_postgres_data") { throw 'ACCEPTANCE_VOLUME_EXISTS' }
}

function Test-EsgAcceptanceRelativePath {
  param([string]$Path)
  if (-not $Path -or $Path -match '[\\:\x00-\x1f]' -or $Path.StartsWith('/') -or $Path.EndsWith('/')) { return $false }
  foreach ($segment in $Path.Split('/')) {
    if (-not $segment -or $segment -in @('.', '..') -or $segment -match '[. ]$|[<>"|?*]' -or $segment -match '^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)') { return $false }
  }
  return $true
}

function Expand-EsgAcceptanceArchive {
  param([string]$ArchivePath, [string]$ChecksumPath, [string]$TargetRoot, [string]$AllowedRoot)
  Assert-EsgAcceptanceTarget -Path $TargetRoot -Root $AllowedRoot
  if (Test-Path -LiteralPath $TargetRoot) { throw 'ACCEPTANCE_TARGET_EXISTS' }
  $name = [IO.Path]::GetFileName($ArchivePath)
  $matching = @(Get-Content -LiteralPath $ChecksumPath | Where-Object { $_ -match ('^[a-fA-F0-9]{64}\s+\*?' + [regex]::Escape($name) + '$') })
  if ($matching.Count -ne 1 -or (Get-FileHash -LiteralPath $ArchivePath -Algorithm SHA256).Hash -ne $matching[0].Substring(0, 64)) {
    throw 'ACCEPTANCE_CHECKSUM_MISMATCH'
  }
  Add-Type -AssemblyName System.IO.Compression.FileSystem
  $zip = [IO.Compression.ZipFile]::OpenRead($ArchivePath)
  try {
    $names = New-Object 'Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
    foreach ($entry in $zip.Entries) {
      if (-not (Test-EsgAcceptanceRelativePath $entry.FullName) -or -not $names.Add($entry.FullName) -or (($entry.ExternalAttributes -shr 16) -band 61440) -eq 40960) {
        throw 'ACCEPTANCE_ZIP_ENTRY_INVALID'
      }
      Assert-EsgAcceptanceTarget -Path (Join-Path $TargetRoot $entry.FullName) -Root $TargetRoot
    }
    # Validate file/directory collisions before creating any target file.
    foreach ($name in $names) {
      $parent = $name
      while ($parent.Contains('/')) {
        $parent = $parent.Substring(0, $parent.LastIndexOf('/'))
        if ($names.Contains($parent)) { throw 'ACCEPTANCE_ZIP_ENTRY_INVALID' }
      }
    }
    New-Item -ItemType Directory -Path $TargetRoot -Force | Out-Null
    foreach ($entry in $zip.Entries) {
      $destination = Join-Path $TargetRoot $entry.FullName
      New-Item -ItemType Directory -Path ([IO.Path]::GetDirectoryName($destination)) -Force | Out-Null
      [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $destination, $false)
    }
  } finally { $zip.Dispose() }
}

function Test-EsgAcceptanceManifest {
  param([string]$TargetRoot)
  $manifest = Get-Content -LiteralPath (Join-Path $TargetRoot 'release-manifest.json') -Raw | ConvertFrom-Json
  if ($manifest.public_version -ne '1.5' -or $manifest.package_version -ne '1.5.0' -or $manifest.git_commit -notmatch '^[a-f0-9]{40}$') { throw 'ACCEPTANCE_MANIFEST_INVALID' }
  $listed = New-Object 'Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
  foreach ($file in $manifest.files) {
    if (-not (Test-EsgAcceptanceRelativePath $file.path) -or -not $listed.Add($file.path)) { throw 'ACCEPTANCE_MANIFEST_INVALID' }
    $path = Join-Path $TargetRoot $file.path
    Assert-EsgAcceptanceTarget -Path $path -Root $TargetRoot
    if (-not (Test-Path -LiteralPath $path -PathType Leaf) -or (Get-Item -LiteralPath $path).Length -ne $file.size_bytes -or (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $file.sha256) { throw "ACCEPTANCE_PAYLOAD_MISMATCH:$($file.path)" }
  }
  foreach ($file in Get-ChildItem -LiteralPath $TargetRoot -Recurse -File -Force) {
    $relative = $file.FullName.Substring([IO.Path]::GetFullPath($TargetRoot).TrimEnd('\').Length + 1).Replace('\', '/')
    if ($relative -ne 'release-manifest.json' -and -not $listed.Contains($relative)) { throw "ACCEPTANCE_UNLISTED_PAYLOAD:$relative" }
  }
  return $manifest
}

function Protect-EsgAcceptanceLog {
  param([string]$Text, [string[]]$Secrets = @())
  foreach ($secret in $Secrets) { if ($secret) { $Text = $Text.Replace($secret, '[REDACTED]') } }
  $Text = [regex]::Replace($Text, '(?i)postgres(?:ql)?(?:\+[a-z0-9_]+)?://[^\s"'']+', '[REDACTED_DATABASE_URL]')
  return [regex]::Replace($Text, '\bsk-[A-Za-z0-9_-]+', '[REDACTED_API_KEY]')
}

function ConvertTo-EsgAcceptanceArgument {
  param([AllowEmptyString()][string]$Value)
  # Windows CreateProcess/C runtime quoting; no shell expansion is used.
  $escaped = [regex]::Replace($Value, '(\\*)"', '$1$1\"')
  $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
  return '"' + $escaped + '"'
}

function Invoke-EsgAcceptanceCommand {
  param(
    [string]$FilePath, [string[]]$ArgumentList = @(), [string]$WorkingDirectory,
    [string]$LogPath, [hashtable]$Environment = @{}, [string[]]$Secrets = @(),
    [int]$TimeoutSeconds = 1800
  )
  $info = New-Object Diagnostics.ProcessStartInfo
  $info.FileName = $FilePath
  $info.Arguments = (($ArgumentList | ForEach-Object { ConvertTo-EsgAcceptanceArgument $_ }) -join ' ')
  $info.WorkingDirectory = $WorkingDirectory
  $info.UseShellExecute = $false
  $info.CreateNoWindow = $true
  $info.RedirectStandardOutput = $true
  $info.RedirectStandardError = $true
  $info.StandardOutputEncoding = New-Object Text.UTF8Encoding($false)
  $info.StandardErrorEncoding = New-Object Text.UTF8Encoding($false)
  $keys = @(Get-Content -LiteralPath (Join-Path (Get-EsgProjectRoot) '.env.example') | Where-Object { $_ -match '^[A-Z][A-Z0-9_]*=' } | ForEach-Object { $_.Split('=')[0] })
  $keys += @('PSModulePath', 'TEST_DATABASE_URL', 'MIGRATION_TEST_DATABASE_URL', 'DATABASE_URL', 'NEXT_PUBLIC_API_BASE_URL', 'PYTHONPATH', 'PYTHONHOME',
    'VIRTUAL_ENV', 'UV_PROJECT_ENVIRONMENT', 'UV_PROJECT', 'UV_WORKING_DIRECTORY', 'UV_PYTHON', 'UV_SYSTEM_PYTHON',
    'UV_NO_PROJECT', 'UV_ENV_FILE', 'NODE_OPTIONS', 'NODE_PATH', 'npm_config_prefix', 'npm_config_userconfig')
  $keys += @($info.EnvironmentVariables.Keys | Where-Object { $_ -like 'COMPOSE_*' })
  foreach ($key in $keys) { $info.EnvironmentVariables.Remove($key) }
  $info.EnvironmentVariables['PYTHONUTF8'] = '1'
  $info.EnvironmentVariables['ESG_AGENT_LAUNCHER_NONINTERACTIVE'] = '1'
  foreach ($key in $Environment.Keys) { $info.EnvironmentVariables[$key] = [string]$Environment[$key] }
  New-Item -ItemType Directory -Path ([IO.Path]::GetDirectoryName($LogPath)) -Force | Out-Null
  Write-Host ('ACCEPTANCE_COMMAND ' + [IO.Path]::GetFileName($LogPath))
  $process = New-Object Diagnostics.Process
  $process.StartInfo = $info
  $timer = [Diagnostics.Stopwatch]::StartNew()
  try {
    if (-not $process.Start()) { throw 'ACCEPTANCE_COMMAND_START_FAILED' }
    $started = $process.StartTime.ToUniversalTime()
    $stdoutTask = $process.StandardOutput.ReadToEndAsync()
    $stderrTask = $process.StandardError.ReadToEndAsync()
    $timedOut = -not $process.WaitForExit($TimeoutSeconds * 1000)
    if ($timedOut -and -not $process.HasExited) {
      # Only terminate this explicitly created child tree; never search/kill by port or name.
      $owned = Get-Process -Id $process.Id -ErrorAction SilentlyContinue
      if ($owned -and $owned.StartTime.ToUniversalTime() -eq $started) {
        & (Join-Path $env:WINDIR 'System32/taskkill.exe') /PID $process.Id /T /F | Out-Null
      }
      $process.WaitForExit(5000) | Out-Null
    }
    $output = ''
    foreach ($task in @($stdoutTask, $stderrTask)) {
      if ($task.Wait(5000)) { $output += $task.Result + [Environment]::NewLine }
      else { $output += '[OUTPUT_PIPE_REMAINED_OPEN]' + [Environment]::NewLine }
    }
    $safe = Protect-EsgAcceptanceLog -Text $output -Secrets $Secrets
    [IO.File]::WriteAllText($LogPath, $safe, (New-Object Text.UTF8Encoding($false)))
    if ($timedOut) { throw 'ACCEPTANCE_COMMAND_TIMEOUT' }
    if ($process.ExitCode -ne 0) { throw "ACCEPTANCE_COMMAND_FAILED:$($process.ExitCode):$([IO.Path]::GetFileName($LogPath))" }
    return [pscustomobject]@{ exit_code = $process.ExitCode; duration_seconds = [Math]::Round($timer.Elapsed.TotalSeconds, 2); output = $safe }
  } finally { $process.Dispose() }
}

function New-EsgAcceptanceConfig {
  param([string]$TargetRoot, [string]$ProjectName, [int]$PgPort, [int]$ApiPort, [int]$WebPort, [string]$Password)
  $path = Join-Path $TargetRoot '.env'
  if (Test-Path -LiteralPath $path) { throw 'ACCEPTANCE_CONFIG_EXISTS' }
  Copy-Item -LiteralPath (Join-Path $TargetRoot '.env.example') -Destination $path
  $values = @{
    APP_ENV = 'demo'; COMPOSE_PROJECT_NAME = $ProjectName; POSTGRES_DB = 'esg_agent_demo'
    POSTGRES_USER = 'esg_agent'; POSTGRES_PASSWORD = $Password; POSTGRES_PORT = [string]$PgPort
    BACKEND_PORT = [string]$ApiPort; FRONTEND_PORT = [string]$WebPort
    DATABASE_URL = Get-EsgDatabaseUrl -Database 'esg_agent_demo' -User 'esg_agent' -Password $Password -Port $PgPort
    NEXT_PUBLIC_API_BASE_URL = "http://localhost:$ApiPort"; BACKEND_CORS_ORIGINS = ('["http://localhost:{0}"]' -f $WebPort)
    OPENAI_COMPATIBLE_API_KEY = ''; EMBEDDING_API_KEY = ''; OCR_ENABLED = 'false'; EMBEDDING_ENABLED = 'false'
  }
  foreach ($key in $values.Keys) { Set-EsgLocalEnvValue -Path $path -Name $key -Value $values[$key] }
}

function Get-EsgAcceptanceFileSnapshot {
  param([string]$Root)
  $snapshot = [ordered]@{}
  if (Test-Path -LiteralPath $Root) {
    foreach ($file in Get-ChildItem -LiteralPath $Root -File -Recurse -Force | Sort-Object FullName) {
      Assert-EsgAcceptanceTarget -Path $file.FullName -Root $Root
      $relative = $file.FullName.Substring($Root.TrimEnd('\').Length + 1).Replace('\', '/')
      $snapshot[$relative] = ('{0}:{1}' -f $file.Length, (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash)
    }
  }
  return $snapshot
}

function Copy-EsgAcceptanceRuntime {
  param([string]$RestoredRoot, [string]$TargetRoot, $Expected)
  $actual = Get-EsgAcceptanceFileSnapshot -Root $RestoredRoot
  if (($actual | ConvertTo-Json -Compress) -cne ($Expected | ConvertTo-Json -Compress)) { throw 'ACCEPTANCE_RUNTIME_MISMATCH' }
  if ((Test-Path -LiteralPath $TargetRoot) -and @(Get-ChildItem -LiteralPath $TargetRoot -Force).Count) { throw 'ACCEPTANCE_RUNTIME_TARGET_NOT_EMPTY' }
  foreach ($relative in $Expected.Keys) {
    if (-not (Test-EsgAcceptanceRelativePath $relative)) { throw 'ACCEPTANCE_RUNTIME_PATH_INVALID' }
    Assert-EsgAcceptanceTarget -Path (Join-Path $TargetRoot $relative) -Root $TargetRoot
  }
  foreach ($relative in $Expected.Keys) {
    $destination = Join-Path $TargetRoot $relative
    New-Item -ItemType Directory -Path ([IO.Path]::GetDirectoryName($destination)) -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $RestoredRoot $relative) -Destination $destination
  }
  if (((Get-EsgAcceptanceFileSnapshot $TargetRoot) | ConvertTo-Json -Compress) -cne ($Expected | ConvertTo-Json -Compress)) { throw 'ACCEPTANCE_RUNTIME_COPY_MISMATCH' }
}

function Invoke-EsgAcceptanceStep {
  param([string]$Target, [string]$Name, [string]$Command, [string[]]$Arguments = @(), [hashtable]$Environment = @{}, [int]$TimeoutSeconds = 1800)
  $script:AcceptanceStepNumber++
  $logName = '{0:d3}-{1}.log' -f $script:AcceptanceStepNumber, $Name
  $result = Invoke-EsgAcceptanceCommand -FilePath $Command -ArgumentList $Arguments -WorkingDirectory $Target `
    -LogPath (Join-Path $script:AcceptanceLogs $logName) -Environment $Environment -Secrets $script:AcceptanceSecrets -TimeoutSeconds $TimeoutSeconds
  $script:AcceptanceSteps.Add([ordered]@{ name = $Name; duration_seconds = $result.duration_seconds; log = "logs/$logName" })
  return $result.output.Trim()
}

function Invoke-EsgAcceptanceScript {
  param([string]$Target, [string]$Name, [string]$Script, [string[]]$Arguments = @(), [hashtable]$Environment = @{})
  return Invoke-EsgAcceptanceStep -Target $Target -Name $Name -Command $script:AcceptancePowerShell `
    -Arguments (@('-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $Target "scripts/delivery/$Script")) + $Arguments) -Environment $Environment
}

function Get-EsgAcceptanceContainer {
  param([string]$Target, [string]$ProjectName)
  $id = Invoke-EsgAcceptanceStep -Target $Target -Name 'container-identity' -Command 'docker.exe' `
    -Arguments @('ps', '-a', '-q', '--filter', "label=com.docker.compose.project=$ProjectName", '--filter', 'label=com.docker.compose.service=postgres')
  if ($id -notmatch '^[a-f0-9]{12,64}$') { throw 'ACCEPTANCE_CONTAINER_ID_INVALID' }
  return $id
}

function Get-EsgAcceptanceDatabaseSnapshot {
  param([string]$Target, [string]$Container)
  $base = @('exec', $Container, 'psql', '-U', 'esg_agent', '-d', 'esg_agent_demo', '-v', 'ON_ERROR_STOP=1', '-Atc')
  $tables = Invoke-EsgAcceptanceStep -Target $Target -Name 'database-tables' -Command 'docker.exe' `
    -Arguments ($base + "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename;")
  $queries = @()
  foreach ($table in ($tables -split '\r?\n')) {
    if ($table -notmatch '^[a-z_]+$') { throw 'ACCEPTANCE_TABLE_NAME_INVALID' }
    $queries += "SELECT '$table' AS name, count(*)::text || ':' || md5(coalesce(string_agg(to_jsonb(t)::text, '|' ORDER BY to_jsonb(t)::text), '')) AS fingerprint FROM public.$table t"
  }
  return Invoke-EsgAcceptanceStep -Target $Target -Name 'database-snapshot' -Command 'docker.exe' -Arguments ($base + (($queries -join ' UNION ALL ') + ' ORDER BY name;'))
}

function Test-EsgAcceptanceJUnit {
  param([string]$Path, [switch]$AllowAuthorizedAssetSkips)
  $settings = New-Object Xml.XmlReaderSettings
  $settings.DtdProcessing = [Xml.DtdProcessing]::Prohibit
  $reader = [Xml.XmlReader]::Create($Path, $settings)
  $document = New-Object Xml.XmlDocument
  try { $document.Load($reader) } finally { $reader.Dispose() }
  $cases = @($document.SelectNodes('//testcase'))
  if (-not $cases.Count -or $document.SelectNodes('//failure|//error').Count) { throw 'ACCEPTANCE_TEST_FAILURE' }
  $allowedSkips = @(
    @{ classname = 'tests.api.test_phase17_product_closure_e2e'; name = 'test_goldwind_digital_pdf_product_closure[asyncio]'; reason = 'authorized Goldwind regression asset is not installed' },
    @{ classname = 'tests.services.test_ai_evaluation_service'; name = 'test_final_adjudication_overlays_manual_baseline_without_mutating_workbook'; reason = 'authorized Envision manual review workbook is not installed' },
    @{ classname = 'tests.tools.test_build_requirement_structure_v2'; name = 'test_real_v3_structure_has_frozen_577_scope'; reason = 'authorized Envision manual review workbook is not installed' }
  )
  $seenSkips = New-Object 'Collections.Generic.HashSet[string]' ([StringComparer]::Ordinal)
  $skipped = @($document.SelectNodes('//testcase[skipped]'))
  foreach ($case in $skipped) {
    $matchedSkips = @($allowedSkips | Where-Object {
      $_.classname -ceq $case.GetAttribute('classname') -and $_.name -ceq $case.GetAttribute('name') -and
      $_.reason -ceq $case.SelectSingleNode('skipped').GetAttribute('message')
    })
    if (-not $AllowAuthorizedAssetSkips -or $matchedSkips.Count -ne 1 -or $case.SelectNodes('skipped').Count -ne 1 -or
        -not $seenSkips.Add($case.GetAttribute('classname') + '::' + $case.GetAttribute('name'))) {
      throw 'ACCEPTANCE_TEST_SKIP_INVALID'
    }
  }
  $migration = @($cases | Where-Object { $_.GetAttribute('classname') -ceq 'tests.db.test_migration_roundtrip' -and $_.GetAttribute('name') -ceq 'test_empty_database_upgrade_downgrade_upgrade_roundtrip' -and -not $_.SelectSingleNode('skipped') })
  if ($migration.Count -ne 1) { throw 'ACCEPTANCE_MIGRATION_TEST_MISSING' }
  return [ordered]@{ total = $cases.Count; passed = $cases.Count - $skipped.Count; skipped = $skipped.Count; migration_roundtrip = 'passed' }
}

function Assert-EsgAcceptanceRuntimePath {
  param([string]$Value, [string]$TargetRoot)
  if (-not (Test-EsgAcceptanceRelativePath $Value) -or -not $Value.StartsWith('backend/data/runtime/demo/', [StringComparison]::Ordinal)) { throw 'ACCEPTANCE_RUNTIME_PATH_INVALID' }
  Assert-EsgAcceptanceTarget -Path (Join-Path $TargetRoot $Value) -Root (Join-Path $TargetRoot 'backend/data/runtime/demo')
}

function Get-EsgAcceptancePostgresIdentity {
  param([string]$Target, [string]$Container, [string]$ProjectName, [int]$PgPort)
  $lock = Get-Content -LiteralPath (Join-Path $Target 'delivery/toolchain-lock.json') -Raw | ConvertFrom-Json
  # Request only public identity fields. Never dump container Config.Env (contains passwords).
  $raw = Invoke-EsgAcceptanceStep -Target $Target -Name 'postgres-identity' -Command 'docker.exe' `
    -Arguments @('inspect', '--format', '{"image":{{json .Config.Image}},"image_id":{{json .Image}},"mounts":{{json .Mounts}},"ports":{{json .NetworkSettings.Ports}},"project":{{json (index .Config.Labels "com.docker.compose.project")}}}', $Container)
  $identity = $raw | ConvertFrom-Json
  $mounts = @($identity.mounts | Where-Object { $_.Destination -eq '/var/lib/postgresql/data' })
  $bindings = @($identity.ports.'5432/tcp')
  if ($identity.image -ne $lock.postgres_image -or $identity.project -ne $ProjectName -or $mounts.Count -ne 1 -or
      $mounts[0].Type -ne 'volume' -or $mounts[0].Name -ne "${ProjectName}_postgres_data" -or -not $bindings.Count -or
      @($bindings | Where-Object { $_.HostPort -ne [string]$PgPort }).Count) { throw 'ACCEPTANCE_POSTGRES_IDENTITY_MISMATCH' }
  $versions = Invoke-EsgAcceptanceStep -Target $Target -Name 'postgres-versions' -Command 'docker.exe' `
    -Arguments @('exec', $Container, 'psql', '-U', 'esg_agent', '-d', 'esg_agent_demo', '-v', 'ON_ERROR_STOP=1', '-Atc', "SELECT current_setting('server_version'), (SELECT extversion FROM pg_extension WHERE extname='vector');")
  $parts = $versions.Split('|')
  if ($parts.Count -ne 2 -or ($parts[0] -split ' ')[0] -ne $lock.postgresql -or $parts[1] -ne $lock.pgvector) { throw 'ACCEPTANCE_POSTGRES_VERSION_MISMATCH' }
  return [ordered]@{ container_id = $Container; project = $ProjectName; volume = $mounts[0].Name; mount_destination = $mounts[0].Destination; postgres_port = $PgPort; image = $identity.image; image_id = $identity.image_id; postgres = $parts[0]; pgvector = $parts[1] }
}

function Invoke-EsgAcceptanceGates {
  param([string]$Target, [int]$PgPort, [int]$ApiPort, [string]$Password, [string]$TestSuffix, [switch]$AllowAuthorizedAssetSkips)
  if ($TestSuffix -notmatch '^[a-z0-9_]+$') { throw 'ACCEPTANCE_TEST_SUFFIX_INVALID' }
  New-Item -ItemType Directory -Path (Join-Path $Target 'tmp') -Force | Out-Null
  $testEnv = @{
    TEST_DATABASE_URL = Get-EsgDatabaseUrl -User 'esg_agent' -Password $Password -Port $PgPort -Database "esg_agent_test_$TestSuffix"
    MIGRATION_TEST_DATABASE_URL = Get-EsgDatabaseUrl -User 'esg_agent' -Password $Password -Port $PgPort -Database "esg_agent_migration_test_$TestSuffix"
  }
  $backend = Join-Path $Target 'backend'
  Invoke-EsgAcceptanceStep -Target $backend -Name 'backend-ruff' -Command 'uv.exe' -Arguments @('run', '--no-sync', 'ruff', 'check', '.') -Environment $testEnv | Out-Null
  Invoke-EsgAcceptanceStep -Target $backend -Name 'backend-pytest' -Command 'uv.exe' `
    -Arguments @('run', '--no-sync', 'pytest', '-q', '-ra', '--junitxml=../tmp/acceptance-pytest.xml', '--basetemp=../tmp/acceptance-pytest') -Environment $testEnv -TimeoutSeconds 3600 | Out-Null
  $summary = Test-EsgAcceptanceJUnit -Path (Join-Path $Target 'tmp/acceptance-pytest.xml') -AllowAuthorizedAssetSkips:$AllowAuthorizedAssetSkips
  Write-EsgJsonFile -Path (Join-Path $Target 'tmp/acceptance-test-summary.json') -Value $summary
  foreach ($gate in @('lint', 'typecheck', 'test', 'build')) {
    $frontendEnvironment = if ($gate -eq 'build') { @{ NEXT_PUBLIC_API_BASE_URL = "http://localhost:$ApiPort" } } else { @{} }
    Invoke-EsgAcceptanceStep -Target (Join-Path $Target 'frontend') -Name "frontend-$gate" -Command $script:AcceptancePowerShell `
      -Arguments @('-NoLogo', '-NoProfile', '-NonInteractive', '-Command', "corepack pnpm $gate; exit `$LASTEXITCODE") `
      -Environment $frontendEnvironment | Out-Null
  }
  return $summary
}

function Invoke-EsgCleanAcceptance {
  param([string]$ArchivePath, [string]$ChecksumPath)
  if (-not $ArchivePath -or -not $ChecksumPath) { throw 'ACCEPTANCE_ARCHIVE_REQUIRED' }
  if ($RunId -notmatch '^[a-z0-9][a-z0-9-]{0,35}$') { throw 'ACCEPTANCE_RUN_ID_INVALID' }
  Assert-EsgAcceptancePorts @($PostgresPort, $BackendPort, $FrontendPort, $RestorePostgresPort, $RestoreBackendPort, $RestoreFrontendPort)
  $archive = [IO.Path]::GetFullPath($ArchivePath)
  $checksum = [IO.Path]::GetFullPath($ChecksumPath)
  $boundary = Join-Path (Get-EsgProjectRoot) 'tmp/clean-acceptance'
  $runRoot = Join-Path $boundary $RunId
  Assert-EsgAcceptanceTarget -Path $runRoot -Root $boundary
  if (Test-Path -LiteralPath $runRoot) { throw 'ACCEPTANCE_TARGET_EXISTS' }
  $source = Join-Path $runRoot 'source'
  $restore = Join-Path $runRoot 'restore'
  Expand-EsgAcceptanceArchive -ArchivePath $archive -ChecksumPath $checksum -TargetRoot $source -AllowedRoot $boundary
  $manifest = Test-EsgAcceptanceManifest -TargetRoot $source
  Expand-EsgAcceptanceArchive -ArchivePath $archive -ChecksumPath $checksum -TargetRoot $restore -AllowedRoot $boundary
  Test-EsgAcceptanceManifest -TargetRoot $restore | Out-Null
  $script:AcceptanceLogs = Join-Path $runRoot 'logs'
  $script:AcceptanceSteps = New-Object 'Collections.Generic.List[object]'
  $script:AcceptanceStepNumber = 0
  $script:AcceptancePowerShell = Join-Path $env:WINDIR 'System32/WindowsPowerShell/v1.0/powershell.exe'
  $password = New-EsgRandomSecret
  $restorePassword = New-EsgRandomSecret
  $script:AcceptanceSecrets = @($password, $restorePassword)
  $sourceProject = "esg-accept-$RunId"
  $restoreProject = "esg-restore-$RunId"
  $record = [ordered]@{
    schema_version = 1; status = 'running'; isolation = 'same-machine-application'; mode = $Mode
    git_commit = $manifest.git_commit; archive_sha256 = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash
    started_at_utc = [DateTime]::UtcNow.ToString('o'); source_project = $sourceProject; restore_project = $restoreProject
    ports = @($PostgresPort, $BackendPort, $FrontendPort, $RestorePostgresPort, $RestoreBackendPort, $RestoreFrontendPort)
    allowed_reuse = @('system tools', 'dependency download caches', 'digest-matching PostgreSQL image when available')
    actual_cache_and_network_observations = 'operator must record observed install output; network absence is not inferred'
    dependencies_may_use_network = $true; clean_windows_verified = $false; offline_install_verified = $false; actual_reboot_verified = $false
    browser_acceptance = 'separate manual acceptance required'; steps = $script:AcceptanceSteps
  }
  $startedTargets = New-Object 'Collections.Generic.List[string]'
  try {
    foreach ($target in @($source, $restore)) {
      foreach ($forbidden in @('.env', 'backend/.venv', 'frontend/node_modules', 'frontend/.next')) {
        if (Test-Path -LiteralPath (Join-Path $target $forbidden)) { throw "ACCEPTANCE_NOT_EMPTY:$forbidden" }
      }
      New-Item -ItemType Directory -Path (Join-Path $target 'tmp') -Force | Out-Null
      Invoke-EsgAcceptanceScript -Target $target -Name 'launcher-verify' -Script 'Build-Launcher.ps1' -Arguments @('-VerifyTrackedArtifact') | Out-Null
    }
    $record.docker_engine = Invoke-EsgAcceptanceStep -Target $source -Name 'docker-engine' -Command 'docker.exe' -Arguments @('version', '--format', '{{.Server.Version}}')
    $record.docker_compose = Invoke-EsgAcceptanceStep -Target $source -Name 'docker-compose' -Command 'docker.exe' -Arguments @('compose', 'version', '--short')
    $lock = Get-Content -LiteralPath (Join-Path $source 'delivery/toolchain-lock.json') -Raw | ConvertFrom-Json
    $record.system_tools = [ordered]@{}
    foreach ($tool in @('uv', 'node', 'corepack')) {
      $version = if ($tool -eq 'corepack') {
        Invoke-EsgAcceptanceStep -Target $source -Name 'corepack-version' -Command $script:AcceptancePowerShell -Arguments @('-NoProfile', '-NonInteractive', '-Command', 'corepack --version; exit $LASTEXITCODE')
      } else { Invoke-EsgAcceptanceStep -Target $source -Name "$tool-version" -Command "$tool.exe" -Arguments @('--version') }
      if ($version -notmatch '(\d+\.\d+\.\d+)' -or $Matches[1] -ne $lock.$tool) { throw "ACCEPTANCE_TOOL_VERSION_MISMATCH:$tool" }
      $record.system_tools[$tool] = $Matches[1]
    }
    $record.system_tools.python = Invoke-EsgAcceptanceStep -Target $source -Name 'python-preinit' -Command 'uv.exe' `
      -Arguments @('run', '--no-project', '--offline', '--python', $lock.python, 'python', '--version')
    $record.volumes_before = Invoke-EsgAcceptanceStep -Target $source -Name 'volumes-before' -Command 'docker.exe' -Arguments @('volume', 'ls', '--format', '{{.Name}}')
    $projectsBefore = Invoke-EsgAcceptanceStep -Target $source -Name 'projects-before' -Command 'docker.exe' -Arguments @('ps', '-a', '--format', '{{.Label "com.docker.compose.project"}}')
    foreach ($project in @($sourceProject, $restoreProject)) {
      Assert-EsgAcceptanceNewProject -ProjectName $project -ExistingProjects ($projectsBefore -split '\r?\n') -ExistingVolumes ($record.volumes_before -split '\r?\n')
    }
    New-EsgAcceptanceConfig -TargetRoot $source -ProjectName $sourceProject -PgPort $PostgresPort -ApiPort $BackendPort -WebPort $FrontendPort -Password $password
    Invoke-EsgAcceptanceScript -Target $source -Name 'initialize-source' -Script 'Initialize-Environment.ps1' -Arguments @('-Environment', 'demo', '-VolumeMode', 'new', '-UseExistingConfig') | Out-Null
    $record.preflight = Invoke-EsgAcceptanceScript -Target $source -Name 'strict-preflight' -Script 'Test-Preflight.ps1' -Arguments @('-StrictDelivery') | ConvertFrom-Json
    if ($record.preflight.status -ne 'ok' -or -not $record.preflight.strict_delivery) { throw 'ACCEPTANCE_PREFLIGHT_INVALID' }
    if (-not (Test-Path -LiteralPath (Join-Path $source 'backend/.venv/pyvenv.cfg')) -or -not (Test-Path -LiteralPath (Join-Path $source 'frontend/node_modules')) -or -not (Test-Path -LiteralPath (Join-Path $source 'frontend/.next/BUILD_ID'))) { throw 'ACCEPTANCE_LOCAL_DEPENDENCIES_MISSING' }
    $sourceContainer = Get-EsgAcceptanceContainer -Target $source -ProjectName $sourceProject
    $record.source_container = $sourceContainer
    $record.source_postgres = Get-EsgAcceptancePostgresIdentity -Target $source -Container $sourceContainer -ProjectName $sourceProject -PgPort $PostgresPort
    $startedTargets.Add($source)
    Invoke-EsgAcceptanceStep -Target $source -Name 'exe-start-source' -Command (Join-Path $source 'ESG-Agent.exe') -Arguments @('--no-browser') -TimeoutSeconds 300 | Out-Null
    Invoke-EsgAcceptanceStep -Target $source -Name 'exe-status-source' -Command (Join-Path $source 'ESG-Agent.exe') -Arguments @('--status') | Out-Null
    $record.health = Invoke-EsgAcceptanceScript -Target $source -Name 'source-health' -Script 'Test-EsgAgent.ps1' | ConvertFrom-Json
    if ($record.health.status -ne 'ok' -or $record.health.app_env -ne 'demo') { throw 'ACCEPTANCE_HEALTH_INVALID' }
    Invoke-EsgAcceptanceStep -Target (Join-Path $source 'backend') -Name 'synthetic-flow' -Command 'uv.exe' `
      -Arguments @('run', '--no-sync', 'python', '-m', 'src.tools.verify_delivery_flow', '--api-base', "http://localhost:$BackendPort", '--report', '../demo/esg-agent-synthetic-report-2025.pdf', '--output', '../tmp/delivery-flow.json') | Out-Null
    $flow = Get-Content -LiteralPath (Join-Path $source 'tmp/delivery-flow.json') -Raw | ConvertFrom-Json
    $record.flow = $flow
    $disabledSql = "SELECT (SELECT count(*) FROM ai_assessment_suggestions), (SELECT count(*) FROM document_chunk_embeddings), (SELECT count(*) FROM evidence_items WHERE source_method ILIKE '%ocr%' OR source_method ILIKE '%vlm%');"
    $record.disabled_rows = Invoke-EsgAcceptanceStep -Target $source -Name 'disabled-feature-rows' -Command 'docker.exe' `
      -Arguments @('exec', $sourceContainer, 'psql', '-U', 'esg_agent', '-d', 'esg_agent_demo', '-v', 'ON_ERROR_STOP=1', '-Atc', $disabledSql)
    if ($record.disabled_rows -ne '0|0|0') { throw 'ACCEPTANCE_EXTERNAL_FEATURE_ROWS' }
    Invoke-EsgAcceptanceStep -Target $source -Name 'exe-stop-source' -Command (Join-Path $source 'ESG-Agent.exe') -Arguments @('--stop') | Out-Null
    $startedTargets.Remove($source) | Out-Null
    $record.database_snapshot = Get-EsgAcceptanceDatabaseSnapshot -Target $source -Container $sourceContainer
    $runtime = Get-EsgAcceptanceFileSnapshot -Root (Join-Path $source 'backend/data/runtime/demo')
    $record.runtime_snapshot = $runtime
    $backup = Join-Path $source 'backups/acceptance.zip'
    Invoke-EsgAcceptanceScript -Target $source -Name 'backup' -Script 'New-EsgAgentBackup.ps1' -Arguments @('-Environment', 'demo', '-ArchivePath', $backup, '-IncludeRuntime') | Out-Null
    $record.backup_sha256 = (Get-FileHash -LiteralPath $backup -Algorithm SHA256).Hash
    New-EsgAcceptanceConfig -TargetRoot $restore -ProjectName $restoreProject -PgPort $RestorePostgresPort -ApiPort $RestoreBackendPort -WebPort $RestoreFrontendPort -Password $restorePassword
    # Bootstrap only the administrative database: the restore destination must not exist.
    Set-EsgLocalEnvValue -Path (Join-Path $restore '.env') -Name 'POSTGRES_DB' -Value 'postgres'
    Invoke-EsgAcceptanceStep -Target (Join-Path $restore 'backend') -Name 'restore-python-install' -Command 'uv.exe' -Arguments @('sync', '--frozen') | Out-Null
    Invoke-EsgAcceptanceStep -Target $restore -Name 'restore-postgres-empty' -Command 'docker.exe' -Arguments @('compose', 'up', '-d', 'postgres') | Out-Null
    $restoreContainer = Get-EsgAcceptanceContainer -Target $restore -ProjectName $restoreProject
    $record.restore_container = $restoreContainer
    New-Item -ItemType Directory -Path (Join-Path $restore 'backups') -Force | Out-Null
    $restoreBackup = Join-Path $restore 'backups/acceptance.zip'
    Copy-Item -LiteralPath $backup -Destination $restoreBackup
    Copy-Item -LiteralPath "$backup.sha256" -Destination "$restoreBackup.sha256"
    Invoke-EsgAcceptanceScript -Target $restore -Name 'restore-backup' -Script 'Restore-EsgAgentBackup.ps1' `
      -Arguments @('-ArchivePath', $restoreBackup, '-TargetDatabase', 'esg_agent_demo', '-ConfirmDatabase', 'esg_agent_demo') | Out-Null
    $restoredSnapshot = Get-EsgAcceptanceDatabaseSnapshot -Target $restore -Container $restoreContainer
    if ($restoredSnapshot -cne $record.database_snapshot) { throw 'ACCEPTANCE_DATABASE_RESTORE_MISMATCH' }
    Copy-EsgAcceptanceRuntime -RestoredRoot (Join-Path $restore 'backend/data/runtime/restores/esg_agent_demo') -TargetRoot (Join-Path $restore 'backend/data/runtime/demo') -Expected $runtime
    $record.restore_postgres = Get-EsgAcceptancePostgresIdentity -Target $restore -Container $restoreContainer -ProjectName $restoreProject -PgPort $RestorePostgresPort
    $storedPaths = Invoke-EsgAcceptanceStep -Target $restore -Name 'restored-storage-paths' -Command 'docker.exe' `
      -Arguments @('exec', $restoreContainer, 'psql', '-U', 'esg_agent', '-d', 'esg_agent_demo', '-v', 'ON_ERROR_STOP=1', '-Atc', "SELECT stored_path FROM reports UNION ALL SELECT 'backend/data/runtime/demo/derived/' || (item->>'relative_path') FROM export_versions, jsonb_array_elements(file_manifest) item;")
    foreach ($storedPath in ($storedPaths -split '\r?\n')) {
      Assert-EsgAcceptanceRuntimePath -Value $storedPath -TargetRoot $restore
      if (-not (Test-Path -LiteralPath (Join-Path $restore $storedPath) -PathType Leaf)) { throw 'ACCEPTANCE_RESTORED_FILE_MISSING' }
    }
    Invoke-EsgAcceptanceScript -Target $restore -Name 'initialize-restored-application' -Script 'Initialize-Environment.ps1' `
      -Arguments @('-Environment', 'demo', '-VolumeMode', 'existing', '-UseExistingConfig') | Out-Null
    $startedTargets.Add($restore)
    Invoke-EsgAcceptanceStep -Target $restore -Name 'exe-start-restored' -Command (Join-Path $restore 'ESG-Agent.exe') -Arguments @('--no-browser') -TimeoutSeconds 300 | Out-Null
    $record.restore_health = Invoke-EsgAcceptanceScript -Target $restore -Name 'restore-health' -Script 'Test-EsgAgent.ps1' | ConvertFrom-Json
    if ($record.restore_health.status -ne 'ok' -or $record.restore_health.app_env -ne 'demo') { throw 'ACCEPTANCE_HEALTH_INVALID' }
    $reportId = $flow.report.report_id
    $restoredReport = Invoke-RestMethod -Uri "http://localhost:$RestoreBackendPort/api/reports/$reportId" -TimeoutSec 30
    if ($restoredReport.file_hash -ne $flow.report.server_file_hash) { throw 'ACCEPTANCE_RESTORED_REPORT_MISMATCH' }
    $pdfDownload = Join-Path $restore 'tmp/restored-original.pdf'
    Invoke-WebRequest -UseBasicParsing -Uri "http://localhost:$RestoreBackendPort/api/reports/$reportId/file" -OutFile $pdfDownload -TimeoutSec 60
    if ((Get-FileHash -LiteralPath $pdfDownload -Algorithm SHA256).Hash -ne $flow.report.source_sha256) { throw 'ACCEPTANCE_RESTORED_PDF_MISMATCH' }
    $record.restored_original_pdf_verified = $true
    foreach ($file in $flow.draft.files) {
      $download = Join-Path $restore ('tmp/restored-download-' + $file.file_id)
      Invoke-WebRequest -UseBasicParsing -Uri "http://localhost:$RestoreBackendPort/api/exports/$($flow.draft.export_id)/files/$($file.file_id)" -OutFile $download -TimeoutSec 60
      if ((Get-FileHash -LiteralPath $download -Algorithm SHA256).Hash -ne $file.sha256) { throw 'ACCEPTANCE_RESTORED_DOWNLOAD_MISMATCH' }
    }
    $audit = Invoke-RestMethod -Uri "http://localhost:$RestoreBackendPort/api/reports/$reportId/audit?limit=100&offset=0" -TimeoutSec 30
    if ($audit.total -lt $flow.audit.total) { throw 'ACCEPTANCE_RESTORED_AUDIT_MISMATCH' }
    $record.restored_downloads_verified = @($flow.draft.files).Count
    $record.restored_audit_total = $audit.total
    Invoke-EsgAcceptanceStep -Target $restore -Name 'exe-stop-restored' -Command (Join-Path $restore 'ESG-Agent.exe') -Arguments @('--stop') | Out-Null
    $startedTargets.Remove($restore) | Out-Null
    if ($Mode -eq 'Full') {
      $record.tests = Invoke-EsgAcceptanceGates -Target $source -PgPort $PostgresPort -ApiPort $BackendPort -Password $password -TestSuffix $RunId.Replace('-', '_') -AllowAuthorizedAssetSkips
    }
    $record.status = 'automated_passed'
  } catch {
    $record.status = 'failed'
    $record.error = Protect-EsgAcceptanceLog -Text $_.Exception.Message -Secrets $script:AcceptanceSecrets
    throw
  } finally {
    foreach ($target in @($startedTargets)) {
      try { Invoke-EsgAcceptanceStep -Target $target -Name 'failure-stop-owned-application' -Command (Join-Path $target 'ESG-Agent.exe') -Arguments @('--stop') | Out-Null }
      catch { $record.cleanup_error = Protect-EsgAcceptanceLog -Text $_.Exception.Message -Secrets $script:AcceptanceSecrets }
    }
    $record.finished_at_utc = [DateTime]::UtcNow.ToString('o')
    Write-EsgJsonFile -Path (Join-Path $runRoot 'acceptance.json') -Value $record
    Write-Host "ACCEPTANCE_RECORD tmp/clean-acceptance/$RunId/acceptance.json"
  }
}

if ($MyInvocation.InvocationName -ne '.') { Invoke-EsgCleanAcceptance -ArchivePath $ArchivePath -ChecksumPath $ChecksumPath }
