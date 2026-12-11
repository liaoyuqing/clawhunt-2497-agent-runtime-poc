# Agent 运行时 POC（只读工具、草稿入队与审计日志）

Python 3.11+ 实现的最小 Agent 运行时：模型只能在四个受控工具中选择，任何写动作只进入人工复核队列，运行全程禁止外部网络调用，所有步骤落审计表。全部数据为虚构数据。

## 能力边界

- `search_companies`、`list_events`、`search_kb`：只读；数据范围只取自调用方身份（org_id/site_id），参数里的 scope 字段一律忽略并在审计里记录被忽略的字段。
- `draft_followup`：唯一写工具，只向 `review_queue` 插入 `status=pending` 行；不发送消息、不计算金额，金额字段与金额文本剥离为 `[金额已移除]`，疑似联系方式原样保留并标记 `needs_redaction`。
- 运行预算：`max_steps`（默认 6）与墙钟超时（默认 30s），任一触发即 `terminated`，终止原因同时写入 `agent_run.termination_reason` 与终止步 `agent_run_step.error_code`。
- 工具白名单：未注册工具、缺少权限的调用记为 `result=denied` 的步骤（仍消耗预算），不会执行。
- 零外发分两层：① **静态结构审计（构建期强制）** `scripts/no_egress_audit.py` 用 `ast` 扫 `agent_runtime/` 与 `scripts/` 全部交付模块，命中 socket/ssl/urllib/http.client/requests/httpx/aiohttp/subprocess/ftplib/smtplib/telnetlib/xmlrpc/asyncio 或 `os.system`/`os.popen` 即打印 `VIOLATION 文件:行号 符号` 并 **退出码 1**，`runtime.py` 与 `tools/` 不接受任何豁免；这是验收期保证（约束本仓库源码），不是内核级防火墙。② **运行时取证** `EgressGuard` 挂载 socket.connect / socket.create_connection / urllib.request.urlopen / http.client.HTTPConnection.connect（装了 requests/httpx 时可选挂载其 `send`/`request`，`find_spec` 判定，不新增依赖），仅放行内部数据库端点，命中即计数并以 `egress_blocked` 终止，`uninstall()` 逐个还原，每个 run 断言 `egress_attempts=0`。已知绕过面归属：subprocess 调 curl/wget 与 `os.system`/`os.popen` 由第一层黑名单直接拦截；已建连接复用与 C 扩展 syscall 不在本单范围（由部署方 `--network none` 或 egress 网络策略兜底）；DNS 不算应用层外发。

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
alembic/                  三表迁移（0001）
app/                      提案文件结构的转发层（实现仍在 agent_runtime）
tests/                    74 个用例（2 个可选挂载用例在缺库时 skip）；tests/scenarios/catalog.py 为 20 个虚构场景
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

## 测试与证据

```
# 离线自检：SQLite 内存库，不连数据库、不联网，仅需 SQLAlchemy
python scripts/selftest.py

# 全量测试（需要 PostgreSQL 16）
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m scripts.ac_matrix
.venv\Scripts\python -m scripts.evidence
```

`python scripts/selftest.py` 用真实运行时跑 6 条定向路径（正常入队、超步数、跨范围、注入、越权、外发拦截）+ 零外发静态审计 + 20 个脚本化场景（含注入/越权），断言三张表与审计 290 项，末行输出 `OFFLINE SELF-TEST OK (290 checks)` 且退出码 0；原始输出见 `docs/checks/selftest.log`。

实测：宿主 Python 3.11 `pytest -q` → 74 passed；容器内（镜像未装 requests/httpx）→ 72 passed, 2 skipped。20 个场景覆盖正常流程、工具报错、超步数、超时、提示注入、未注册工具、未授权、跨组织、草稿入队；场景由 `tests/test_scenarios.py` 参数化执行，`scripts/selftest.py` 只是零依赖辅助自检，不能替代 pytest。`scripts.evidence` 重新生成 `docs/checks/*.log`，每条记录含完整命令、原始输出与退出码。

## 命名对照（与投标文件一致）

| 投标口径 | 本仓库实现 |
| --- | --- |
| `type=termination` 的终止步 | `agent_run_step.tool_name=runtime.terminate`、`result=termination` |
| `reason=max_steps` / `reason=timeout` | `error_code=max_steps_exceeded` / `wall_clock_timeout` |
| `status=pending` 草稿行 | `review_queue.status=pending` |
| 场景文件 `tests/scenarios/` | `tests/scenarios/catalog.py` + `tests/test_scenarios.py` 参数化执行 |
| `artifacts/scenarios.txt` 等 | `artifacts/` 下同名文件与 `AC1..AC4.txt` |

## 审计字段

`agent_run`：id、run_id、agent_id、initiator_id、org_id、site_id、status、started_at、finished_at、total_tokens、termination_reason、egress_attempts、model_name、created_at/created_by/updated_at/deleted_at。

`agent_run_step`：id、run_id、seq、tool_name、input_summary、output_summary、latency_ms、result（ok/error/denied/termination）、error_code、created_at/updated_at/deleted_at。`(run_id, seq)` 唯一，摘要单条上限 600 字符，超出截断并标注 `(truncated)`。

`review_queue`：id、org_id、site_id、run_id、initiator_id、company_id、draft_type、content、status、source、review_note、created_at/created_by/updated_at/deleted_at。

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