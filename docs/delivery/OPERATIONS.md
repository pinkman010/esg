# ESG-Agent 1.5 本地运维与恢复

## 1. 运行边界

本交付面向单机 Windows demo 运行。PowerShell 脚本是可审计的唯一生命周期实现，`ESG-Agent.exe` 只映射固定动作。数据库由 Docker Compose 管理，后端和前端作为隐藏的本机进程运行。

2026-09-07 确认通过本地定制 Windows ZIP、SHA256SUMS、attestation 三文件向授权接收方交付；安装或恢复时成套保留并核对 commit 与哈希。Git 仅用于源码维护、审计和备份，不提供 Git 链接作为接收方安装入口，不创建新 tag、GitHub Release 或上传交付附件。仓库保持 public，平台自动源码 ZIP 不能替代定制交付包；业务备份仍按第 4 节单独授权和管理。

关键相对位置：

| 内容 | 位置 |
| --- | --- |
| 本地配置 | `.env`，不提交、不打包 |
| preflight 与服务日志 | `backend/data/runtime/logs/` |
| 进程与构建状态 | `backend/data/runtime/delivery/` |
| demo 上传和派生文件 | `backend/data/runtime/demo/` |
| 默认备份 | `backups/` |
| 临时验收输出 | `tmp/` |

## 2. 启动、检查与停止

```powershell
./ESG-Agent.exe --no-browser
./ESG-Agent.exe --status
./ESG-Agent.exe --stop
```

详细诊断使用：

```powershell
./scripts/delivery/Test-Preflight.ps1
./scripts/delivery/Test-EsgAgent.ps1
Get-Content ./backend/data/runtime/logs/preflight.json
```

`Test-EsgAgent.ps1` 必须同时返回 `APP_ENV=demo`、migration `0012_chunk_embeddings`、后端 health、匹配的 OpenAPI 版本、前端 HTTP 200 和外部能力关闭状态。

## 3. 数据库分类、升级和回滚

- `esg_agent`：维护者正式/历史运行库，不进入发布包。
- `esg_agent_demo`：接收方 demo 库，用于本地演示。
- `esg_agent_test` 或本次唯一 `esg_agent_test_*`：自动测试库，不承载正式数据。
- `esg_agent_migration_test_*`：唯一临时 migration 往返库；与应用库和其他测试库分离。

空库初始化：

```powershell
./scripts/delivery/Initialize-Database.ps1 -Environment demo -VolumeMode new
```

已确认 volume 初始化或补 migration：

```powershell
./scripts/delivery/Initialize-Database.ps1 -Environment demo -VolumeMode existing
```

真实库不直接执行 Alembic downgrade。迁移前先停前后端、生成备份；失败时保留失败库与日志，在新目标库恢复升级前备份，再切换配置。迁移 round-trip 只允许 `Environment=test` 的隔离库。

## 4. 备份与恢复

只备份数据库：

```powershell
./scripts/delivery/New-EsgAgentBackup.ps1 -Environment demo
```

包含上传、派生和导出运行文件的备份可能含非公开报告，必须单独授权：

```powershell
./scripts/delivery/New-EsgAgentBackup.ps1 -Environment demo -IncludeRuntime
```

每个备份 ZIP 都有外部 `.sha256`，内部包含 `backup-manifest.json` 和 `SHA256SUMS.txt`。完整恢复前先停止源应用，再生成包含 runtime 的一致备份；停止动作不删除数据库。

```powershell
./scripts/delivery/Stop-EsgAgent.ps1
./scripts/delivery/New-EsgAgentBackup.ps1 -Environment demo -IncludeRuntime
```

### 4.1 接回 demo 应用的恢复顺序

使用新解压目录、独立 Compose project、独立端口和新 volume。该实例先以 `POSTGRES_DB=postgres` 启动，恢复目标仍为 `esg_agent_demo`，且恢复前必须不存在。不要先运行默认完整初始化创建 demo 库再删除，也不要让 demo 连接 `esg_agent_demo_restore`；demo 安全校验固定数据库名。

1. 校验原备份 ZIP 及外部 `.sha256`，将二者复制到新目录的 `backups/`；原件保留。
2. 以 `.env.example` 建立新配置，生成新密码及 Compose 名，选定三个可用端口，设置 `POSTGRES_DB=postgres`。模型 key 保持空值、OCR/embedding 关闭。使用新的 PowerShell 会话，不继承其他应用的 `COMPOSE_*`、`UV_PROJECT_ENVIRONMENT` 或数据库配置。
3. 在 `backend/` 执行 `uv sync --frozen` 安装新虚拟环境；在新目录运行 `docker compose --env-file .env -f docker-compose.yml up -d postgres`，核对新 project/volume 和 PostgreSQL health。
4. 执行恢复，目标数据库名双重确认：

```powershell
./scripts/delivery/Restore-EsgAgentBackup.ps1 `
  -ArchivePath ./backups/approved-backup.zip `
  -TargetDatabase esg_agent_demo `
  -ConfirmDatabase esg_agent_demo
```

5. 恢复工具把运行文件放在 `backend/data/runtime/restores/esg_agent_demo/`，不会自动切换运行路径。核对备份清单与文件 SHA-256，将已验证的 `uploads/`、`derived/`、`exports/` 部署到新目标空的 `backend/data/runtime/demo/`；目标非空则停止，不覆盖。数据库中的原 PDF 与导出路径必须解析到新目标，不能回指源安装目录。
6. 在新目录执行下列命令，重建实际 API 地址和绑定本目录的前端构建清单，然后启动：

```powershell
./scripts/delivery/Initialize-Environment.ps1 -Environment demo -VolumeMode existing -UseExistingConfig
./ESG-Agent.exe --no-browser
./scripts/delivery/Test-EsgAgent.ps1
```

7. 核对 migration、数据库记录、原 PDF 下载、所有草稿文件 SHA-256、人工快照、整改与审计。验证完成前保留源安装、原库和原备份；失败目标及日志也保留。

上述完整接回流程在 [同机隔离验收脚本](../../scripts/delivery/Invoke-CleanAcceptance.ps1) 中有可审计实现。该脚本自动流程只处理本次合成 demo；真实业务备份仍需操作员单独确认数据范围，不能混入源码 ZIP。

### 4.2 旧路径与进程守卫

路径规范化默认只做 dry-run。`ready`、`ambiguous`、`no_hash_match` 等需要人工处理，命令退出 0 不代表路径已经迁移。恢复已经创建目标数据库后，不要仅为增加 `-ApplyPathNormalization` 再次运行恢复脚本；它会因目标库已存在而拒绝，也不得删除目标库来绕过。

需要处理旧绝对路径时，在第 4.1 节第 5 步部署并验证 runtime 之后、第 6 步启动应用之前，打开仅用于新目标的 PowerShell 会话，在新解压根目录加载其配置并单独检查报告路径：

```powershell
. ./scripts/delivery/Delivery.Common.ps1
$restoreConfig = Get-EsgEnvMap -Path ./.env
$restoreProjectRoot = Get-EsgProjectRoot
$env:DATABASE_URL = Get-EsgDatabaseUrl -User $restoreConfig.POSTGRES_USER `
  -Password $restoreConfig.POSTGRES_PASSWORD -Port ([int]$restoreConfig.POSTGRES_PORT) `
  -Database esg_agent_demo
$env:APP_ENV = 'demo'
$env:UPLOAD_DIR = Join-Path $restoreProjectRoot 'backend/data/runtime/demo/uploads'
$env:DERIVED_DIR = Join-Path $restoreProjectRoot 'backend/data/runtime/demo/derived'
$env:OCR_ENABLED = 'false'
$env:EMBEDDING_ENABLED = 'false'
$env:OPENAI_COMPATIBLE_API_KEY = ''
$env:EMBEDDING_API_KEY = ''
cd backend
uv run --frozen --no-sync python -m src.tools.normalize_runtime_paths --dry-run
```

逐项确认输出，只有文件哈希唯一匹配且目标路径属于新 runtime 的 `ready` 项才可授权应用。存在 `ambiguous`、`no_hash_match` 或其他未解决项时先人工处理，不宣称完整恢复成功。确认后，在同一会话执行：

```powershell
uv run --frozen --no-sync python -m src.tools.normalize_runtime_paths `
  --apply --confirm-database esg_agent_demo
uv run --frozen --no-sync python -m src.tools.normalize_runtime_paths --dry-run
```

每条命令非零退出即停止。该工具只更新报告的 `reports.stored_path`，不能代替导出文件路径和下载检查；其他不兼容路径保留并单独处理。完成后关闭这个临时会话，再按第 4.1 节第 6–7 步启动并验证。不打印数据库连接串，不修改源安装或源数据库。

恢复守卫读取 UTF-8 的 `backend/data/runtime/delivery/processes.json`，校验目录、根哈希、PID 和精确 UTC 启动时间。活的本应用进程返回 `APPLICATION_STILL_RUNNING`；退出或 PID 已复用的记录不误拦，损坏、重复字段、身份不一致或无法判明状态的清单拒绝恢复。不得通过删除清单绕过守卫。

Windows PowerShell 5.1 对非标准附加 `metadata.__type` 对象/数组保留原生 JSON 解析限制；实际启动器生成的清单不使用此字段。

## 5. 故障矩阵

| 故障 | 检查点 | 处理与回滚 |
| --- | --- | --- |
| 工具安装失败 | preflight 错误码、实际版本、安装日志 | 补齐 `delivery/toolchain-lock.json` 固定版本后重跑；不修改 lockfile 绕过 |
| Docker daemon 无法启动 | Desktop 版本、进程、诊断日志、残留 socket | 完全退出 Docker 后按第 6 节人工检查并重命名临时 socket 目录；脚本不自动处理 |
| Docker Desktop 升级 | 数据库与运行文件备份、volume 身份、报告计数、安装包来源 | 单独审批后人工升级；失败时保留数据盘与备份，恢复旧 Desktop 或转移到独立验收机；禁止 factory reset |
| Docker volume 不可见 | `docker volume ls`、`docker ps -a`、数据盘状态 | 停止创建同名新 volume，先恢复或确认原数据；禁止 `Clean up data` |
| 启动器无法运行 | launcher manifest、EXE SHA-256、.NET Framework、系统 Windows PowerShell、相对目录 | 运行 `Build-Launcher.ps1 -VerifyTrackedArtifact`；直接使用等价 PowerShell 脚本；不从非交付来源替换 EXE |
| 启动器重复点击 | 启动锁、process manifest、综合 health | 等待同目录已有启动完成；不得创建第二组服务进程 |
| 端口被进程占用 | `.env` 中端口、监听 PID | 修改本地端口或停止已确认进程；交付脚本不代替用户杀未知进程 |
| Windows 排除端口 | IPv4/IPv6 excluded port ranges | 不修改系统排除规则；在 `.env` 选择可用端口并重新执行初始化以重建前端 API 地址 |
| PostgreSQL 连接失败 | Compose 状态、`pg_isready`、容器日志、数据库名 | 检查 `.env` 和端口，不输出密码；保留 volume |
| migration 失败 | Alembic revision、升级日志、备份 checksum | 停止服务，恢复升级前备份到新库；真实库不直接 downgrade |
| Ghostscript/Tesseract 缺失 | OCR capability 与语言包 | 保持 OCR 关闭继续默认链路；确需 OCR 时另行安装并取得请求授权 |
| 前端构建失败 | Node/pnpm 版本、frozen lock、build log | 删除范围只限已确认的本地依赖缓存，按 frozen lock 重装；不得升级依赖绕过 |
| 后端启动失败 | stderr、Python 版本、数据库 head | 修复配置或 migration 后重启，不清库 |
| 恢复上一版本 | 旧归档 checksum、旧数据库备份、兼容 revision | 旧代码与对应备份成对恢复，不让旧代码共享已升级数据库 |
| 数据库恢复失败 | ZIP 与内外 checksum、目标库是否为空 | 保留原库，删除或隔离失败的新目标库需单独确认，再换新目标重试 |

## 6. Docker 残留 socket 的人工恢复

该流程只处理 Docker Desktop 临时 socket，不接触 Docker 数据盘、volume、镜像或业务文件。

1. 在错误窗口选择退出 Docker Desktop，确认 Docker Desktop、backend 和相关辅助进程已经结束。
2. 检查 `$env:LOCALAPPDATA\Docker\run` 与 `$env:LOCALAPPDATA\docker-secrets-engine`。只有目录内全部是预期、零字节、`ReparsePoint` socket 时才继续。
3. `Docker\run` 的已知项包括 `dockerInference`、`dockerEthernetVfkit`、`userAnalyticsOtlpHttp.sock`；一次失败启动还可能留下同批次的 `sailor-ingest.sock`。secrets 目录只允许 `engine.sock`。
4. 将整个临时目录重命名为带时间戳的 `.stale-*` 备份；不删除目录。存在其他文件、子目录或非零内容时立即停止。
5. 启动 Docker Desktop，依次核对 `docker info`、原 volume、原容器、`pg_isready`、数据库名、Alembic revision 和报告计数。

不要选择 `Reset to factory defaults` 或 `Clean up data`。不要删除或移动 Docker 数据盘。完整、经实际执行的恢复记录保留在 `docs/DEVELOPMENT.md` 的 2026-09-03 开发日志。

## 7. Docker Desktop 升级边界

升级属于独立高风险动作，不由交付脚本执行。升级前保存：

- demo 与正式库 custom dump 及 checksum；
- 授权范围内的 runtime 备份；
- Docker 数据盘备份；
- Desktop/Engine/Compose 版本、容器 ID、镜像 ID、volume 名、挂载点、Alembic revision 和报告计数。

升级后逐项复核。容器被重建时先停应用验收，确认仍挂载原 volume。缺少原 volume 时禁止创建同名空 volume。

## 8. 密钥、日志与问题移交

日志和验收输出不得复制真实 `.env` 内容。问题移交只提供错误码、工具版本、相对日志路径、非敏感 health、commit、archive checksum、migration revision 和经授权的计数。

DeepSeek、SiliconFlow、embedding、OCR 和 VLM 在 demo 交付中保持关闭。任何启用行为都需要独立授权，且不能覆盖规则结果或人工快照。
