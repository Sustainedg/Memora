> **历史归档，禁止作为当前任务单执行。** 以下为原文，包含第 11–16 节交接记录。执行顺序、放行范围及后续工作见[修订版架构整改方案](architecture-remediation-plan.md)。「待实施」和「下一步」均为当时记录。

# Memora 架构整改与发布验收执行方案

**执行基线**　`f18ea0c`（引擎端口化 `b19c5b7`，对照 `f8bd91a`）
**状态**　待实施。本文记录评审证据、建议方案和验收条件。尚未修改产品或测试源码。
**交付对象**　执行开发的 DeepSeek 与负责复核的维护者。仓库根目录为所有命令的起点，正文中的 `application/`、`api/` 等后端路径均相对于 `backend/memora/`。

## 1. 可直接交给 DeepSeek 的首轮指令

> 在 Memora 仓库阅读 `AGENTS.md`、`docs/功能文档/coding-standards.md`、`docs/功能文档/architecture.md`、本文和本文列出的相关 ADR。先看 `git status --short`、`git rev-parse --short HEAD`，对照现有调用方和测试，保护未提交修改。首轮只执行 R0、R1、R2，按顺序逐批验证。R0 的已知红灯是 R1、R2 的输入。R1 只改测试，R2 只改候选环境副本的引用处理和相关测试。先复现再修复，不更改既有对外契约、数据布局、已发布迁移和第三方源码。不使用真实用户数据、现有部署目录或数据库。禁止靠删断言、跳过、关闭检查、伪造成功或恢复废弃生产字段让测试通过。完成后运行仓库质量门禁，按第 10 节交接，列出剩余失败及未验项。不要在这个批次顺手拆 ProjectService 或重写升级体系。若基线已变化，按函数名定位并先证明问题是否仍存在，已修复的项只补缺失证据。

后续调用可直接使用「按本文执行 R3」或「从最后一份交接记录继续下一个已满足前置条件的子批次」。每次只让一个执行者修改同一条业务链。任务分批用于控制差异范围，不要求自动提交、推送或发布。

### 1.1 批次、依赖与交付

| 批次 | 优先级 | 前置 | 本批产物 | 退出条件 |
|---|---|---|---|---|
| R0 | P0 | 无 | 当前提交的失败清单与环境记录 | 区分已知失败、额外失败、环境缺失 |
| R1 | P0 | R0 | 两处迁移测试绑定修正 | 两项独立通过，迁移全套无新增失败 |
| R2 | P0 | R0 | Windows 预检路径修复与跨平台用例 | 配置语义正确，源副本不变，异常仍阻断 |
| R3 | P0 | R1、R2 | Windows/Linux 门禁和真实 BM 结果表 | 对每个拟支持的组合给出证据或标记未验证 |
| R4 | P1 | R1、R2 后的离线基线 | 目录清单基准、等价优化 | 清单语义与原实现一致，给出实测差异 |
| R5 | P1 | R4 稳定后 | ProjectService 按职责拆分 | 每次抽取后验证事务、锁、隔离、恢复 |
| R6 | P1 | R3 取得可比较的升级结果，R5 接口稳定 | 升级端口、同一运行时、缩减兼容层 | 新旧行为对齐，重新执行真实切换与回滚 |
| R7 | P2 | 随 R4–R6 分批进行 | 类型收紧、部署说明和最终验收清单 | 代码、ADR、README、检查规则一致 |

环境缺失只阻断依赖该证据的验收。可以继续基准测量、离线契约测试和独立文档工作。真实集成未完成的组合不得写成可发布。R3 在 R4、R5、R6 改动相关路径后必须针对最终提交复跑。

### 1.2 依据与范围

- 必读 [编码规范](../功能文档/coding-standards.md)、[架构说明](../功能文档/architecture.md) 第 1 节及相关目标、[引擎接口化执行记录](engine-interface-execution-plan.md)、[存储与引擎升级记录](storage-bm-execution-plan.md)。历史执行记录中的环境路径不作为本轮命令使用。
- 授权遵循 [ADR-0001](../decisions/0001-project-authorization-boundary.md)、[0003](../decisions/0003-agent-private-projects.md)、[0004](../decisions/0004-shared-projects.md)、[0005](../decisions/0005-agent-search.md)。0004 取代 0001 第 6 条，共享项目初始无成员。
- 运行时遵循 [0002](../decisions/0002-installation-jobs.md)、[0007](../decisions/0007-vector-lifecycle.md)、[0008](../decisions/0008-shared-engine.md)、[0010](../decisions/0010-maintenance.md)、[0011](../decisions/0011-platform-self-upgrade.md)。目录与升级遵循 [0013](../decisions/0013-fresh-storage-layout.md)、[0014](../decisions/0014-project-rename-relocation.md)、[0015](../decisions/0015-knowledge-engine-interface.md)。
- 旧 E0–E4 方案中的 C1/C2 冻结范围属于当时的重构阶段。本轮仅 R2 处理既有预检行为，R6 单独进行升级接口化。边界、持久格式或兼容语义发生变化时先写增量 ADR，保留历史决策。不要把本文目标提前写进「当前实现」。
- 本轮保持单平台进程，继续支持 isolated 与 shared。保留现有 API、错误码、目录布局、数据库结构和合法旧任务的恢复行为。多副本、第二套引擎、PostgreSQL 快照实现、跨 Workspace 分享和新前端功能另行立项。

## 2. R0 · 建立可复现基线

### 2.1 已有证据与局限

评审时 Windows、Python 3.13.12、临时 SQLite，七组定向用例共 197 项，189 通过、1 失败、2 报错、5 跳过。五项跳过均涉及 Windows 符号链接创建。下表仅描述 `f18ea0c`，不固定未来测试数量。

| 证据 | 能得出的结论 | 保留的验证项 |
|---|---|---|
| 两个迁移用例在 `patch.object` 处抛出 `AttributeError` | 项目服务已迁移到运行时端口，两个测试仍引用旧注入字段 | 测试恢复后验证提交后重试和 blocked 项目隔离 |
| 临时副本仅替换两个 patch 的第一个参数，两项独立通过 | R1 有可复现的最小修法，工作树未改 | 正式修改后整组复跑 |
| `SandboxCopyTests.test_copy_rewrites_every_reference_and_keeps_the_source` 失败。临时副本仅将配置断言改为 `json.loads` 后比较 `projects.main.path`，仍得到源目录而非候选目录 | 已复现副本字段未改写。原字节残留检查先返回，不能只调整断言或显示形式 | 复验完整候选配置和真实跨版本切换。单元测试不能说明完整流程发生了写回 |
| 旧记录有 BM 1.0.0 → 1.1.0 演练，E0–E4 未复跑真实 BM | 历史演练可用于选版本和用例 | 当前提交的真实运行、跨版本切换、失败恢复仍待验证 |

### 2.2 环境与命令

1. 使用独立虚拟环境和干净测试进程，参考 `.github/workflows/quality.yml` 的 Python 3.13、Node 24、pnpm 11.25.0。记录版本和 HEAD，不打印环境变量全集。在当前进程检查是否继承 `MEMORA_*`、`BMP_*` 配置，只记录变量名。离线测试子进程排除部署配置及真实集成开关，显式将平台数据、SQLite 连接和随机签名密钥指向本次临时环境。不得借用 `platform-data`、备份目录、现有 `.env`、NAS 或业务 PostgreSQL。
2. 首次在新虚拟环境运行 `python scripts/check.py --install`，日常在仓库根目录运行 `python scripts/check.py`。脚本先跑前端，再跑 Ruff 和 unittest，遇错即停。若安装或前端中断，记录中断阶段，补跑能独立执行的后端定向测试。不要把未到达的步骤记为通过。
3. 定向测试在独立进程运行。PowerShell 先执行 `$env:PYTHONPATH = (Resolve-Path backend).Path` 和 `$env:PYTHONUTF8 = "1"`，Linux 用 `export PYTHONPATH="$PWD/backend" PYTHONUTF8=1`。以下各行是独立命令，逐条记录退出码。

```text
git status --short
git rev-parse --short HEAD
python -m unittest -v tests.test_architecture tests.test_engine_contract tests.test_engine_isolation tests.test_scoped_search tests.test_engine_switch tests.test_project_relocation tests.test_engine_preflight
python -m unittest -v tests.test_concurrency tests.test_config_publication tests.test_storage_layout tests.test_fresh_storage
python -m unittest -v tests.test_app
git diff --check
```

以下片段可保存为仓库外的临时 `run_offline.py`，用当前虚拟环境解释器从仓库根运行。示例为 `python <临时脚本路径> -m unittest -v tests.test_engine_preflight.SandboxCopyTests` 或 `python <临时脚本路径> scripts/check.py`。它只隔离临时设置并透传退出码，不能用于 live 验收，`check.py` 仍会正常构建前端。使用新检出时先安装必要依赖。

```python
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

if len(sys.argv) < 2 or not Path("backend/memora").is_dir():
    raise SystemExit("请从仓库根运行并传入 Python 子命令")
with tempfile.TemporaryDirectory(prefix="memora-offline-") as temporary:
    env = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith(("MEMORA_", "BMP_"))
    }
    database = Path(temporary, "platform.db").as_posix()
    env.update(
        MEMORA_DATA_DIR=temporary,
        MEMORA_DATABASE_URL=f"sqlite+aiosqlite:///{database}",
        MEMORA_SECRET_KEY=secrets.token_hex(32),
        PYTHONPATH=str(Path("backend").resolve()),
        PYTHONUTF8="1",
    )
    result = subprocess.run([sys.executable, *sys.argv[1:]], env=env)
    raise SystemExit(result.returncode)
```

若发现额外失败，按「同一解释器、同平台、同测试输入、基线与新代码各跑一次」归因。用干净临时检出作对照，不重置用户工作区。macOS 的历史 `renameat2`、`/var` 结果不能代替本机复现。记录实际失败名称及首个有效异常，不用堆栈末尾的汇总数推断原因。

## 3. R1 · 恢复迁移回归测试

范围限定在 [tests/test_project_relocation.py](../../tests/test_project_relocation.py) 和必要的测试辅助代码。先运行以下命令。

```text
python -m unittest -v tests.test_project_relocation.InterruptionRecoveryTests.test_normal_project_rename_succeeds_while_another_is_blocked tests.test_project_relocation.InterruptionRecoveryTests.test_registration_failure_after_commit_stays_retryable
```

1. 查看 `RelocationBase.asyncSetUp`，确认 `compat_engine(self.root, self.runtime)` 注入的测试运行时。生产 `ProjectService._ensure_runtime` 调用 `self.engine.runtime.ensure_ready(scope)`。测试适配器 [tests/legacy_engine.py](../../tests/legacy_engine.py) 中的 `ensure_ready` 才持有 `_runtime_ensure` 回调并转换返回类型。
2. 基线约第 842、1187 行，仅将这两个 `patch.object(self.service, "_runtime_ensure", …)` 改为 `patch.object(self.service.engine.runtime, "_runtime_ensure", …)`。同文件已有使用 `service.engine.runtime` 的先例。保留原 AsyncMock 返回的字典，别给正式端口的 `ensure_ready` 返回字典。不要全局替换其他 patch。
3. 不加 `create=True`，不恢复生产服务的旧字段，不跳过真实业务断言。第一项检查正常项目成功改名并发布、另一项目仍为 `blocked`。第二项检查数据库提交后登记失败仍可用原请求号恢复，最终只保留一份项目与正确绑定。对照原断言，缺少的持久状态断言单独补充。
4. 重跑上述两项，再跑 `python -m unittest -v tests.test_project_relocation tests.test_engine_contract tests.test_concurrency`。此步允许 R2 已记录的独立失败继续存在。若异常转到真实业务逻辑，记录新的失败位置，再决定是否需要独立修复。

## 4. R2 · 修正 Windows 候选沙箱的引用处理

**验收目标**　源沙箱内容与清单保持原样。候选副本中需要迁移的路径、端口和数据库引用均指向候选环境。遇到不能确认的配置时终止当前预检，候选不进入可切换状态。

### 4.1 先建立能区分实现和断言的测试

涉及 [运行时预检辅助函数](../../backend/memora/infrastructure/runtime/preflight.py)、[应用层预检](../../backend/memora/application/engine_preflight.py) 和 [预检测试](../../tests/test_engine_preflight.py)。先跟踪 `copy_sandbox_tree → rewrite_sandbox_references → _verify_candidate_isolation → _verify_config_data / assert_no_references / _verify_candidate_paths`，核实每步的输入、异常映射和清理责任。

原测试向 `config.json` 写入 `json.dumps` 的结果。JSON 文本里的 Windows 分隔符被转义，`_rewrite_text_file` 在文本上做原始字符串替换，`assert_no_references` 在字节上查找原串。这两者与「解码后的字段值」有不同语义。先将原测试中配置部分改为解码后比较完整值，保留其余原断言，再复现一次。

```python
source_config = self.source_root / "config" / "config.json"
target_config = target_root / "config" / "config.json"
original = json.loads(source_config.read_text(encoding="utf-8"))
copied = json.loads(target_config.read_text(encoding="utf-8"))
self.assertEqual(original["projects"]["main"]["path"], str(self.source_root))
self.assertEqual(copied["projects"]["main"]["path"], str(target_root))
self.assertEqual(copied["projects"]["main"]["mode"], "local")
self.assertEqual(sandbox_manifest(self.source_root), self.source_manifest)
```

这里使用原测试的变量名和简化 fixture。另加一个不依赖宿主 OS 的字符串级测试，输入固定 Windows 风格的合成路径并通过 `json.dumps` 序列化，不在 Linux 上把 Windows 字符串当作本机绝对路径解析。真实文件系统的包含关系仅在对应 OS 的临时目录中验证。

### 4.2 建议实现顺序

1. **区分文件类型。** 保留现有链接、普通文件检查、SQLite 专用分支、文本分支和二进制残留检查。明确识别 BM 写出的配置文件，优先按已有存储对象和候选计划确定文件范围。避免把项目笔记、所有 JSON 附件或任意用户文档都当成引擎配置重新序列化。盘点前后两版 BM 实际产生的其他结构化配置并列出范围。
2. **在解码后的值上迁移。** 对受管配置解析 UTF-8 JSON，验证根对象。兼容 `projects[name]` 为路径字符串和 `{"path": "..."}` 两种形式。按配置定义处理数据库 URL、本地提供方 URL 和端口等旧引用。保留数字、布尔、列表、未知字段、项目名和默认项目关系。不要对整份 JSON 全局替换反斜杠。多个映射存在包含关系时，按字段语义选择完整引用或带目录边界的前缀，避免把相似目录名一起改掉，避免同一值连续替换两次。
3. **写入与失败。** 内容确实改变才写候选副本，沿用同目录临时文件和原子替换，异常清理临时文件。受管配置解码失败、形状异常或写入失败按预检失败处理。不可回退为普通文本并继续启动。保持已有异常类别、对外错误码和日志脱敏。源目录和活动环境禁止写入。
4. **独立校验。** 对候选配置重新从磁盘解码，逐个核对项目集合、默认项目、真实归属路径、数据库后端、预期 URL、端口及 shared 空 main。复用 `_verify_config_data` 等既有检查，保留普通文件的字节残留检查。再通过一个只运行验证、不先执行改写的反例，证明验证器可以独立识别未迁移的受管配置。不能仅用生成替换结果的同一函数再次生成期望值。
5. **控制改动面。** 不更改兼容记录格式、环境选择规则、业务库、指针和安装任务阶段。先修临时副本处理，若真实 BM 产生预期之外的配置形态，留脱敏字段结构并增加对应 fixture 后再处理。

### 4.3 必测场景

| 输入 | 应有结果 |
|---|---|
| 原生 Windows / POSIX 路径、中文、空格、多项目、两种项目值格式 | 配置解码后与候选计划逐项相等，源清单相等 |
| 共享模式 main 和两个用户的同名项目 | main 仍为空，业务项目分别映射到正确根，项目数不变 |
| 合成 Markdown、SQLite 中的路径及端口 | 保留原有正文和 SQL 断言，除预期迁移字段外内容不变 |
| 不相关字符串、数值、布尔值、无改动的配置 | 非目标值不变，未变化文件保持原字节 |
| 未迁移的配置、损坏 JSON、配置集合不匹配、临时写失败 | 不启动候选业务进程，不记录为 verified，不切换指针，清理候选临时产物 |
| 无法解析的二进制残留、链接、目录被占用 | 既有拒绝行为和原测试保留。缺少系统能力标为跳过 |

```text
python -m unittest -v tests.test_engine_preflight.SandboxCopyTests tests.test_engine_preflight.SandboxConfigurationTests
python -m unittest -v tests.test_engine_preflight tests.test_engine_switch tests.test_installations tests.test_architecture
python scripts/check.py
```

## 5. R3 · 平台矩阵与真实集成验收

### 5.1 离线质量门禁

修改 [quality.yml](../../.github/workflows/quality.yml) 前先检查现有必需检查名称。当前只有 `ubuntu-latest` 的 `quality-gate`。首选保留该作业及名称，新增独立 `windows-latest` 作业，使用相同版本和 `python scripts/check.py --install`。两个作业都应保留退出码、失败明细及跳过原因。不要将失败转为允许忽略，也不要误改分支保护。按实测耗时决定 Windows 超时。若使用矩阵，保留同名汇总门禁并确认任一平台失败时汇总失败。

- Linux 需实跑排他改名与链接相关测试。Windows 需实跑原生路径、大小写改名和候选配置复制。Windows 不能创建符号链接时单列跳过与补验环境，Linux 结果不可替代 Windows 联接点验证。
- 仓库 `check.py` 默认汇总 unittest 的跳过数。需要名称时，附加 `python -m unittest discover -s tests -v` 或对相关模块 `-v` 复查。不解析「进程退出 0」作为 live 场景已经跑过的证据。
- 真实 BM 和临时 PostgreSQL 在专门的隔离任务里显式启用。不要把部署凭据或本机目录接入常规 PR 作业。

### 5.2 真实环境准备与命令

先根据测试文件顶部的 opt-in 条件确认变量类型。每一行测试使用新进程，构造临时工作目录与测试数据库。只传本行所需变量，用后释放进程、连接及本次创建的临时资源。保留原始运行时作为输入，不把活动部署作为测试根。

| 环境变量 | 需要提供的对象 | 易混点 |
|---|---|---|
| `MEMORA_TEST_RUNTIME_ROOT` | 独立测试数据根，内有可启动的 BM，建议以 `basic-memory-runtime/` 布置目标版本 1.1.0 | 不是解释器文件。普通 live 用例和候选版本选择均需可解析 |
| `MEMORA_TEST_ENGINE_SOURCE_ROOT` | 已安装旧版 BM 的独立环境目录，建议 1.0.0 | 与上一项层级不同。两版元数据必须真实且不同 |
| `MEMORA_VECTOR_RUNTIME_ROOT` | 向量维度切换专用的隔离运行时根 | `test_vector_engine` 有独立开关，使用真实 BM 与本地测试提供方 |
| `MEMORA_TEST_SHARED_VECTORS` | 有可用测试模型时设为 `1` | 另备 FastEmbed 测试缓存。共享全文通过不代表向量通过 |
| `MEMORA_TEST_POSTGRES_URL`、`MEMORA_TEST_SETUP_POSTGRES_URL` | 分别用于迁移约束、首次建库的可丢弃 PostgreSQL 环境 | 禁用业务连接串。建库用例需要独立建库权限，结果不代表支持 PostgreSQL 自动回滚 |

```text
python -m unittest -v tests.test_live_runtime
python -m unittest -v tests.test_relocation_live
python -m unittest -v tests.test_shared_engine.SharedEngineTests.test_live_shared_search
python -m unittest -v tests.test_app.PrivateAgentTests.test_live_indexed_search
python -m unittest -v tests.test_vector_engine
python -m unittest -v tests.test_live_engine_upgrade
python -m unittest -v tests.test_migrations tests.test_initialization
```

### 5.3 需要交付的业务证据

| 场景 | 应验证的业务结果 |
|---|---|
| 两用户、同用户两项目、同一相对路径 | 列表、详情、预览和检索均返回正确项目的合成标记。切换默认后显式 ID 仍稳定，无效 ID 不回落 |
| 双 Agent 私有与显式共享 | REST/MCP 的发现、读写和联合检索一致。验证 read/write/delete、撤销、新请求、在途请求、禁用、轮换；拒绝时无笔记文件及上游内容调用 |
| shared 与 isolated | 分开核对登记集合、外部 UUID、编号与预览归属。shared 禁止通用代理。离线本地笔记仍可用 |
| 目录迁移与重新关联 | 对照 `test_relocation_live` 的六个基线用例，记录原 UUID、任务阶段、重复请求、重启后索引、另一项目仍可用 |
| 旧版到新版 | `test_live_engine_upgrade` 基线六项分别为两种模式下的预检、切换成功、失败回滚。核验活动环境、源清单、配置、库、文件、映射、原有笔记可查。区分实装环境副本、故障注入与实际在线下载安装 |
| 真实浏览器 | 若任务接口、状态显示或轮询受影响，在临时站点验证刷新恢复、重复提交、短时断网、切账号、管理员与普通用户。记录任务 ID 一致性和迟到响应处理，不留凭据截图 |

现有测试未覆盖的格子单独补测或标为未验证。特别检查真实测试中旧包装层所用的运行时根与临时笔记根是否一致。若适配层已要求严格根归属，应调整测试装配与临时布局，保持生产路径校验。不同版本组合、操作系统、引擎模式和数据库分别记录，不从一格外推其他格。

## 6. R4 · 降低保存笔记时的目录扫描成本

### R4a　先分清耗时来自哪里

调用链为 `api/notes.py:create_note/update_note` 和 `application/agent_memory.py:create/update/delete` → `ProjectService.refresh_ownership_evidence` → `infrastructure/project_storage.py:directory_manifest`。用户写入期间持有项目门，Agent 写入还持有 Workspace 锁。`asyncio.to_thread` 释放事件循环，但调用方仍等待结果。在线且已绑定时，索引状态与清单匹配后还会复扫。

评审时在 Windows 临时目录建立 100、1,000、3,000 篇各 4 KiB 的合成文件，每组连续四次调用 `directory_manifest`，后三次中位数分别为 118、1,367、3,931 毫秒。当时有回归测试并行运行。这组数据只用于定位，不能当成保存 API 的耗时、SLA 或跨机器门槛。

建议交付 `scripts/benchmark_project_evidence.py`。脚本只在自建 TemporaryDirectory 中生成合成内容，不接收现有项目路径，不读部署文件。把生成、清理时间排除在计时外。记录 OS、文件系统、Python、提交、数据规模、并发度、冷暖轮次和样本数。报告只保留聚合数据。

| 维度 | 基线和候选都要测 |
|---|---|
| 数据 | 100、1,000、3,000 篇各 4 KiB；多层目录、中文、空目录；少量大附件作为第二组 |
| 操作 | 独立清单；人类更新；Agent 写入；同项目竞争；同 Workspace 不同项目写入 |
| 引擎 | 离线、在线已绑定且空闲、在线尚未满足检查点。模拟和真实结果分表 |
| 指标 | 清单调用次数、读取字节、锁等待和持有时间、数据库及引擎等待、请求总耗时、冲突次数 |
| 方法 | 同机、无其他重负载、同数据分布，先预热再至少 5 次取中位数；报告 P95 时至少 20 次并给样本数。每轮真正改变正文且使用新版本摘要 |

### R4b　第一轮仅做等价优化

1. 先加特征测试。用同一临时树、同一根目录身份比较基线与新实现的清单字符串，覆盖多层排序、大小写、Unicode、空文件、空目录、大文件和旧清单回读。根目录设备号及文件标识随实际目录变化，不能拿两个复制目录的完整 JSON 直接比较。
2. 优先检查遍历期间重复的元数据查询和路径转换。可以评估 `os.scandir` 及单次遍历内复用可信元数据。`os.walk` 本身已使用 scandir，换 API 不能算性能成果。保留原有文件打开、链接及 Windows 联接点判断、目录首尾身份复核、读异常处理和必要的重新取值。缓存对象不能代替末尾重新读取文件系统身份。
3. 保持清单完全兼容。`root` 为原设备和文件标识，`directories` 排序，`files` 保持原遍历与文件排序、POSIX 相对路径、字节数和完整 SHA-256，保持 `ensure_ascii=False`、`sort_keys=True`、紧凑分隔符。不要把原有逐目录顺序擅自换成所有文件的全局排序。
4. 保留直接写、索引完成、首次索引改写、后台补验、重新关联和移动恢复各自的检查点。不同时间的两次复核不能合并。扫描失败时不写部分清单，不把未验证的变更作为新归属。不要仅凭文件大小、mtime 或文件名推断内容未变。
5. 比较优化前后同机结果。建议目标为 3,000 文件组扫描中位数下降至少 25%，小项目和锁等待无稳定退化。该数字是本方案提出的实验目标，维护者可据基线调整，不能写成已有性能承诺或共享 CI 的绝对耗时断言。差异落在波动范围内时保留基准和测试，撤回增加复杂度的实现，明确说明全量读取仍随目录规模增长。

### R4c　只有测量证明仍需改变算法时才进入设计评审

这一小节是后续方案的决策条件，不直接实施异步化。先测 R4b。若主耗时仍是全量读取，单独写 ADR 比较「继续同步全扫」「可信写入产生增量记录，关键动作全量复验」「持久化待验证快照并合并后台处理」。列出数据格式、任务生命周期、崩溃窗口和回退代价。任何需要新表或改变写入可见时机的改动另开批次。

必须先用状态表证明下列约束成立。

| 状态或事件 | 不可丢失的语义 |
|---|---|
| 首次离线可信写入，无历史 pending | 保留当前离线取证与随后外部改名重新关联能力 |
| 已有 `pending_checkpoint_at` 后引擎离线 | 保持待验，不能仅凭离线升级为可信 |
| 在线索引重写 Markdown | 绑定一致、索引空闲、所有观察文件和清单逐项匹配、磁盘复验一致，方可接受 |
| 复验期间再次写入、迁移或归档 | 提交前复查 workspace、项目状态、revision、根路径、目录名、旧 manifest 和旧 pending，旧结果不能覆盖新版本 |
| 未知外部新增、同路径替换、隔离中、扫描中断 | 不因读取、导出、搜索或后台重试建立新信任，保留既有隔离与人工恢复语义 |
| 写入后立即崩溃、重启、任务重复 | 不能把仅存在于内存的队列作为唯一恢复依据。不要复用语义不同的 pending 字段来隐藏缺失状态 |

最低回归包含 `tests.test_project_relocation` 的 `OwnershipEvidenceHookTests`、`OwnershipQuarantineTests`、`IndexCheckpointTests`、`EngineStartGateTests`、`ReassociationTests`，以及 `tests.test_concurrency`、`tests.test_config_publication`、`tests.test_engine_contract`。加同大小同 mtime 但内容变化、扫描异常、首次索引改写和并发写入的断言。重跑 R3 的真实迁移与重新关联。

## 7. R5 · 拆分 ProjectService，保持原调用方式

基线 [projects.py](../../backend/memora/application/projects.py) 约 3,715 行。保留该文件作为现有 `memora.application.projects` 的公共入口，内部新建 `application/project_services/`。不要同时创建同名 `projects.py` 与 `projects/`。保留原异常类身份、函数签名、返回对象和上下文管理器。逐批搬迁后撤销旧实现，避免维护两份业务分支。

### 7.1 抽取顺序

| 子批次 | 目标与入口 | 本步验收 |
|---|---|---|
| R5a | 先盘点 `api/dependencies.py`、`app.py`、`agents.py`、`agent_memory.py`、`indexing.py`、`search.py`、测试 patch 与所有导入。以 `KnowledgeEngine` 或最小结构化 Protocol 替换无约束的引擎类型，确认 Fake 与测试适配器满足契约 | 保存公开导入清单，构造兼容、显式 ID 和默认分支均通过。无业务逻辑搬迁 |
| R5b | `coordination.py` 收口 `coordinate`、`workspace_lock`、`project_gate(s)`、`publication_scope`。外层只转发 | 同一服务图共用同一个协调对象，任务取消能释放锁，子 Task 不继承实例锁所有权 |
| R5c | `ownership.py` 先抽清单解析、检查点匹配等纯函数，再抽 `refresh_ownership_evidence`、`finalize_ownership_checkpoint`、`reconcile_ownership_evidence` 和根身份校验 | R4 全部特征测试，重新测清单次数，读操作不刷新证据 |
| R5d | `publication.py` 抽登记集合与 `_publish_all`；`synchronization.py` 抽 `_verify_registry`、`synchronize` 和绑定重试。给启动钩子提供公开的窄接口 | `api/dependencies.py` 不再直接调用私有 `_publish_all`。保留启动前复验、共享 empty main、独立工作区各自发布 |
| R5e | `relocation.py` 抽移动和提交；`reassociation.py` 抽候选与消费；`recovery.py` 抽任务恢复。分别提交评审，保留统一状态机 | 在各持久阶段重建服务对象重试，数据库行、文件、原 UUID、审计与请求重放一致 |
| R5f | 最后提取 `access.py` 与 `lifecycle.py` 的所有者项目查询、创建、默认、归档、恢复 | Agent 的 `_visible` 仍在专用授权路径，禁止复用人类所有者查询替代 Agent 授权 |

共享依赖显式传递 session factory、部署根、引擎、协调对象和必要的窄接口。不要给每个子服务新建一个 ProjectService、锁字典或默认运行时。可让协调器只管理锁和作用域，由上层用例组合「校验、文件操作、提交、发布」。遇到循环依赖，提炼公共类型或最小回调，避免子模块反向导入公共入口取全局服务。借用调用方事务的函数不自行 commit。

### 7.2 逐条保持的并发和恢复语义

- 基线需要多层锁的迁移与重新关联按 `coordinate → Workspace 锁 → 项目门 → 维护作用域` 进入，按相反顺序退出。只在原先需要的路径获取对应锁。普通本地读取不能新增整个实例锁。共享协调允许**同一个 asyncio Task**嵌套，项目门不可递归申请，多项目按去重后的稳定顺序获取。
- 人类读写在项目门内复查项目状态和根。Agent 写入持有 Workspace 锁，门内再次按动作查授权。撤销提交后新请求重新查库，已授权的在途读取按原契约完成。不要在持有项目门时反向等待 Workspace 锁。
- `publication_scope` 的临时放行仅覆盖已复验的当前迁移项目，异常与取消时恢复原作用域。共享发布不得代替其他 Workspace 完成迁移。启动时暂缓不安全的引擎发布，但保留管理、登录和恢复入口。
- 保持 `prepared → directory_moved → committed → completed` 的落盘点。未提交仅在原目录身份和清单可证明时回滚，已提交只重试登记，不回移已提交目录。`blocked` 保留现场。不得把上游 HTTP 请求塞进原有数据库事务。
- 核验 `(workspace_id, request_id)` 幂等、`revision` 与 `permission_version` 独立、候选过期和一次消费、旧外部 UUID、无原绑定的恢复分支。重试不得重复迁移、重复消费或重复创建项目。

每小步先跑对应测试，再跑下面的组合。CI 中增加项目子模块依赖方向的 AST 守卫和正反例时复用现有递归扫描，覆盖绝对导入、相对导入、别名和函数内导入。已有测试若 patch 位置改变，确保新的位置实际被调用，测试仍验证外部行为。

```text
python -m unittest -v tests.test_architecture tests.test_engine_contract tests.test_engine_isolation tests.test_concurrency tests.test_project_relocation tests.test_config_publication tests.test_scoped_search
python -m unittest -v tests.test_app tests.test_shared_engine tests.test_index_jobs
```

## 8. R6 · 引擎升级接口化与兼容层退出

### R6a　用契约固定当前行为

先给 [installations.py](../../backend/memora/application/installations.py)、[engine_switch.py](../../backend/memora/application/engine_switch.py)、[engine_recovery.py](../../backend/memora/application/engine_recovery.py)、`engine_preflight.py`、`updates.py` 画出谁取得资源、谁写任务、谁释放、谁在重启后接管。保留现有 `Installation`、恢复元数据、指针、兼容记录、API 字段及任务阶段值。用临时数据构造上一版可读取的中断快照，在新实现下恢复，禁止引入第二套任务记录。

新 ADR 中先写明下面的职责分配，再修改 `application/ports/engine.py` 的 `KnowledgeEngine.upgrades: object | None`。建议定义 `EngineUpgradePort | None` 并将较大的接口放到 `application/ports/upgrades.py`。以下是契约草案，实际命名可跟随现有类型。

| 所有者 | 保留或提供的行为 | 不应承担 |
|---|---|---|
| InstallationService | 管理 202 任务、幂等、快照落盘、后台任务、重启入口与状态投影 | BM 包布局、CLI 和进程表 |
| 应用层切换用例 | 按阶段编排，判断已验证与跨版本、决定切换/恢复/维护阻断 | 自行解析 BM 内部表、原生配置和具体运行时 |
| EngineUpgradePort | 获取活动环境描述、安装候选、预检确切候选、弃用候选、激活、验证当前或恢复后的引擎 | 用户授权、平台 ORM 事务、公开任务响应 |
| 恢复用例与存储适配器 | 平台编排项目文件与映射恢复，适配器处理引擎配置、指针和库的备份、验证、恢复 | 将平台 Project 所有权下放给 BM |
| 运行时协调接口 | 安装认领/释放、执行作用域、操作员作用域、维护进退、平台更新互斥，与索引复用同一运行时 | 为每个端口单独分配锁或进程表 |

候选引用至少带 environment_id 和 version，兼容结果带 record_id、verified、cross_version 和可公开错误码。恢复引用绑定 job_id 与恢复点标识。绝对路径、解释器、连接串和具体 SDK 对象留在内部实现。明确同步、异步、上下文管理器和取消语义，不把所有操作合成 `run(dict)`。若 `upgrades=None` 则走明确的能力不可用处理，不能静默取得另一套默认 BM。现有 BM 装配必须提供完整能力。

### R6b　按接缝迁移，避免一次改写

1. 先把 `installations.py` 和 `updates.py` 的资源认领与释放改为显式注入的协调接口。沿用 `BasicMemoryRuntime` 实例，检查 `app.py`、`api/dependencies.py`、`infrastructure/engines/factory.py` 和 `basic_memory/__init__.py` 的装配。对同一个部署根验证状态互见，对两个临时根验证互不影响。`updates.py` 只迁移互斥依赖，不改平台包升级策略。
2. 再迁移候选安装与预检。区分独立预检时由 `candidate_reservation` 持有资源和切换任务已持有执行互斥两种路径。避免再次申请同一把非重入锁。先包装旧实现并跑回归，再将 BM 专属协议移入适配器。基础设施不能反向导入应用服务以调用旧业务流程。
3. 最后迁移切换、恢复与复验。保留持久化边界和状态顺序，每一阶段只允许一条执行路径。若内部适配器需要读取平台映射，通过应用层准备的快照和窄回调交接，隔离 SQLAlchemy 会话。恢复旧任务的兼容读取与测试先于移除旧入口。
4. 清点 `memora.manager` 的所有调用，包括 `tests/legacy_engine.py`、live 测试、CLI、worker 和兼容入口。逐个迁移旧 patch 到实际注入对象。无依赖后再移除 `manager.py` 的 `_inside_mock_patch`、模块类动态转发和备份栈。仍有历史入口时保留显式薄包装及删除条件，不能提前删文件。
5. 每迁走一个模块，同步缩减 `tests/test_architecture.py` 的 `APPLICATION_IMPORT_EXEMPTIONS`。基线是五个文件对受限根整体豁免和初始化仅放行 `asyncpg`。先按实际依赖收窄，再逐项删除；初始化数据库的例外独立核实。增加反例覆盖残留 `manager`、BM 具体包、旧 registry/views 和新增的直接底层引用，保留 API 零豁免。

### R6c　逐个演练失败与恢复

| 时间点 | 必须核对 |
|---|---|
| 提交、快照写入、任务调度 | 同幂等键同参数返回原任务，含 target=None。键相同参数不同或资源忙按原契约拒绝。持久化失败不启动，认领资源只释放一次 |
| `candidate_install`、`capability_verification` | 已运行引擎和本地读写保持可用；未验证、错误版本、升级缺跨版本证据均不能激活；候选清理失败不覆盖原异常 |
| `backup_verification` | 进入短维护窗口，验证配置、数据库、项目文件和平台映射。无可验证恢复点时保留原指针，正常释放未切换的维护状态。保留 PostgreSQL 拒切语义 |
| `stop_old_process`、`switch` | 停旧、再次核验恢复点与旧指针、激活本次已验 environment_id、写入任务快照。单测模拟指针已落盘但 `pointer_switched` 尚未持久化 |
| `business_verification` | 成功后退出维护；失败先停新进程，再恢复旧解释器与指针、配置、库、文件和映射，复验旧版并确认原笔记可查。复验范围分清当前实现与额外 live 断言 |
| 重启与恢复失败 | 对照磁盘指针、恢复点和任务记录。未切换且状态可证明时标中断，不重放安装。有切换可能但无法可靠恢复则保持 `maintenance_blocked`；重启后仍拒绝写入，指引不含密钥或绝对路径 |
| 并发与取消 | 安装、平台升级、重建、重启冲突时只有一个写入者；异常和取消后不遗留占用。恢复失败需持续维护阻断，不能在通用 finally 中无条件解锁 |
| 状态读取 | 管理员轮询只读、no-store，不启动引擎、不访问外网、不改变任务，普通账号无管理权限 |

```text
python -m unittest -v tests.test_engine_contract.RuntimeStateSharingTests tests.test_manager tests.test_index_jobs tests.test_updates
python -m unittest -v tests.test_installations tests.test_engine_preflight tests.test_engine_switch tests.test_architecture
python -m unittest -v tests.test_app
```

在 R3 的两个真实版本环境再跑 `tests.test_live_engine_upgrade` 和 `tests.test_relocation_live`。实测切换前后版本和原笔记检索。若运行时状态分裂、旧任务无法读取、回滚不完整、切换前后身份或映射不一致，停止该批发布，保留恢复现场，回到上一批已验证代码分析。

## 9. R7 · 发布范围、类型与文档

- 类型从实际消费端收紧。优先 `ProjectService.engine`、搜索依赖、引擎配置视图和升级结果。优先沿用已有领域对象，仍属动态 JSON 的部分在适配器入口校验，避免靠 `Any`、批量类型忽略或伪造默认值过检查。
- README 将 isolated 描述为「每个 Workspace 独立引擎进程和引擎数据库，平台与主机仍共享」。shared 描述为「平台逐项目授权，共用引擎进程和引擎库」。清楚标明传统部署与向导的不同默认值、单平台进程约束、受信主机、引擎仅回环、数据目录访问限制和备份对象。不要承诺完全隔离、多副本或 PostgreSQL 自动恢复。
- 保持前端请求走 `frontend/src/api/client.ts`。若变动任务状态，核对 `installation.ts`、`engineStatus.ts`、`updates.ts`、`state.ts` 的中止和迟到响应处理，补 Vitest 与真实浏览器记录。若未变更前端，避免顺手改页面。
- 检查 [架构说明](../功能文档/architecture.md)、架构图、运维手册与实际入口一致性。文档有用户未提交改动时先读取当前文件并做最小合并，避免覆盖。标注实际验证的版本组合与限制。新增可自动判断的边界必须有检查和违规反例。

### 最终放行表

| 项目 | 放行依据 | 不能放行或须限制声明的情况 |
|---|---|---|
| 离线质量 | 当前提交两平台门禁、定向回归、`git diff --check`，失败均已处置 | 仍有新增失败、环境跳过覆盖核心路径却没有补验证据 |
| 数据归属与授权 | 双用户、双 Agent、同路径、共享撤权、归档、迁移中断、外部替换及恢复均验证 | 错项目内容、未决目录被接管、旧任务不兼容 |
| 真实引擎 | 按 R3 逐项记录 OS × BM 版本 × 模式 × 数据库 × 功能 | 仅有 FakeEngine、同版本演练或历史提交结果 |
| 可恢复性 | 切换前、指针写入后、复验失败和恢复失败都有证据 | 不能确认恢复一致性或维护状态未保留 |
| 性能 | 同机前后对照、锁等待、扫描次数、测试规模和取样方法齐全 | 不达目标则明确保留原实现或记录剩余成本，不发布未经证明的加速数字 |

**代码回退和数据恢复分开处理。** 每批保留可独立评审的差异，未通过时只撤回本批自己的实现改动，保留新增回归测试和用户工作。已有持久化任务或引擎切换发生时，先按既有恢复点、任务状态和运维手册处置，不能用切换 Git 版本代替数据恢复。不要自动删除未知目录、恢复点或重新创建缺失目录。

## 10. 每批交接模板

复制到执行记录末尾或独立交接文件。保留失败和跳过，明确新证据覆盖了哪些历史结论。不要把计划表直接改成通过。

```text
批次 / 日期 / 基线 HEAD / 验证 HEAD（未提交时写工作树差异范围）
实际状态    已完成 | 部分完成 | 阻断
环境        OS、文件系统、Python、Node、pnpm、BM 源和目标、模式、数据库
复现        测试全名、原失败、首次有效异常、与基线差异
实现        文件及函数、调用链变化、未改变的契约、需要维护者确认的设计选择
验证        每条命令、退出码、实际通过 / 失败 / 报错 / 跳过及原因
真实集成    实际运行的组合、使用替身的边界、业务结果、未验证组合
数据核验    合成标记、ID / 修订号 / 目录身份 / 映射 / 恢复阶段的前后关系
性能        数据规模、样本数、基线与候选结果、锁等待、扫描次数（如适用）
风险与回退  剩余问题、上一个稳定批次、是否需数据恢复、停止条件
下一步      唯一建议执行的子批次、依赖、第一条复现或验证命令
```

## 11. R0–R2 执行交接记录（2026-12-26）

### R0 · 可复现基线

| 字段 | 记录 |
| --- | --- |
| 批次 / 日期 / 基线 HEAD / 验证 HEAD | R0 / 2026-12-26 / f18ea0c / f18ea0c（未提交工作树：R0 阶段源码未改，保留原有 `docs/功能文档/architecture.md`、`architecture-overview.html`、`backend-architecture.html` 未提交改动；R1/R2 改动见下） |
| 实际状态 | 已完成 |
| 环境 | Windows 10 企业版 LTSC 10.0.19044、NTFS、临时数据目录与临时 SQLite（`sqlite+aiosqlite`）、Python 3.13.12（项目 `.venv`）、Node v24.22.3、pnpm 12.30.1；本机未设置 `MEMORA_*`/`BMP_*` 变量；BM 源/目标版本未安装（真实集成未验证）；平台模式/业务引擎未启动 |
| 复现 | `tests.test_project_relocation.InterruptionRecoveryTests.test_normal_project_rename_succeeds_while_another_is_blocked` 与 `test_registration_failure_after_commit_stays_retryable`：在 `patch.object(self.service, "_runtime_ensure", …)` 抛出 `AttributeError: ProjectService object has no attribute '_runtime_ensure'`（首个有效异常，分别约第 840、1185 行）；`tests.test_engine_preflight.SandboxCopyTests.test_copy_rewrites_every_reference_and_keeps_the_source`：原断言在配置 JSON 文本中找不到 `str(target_root)`，原因为 Windows 分隔符在 JSON 文本中转义；按 4.1 改为解码比较后复现 `copied["projects"]["main"]["path"]` 仍为源目录而非候选目录。与基线统计一致：197 项中 1 failure、2 errors、5 skipped。 |
| 实现 | R0 未修改产品源码或测试源码；仅使用仓库外临时 `run_offline.py` 隔离临时数据目录、临时 SQLite 与随机签名密钥，未借用 `platform-data`、`.env`、备份目录或业务数据库。 |
| 验证 | `git status --short` 与 `git rev-parse --short HEAD`：f18ea0c；第一组 7 个定向模块（architecture、engine_contract、engine_isolation、scoped_search、engine_switch、project_relocation、engine_preflight）：197 项，189 通过、1 失败、2 报错、5 跳过，退出码 1（5 跳过均为 Windows 符号链接能力/权限限制）；第二组（concurrency、config_publication、storage_layout、fresh_storage）：53 项，52 通过、1 跳过，退出码 0（跳过为文件符号链接不可创建）；`tests.test_app`：48 项，47 通过、1 跳过，退出码 0（跳过为未设置 `MEMORA_TEST_RUNTIME_ROOT` 的 live 搜索）；`git diff --check` 退出码 0。未到达的全量入口未记为通过。 |
| 真实集成 | 未运行真实 BM/浏览器/PostgreSQL；只使用临时 SQLite 与测试替身/桩。BM 源版本和目标版本、跨版本切换、失败恢复均未验证。 |
| 数据核验 | 所有测试根目录由 `TemporaryDirectory` 创建，临时平台库位于该目录；R0 未改写仓库数据、现有部署目录或数据库。 |
| 性能 | 不适用（R0 仅建基线）。 |
| 风险与回退 | R0 仅记录，不改代码；若基线已变化需重新按函数名确认问题存在。已知红灯作为 R1/R2 输入保留，未关闭或跳过。 |
| 下一步 | R1：先复现两个迁移测试的 `patch.object` 失败，再只更新测试注入位置并补充持久状态断言。 |

### R1 · 恢复迁移回归测试

| 字段 | 记录 |
| --- | --- |
| 批次 / 日期 / 基线 HEAD / 验证 HEAD | R1 / 2026-12-26 / f18ea0c / 工作树差异范围：`tests/test_project_relocation.py` |
| 实际状态 | 已完成 |
| 环境 | 同 R0：Windows 10 LTSC、NTFS、Python 3.13.12（`.venv`）、临时数据目录与临时 SQLite；未设置 `MEMORA_*`/`BMP_*`。 |
| 复现 | 基线两个用例在约第 840、1185 行 `patch.object(self.service, "_runtime_ensure", …)` 抛出 `AttributeError`；调用链确认 `RelocationBase.asyncSetUp` 通过 `compat_engine(self.root, self.runtime)` 注入测试运行时，生产 `ProjectService._ensure_runtime` 调用 `self.engine.runtime.ensure_ready(scope)`，`tests/legacy_engine.py` 的 `_CompatRuntime.ensure_ready` 才持有 `_runtime_ensure` 回调并转换返回类型。 |
| 实现 | 仅修改 `tests/test_project_relocation.py`：将两处 `patch.object(self.service, "_runtime_ensure", …)` 改为 `patch.object(self.service.engine.runtime, "_runtime_ensure", …)`；保留原 AsyncMock 返回字典与原有业务断言，未加 `create=True`、未恢复生产旧字段、未跳过断言。对照持久状态补充断言：第一项补充成功后 `memory_project_id == "external-b"` 且 `sync_pending` 为 False；第二项补充重试完成后 `memory_project_id == "external-new"`、`sync_pending` 为 False 且目标目录名项目仅 1 份。 |
| 验证 | 失败先行后：两个目标用例（`InterruptionRecoveryTests.test_normal_project_rename_succeeds_while_another_is_blocked`、`test_registration_failure_after_commit_stays_retryable`）2 项通过，退出码 0；`tests.test_project_relocation tests.test_engine_contract tests.test_concurrency` 共 129 项，128 通过、1 跳过，退出码 0（跳过为 Windows 不支持创建符号链接）；R2 的独立失败在 R1 验证时继续保留、未掩盖。 |
| 真实集成 | 未运行真实 BM；使用既有 `tests/legacy_engine.py` 测试适配器与临时目录/数据库。未以 Fake/mock 替代真实集成验收。 |
| 数据核验 | 断言覆盖正常项目改名并发布、另一项目保持 `blocked`；提交后登记失败重试仍用原请求号完成、最终单项目与正确外部绑定、`sync_pending` 清空；未发现重复项目或重复迁移。 |
| 性能 | 不适用。 |
| 风险与回退 | 仅测试变更，无产品代码行为变化；若后续发现断言与实际契约不符，按调用链核实后再补，不删除真实业务断言。 |
| 下一步 | R2：先按 4.1 改配置断言并复现候选副本配置未改写，再实现受管配置的解码字段级迁移与独立校验。 |

### R2 · 修正 Windows 候选沙箱的引用处理

| 字段 | 记录 |
| --- | --- |
| 批次 / 日期 / 基线 HEAD / 验证 HEAD | R2 / 2026-12-26 / f18ea0c / 工作树差异范围：`backend/memora/infrastructure/runtime/preflight.py`、`backend/memora/application/engine_preflight.py`、`tests/test_engine_preflight.py`（另见 R1 文件） |
| 实际状态 | 已完成（离线范围；真实 BM 跨版本副本验证仍属 R3 未验证项） |
| 环境 | 同 R0：Windows 10 LTSC、NTFS、Python 3.13.12（`.venv`）、Node v24.22.3、pnpm 12.30.1、临时数据目录与临时 SQLite；未设置 `MEMORA_*`/`BMP_*`；无真实 BM 1.0.0/1.1.0 环境。 |
| 复现 | 按 4.1 将 `SandboxCopyTests` 配置断言改为解码比较完整字段后复现：`copied["projects"]["main"]["path"]` 仍为 `str(source_root)` 而非 `str(target_root)`，`AssertionError` 退出码 1；原因确认 `_rewrite_text_file` 对 JSON 文本做原始字符串替换，无法匹配被 `json.dumps` 转义的 Windows 分隔符，且 `assert_no_references` 字节扫描同样找不到转义后的旧路径。 |
| 实现 | `backend/memora/infrastructure/runtime/preflight.py`：新增受管配置识别与解码字段级迁移 `_is_managed_config_file` / `_discover_managed_config_files` / `_rewrite_managed_config`，支持 `projects` 与 `memora_isolated_projects` 中字符串路径及 `{"path": ...}` 两种形式，字段级处理项目路径、`semantic_embedding_cache_dir`、`database_url`、`semantic_embedding_api_base`、`reranker_api_base`，保留数字、布尔、列表、项目名、默认项目关系与未知字段；路径引用按目录边界前缀选择完整引用，URL/主机端口/库名引用单次最长匹配，避免相似目录误改与重复替换；`rewrite_sandbox_references` 接受来自候选计划的显式 `config_paths`（未提供时仅识别已知沙箱布局中的 `config.json`，不把项目笔记或任意 JSON 当引擎配置），受管配置损坏/形状异常/写入失败抛既有 `PreflightIsolationError` 且清理同目录临时文件，未回退为文本改写；`_rewrite_text_file` 与 `_rewrite_sqlite` 改为单次边界感知替换（SQLite 按 rowid 逐行处理文本列，保留非文本值，无法按 rowid 寻址时保留原 SQL 分支）；新增 `assert_config_no_references` 对解码配置递归检查旧引用，`assert_no_references` 增加可选排除受管配置路径。`backend/memora/application/engine_preflight.py`：新增 `_candidate_config_paths` 从源计划存储对象推导候选配置路径并传入改写；`_verify_config_data` 增加候选 fixture URL/端口、缓存目录与可选 reranker URL 核对；`_verify_candidate_isolation` 对候选配置重新解码并执行引用检查，普通文件字节检查排除受管配置后继续执行。未改数据库结构、已发布迁移、第三方 BM 源码、外部 API 契约、指针/环境选择/安装任务阶段或兼容记录格式。受管结构化配置盘点范围：当前仓库中每个引擎存储对象仅 `storage.config_file`（`config.json`），其他笔记/附件按普通文本或二进制处理，SQLite 按专用分支处理；未识别到其他 BM 结构化配置文件。 |
| 验证 | 目标类：`tests.test_engine_preflight.SandboxCopyTests tests.test_engine_preflight.SandboxConfigurationTests` 共 18 项，17 通过、1 跳过，退出码 0（跳过为 Windows 链接创建权限）；R2 计划组合：`tests.test_engine_preflight tests.test_engine_switch tests.test_installations tests.test_architecture` 共 91 项，87 通过、4 跳过，退出码 0（4 项均为 Windows 链接权限限制）；最终仓库门禁：`.venv\Scripts\python.exe scripts/check.py` 退出码 0：前端 lint / format:check / Vitest（11 文件 66 测试）/ build 通过，Ruff check 与 format --check 通过，unittest discover 共 425 项，395 通过、30 跳过（跳过为历史 live/PostgreSQL/链接权限/环境 opt-in 项）；`git diff --check` 退出码 0。 |
| 真实集成 | 未运行真实 BM（无 BM 1.0.0/1.1.0 临时运行时或引擎源环境；`MEMORA_TEST_RUNTIME_ROOT`、`MEMORA_TEST_ENGINE_SOURCE_ROOT` 未提供）；未运行真实浏览器/PostgreSQL。当前证据全部为临时目录/临时 SQLite 上的离线与桩测试；真实 BM 产生的配置形态、跨版本复制改写与完整切换需在 R3 复核。 |
| 数据核验 | 新增离线回归覆盖：固定 Windows 风格合成路径（中文、空格、多项目、两种项目值格式、相似目录名、未知字段/数值/布尔/列表）在任意宿主 OS 解码后逐项等于预期且不误改相似目录；源清单在复制/改写后保持不变；共享模式 `main` 仍为空、两个用户同名项目映射到各自根、项目数不变；Markdown 与 SQLite 中路径/端口迁移且正文和其他值不变；未变化配置与文本保持原字节；损坏 JSON、未迁移配置验证反例、预期 URL/端口/缓存目录校验、临时写失败、候选创建失败清理候选目录并保持指针与兼容记录不存在；二进制残留、链接、占用目录既有拒绝测试保留。 |
| 性能 | 不适用（R2 未做 R4 目录扫描性能优化，也未宣称性能数字）。 |
| 风险与回退 | 剩余风险：① 真实 BM 1.0.0/1.1.0 实际 `config.json` 形态及其他结构化文件未实测，若发现预期外形态需按 4.2.5 留脱敏字段结构并补 fixture 后再扩展；② 解码配置校验对未知字段中的旧引用采取失败安全策略，真实预检若遇到未知字段旧值将阻断候选，需根据真实字段语义决定迁移或保留说明；③ Windows 链接用例因权限跳过，Linux/符号链接组合未在本机复跑；④ 工作区原有 `docs/功能文档/architecture.md`、`architecture-overview.html`、`backend-architecture.html` 未提交改动及后续出现的未跟踪文档保留未动。回退方式：本批仅涉及上述四个源码/测试文件，可独立撤回 R2 改动并保留新增回归测试；无数据恢复动作（未改持久化数据、数据库结构或指针）。 |
| 下一步 | R3：依赖 R1、R2 已满足；先检查 `.github/workflows/quality.yml` 现有必需检查名称，再按第 5.1 节保留 `quality-gate` 并新增独立 `windows-latest` 作业（相同 Python 3.13 / Node 24 / pnpm 11.25.0 与 `python scripts/check.py --install`），然后按第 5.2 节在独立临时运行时上补真实 BM 跨版本证据；本地第一条复核命令建议先运行 `python scripts/check.py`（独立虚拟环境）再进入 R3 的离线/真实矩阵。 |

## 12. R2.1 补修交接记录（2026-12-26）

| 字段 | 记录 |
| --- | --- |
| 批次 / 日期 / 基线 HEAD / 验证 HEAD | R2.1 / 2026-12-26 / f18ea0c / 未提交工作树：`backend/memora/infrastructure/runtime/preflight.py`、`backend/memora/application/engine_preflight.py`、`tests/test_engine_preflight.py`（保留 R0–R2 全部改动及原有无关文档改动） |
| 实际状态 | 已完成（离线 R2.1 四项补修；真实 BM 集成仍未执行） |
| 环境 | Windows 10 企业版 LTSC 10.0.19044、NTFS、Python 3.13.12（项目 `.venv`）、Node v24.22.3、pnpm 12.30.1、临时数据目录与临时 SQLite；未设置 `MEMORA_*`/`BMP_*`；无真实 BM 1.0.0/1.1.0 运行时、无浏览器、无 PostgreSQL。工作区未发现复审方提供的 `R0-R2-review.md` 与 `review_r2.py`，因此未直接运行该外部脚本；按四项描述在仓库正式测试中独立复现并补齐等价回归，未修改任何外部复审脚本（脚本不存在于当前工作区）。 |
| 复现 | 独立脚本在临时目录确认四项旧行为：① 旧 `assert_no_references` 原始子串扫描会把 `source-copy` 或 `127.0.0.1:43210`（含旧端口前缀 `127.0.0.1:4321`）误判为残留（`finding1_old_raw_scan_false_positive=True`）；② 旧 SQLite WITHOUT ROWID 分支串联 `replace` 将旧 URL 迁移成 `http://127.0.0.1:432100/v1`（`finding2_old_sqlite_without_rowid_value`）；③ Windows 上旧 `write_text` 将 CRLF 改写为 `b'line1\r\r\nline2\r\r\n'`（`finding3_old_write_text_crlf_bytes`）；④ 旧校验在 `reranker_enabled=True` 但缺失 `reranker_api_base` 等字段时仍接受（`finding4_old_reranker_missing_base_accepted=True`）。新增正式回归用例覆盖同样场景，修复后全部通过。 |
| 实现 | `preflight.py`：① 新增 `_file_contains_reference` / `_sqlite_contains_reference` / `_bytes_contain_any`；`assert_no_references` 对 UTF-8 文本与 SQLite（schema、text 列、BLOB）采用与改写一致的边界匹配语义，非 UTF-8 二进制继续保留严格字节子串残留检查；② `_rewrite_sqlite` 统一普通表与 WITHOUT ROWID 表：普通表按 `_rowid_`，无 rowid 时按 `PRAGMA table_info` 的 PK 列逐行定位，所有文本列统一走 `_rewrite_reference_text` 单次边界替换，仅无 rowid 且无 PK 的虚拟表保留原 SQL 回退；③ `_rewrite_text_file` 改用 `write_bytes(changed.encode("utf-8"))`，避免 Windows 行结束符转换，保持 Markdown 原始 LF/CRLF/混合换行字节。`engine_preflight.py`：`_verify_config_data` 校验 `reranker_enabled` 必须为布尔；启用时要求 `reranker_provider`、`reranker_model`、`reranker_api_key` 非空，`reranker_api_base` 等于候选 fixture URL，`reranker_timeout` 为正数，`reranker_candidates` 为正整数；未启用时保留已有可选 `reranker_api_base` 不一致检查。未删除原有二进制残留、配置隔离、失败恢复检查，未改数据库结构/已发布迁移/第三方 BM 源码/外部 API 契约。 |
| 验证 | 正式新增回归：`SandboxCopyTests` 新增/加强 `test_markdown_and_sqlite_rewrite_paths_and_ports`（加入相似目录 SQLite 值与 `assert_no_references`）、`test_residual_check_uses_the_same_boundary_semantics_as_rewrite`、`test_sqlite_without_rowid_matches_regular_table_rewrite`、`test_markdown_rewrite_preserves_original_newline_bytes`；`SandboxConfigurationTests` 新增 `test_reranker_enabled_requires_complete_fixture_configuration`。目标类 `tests.test_engine_preflight.SandboxCopyTests tests.test_engine_preflight.SandboxConfigurationTests`：共 22 项，21 通过、1 跳过，退出码 0（Windows 链接权限）；R2 组合 `tests.test_engine_preflight tests.test_engine_switch tests.test_installations tests.test_architecture`：共 95 项，91 通过、4 跳过，退出码 0（4 项均为 Windows 链接权限）；仓库门禁 `.venv\Scripts\python.exe scripts/check.py` 退出码 0：前端 lint / format:check / Vitest（11 文件 66 测试）/ build 通过，Ruff check 与 format --check 通过，unittest discover 共 429 项，399 通过、30 跳过；`git diff --check` 退出码 0。 |
| 真实集成 | 未运行真实 Basic Memory、真实浏览器或 PostgreSQL；本轮全部证据为临时目录/临时 SQLite 上的离线与桩测试。真实 BM 1.0.0/1.1.0 配置形态、跨版本复制改写与完整切换仍属 R3 未验证项，未以离线结果替代真实集成结论。 |
| 数据核验 | 新增/加强断言覆盖：相似目录与新端口不误报残留、未迁移精确旧引用仍被拒绝、二进制残留仍被拒绝、SQLite 普通表与 WITHOUT ROWID 表语义一致（路径、相似目录、URL/端口、非文本值、未变化内容）、Windows CRLF 与混合换行原始字节保持、Reranker 启用时必需字段缺失/空值/错误 URL/非法类型均阻断候选配置校验；所有测试使用临时目录与临时数据库，未操作现有部署或用户数据。 |
| 性能 | 不适用；本轮未做 R4 扫描性能优化，未声称性能数字。 |
| 风险与回退 | ① 工作区缺少外部 `R0-R2-review.md` / `review_r2.py`，故未直接执行其五项脚本，需复审方在目标环境运行确认；② 真实 BM 产生配置形态仍未实测，Reranker 启用时新增的 timeout/candidates 校验若与真实 BM 持久化配置不符需按实测调整；③ `assert_no_references` 为语义校验会整文件读入候选沙箱文件（仅预检临时沙箱，非业务大目录）；④ Windows 链接权限跳过项与历史 live/PostgreSQL opt-in 跳过项保持如实记录。回退：仅撤回 R2.1 在 `preflight.py`、`engine_preflight.py`、`tests/test_engine_preflight.py` 的本轮补修即可，保留既有 R0–R2 证据与新增回归；无数据恢复动作。 |
| 下一步 | R3：依赖 R1、R2、R2.1（复审通过后）满足；先核对 `.github/workflows/quality.yml` 与真实 BM 运行条件，再按第 5.1/5.2 节补两平台离线门禁与真实 BM 矩阵证据；第一条复核命令建议在独立虚拟环境运行 `python scripts/check.py`，并在有 `review_r2.py` 的环境运行该独立回归脚本。 |

## 13. R2 扩展复审补修与 R3 进展交接记录（2026-12-26）

| 字段 | 记录 |
| --- | --- |
| 批次 / 日期 / 基线 HEAD / 验证 HEAD | R2.2（R2 扩展复审 A/B/C 补修）及 R3 部分进展 / 2026-12-26 / f18ea0c / 未提交工作树：`backend/memora/infrastructure/runtime/preflight.py`、`backend/memora/application/engine_preflight.py`、`tests/test_app.py`、`tests/test_engine_preflight.py`、`tests/test_project_relocation.py`、`.github/workflows/quality.yml`（保留此前 R0–R2.1 改动及原有无关文档改动） |
| 实际状态 | R2 扩展复审 A/B/C 已完成并验证；R3 已完成 Windows CI 作业配置与 Windows 真实 BM 1.0.0→1.1.0 跨版本/运行时部分验收，Linux 远端 CI、实时目录重新关联两项失败排查、PostgreSQL、向量/浏览器等仍部分或未验证（见下）。 |
| 环境 | Windows 10 企业版 LTSC 10.0.19044、NTFS、Python 3.13.12（项目 `.venv`）、Node v24.22.3、pnpm 12.30.1（本地实际版本；CI 配置保持 11.25.0）；临时 SQLite；真实集成使用 `%TEMP%\memora-r3-real` 下独立临时 venv：`basic-memory==1.1.0` 候选运行环境与 `basic-memory==1.0.0` 源环境，全部测试数据根/数据库为临时目录与临时 SQLite，未使用现有部署目录或用户数据。 |
| 复现 | 修复前运行外部 `review_r0_r3.py`：8 项中 3 项失败（`test_declared_rowid_name_preserves_both_records` 两行都变成 beta；`test_path_only_update_does_not_invoke_title_trigger` 标题历史 1 条；`test_planned_reranker_cannot_disappear_from_copy` 缺失整组 reranker 配置仍通过）。独立运行 `tests.test_app.PrivateAgentTests.test_live_indexed_search`（无临时 BM）：业务用例跳过但 `tearDownModule` 报 `PermissionError [WinError 32] platform.db`，退出码 1。真实 BM 首次运行暴露 R3 集成问题：预检 `_SERVER`/`_WORKER` 指向仅导入 `memora` 的兼容薄壳，在只安装 Basic Memory 的临时 venv 中源引擎启动退出（`invalid literal for int() b''`）且 reindex 失败。 |
| 实现 | `preflight.py`：`_rewrite_sqlite` 改为基于实际声明列与 schema 选择可靠行键：优先选择未被声明列遮蔽的隐式 `rowid`/`_rowid_`/`oid`，普通表别名全被遮蔽时回退主键列，WITHOUT ROWID 使用主键列；无可靠行键或检测到重复键时明确抛出 `PreflightIsolationError`；UPDATE 仅包含实际发生变化的文本列，保留未变化列（包括 title 触发器不触发）、NULL、BLOB、非文本值和原有事务/checkpoint/VACUUM。`engine_preflight.py`：`_verify_config_data` 接收可选 `FeatureProfile`，先比较计划开关与持久化 `reranker_enabled`（缺失或 null 视为关闭；启用时缺失/为 false 与计划冲突拒绝），再校验启用时必需字段；`_verify_candidate_isolation` 与 `_check_config` 传入 `self._profile`；修复真实 BM 预检入口 `_SERVER` 与 `_WORKER` 指向 `infrastructure/engines/basic_memory/` 内部可独立运行脚本而不是导入 `memora` 的顶层兼容壳。`tests/test_app.py`：`tearDownModule` 在删除临时目录前显式 `dispose()` 平台异步 SQLAlchemy 连接池，不吞掉处置异常。`tests/test_engine_preflight.py`：新增声明 `_rowid_` 列多行保真、按列 UPDATE 触发器、复合主键/无可靠行键拒绝、Reranker 计划与持久化开关一致性等正式回归。`.github/workflows/quality.yml`：保留原 `quality`/`quality-gate` Ubuntu 作业与名称，新增独立 `windows-latest` 作业 `quality-gate-windows`（Python 3.13、Node 24、pnpm 11.25.0、超时 30 分钟、执行 `python scripts/check.py --install`，不忽略失败）。`tests/test_project_relocation.py`：替换候选测试写入不同正文，避免 Linux 文件系统复用被删目录 inode 时测试夹具与替换后内容不可区分；保留 `ProjectRenameBlocked`、revision=0、候选未消费的原业务断言，待 Linux 实机复验。未修改数据库结构、已发布迁移、第三方 BM 源码或外部 API 契约。 |
| 验证 | 外部 `review_r0_r3.py`：8 项全部通过（OK，约 10 秒）。R2 扩展定向：`SandboxCopyTests SandboxConfigurationTests` 共 26 项，25 通过、1 跳过（Windows 链接权限）；R2 组合 `test_engine_preflight test_engine_switch test_installations test_architecture` 共 99 项，95 通过、4 跳过；`ReassociationTests.test_replaced_candidate_after_selection_is_rejected` 1 项通过。`tests.test_app.PrivateAgentTests.test_live_indexed_search` 单独执行：1 项跳过、0 报错、退出码 0。最终 `scripts/check.py` 退出码 0：前端 lint/format/Vitest（11 文件 66 测试）/build、Ruff check/format 通过，unittest discover 共 433 项、403 通过、30 跳过；`git diff --check` 退出码 0（Git 提示 quality.yml 未来检出换行符转换，不影响 diff 检查）。 |
| 真实集成 | **已验证（Windows × SQLite × 真实 BM，临时 venv 与临时数据）**：`tests.test_live_runtime` 2 项通过（BM 1.1.0，真实 API/项目映射/预览）；`tests.test_live_engine_upgrade` 6 项全部通过（约 1393 秒，BM 1.0.0→1.1.0，isolated 与 shared 的跨版本预检、受控切换成功、业务复验失败自动回滚；故障注入仅在业务复验阶段）。**未验证/未通过**：`tests.test_relocation_live` 6 项中 4 项通过（isolated/shared online move、shared dual reassociation、blocked project 不阻塞其他），2 项报错（`test_isolated_dual_reassociation`、`test_shared_dual_reassociation_background_first`）：45 秒内 `ownership evidence did not settle`，需结合真实引擎索引检查点继续定位；`test_shared_engine.SharedEngineTests.test_live_shared_search`、`test_app.PrivateAgentTests.test_live_indexed_search`、`test_vector_engine`、真实浏览器、PostgreSQL 迁移/初始化未运行（无 PostgreSQL 服务或未启用相应 opt-in）；Linux 本地与 GitHub Actions 远端新岗位尚未实际运行，`.github/workflows/quality.yml` 仅做本地 YAML 解析校验。不可将离线脚本或同平台单版本结果替代上述未验证组合。 |
| 数据核验 | 合成 SQLite 回归断言每行 `_rowid_` 声明列、label、路径、BLOB、NULL 在迁移前后逐行一致；仅变化列进入 SET，触发器历史保持 0；复合主键与 WITHOUT ROWID 对照一致；无可靠键表拒绝且不修改数据库字节；真实 BM 测试使用临时平台库、临时工作区、临时 BM 引擎库与独立临时运行时/源环境，未操作现有部署；真实跨版本测试核验源清单、版本差、切换/回滚后状态与能力记录（由测试断言执行）。 |
| 性能 | 不适用（R2.2/R3 未做 R4 扫描性能优化，不宣称性能数字）。 |
| 风险与回退 | ① 真实目录重新关联 2 项在 Windows/BM 1.1.0 临时环境中 `ownership evidence did not settle` 未解决，需确认是索引检查点/模型缓存等待还是真实缺陷，不能据此宣称 R3 完成；② Linux 上 `test_replaced_candidate_after_selection_is_rejected` 的夹具改动尚未在 Linux 实机复验；③ 远端 GitHub Actions 新 Windows 作业尚未产生运行日志；④ PostgreSQL、向量模型、真实浏览器、跨模式全矩阵未验证；⑤ 真实 BM 预检入口路径修复属于 R3 实测发现的最小修复，未改变升级状态机。回退：按文件撤回 R2.2/R3 改动，保留新增回归与已有 R0–R2.1 证据；无数据恢复动作（无 schema/迁移/持久格式变化）。 |
| 下一步 | 继续 R3：先将当前版本在目标 Linux 环境与 GitHub Actions 跑通双平台门禁，再定位 `test_isolated_dual_reassociation` / `test_shared_dual_reassociation_background_first` 的真实引擎证据超时（检查索引阶段与 FastEmbed 缓存/等待窗口，不弱化断言），最后按第 5.2/5.3 节补齐剩余真实 BM、PostgreSQL、向量与浏览器格子；在此之前不宣称 R3 完成。 |

## 14. R2.3 复审 P1/P2 小范围补修交接记录（2026-12-27）

| 字段 | 记录 |
| --- | --- |
| 批次 / 日期 / 基线 HEAD / 验证 HEAD | R2.3（复审新增 P1 目录身份独立覆盖、P2 SQLite 兼容性修正）/ 2026-12-27 / f18ea0c / 未提交工作树：`backend/memora/infrastructure/runtime/preflight.py`、`tests/test_engine_preflight.py`、`tests/test_project_relocation.py`（保留此前 R0–R2.2 及 R3 工作树改动；未改数据库结构、已发布迁移、第三方 BM 或外部 API 契约） |
| 实际状态 | 已完成；复审建议的小范围补修已落地并通过外部复核脚本；R3 仍按第 13 节列为部分完成，整体不结项。 |
| 环境 | Windows 10 企业版 LTSC 10.0.19044、NTFS、Python 3.13.12（项目 `.venv`）、临时目录与临时 SQLite；真实 BM 复验使用 `%TEMP%\memora-r3-real` 下临时 BM 1.0.0 源环境与 1.1.0 候选环境，临时数据根与临时数据库；未运行 PostgreSQL、真实浏览器或 Linux 本机环境。 |
| 复现 | 修复前原样运行 `review_r22_extra.py`：退出码 1，Ran 5 tests，3 类失败——目录 3 项通过；`test_nullable_fallback_key_must_update_or_explicitly_refuse` 失败（NULL 回退键未被更新也未拒绝）；`test_sqlite_without_rowid_options` 的 `WITHOUT ROWID, STRICT` 与 `WITHOUT  ROWID` 两个子例报错（误选 `rowid` 导致 `no such column: rowid`）。与复审报告一致。 |
| 实现 | `preflight.py`：① `_sqlite_without_rowid` 优先使用 `PRAGMA table_list` 的 `wr` 属性（按 main schema 与表名匹配）判断实际表属性，旧 SQLite 无该元数据时解析建表语句闭括号后的选项 token，兼容选项顺序与多空格；② `_sqlite_table_key` 使用该判断结果，保留声明列遮蔽隐式别名与主键顺序逻辑；③ 回退到声明主键时，在当前表第一条 UPDATE 前拒绝本表键值含 NULL 的行，并保留重复键检查；④ 每次 UPDATE 校验 `cursor.rowcount == 1`，异常在事务提交前抛出并由关闭连接回滚本库未提交修改，避免部分变更。需注意：`_rewrite_sqlite` 逐表检查、逐表更新、单库最后统一提交；后表失败时前面已执行语句随关闭连接回滚。`rewrite_sandbox_references` 逐数据库调用，不是跨数据库/跨配置文件原子提交；候选副本构造失败由上层清理整份临时沙箱。`tests/test_engine_preflight.py`：新增四种 `WITHOUT ROWID` 选项写法、单列/复合主键 NULL 回退键拒绝且较早表无部分变更、普通非空回退键正常更新等正式回归。`tests/test_project_relocation.py`：在 `ReassociationTests` 新增 `test_replaced_candidate_identity_only_is_rejected`（保留旧目录后 `copytree` 重建，先断言文件清单相同且根身份不同，再断言拒绝及修订号/目录名/旧路径/候选未消费等原状态断言）与 `test_replaced_candidate_content_only_is_rejected`（先断言根身份相同且文件清单不同，再断言同样业务状态）；原替换用例保留。 |
| 验证 | 外部脚本 `review_r22_extra.py`：Ran 5 tests，OK（约 4.5 秒）；上轮 `review_r0_r3.py`：Ran 8 tests，OK（约 9.8 秒）；`SandboxCopyTests` + `SandboxConfigurationTests`：29 项，28 通过、1 跳过（Windows 链接权限）；3 项目录替换回归全部通过（identity-only/content-only/original）；最终 `scripts/check.py` 退出码 0：前端 lint/format/Vitest（11 文件 66 测试）/build、Ruff check/format 通过，unittest discover 共 438 项、408 通过、30 跳过；`git diff --check` 退出码 0（仅 Git 提示 quality.yml 未来换行符转换）。 |
| 真实集成 | 第 14 节仅记录本机 R2.3 复验：为确认 SQLite 改写变动未破坏真实预检，复跑真实 BM 1.0.0→1.1.0（临时运行时/临时数据）：`tests.test_live_runtime` 2 项通过 + `tests.test_live_engine_upgrade.LiveEnginePreflightTests.test_isolated_cross_version_preflight` 1 项通过（合计 3 项，约 144.7 秒）。其他真实结果来源另记：第 13 节记录本机 R2.2 的 6 项跨版本测试及当时 2 项重新关联超时；`R22-R3-review.md` 独立复审后来记录共享全文检索、Agent 索引检索、向量维度切换及两项重新关联正逆序 2/2 通过；`R23-review.md` 独立复审记录运行时 2 项、isolated/shared 跨版本预检 2 项、共享向量检索 1 项通过。这些不同轮次、不同执行者的结果不得混写为同一轮本机实测。R3 仍未完成：当前版本 Linux 与 GitHub Actions 双平台结果、PostgreSQL 迁移/首次建库、适用浏览器交互、完整业务组合及重新关联超时诊断样本。 |
| 数据核验 | SQLite 合成回归覆盖 NULL 单键、复合键含 NULL、普通非空回退键、重复键检查保留、按列更新、BLOB/NULL 保持与早先表无部分变更；目录回归分别验证「仅根身份变化」与「仅文件内容变化」两条独立拒绝路径，并保持 revision=0、directory_name 不变、旧项目路径不存在、候选 `consumed_at` 为空；真实 BM 使用临时数据，未触碰现有部署或用户数据。 |
| 性能 | 不适用（未做 R4 性能改造，不宣称性能数字）。 |
| 风险与回退 | ① 目录身份用例的 Linux 实机结果与历史 Ubuntu inode 复用解释仍未在 Linux 本机验证；新增的两项独立断言按两平台设计，但本次仅 Windows 复跑（外部 `review_r22_extra.py` 通过），需在 Linux 门槛复验；② SQLite 合成表结构边界未确认真实 BM 1.0.0/1.1.0 会生成，当前无证据显示用户数据库受影响；③ R3 其余未验证项与重新关联超时可诊断性见上，不能宣称 R3 结项。回退：仅撤回第 14 节对应文件改动并保留测试；无数据恢复动作（未改 schema、迁移或指针）。 |
| 下一步 | 集中完成 R3 验收：在包含全部工作树改动的同一提交上运行 Linux 与 GitHub Actions 双平台门禁，补齐 PostgreSQL、共享向量/剩余业务组合与适用浏览器记录，并为 `test_relocation_live` 的等待超时增加不含路径/密钥的诊断采样后再决定是否调整等待窗口；在此之前保持 R3 部分完成。 |

## 15. R2.4 复审 P3 小修与 R2 冻结交接记录（2026-12-28）

| 字段 | 记录 |
| --- | --- |
| 批次 / 日期 / 基线 HEAD / 验证 HEAD | R2.4（复审低优先级 P3 表名元数据匹配修正、记录精度修订）/ 2026-12-28 / 整改起点 f18ea0c，实际复审/验收 HEAD 33ca8b3 + 未提交工作树：`backend/memora/infrastructure/runtime/preflight.py`、`tests/test_engine_preflight.py`、`docs/任务计划/architecture-remediation-plan.md`（保留此前 R0–R3 工作树改动） |
| 实际状态 | 已完成；R2 阶段按复审结论关闭，R3 仍部分完成，不宣称整体结项。 |
| 环境 | Windows 10 企业版 LTSC 10.0.19044、NTFS、Python 3.13.12（项目 `.venv`）、SQLite 3.50.4、临时数据目录与临时 SQLite；本次质量门禁使用临时安装的 pnpm 11.25.0（匹配 CI 版本）；真实 BM 复验沿用 `%TEMP%\memora-r3-real` 临时 BM 1.0.0 源环境与 1.1.0 候选环境，不接触现有部署。 |
| 复现 | 修复前原样运行 `review_r23.py`：Ran 4 tests，退出码 1，3 通过、1 报错；`test_distinct_catalog_names` 中 `Straße`（WITHOUT ROWID）与 `STRASSE`（普通表）被 Python `casefold()` 折叠为同名元数据，前者误选 `rowid` 导致 `OperationalError: no such column: rowid`，包装为 `PreflightIsolationError`。与复审报告一致。 |
| 实现 | `preflight.py`：① 新增 `_sqlite_table_flags`，每个数据库连接读取一次 `PRAGMA table_list`，仅按 `schema == "main"` 且**精确原始表名** `str(row[1]) == table` 建立 `wr` 标志映射；② `_sqlite_without_rowid` 接收可选缓存标志（保持直接调用兼容），缺失元数据时继续使用闭括号后选项 token 回退解析（兼容旧 SQLite、选项顺序与多空格）；③ `_sqlite_table_key` 的声明列遮蔽判断改用 ASCII 小写映射，匹配 SQLite 标识符语义，避免 Python Unicode `casefold()` 折叠；④ 保留虚拟表跳过、逐表主键顺序、NULL/重复键拒绝、逐列更新、影响行数检查与事务回滚逻辑。`tests/test_engine_preflight.py` 新增正式回归：`test_sqlite_distinct_table_names_keep_own_rowid_flag`（`Straße`/`STRASSE` 两表并存分别准确迁移）、`test_sqlite_zero_row_update_rolls_back_earlier_writes`（DELETE/WAL 两种 journal 模式下触发器使第二次 UPDATE 命中 0 行，第一行及触发器写入回滚且 `integrity_check=ok`）、`test_sqlite_without_table_list_metadata_falls_back_to_schema_options`（authorizer 忽略 `table_list` 时验证六组选项回退分支）。同时按复审“记录精度”意见修正第 14 节实现描述（NULL 检查限定当前表第一条 UPDATE 前、单库回滚而非跨库/跨配置原子提交）与真实集成来源归属，避免把不同轮次/执行者结果混写。未修改数据库结构、已发布迁移、第三方 BM 源码或外部 API 契约。 |
| 验证 | 外部脚本：`review_r23.py` 4/4 通过（0.2 秒）；`review_r22_extra.py` 5/5 通过；`review_r0_r3.py` 8/8 通过。正式定向：`SandboxCopyTests` + `SandboxConfigurationTests` 共 32 项，31 通过、1 跳过（Windows 链接权限）。最终 `scripts/check.py` 退出码 0：前端 lint/format/Vitest（11 文件 68 测试）/build、Ruff check/format 通过，unittest discover 共 446 项、415 通过、31 跳过；`git diff --check` 退出码 0（仅 Git 提示 quality.yml 未来换行符转换）。注：首次完整门禁在冷启动前端 `tests/navigation.test.ts > retains note scope and protects unsaved edits` 出现一次 5000ms Vitest 超时，单独重跑前端测试 68/68 通过，随后完整门禁从头通过；该超时与本轮后端改动无关，但保留为前端测试稳定性观测项。 |
| 真实集成 | 本轮 P3 修改仅涉及 SQLite 元数据匹配与缓存，未重新运行真实 BM 全套。既有真实证据按来源分列：① 第 13 节本机 R2.2 运行：真实 BM 1.0.0→1.1.0 六项跨版本测试（isolated/shared 预检、切换成功、失败回滚）通过，`tests.test_live_runtime` 2 项通过，`test_relocation_live` 当时 4 通过、2 报错（`ownership evidence did not settle`）；② 第 14 节本机 R2.3 复验：`tests.test_live_runtime` 2 项 + 真实 BM isolated 跨版本预检 1 项通过（约 144.7 秒）；③ `R22-R3-review.md` 独立复审记录：重新关联两项正逆序 2/2 通过、共享全文检索通过、Agent 索引检索通过、向量维度 384→1024 通过；④ `R23-review.md` 独立复审记录：真实运行时 2 项、isolated/shared 跨版本预检 2 项、共享向量重建与混合检索 1 项通过（共享检索首次出现读取项目登记警告，分阶段重跑未复现，原因未定）；其中两模式切换成功与失败回滚四项沿用第 13 节历史本机结果，独立复审本轮未重跑。仍缺证据：当前提交 Linux 与 GitHub Actions 双平台门禁、PostgreSQL 迁移与首次建库、共享向量之外剩余业务组合、真实浏览器交互、重新关联超时诊断样本。 |
| 数据核验 | P3 回归验证 `Straße`/`STRASSE` 两表各自路径按预期改写；零行更新回归验证 DELETE/WAL 两种模式下第一行与触发器写入全部回滚、表内容保持原值、`PRAGMA integrity_check` 为 `ok`；无 `table_list` 回退回归验证普通表/STRICT/四种 WITHOUT ROWID 写法；所有测试均为临时 SQLite 与合成数据，未触碰真实用户数据或部署。 |
| 性能 | 不适用（仅将 `PRAGMA table_list` 改为每连接读取一次；未做 R4 性能改造，不宣称性能数字）。 |
| 风险与回退 | ① P3 仅在合成 SQLite 复现，无证据显示真实 BM 1.0.0/1.1.0 受影响；② 前端导航测试冷启动超时需继续观察；③ R2.3 目录身份用例仍待 Linux 实机执行；④ R3 尚未完成的平台/数据库/浏览器/超时诊断项见上，不可据此宣布 R3 完成。回退：仅撤回第 15 节 `preflight.py` 与 `tests/test_engine_preflight.py` 小修并保留测试；无数据库迁移、数据恢复或外部 API 变更。 |
| 下一步 | 冻结 R2，集中完成 R3：将包含当前全部改动的同一提交推送到 CI 获取 Linux `quality-gate` 与 Windows `quality-gate-windows` 实际结果；在可丢弃 PostgreSQL 上执行迁移与首次建库；补齐剩余真实 BM 业务组合与适用浏览器测试；为 `test_relocation_live` 超时增加不含路径/密钥的诊断采样并采集冷启动/热启动样本后再决定是否调整等待窗口。 |

## 16. R3 集成修复：预检 reindex worker 缺少沙箱 users 目录参数（2026-12-28）

| 字段 | 记录 |
| --- | --- |
| 批次 / 日期 / 基线 HEAD / 验证 HEAD | R3 集成修复（复审 P1）/ 2026-12-28 / 整改起点 f18ea0c；本次验收 HEAD `33ca8b3` + 未提交工作树：`backend/memora/application/engine_preflight.py`、`tests/test_engine_preflight.py`、`docs/任务计划/architecture-remediation-plan.md`（保留 R0–R2.4 与 `33ca8b3` 改动，未修改第三方 BM、数据库结构、已发布迁移或外部 API 契约） |
| 实际状态 | 预检重建索引 P1 已修复并通过真实 BM 复验；R2 保持冻结，R3 仍为部分完成（其余平台/数据库/浏览器/超时诊断证据待补）。 |
| 环境 | Windows 10 企业版 LTSC 10.0.19044、NTFS、Python 3.13.12（项目 `.venv`）、SQLite 3.50.4、pnpm 11.25.0（临时安装于临时目录以匹配 CI）；真实集成使用 `%TEMP%\memora-r3-real` 下独立临时环境：基本内存 `basic-memory==1.0.0` 源环境（`source-bm10`）与 `basic-memory==1.1.0` 候选数据根（`candidate/basic-memory-runtime`），全部测试根与数据库为临时目录/临时 SQLite，未使用现有部署或用户数据。 |
| 复现 | 应用补丁前，使用真实 BM 1.0.0→1.1.0 临时环境运行 `tests.test_live_engine_upgrade.LiveEnginePreflightTests.test_isolated_cross_version_preflight`：失败，capability `reindex` 为 `failed`（`reindex_failed`），后续 `vector_search`/`hybrid_search` 为 `unverified`，耗时约 98 秒。直接用候选解释器以空 stdin 启动 `backend/memora/infrastructure/engines/basic_memory/worker.py` 复现 `worker.py:62` `protect_project_roots(Path(sys.argv[1]))` 抛出 `IndexError: list index out of range`。根因：`33ca8b3` 要求 worker 读取 users 目录，生产 `BasicMemoryIndexingAdapter` 已传入 `storage.users_dir`，`_reindex_project` 仍只传解释器与脚本路径。 |
| 实现 | 按复审提供的 `R24-reindex-worker.patch` 应用最小改动：`_reindex_project` 启动子进程时在 `str(_WORKER)` 后传入 `str(engine.storage.users_dir)`；保留现有工作目录、沙箱环境白名单、stdin JSON 请求 `{"action":"index","project":...,"full":True}`、返回码/输出长度/超时与候选清理逻辑；不向预检传入生产用户目录，也不移除 worker 的目录守卫。正式新增 `SandboxConfigurationTests.test_reindex_worker_receives_sandbox_users_dir`：在 isolated 与 shared 两种临时根下用真实 Python 子进程运行记录参数脚本，断言命令行参数为对应沙箱 `users` 目录且 JSON 请求完整。另在交接记录修正测试增量来源：按复审核对，`f18ea0c`→工作树的测试增量中前端 66→68 来自 `33ca8b3` 新增 2 项，后端 438→446 含 R2.4 新增 3 项 SQLite 回归及 `33ca8b3` 新增 4 项外部目录变化测试与 1 项存储布局测试，跳过 30→31 来自 `tests/test_external_project_changes.py` 的真实 BM 重启测试；本轮补丁再新增 1 项 worker 参数回归后完整门禁为 447 项。 |
| 验证 | 外部脚本：`review_r0_r3.py` 8/8、`review_r22_extra.py` 5/5、`review_r23.py` 4/4 均通过。正式定向：`SandboxCopyTests` + `SandboxConfigurationTests` 共 33 项，32 通过、1 跳过（Windows 链接权限）；补齐 worker 参数回归通过。真实集成：`tests.test_live_engine_upgrade.LiveEnginePreflightTests`（isolated 与 shared 两项）均通过，Ran 2 tests in 205.338s；此前真实目录变化/重启测试证据按第 15 节及复审记录保留。完整门禁 `scripts/check.py` 退出码 0：前端 lint/format/Vitest（11 文件 68 测试）/build、Ruff check/format 通过，unittest discover 共 447 项、416 通过、31 跳过；`git diff --check` 退出码 0（仅 Git 提示 quality.yml 未来换行符转换）。 |
| 真实集成 | 本轮实际验证：Windows × 真实 BM 1.0.0→1.1.0 × SQLite 临时环境，isolated 与 shared 跨版本预检 2/2 通过，覆盖源清单不变、版本差、两用户/项目登记、配置校验与 reindex/向量/混合检索能力；此前第 13 节完整六项跨版本切换与回滚为本机历史结果，第 15 节及 `R22-R3-review.md` 的共享全文/Agent 检索/向量维度/重新关联复验为对应轮次与执行者结果，不混写为本轮实测。未执行/未验证：当前提交的 Linux 与 GitHub Actions 双平台实际结果、PostgreSQL 迁移与首次建库、两模式真实切换与失败回滚在本轮的复跑、其余真实 BM 业务组合、真实浏览器交互、重新关联超时诊断样本（第 15 节已记录的冷/热等待观测仍需进一步采集）。 |
| 数据核验 | 预检使用临时源/候选沙箱与临时 SQLite，源清单保持不变；`worker` 参数测试断言 isolated 与 shared 两种沙箱均只接收各自临时 `users` 目录；真实 BM 预检报告 5 个合成项目、双用户断言与版本差通过，未触碰真实部署、NAS 或业务数据库。 |
| 性能 | 不适用（本轮未做 R4 性能优化；真实跨版本预检耗时受临时环境冷启动影响，未作为发布性能承诺）。 |
| 风险与回退 | ① 本轮修复依赖 `33ca8b3` 已确立的 worker 参数契约，回退时不能只撤销参数而保留 `33ca8b3` 的 worker 守卫；应保持整批提交一致性。② 真实集成仅在 Windows + SQLite + 临时 BM 1.0.0/1.1.0 验证；Linux、PostgreSQL、真实浏览器及其余业务组合仍未验证。③ 重新关联超时根因仍需诊断采样，不因本次修复而推断已解决。回退：仅撤回 `engine_preflight.py` 的 `users_dir` 参数与新增回归测试会重新引入 `reindex_failed`，因此应在不发布升级的前提下连同依赖该契约的改动一并处置；无数据恢复动作。 |
| 下一步 | 继续 R3：在当前 `33ca8b3` + 完整工作树（含本补丁）的同一提交上获取 Linux `quality-gate` 与 Windows `quality-gate-windows` 实际运行结果；在可丢弃 PostgreSQL 执行迁移与首次建库；复跑真实切换成功/失败回滚及剩余业务组合；按需执行真实浏览器测试；为 `test_relocation_live` 增加不含路径/密钥的诊断采样并采集冷/热启动样本后再决定是否调整等待窗口。 |
