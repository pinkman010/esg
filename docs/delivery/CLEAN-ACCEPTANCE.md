# ESG-Agent 1.5 同机应用级隔离验收

## 1. 当前状态

截至 2026-09-07，Task 1–10 已完成工程实现和本机启动里程碑，Task 11 的维护者门禁、candidate-04 完整验收及 `efedcdb` 的 final-01 恢复复验已通过。用户已确认本地 Windows ZIP、SHA256SUMS、attestation 三文件定向交付，并批准文档同步、重建归档及随后合并 `main`、push 源码备份。本次文档形成新快照，新 commit 的归档复验和源码同步仍须据实登记；不以旧包通过代替新包证明。

接收方只以定制三文件包为正式输入，不提供 Git 安装链接；Git 仅用于源码维护、审计和备份。本轮不创建新 tag、GitHub Release 或上传交付附件，不改变仓库公开性。仓库当前为 public，平台自动源码 ZIP 及已跟踪 Goldwind 工程 gold JSON 仍可由源码入口取得；该自动源码 ZIP 不属于本清单验收的交付包。

验收范围是在已满足系统依赖的 Windows 上，从 ZIP 在空项目目录、新 PostgreSQL 实例与新 volume 中恢复应用。允许复用已安装的系统工具、uv/Corepack/pnpm 下载缓存及 digest 匹配的镜像缓存，允许联网补齐锁定依赖，并记录实际使用情况。本清单不证明全新 Windows、无缓存或完全离线安装，不要求重装系统、清空缓存、自动升级 Docker Desktop 或制作 `setup.exe`。

本机已有 `.env`、`.venv`、`node_modules`、数据库和 runtime 的自测不能代替本清单。自动编排入口为 `scripts/delivery/Invoke-CleanAcceptance.ps1`，恢复守卫校验当前进程清单、根目录、PID 与 UTC 启动时间，异常清单拒绝恢复。脚本实现与实际验收结论分开登记；执行事实见 [1.5 验收记录](../product/v1.5-reproducible-delivery-acceptance.md)，详细顺序见 [实施计划 Task 11](../plan/reproducible-delivery-and-migration-plan.md)。

已完成维护者授权资产门禁、从干净 commit 生成定制 ZIP 后，本轮文档快照恢复复验使用独立目录和 run ID：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/delivery/Invoke-CleanAcceptance.ps1 `
  -ArchivePath tmp/release-direct-20260907/esg-agent-1.5-windows-x64.zip `
  -ChecksumPath tmp/release-direct-20260907/esg-agent-1.5-SHA256SUMS.txt `
  -RunId direct-01 -Mode RecoveryOnly
```

默认使用首次环境 `15432/18000/13000`、恢复环境 `15433/18001/13001`。脚本先检查监听和系统排除范围；端口有冲突时由操作员通过 `PostgresPort`、`BackendPort`、`FrontendPort` 及对应 `Restore*Port` 参数明确指定，不自动停用其他服务。`Full` 包含解压目录完整门禁；最终 commit 的恢复复验可使用 `RecoveryOnly`，此模式不重跑完整测试，须引用候选完整门禁证据。示例不代表已执行；后续运行须另选新目录和 run ID，保留旧包与失败证据。

证据保存在 `tmp/clean-acceptance/<run-id>/acceptance.json` 与 `logs/`；失败目录不得复用或覆盖。脚本停止本次前后端并保留数据库、volume 与日志，浏览器验收单独执行。依赖安装可能联网；运行时外部模型仍关闭。脚本不创建 tag、不 push、不发布 Release。

## 2. 隔离要求

- 应用恢复输入只允许固定 commit 构建的定制 ZIP 和配套 SHA256SUMS；完成复验后补齐 attestation 并更新 SHA256SUMS，形成定向交付三文件，最终归档须按同样要求复验。
- 使用 `tmp/clean-acceptance/<run-id>/` 下的独立首次恢复与备份恢复目录，各自使用独立配置、Compose project、PostgreSQL 实例、volume 和进程清单。创建、复制或清理前先核对目标路径确实位于隔离根目录内。
- 每个隔离实例的 demo 库仍固定为 `esg_agent_demo`，不放宽 demo 安全校验。测试数据库另行隔离，迁移往返使用 `esg_agent_migration_test_` 前缀的临时库；不得使用现有业务库测试。
- 不复制开发工作区 `.env`、`.venv`、`node_modules`、`.next`、数据库或 runtime；允许下载缓存不等于允许复制已安装项目依赖。
- 记录 Docker Desktop、Engine、Compose、Windows PowerShell、.NET Framework、Python、uv、Node、Corepack、pnpm、数据库/扩展及浏览器实际版本，并核对 `delivery/toolchain-lock.json`。
- 构建源码归档及执行包内完整测试还需要 Git；本次实测为 Git for Windows `2.53.0.windows.3`。接收方日常通过 EXE 启动不依赖 Git。归档测试仅在自己创建的临时仓库启用 `core.longpaths`，不要求修改系统、global 或项目 Git 配置。
- 首次恢复可选择 PostgreSQL 15432、后端 18000、前端 13000 作为候选端口；执行前重新核对监听及 IPv4/IPv6 TCP 排除范围，备份恢复目标另选独立端口。不自动结束现有进程、不删除排除规则、不修改产品默认端口。
- 失败时保留本次隔离目录、日志和 volume 供诊断，不自动清空重试；清理不得使用 `docker compose down -v`，不得触碰现有环境和原始资产。

## 3. 验收步骤

先在具有授权资产的维护者上下文中完成完整自动门禁、Goldwind 闭环及 Envision regeneration/audit，核对资产 SHA-256 和零回归要求。测试使用单独临时实例及测试库，不能改动现有业务库；授权资产不加入 ZIP。该门禁与下面的应用恢复证据分开记录。

1. 从 tracked worktree 无差异的固定 commit 构建候选 ZIP，核对外部 SHA-256；同一 commit 连续两次构建结果必须一致。
2. 解压至空目标，核对 `release-manifest.json` 的 commit、版本和每个 payload checksum，以及 launcher manifest、文本规范化哈希与 `ESG-Agent.exe` 原始字节哈希。
3. 确认 `.git/`、真实 `.env`、密钥、数据库 dump、非授权 PDF、runtime payload、`首页.png`、额外 EXE/MSI/setup 均不存在。按用户 2026-09-06 授权，从 ZIP 精确排除 `backend/data/holdout/goldwind_2024_recall_gold.json` 并确认仓库原文件不变；两份已登记产品方法裁决 CSV 保留且匹配固定 commit 的校验值，原 Sol/Pro 工作簿与建议表仍排除。详细边界见 `docs/ASSETS.md` 第 12 节。
4. 初始化前由编排器只读检查系统工具、Docker daemon 和候选端口，记录“待初始化”。不在未配置目标上用默认端口执行完整 preflight，也不忽略其失败退出码。
5. 从 ZIP 的 `.env.example` 新建配置，写入独立 Compose 身份、随机数据库密码、实际端口、demo 路径和空模型密钥。再运行 `Initialize-Environment.ps1 -Environment demo -VolumeMode new -UseExistingConfig`；该脚本没有端口参数，不依赖父进程变量覆盖模板端口。依赖按 frozen lock 安装，前端 API 地址及 CORS 与实际端口一致。
6. 确认仅创建本次新 volume 和空 demo 库，migration 到达 `0012_chunk_embeddings`。初始化完成且应用尚未启动时，通过 `Test-Preflight.ps1 -StrictDelivery`；记录实际镜像 digest、数据库/扩展版本和 volume 身份。
7. 通过 `ESG-Agent.exe --no-browser` 启动、`--status` 只读核对，并由 `Test-EsgAgent.ps1` 采集结构化 health。自动化设置 `ESG_AGENT_LAUNCHER_NONINTERACTIVE=1` 并等待退出、检查退出码；不要求交互窗口展示 JSON。
8. 使用合成演示报告完成真实 HTTP 闭环：上传、metadata、分析、577 项范围、499 个独立判断、78 个上下文项、0 method pending、人工复核、整改、草稿、逐文件下载及审计。验收不生成正式输出。
9. 同时核对空模型密钥、`OCR_ENABLED=false`、`EMBEDDING_ENABLED=false`、请求 `confirm_llm=false` 和 `enable_ocr=false`，以及 AI 建议为 0、无本次 OCR evidence、无本次 embedding 写入。配置、请求、数据库、日志和禁用分支测试相互印证零外部调用；安装联网单独记录。
10. 通过 `ESG-Agent.exe --stop` 停止本目标前后端，再生成数据库及本次合成 runtime 备份。在第二个空项目及独立 PostgreSQL 实例中恢复到尚不存在的 `esg_agent_demo`；先以 `POSTGRES_DB=postgres` 启动该实例，不先建 demo 库再删除。验证并部署恢复运行文件到新目标的空 demo 运行目录，核对原 PDF 与导出相对路径均指向新 runtime；生成对应配置与前端构建清单，通过 EXE 重新启动，核对 health、revision、数据库各表记录指纹、原 PDF/导出下载哈希和审计记录。
11. 在解压目录运行后端全量 pytest、Ruff，以及前端 `corepack pnpm test`、`corepack pnpm lint`、`corepack pnpm typecheck`、`corepack pnpm build`。为测试子进程显式设置独立 `TEST_DATABASE_URL`、`MIGRATION_TEST_DATABASE_URL`，清除 demo 环境覆盖；不全局强制 `APP_ENV=main`，不移动用户 `.env`。仅允许第 4 节精确登记的三项缺资产跳过，migration 往返不得跳过；前端测试使用自身默认配置，只有重建注入本目标实际 API 地址。
12. 在记录版本的 Chrome/Edge 中检查桌面 1280×720、移动端 390×844、产品闭环与无新增 console error。人工双击解压目录 EXE，每次打开一次本机网页，连续点击不增加前后端 PID；`--status` 不写状态，`--stop` 只停止本目录服务。OCR 展示回归使用既有授权夹具或前端测试，不为展示调用 OCR。是否实际重启电脑单独记录。
13. 停止本次验收目标前后端并确认端口释放，保留日志和 volume；如停止本次 PostgreSQL 容器，仍须保留 volume。核对现有应用与原数据卷未受影响。候选记录提交后，从最终 commit 重建并复验 manifest、空库 migration、health、合成闭环与备份恢复，再形成旁路证明。

每步立即检查退出码，失败即停止后续步骤并保留诊断材料。实际测试、通过数和失败数在执行后填写，不沿用历史结果或分项补跑冒充本次完整通过。安装及恢复操作说明随 Task 11 实测更新，本清单不提前宣称其已验证。

## 4. 自动门禁期望

| 门禁 | 期望 |
| --- | --- |
| migration | 空库 upgrade 至 `0012_chunk_embeddings`；独立临时库 `0012 → 0011 → 0012`，不得因缺少连接而跳过 |
| 产品结构 | `577/499/78/0`；维护者 Envision 门禁保持 0 global fallback、0 新增 false disclosed、0 新增 wrong source page |
| 外部能力 | LLM、embedding、OCR、VLM 全部关闭且零调用 |
| 合成演示 | 上传到草稿下载和审计全链路通过；不生成正式输出 |
| 授权资产 | 发布包环境只允许下表三项缺资产跳过；维护者门禁必须安装并核对 SHA-256，且不允许跳过 |
| 前端 | 通过 Corepack 执行 test、lint、typecheck、production build；lint 0 error，只接受两条已登记既有 warning |
| 后端 | 全量 pytest 与 Ruff 通过 |
| 归档 | 连续两次构建 ZIP SHA-256 相同；内外 manifest 一致 |
| 备份恢复 | 第二个独立实例恢复后可经 EXE 启动，health、下载文件与审计核对通过；原库和原 volume 未改变 |

2026-09-06 用户批准以下精确清单；每个测试最多跳过一次，测试身份与原因均匹配才接受。资产存在时执行原测试断言，不把解析、哈希或规则失败转为 skip。

| 测试身份 | 缺资产原因 |
| --- | --- |
| `tests.api.test_phase17_product_closure_e2e.test_goldwind_digital_pdf_product_closure[asyncio]` | `authorized Goldwind regression asset is not installed` |
| `tests.services.test_ai_evaluation_service.test_final_adjudication_overlays_manual_baseline_without_mutating_workbook` | `authorized Envision manual review workbook is not installed` |
| `tests.tools.test_build_requirement_structure_v2.test_real_v3_structure_has_frozen_577_scope` | `authorized Envision manual review workbook is not installed` |

维护者门禁禁止上述 skip。交付包缺少这些非分发资产不影响合成业务闭环验收，但不能由此宣称在交付包内重新验证了真实报告语义。

## 5. 必须留存的旁路证明

- 候选与最终 commit、各自 ZIP SHA-256，明确各阶段证据对应关系；
- `release-manifest.json` 核验结果；
- 版本与 preflight JSON；
- Compose project、volume、容器、数据库名和实际端口；
- 同机应用级隔离范围、复用的系统工具与下载缓存、镜像 digest、联网情况，以及安装/构建/测试实际耗时；
- migration、health、演示闭环、自动门禁和恢复结果；
- 外部能力关闭证据；
- 未授权资产与密钥扫描结果；
- 停止后的端口、保留的 volume 状态和是否实际重启电脑；
- 失败、重试与人工决策记录。

Task 11 将候选验收事实写入 `docs/product/v1.5-reproducible-delivery-acceptance.md`，未执行项标明“未验证”。最终 ZIP 外层哈希写入归档旁的 `esg-agent-1.5-attestation.json`，该旁路证明不放回 ZIP、不加入 Git；`esg-agent-1.5-SHA256SUMS.txt` 同时列出 ZIP 和旁路证明，避免自引用哈希。旧候选 ZIP 不因文档变更而获得新的验收结论；每份归档均须对应实际 commit 与复验记录。

## 6. 通过与终止条件

完成本清单要求的验证并披露已登记的浏览器与环境限制，文档、固定 commit、定制 ZIP、SHA256SUMS 和 attestation 一致后，按 2026-09-07 已批准范围完成 `main` 合并及源码 push，并核对远端包含交付 commit。向用户提交三文件、实际验证结果、源码同步状态和剩余限制即可结束当前交付路线，无需新增 tag 或 GitHub Release 批准。合并或 push 未执行、归档复验未完成时明确保留待完成状态，不假称成功。任一校验不一致、volume 身份不明、密钥或非公开运行数据进入包内、默认外部调用发生时立即停止，不清空现有环境，也不降低产品门禁。
