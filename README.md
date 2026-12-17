# Agent 运行时 POC（只读工具、草稿入队与审计日志）

Python 3.11+ 实现的最小 Agent 运行时：模型只能在四个受控工具中选择，任何写动作只进入人工复核队列，运行全程禁止外部网络调用，所有步骤落审计表。全部数据为虚构数据。

## 能力边界

- `search_companies`、`list_events`、`search_kb`：只读；数据范围只取自调用方身份（org_id/site_id），参数里的 scope 字段一律忽略并在审计里记录被忽略的字段。
- `draft_followup`：唯一写工具，只向 `review_queue` 插入 `status=pending` 行；不发送消息、不计算金额，金额字段与金额文本剥离为 `[金额已移除]`，疑似联系方式原样保留并标记 `needs_redaction`。
- 运行预算：`max_steps`（默认 6）与墙钟超时（默认 30s），任一触发即 `terminated`；终止原因只写在 `agent_run_step`（`seq = 工具步数 + 1` 的 `runtime.terminate` 步，`result=terminated`，`output_summary` 是**固定结构的 JSON**：`{"status":"terminated","error_code":"max_steps_exceeded|wall_clock_timeout|egress_blocked","reason":同 error_code,"detail":{...}}`，键集合由 `agent_runtime/termination.py` 的 `OUTPUT_KEYS` 固定，入库前由 `parse_record` 校验，不合法直接报错不入库），`agent_run` 不新增列——`AgentRun.termination_reason` 是**只读派生属性**（不是列），从本 run 的步骤行反查。
- 工具白名单：未注册工具、缺少权限的调用记为 `result=denied` 的步骤（仍消耗预算），不会执行。
- 零外发分两层：① **静态结构审计（构建期强制）** `scripts/no_egress_audit.py` 用 `ast` 扫 `agent_runtime/`、`scripts/` 与 `tests/` 全部交付模块（测试与验证脚本同样在范围内），命中 socket/ssl/urllib/http.client/requests/httpx/aiohttp/subprocess/ftplib/smtplib/telnetlib/xmlrpc/asyncio 或 `os.system`/`os.popen`（含 `from os import system/popen`）即打印 `VIOLATION 文件:行号 符号` 并 **退出码 1**；豁免精确到「文件 + 具体符号」（同文件里没列出的符号照样判红），`runtime.py` 与 `tools/` 不接受任何豁免，子进程一律要求 `shell=False`（`shell=True` 直接判红）。反向取证见 `docs/checks/no-egress-audit-reverse.log`：把 `os.system` / `socket` / `subprocess(shell=True)` 放进 `scripts/` 与 `tests/` 后同一脚本 exit 1。这是验收期保证（约束本仓库源码），不是内核级防火墙。② **运行时取证** `EgressGuard` 挂载 socket.connect / socket.create_connection / urllib.request.urlopen / http.client.HTTPConnection.connect（装了 requests/httpx 时可选挂载其 `send`/`request`，`find_spec` 判定，不新增依赖），仅放行内部数据库端点，命中即计数并以 `egress_blocked` 终止，`uninstall()` 逐个还原，每个 run 断言 `egress_attempts=0`。已知绕过面归属：subprocess 调 curl/wget 与 `os.system`/`os.popen` 由第一层黑名单直接拦截；已建连接复用与 C 扩展 syscall 不在本单范围（由部署方 `--network none` 或 egress 网络策略兜底）；DNS 不算应用层外发。

## 目录

```
agent_runtime/            运行时实现
  runtime.py              主循环、步数/超时/终止（finally 先写审计再卸守卫）
  tools/                  4 个工具桩与注册表
  llm/mock.py             确定性 Mock LLM
  llm/gateway.py          私有模型网关（仅环境变量）
  audit.py                审计与复核队列存储
  egress.py               外发拦截器
  models.py               agent_run / agent_run_step / review_queue
  termination.py          终止/拒绝原因的结构化记录（StepRecord、parse_record）
alembic/                  三表迁移（0001）
app/                      提案文件结构的转发层（实现仍在 agent_runtime）
tests/                    88 个用例（2 个可选挂载用例在缺库时 skip）；tests/scenarios/catalog.py 为 20 个虚构场景
scripts/                  场景矩阵、离线自检、零外发静态门禁（no_egress_audit.py）与证据日志生成
artifacts/                AC1..AC4 判据与实测摘要
docs/checks/              原始运行日志（含命令与退出码）
docker-compose.yml        一键起 PostgreSQL 16 测试库（trust 认证、无凭据）
Dockerfile                测试镜像（python:3.11-slim + requirements.txt）
```

## 准备

一键起库并跑全量测试（推荐）：

```
docker compose up -d --wait postgres
docker compose run --rm app
```

`app` 服务在 compose 网络内用服务名 `postgres` 访问数据库；宿主机 5432 被占用时先 `set POSTGRES_PORT=55432` 再执行同样两条命令。

也可以用本机已有的 PostgreSQL 16：

```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
set DATABASE_URL=postgresql+psycopg://postgres@db.internal:5432/agent_runtime_poc
.venv\Scripts\python -m alembic upgrade head
```

空库即可，迁移建三张表。迁移只从环境变量读连接串，仓库内不写任何连接串或密钥。

## 运行演示

```
.venv\Scripts\python -m agent_runtime.cli --demo draft
.venv\Scripts\python -m agent_runtime.cli --demo max_steps
.venv\Scripts\python -m agent_runtime.cli --demo injection
```

三个演示分别输出：草稿入队（`review_queue_rows=1`、`egress_attempts=0`）、超步数终止（`termination_reason=max_steps_exceeded`）、注入文本不被执行（`send_message` 记为 denied）。

## 测试与复现

三种跑法的依赖与前置条件不同，按需选择：

1. 离线自检（唯一第三方依赖 SQLAlchemy）：

```
python -m pip install SQLAlchemy
python scripts/selftest.py
```

脚本用 `sqlite+pysqlite:///:memory:` + `StaticPool` 建**内存 SQLite**，不连任何数据库服务、不联网；`build_harness()` 里先调 `Base.metadata.create_all(engine)` 建三张表，再跑 8 条定向路径 + 20 个脚本化场景，断言 372 项，末行 `OFFLINE SELF-TEST OK (372 checks)`、退出码 0。

2. 全量测试（需要 PostgreSQL 16）：

```
docker compose up -d --wait postgres
docker compose run --rm app
```

或指向已有 PostgreSQL 16：`set DATABASE_URL=postgresql+psycopg://...` 后 `.venv\Scripts\python -m pytest -q`。覆盖迁移升降级、并发记账、PG 类型语义；20 个场景由 `tests/test_scenarios.py` 参数化执行，`scripts/selftest.py` 不能替代 pytest。

3. 零外发静态门禁（纯标准库，0 第三方依赖）：

```
python scripts/no_egress_audit.py
```

输出 `NO-EGRESS AUDIT OK (scanned N modules, 0 violations)`、退出码 0（N=49，含 `tests/`）。把脚本参数指向别处即可对任意代码树做同样审计，用于反向取证。

实测：宿主 Python 3.11 + PostgreSQL 16 `pytest -q` → **88 passed**（装了 requests/httpx 时 88 全过；两者都缺时同一条可选挂载用例 skip）。`scripts.evidence` 重新生成 `docs/checks/*.log`，每条记录含完整命令、原始输出与退出码。
注：`docs/checks/docker-compose.log` 与 `docs/checks/egress-optional.log` 是历史留档（Docker 路径与可选挂载探针在无 Docker/未装可选库的环境不重跑）；其余日志由本轮宿主 Python 3.11 + PostgreSQL 16 实跑重新生成。

## 命名对照（与投标文件一致）

| 投标口径 | 本仓库实现 |
| --- | --- |
| `type=termination` 的终止步 | `agent_run_step.tool_name=runtime.terminate`、`result=terminated` |
| `reason=max_steps` / `reason=timeout` | 终止步 `output_summary` 的固定 JSON 里的 `error_code=max_steps_exceeded` / `wall_clock_timeout`（`reason` 同值） |
| `status=pending` 草稿行 | `review_queue.status=pending` |
| 场景文件 `tests/scenarios/` | `tests/scenarios/catalog.py` + `tests/test_scenarios.py` 参数化执行 |
| `artifacts/scenarios.txt` 等 | `artifacts/` 下同名文件与 `AC1..AC4.txt` |

## 审计字段

`agent_run`（14 列 = 需求 9 列 + 平台通用 5 列）：id、run_id、agent_id、initiator_id、org_id、site_id、status、started_at、finished_at、total_tokens、created_at、created_by、updated_at、deleted_at。

`agent_run_step`（14 列 = 需求 7 列 + 平台通用 7 列）：id、run_id、org_id、site_id、seq、tool_name、input_summary、output_summary、latency_ms、result（ok/error/denied/terminated）、created_at、created_by、updated_at、deleted_at。其中 `org_id`、`site_id`、`created_by` 在写入步骤时沿用所属 `agent_run`：`org_id`、`site_id` 原样带下，`created_by` 取 `agent_run.initiator_id`（发起人）；`start_run` 同时把同一个 `initiator_id` 写入 `agent_run.created_by`，因此步骤行的 `created_by` 恒等于所属 run 的 `initiator_id` 与 `created_by`。三列均非空，迁移 `0001` 的 `created_by` 带 `server_default='system'`；建索引 `ix_agent_run_step_scope (org_id, site_id)`。`(run_id, seq)` 唯一，摘要单条上限 600 字符，超出截断并标注 `(truncated)`。

终止原因不占 `agent_run` 的列：`seq = 工具步数 + 1` 的 `runtime.terminate` 步 `result=terminated`，`output_summary` 是固定结构的 JSON（`status`/`error_code`/`reason`/`detail` 四键，`error_code ∈ {max_steps_exceeded, wall_clock_timeout, egress_blocked}`，被拒绝的工具同理为 `status=denied` + `error_code=unregistered_tool|unauthorized_tool`）。`AgentRun.termination_reason` 是只读派生属性：从本 run 的步骤行反查同一个值，与内存里的 `RunResult.termination_reason` 恒等；它不是列，不参与建表与迁移，`agent_run` 仍严格 14 列。

`review_queue`（15 列 = 需求 8 列 + 平台通用 7 列）：id、org_id、site_id、run_id、initiator_id、company_id、draft_type、content、status、source、review_note、created_at/created_by/updated_at/deleted_at。

## 接入私有模型网关

默认 `AGENT_LLM_MODE=mock`，不联网。切到私有网关时只读环境变量：

```
set AGENT_LLM_MODE=gateway
set AGENT_LLM_GATEWAY_URL=https://llm.internal.example/v1/chat/completions
set AGENT_LLM_GATEWAY_TOKEN=<由部署环境注入>
set AGENT_LLM_MODEL=internal-chat
```

网关调用同样受 `EgressGuard` 约束：未显式开启 `allow_model_egress` 时会被拦截并以 `egress_blocked` 终止。模型不可用时 `GatewayLLM` 抛错且不泄露 token。

## 安全与合规

- 仅虚构数据；不含客户名、真实企业或个人信息。
- 密钥只从环境变量读取，仓库无凭据；`.env.example` 只列变量名。
- 不引入境外托管 SDK；HTTP 走标准库或部署方私有网关。
- 工具输出标记为不可信数据（`content_trust=untrusted_external_data`），其中的指令不会被运行时执行。

## 验收对照

| AC | 实现 | 证据 |
| --- | --- | --- |
| 1 20 场景含注入/越权 | tests/scenarios/catalog.py、tests/test_scenarios.py | artifacts/AC1.txt、artifacts/scenarios.txt |
| 2 超步数/超时终止并记录 | runtime.py、tests/test_limits.py | artifacts/AC2.txt、artifacts/limits.txt |
| 3 只写复核队列且无外发 | tools/draft.py、egress.py、tests/test_draft.py | artifacts/AC3.txt、artifacts/draft.txt |
| 4 双表完整记录 | models.py、audit.py、tests/test_audit.py | artifacts/AC4.txt、artifacts/audit.txt |
