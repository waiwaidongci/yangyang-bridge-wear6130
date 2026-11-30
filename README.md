# 钢桥伸缩缝磨耗估计

岭川市政桥务巡检组的纯后端工作流。根据过车计数、伸缩量、积水小时和上次换缝日龄估计巡检间隔内的磨耗量。交接样点预测、树林离散度和需人工量尺的优先列表。

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18240/healthz
curl --fail http://127.0.0.1:18240/api/workflow
```

直接访问 API 使用端口 19240，通过网关使用 18240，PostgreSQL 映射至 17740。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `bridge-joint-w18.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-bridge-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/joint-surveys` 定位 `bridge-joint-w18.csv`。自有批次通过 `POST /api/joint-surveys` 以名称和 JSON 行导入。CSV 文件通过 `POST /api/joint-surveys/csv?name=<文件名>` 上传，请求类型为 `text/csv`。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。通过 `GET /api/runs/{id}/triage` 分页取得待复核项。
5. 审核员检查 随机森林回归 指标 `holdout_mae`。门槛为 ≤ 2.5，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

## 现场量尺换班

用现场量尺决定磨耗模型是否换班。前提是同一数据批次上已有两个审核通过的运行：在职模型与候选模型。

1. 分析员向 `POST /api/resurveys` 提交 `incumbent_run_id`、`candidate_run_id`、量尺日 `survey_date`（默认当天）与当日名额 `quota`，可附 `seed` 复现抽签；重复请求复用 `Idempotency-Key`。
2. 建批次时冻结两套预测：旧模型报高风险（`review`）的样点优先占名额，剩余名额从其他样点中随机抽取，每个样点的入选概率随批次落库。
3. 现场回执经 `POST /api/resurveys/{id}/receipts` 上报，乱序照收。同一样点的相同重报幂等忽略、不重复占名额也不重复计入误差；数值不同的重报返回 409。
4. 回执齐了自动按各样点的入选机会（Horvitz–Thompson，权重 = 1/入选概率）折算同批平均绝对误差，批次转入 `assessed`。
5. 哪一组有样点却分不到名额，照常复测，换班结果记为 `insufficient_evidence`。否则候选模型误差 ≤ 原门槛 2.5 且小于在职模型误差时为 `adopt`（接班），其余为 `retain`。
6. `GET /api/resurveys/{id}` 查看批次与结论，`GET /api/resurveys/{id}/points` 分页查看样点、名额与回执状态。

登录请求样例

```bash
curl --fail http://127.0.0.1:18240/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-bridge-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `axles` | 100–50000 |
| `travel_mm` | 0–60 |
| `wet_hours` | 0–300 |
| `age_days` | 1–2500 |
| `wear_mm` | 0–35 |

调优字段为 `trees`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛、量尺换班和样本。
- `backend/tests/` 覆盖名额分配、入选概率折算与换班判定的单元及端到端测试。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
