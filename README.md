# 云桥电商 · 多 Agent 智能客服（本地演示版）

一个可本地运行的电商客服多 Agent 系统：**FastAPI 后端 + 四个只读领域 Agent 的规则编排层 + 客户聊天页**。

> 说明：本项目是**本地 SQLite 演示/联调版**，用于展示架构、状态机与交互；不含 PostgreSQL 生产适配、真实 LLM/RAG、真实资金或消息写入。文中所有「订单/物流/政策」均为虚构演示数据。

![客户聊天页](docs/screenshots/chat-page.png)

## 能做什么

- **多 Agent 编排（设计文档第 06 章）**：规则 Planner 先校验（未知 Agent、循环依赖、重复步骤、实体白名单等一律拒绝），再按依赖顺序调度 4 个只读领域 Agent，按 `(task_id, plan_version, step_id, attempt)` 归并结果，最后 Verifier 交叉校验后生成答复或转人工。
- **四个只读 Agent**：`order`（订单）、`logistics`（物流，无轨迹返回 `no_result`、不虚构 ETA）、`knowledge`（政策检索，按租户 + ACL + 生效/过期过滤并返回证据引用）、`risk`（确定性风控规则，资金动作强制高风险，模型无法降级硬规则）。
- **安全交互**：客户询问「我要退款」缺订单号 → `needs_info` 追问；带订单号的退款申请 → 转人工并生成工单，**不会**宣称「已退款/已到账」，也不产生资金动作。
- **后端能力**：审批决策/撤回/过期、请求幂等与重放、Outbox 租约围栏、SSE 事件流（`plan` / `agent_done` / `done` 等）、转人工工单领取、限流、统一错误体、CORS 白名单。
- **客户聊天页**（`web/chat.html`）：离线示例模式（双击即可体验）或连接真实后端（在「连接设置」填后端地址与本地令牌），实时展示分支进度、来源标签与转人工工单号。

![连接后端后的聊天页](docs/screenshots/chat-page-backend.png)

## 快速开始（3 步）

环境要求：**Python 3.11+**（本机验证用 3.13）。本地演示不需要数据库服务。

```bash
pip install -r backend/requirements.txt
python -m backend.main
```

启动后浏览器打开 **http://127.0.0.1:8088/chat** 即可聊天。想连接真实后端时，点右上角「连接设置」，后端地址填 `http://127.0.0.1:8088`，令牌用：

```bash
python -m backend.scripts.local_token --user u_demo_cust
```

把输出整串粘贴到「登录令牌」→ 点「连接后端」，状态变绿即可。也可以直接双击 `web/chat.html` 用离线示例模式（无需后端）。

PowerShell 里显式配置（可选）：

```powershell
$env:DESK_MODE = "local"
$env:DESK_STORE = "sqlite"
$env:DESK_TOKEN_SECRET = "<至少32字符的随机串>"
$env:DESK_PORT = "8088"
$env:DESK_WORKER = "on"
python -m backend.main
```

## 测试与验证

```bash
# 后端 Agent 层（29 项）+ 后端 API（9 项）
python -m unittest backend.tests.test_agent_layer -q
python -m unittest backend.tests.test_api -q
# 数据库仓储层（7 项）
python -m unittest discover -s database/tests -q
# 真实 TCP 冒烟（临时库，验证 202、后台完工、幂等重放、SSE done、有序停机）
python -m backend.scripts.check_runtime
```

前端（`web/`）：

```bash
cd web && npm install && node --test tests/chat.test.cjs tests/desk.test.cjs
```

已验证结果：后端 **38 项**、数据库 **7 项**、前端 **11 项** 全部通过；真实 TCP 冒烟通过；真实 Edge 浏览器访问同源 `/chat` + 真实后端联调通过（页面 200、离线回答、连接后端、真实退款申请转人工显示 `tk_` 工单、无页面报错）。

## 目录结构

| 路径 | 职责 |
| --- | --- |
| `backend/domain/` | 领域模型、端口协议、错误；`agents.py` 四领域 Agent、`workflow_plan.py` 规则 Planner/校验/合流/Verifier、`orchestrator.py` 编排器 |
| `backend/infrastructure/` | `sql_datastore.py` SQLite 仓储与 Worker 指令、`agent_adapters.py` 只读数据适配器、`identity.py` 本地 HMAC 令牌 |
| `backend/application/` | `gateway.py` 服务与 Worker、`backpressure.py` 限流准入 |
| `backend/transport/` | `http.py` FastAPI 路由、SSE、同源静态托管（`/chat`） |
| `backend/scripts/` | `local_token.py` 本地令牌 CLI、`check_runtime.py` 真实 TCP 冒烟 |
| `backend/tests/` | API 集成测试与 Agent 层单元/集成测试 |
| `database/` | SQLite 迁移 `migrations/`、仓储 `store.py`、可重现种子 `seed.py`、演示库 `data/desk_demo.sqlite3`、7 项测试 |
| `web/` | 客户聊天页 `chat.html`（离线/联网两用）、服务台原型 `index.html`、测试 `tests/` |
| `docs/screenshots/` | 聊天页截图 |
| `agents/ workflow/ adapters/ storage/ api/ platform/ tests/` | 早期 TypeScript 架构骨架与端口定义（Node.js 24 直接运行 `.ts`，见文末） |

演示库 `database/data/desk_demo.sqlite3`：3 个租户、222 任务、222 会话、65 工单、45 审批单、2 份政策文档、377 条消息、220 条 Agent 分支记录；`PRAGMA integrity_check = ok`、外键 0 违例。

## 诚实边界（给评审/客户看的范围说明）

- **仅本地 SQLite 演示版**：未实现 PostgreSQL 适配（`DESK_STORE=postgresql` 会拒绝启动而非静默回退）；单机并发与崩溃恢复不等于生产验证。
- **只读编排与默认演示适配器**：Agent 的数据来自本地演示 SQLite 的只读适配器；未接入真实 LLM、真实 RAG 检索或外部订单/物流系统。
- **真实写入默认关闭**：`DESK_WORKER` 可处理只读查询与转人工投影；资金/消息写入仍处于禁用状态（`ACTION_SEND` 不执行），售后写请求只会转人工，不代表能真实退款。
- **认证**：仅本地 HMAC Bearer 令牌（`local_token.py`），不能暴露公网；生产需替换为 OIDC/JWT。
- **前端与服务台**：`web/chat.html` 是客户聊天页；`web/index.html` 是离线模拟的坐席服务台原型，未接入后端真实数据。
- 文档 `电商客服多Agent架构评审与模块集成设计.docx` 与 `.workbuddy-ai/` 属内部协作资料，不随仓库公开。

## 早期 TypeScript 骨架（可选）

`api/`、`domain/`、`workflow/`、`adapters/`、`storage/`、`platform/` 是按设计文档第 02 章搭建的 Node.js 24 工程骨架（端口与目录边界），业务接口目前为 501 占位，用于对照模块划分：

```bash
npm install
npm run typecheck
npm test
```

实际可运行的后端与 Agent 编排在 `backend/`（Python）。
