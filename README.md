# 冰场养护热负荷排程

芦原体育中心制冰组的纯后端工作流。按固定时间窗口记录每次补冰热负荷，用日内周期和趋势估计未来工作窗口。向制冰班输出预测和留出误差，供班次间隔安排。

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18243/healthz
curl --fail http://127.0.0.1:18243/api/workflow
```

直接访问 API 使用端口 19243，通过网关使用 18243，PostgreSQL 映射至 17743。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `rink-bay2-48h.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-rink-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算与盲测、浏览并下载已发布产物 |
| reviewer | 审核门槛、盲测签发、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要、盲测状态和已发布产物 |

## 季节平滑盲测

盲测用于在不泄漏留出结果的前提下比较几套季节平滑设置，规则在代码中强制实现：

1. 分析员通过 `POST /api/blind-tests` 提交 `dataset_id` 与可选 `candidate_ids`（缺省比较全部候选）。系统选出**三个完整留出日**，并保证每个留出日之前至少有 48 个观测槽可供拟合。
2. 候选在三个留出日上共用同一样本；每个留出日的拟合**只使用该日之前的观测**，不读取任何未来槽位。
3. 试算（`POST /api/runs`）成功后，其打分覆盖的日子会写入只追加的 `trial_burns`。**已被试算出过分的日子永久烧录**，即使重传同一批次也不能再充当盲测留出日。
4. 签发之前，若并发试算出了某个封存留出日的分数，受影响日会被整组替换，并对全部候选重算；替换历史写入 `blind_contaminations`。若无法再凑齐三个干净日，盲测进入 `blocked`，**暂停签发**；新观测到达后可用 `POST /api/blind-tests/{id}/retry` 恢复。
5. 签发（`PUT /api/blind-tests/{id}/issue`，reviewer）之前，盲测分数对所有角色返回 `null`；签发后分数与排名公开，留出样本随之冻结。此后即使再有试算出分，也**不改换留出日、不重算样本**，重试只回读原始结果比较。

盲测状态机：`pending → running → sealed → issued`，污染时经 `recalculating` 重算，凑不齐干净日为 `blocked`，拟合异常为 `failed`。`GET /api/blind-tests` 与 `GET /api/blind-tests/{id}` 对所有登录角色可见，但仅在 `issued` 后包含 `scores` 与 `ranking`。候选定义见 `backend/src/domain/algorithm.py` 的 `CANDIDATE_SETTINGS`，协议纯规则见 `backend/src/domain/blind.py`。


## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/resurface-loads` 定位 `rink-bay2-48h.csv`。自有批次通过 `POST /api/resurface-loads` 以名称和 JSON 行导入。CSV 文件通过 `POST /api/resurface-loads/csv?name=<文件名>` 上传，请求类型为 `text/csv`。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。通过 `GET /api/runs/{id}/triage` 分页取得待复核项。
5. 审核员检查 季节指数平滑 指标 `holdout_mape`。门槛为 ≤ 0.16，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18243/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-rink-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `slot` | 0–5000 |
| `load_kwh` | 0–400 |

调优字段为 `horizon`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

无数据库服务器的环境可运行纯 Python 测试：在 `backend/` 执行 `python -m pytest`。盲测协议的领域规则、污染替换与签发冻结由内存假仓库覆盖，`tests/conftest.py` 提供 `psycopg_pool` 的最小桩，因此不依赖 Postgres/Redis 进程；`src/domain/holtwinters.py` 在缺少 statsmodels 时提供等价的加性 Holt–Winters 回退实现。

License: MIT
