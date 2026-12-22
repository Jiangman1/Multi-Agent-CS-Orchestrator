电商客服多 Agent 后端（本地集成版）

1. 准备环境
   python -m pip install -r backend/requirements.txt
   SQLite 演示库使用 database/data/desk_demo.sqlite3；接口测试默认改动临时隔离库，不改演示数据。

2. 启动（Windows PowerShell）
   $env:DESK_MODE = "local"
   $env:DESK_STORE = "sqlite"
   $env:DESK_TOKEN_SECRET = "请使用32字符以上随机密钥，不要提交到仓库"
   $env:DESK_PORT = "8088"
   python -m backend.main
   git bash 下用 DESK_TOKEN_SECRET=... python -m backend.main。

3. 本地联调令牌（仅本地 HMAC 认证）
   $env:DESK_TOKEN_SECRET 设置与启动服务相同。
   python -m backend.scripts.local_token --user u_10038
   python -m backend.scripts.local_token --user sv_0 --role supervisor --scope "*" --quota 100000
   python -m backend.scripts.local_token --user agent_demo --role agent --scope "*"
   通过 Authorization: Bearer <token> 访问业务接口；服务端只从令牌取身份。不要暴露该认证方案到公网。
   token 的 sub 是本地演示引用；可用 --user u_10038 访问示例库中的 cv_10038/t_10038。
   本地脚本只签发令牌，不会创建员工或分配工单权限；演示工单按 owner_ref/category/scope 匹配。
   演示库新工单的 owner_ref 为 None 时，有 category 范围且 --scope 与类别一致的坐席可认领。

4. 已验证的接口
   GET  /health
   POST /api/chat
   GET  /api/tasks/{task_id}
   GET  /api/tasks/{task_id}/stream
   GET  /api/approvals、GET /api/approvals/{approval_id}
   POST /api/approvals/{approval_id}/decision、POST /api/approvals/{approval_id}/withdraw
   POST /api/conversations/{conversation_id}/handoff、GET /api/conversations/{conversation_id}/routing
   GET  /api/tickets/{ticket_id}、POST /api/tickets/{ticket_id}/claim
   带 Idempotency-Key 的写请求同键同体返回原回执，异体返回409。POST /api/chat 返回 202 是持久化受理，不是处理完成。
   POST /api/approvals 的决定是业务流程决定，不代表退款到账。

5. 验证
   python -m unittest backend.tests.test_api -q
   python -m unittest discover -s database/tests -q
   python -m backend.scripts.check_runtime
   （真实 TCP 烟测使用临时库，启动进程内 Uvicorn，验证 202、后台完工、SSE done 和停止。）

6. 边界与后续适配
   * 当前实现是 SQLite 本地事务版，不保证 PostgreSQL 双连接并发或崩溃恢复，不适合直接承载生产资金操作。
   * DESK_STORE=postgresql 不自动回退，需提供 Repository 适配器并做真实 PostgreSQL 测试；接口端口定义在 backend/domain/ports.py。
   * 外部动作默认关闭；任何真实写必须注入实现 ActionPort 的受控服务，并校验业务键、摘要、外部回执和原键对账，不能把超时当拒绝。
   * 默认只读编排器是规则示例，不是真实 RAG 或多 Agent DAG。接入编排引擎应实现 OrchestratorPort，并做检查点、中断、恢复与版本一致性验证。
   * 前端当前 web/ 仍是离线演示页；联调时使用 web/src/service.js 的 apiClient 或将生产认证与地址配置注入客户端，不在页面硬编码密钥。
   * /api/approvals 列表当前按当前身份与订单部门范围过滤；生产应将该筛选读路径落到 PostgreSQL 查询及真实策略引擎。
