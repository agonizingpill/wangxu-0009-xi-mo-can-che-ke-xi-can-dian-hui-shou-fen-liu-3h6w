# wangxu-0009 席末 · 餐车可洗餐垫回收分流

拱桥晚集的 5 人后场小组在收摊后接回多辆餐车的餐垫。以前摊员抄一份总数，分筐员按材质和折边检测标记分筐，司机凭纸单点收。尾件落在车上、湿垫与干垫混筐，以及纸单件数超过筐载量都会拖住交接。

服务把还垫签、每张餐垫的折边读数、干湿分筐和逐筐带走的运单连在一起。按材质设定的折边分数用于排分拣路线。现场登记的湿渍与可见污迹直接决定对应的回洗通道。

## 启动

```sh
cp .env.example .env
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
curl -fsS http://127.0.0.1:18428/health
curl -fsS http://127.0.0.1:18428/openapi.json
```

本地网关端口 `18428`，直连 FastAPI 端口 `19428`，PostgreSQL 端口 `17928`。Nginx 转发 JSON 请求，FastAPI 处理收件和分筐，worker 调用 scikit-learn 实算折边密度，PostgreSQL 持久化读数与交接票，Redis 保存服务心跳。数据库和 Redis 分别使用持久卷。

`.env.example` 收录 `GATEWAY_PORT`、`BACKEND_PORT`、`DB_PORT`、`DB_PASSWORD`、`JWT_SECRET` 与 `SEED_DEMO`。首次建号密码可用 `DEMO_ADMIN_PASSWORD`、`DEMO_OPERATOR_PASSWORD`、`DEMO_VIEWER_PASSWORD` 设置。源码改动后可运行 `docker compose up -d --build --wait backend worker gateway`。Python 依赖见 `backend/requirements.txt`，迁移在 `backend/migrations/`，收车、判读、分筐与移交代码在 `backend/domain/`。项目采用 MIT 许可。

| 账号 | 演示密码 | 可操作事项 |
|---|---|---|
| `operator` | `operator-wangxu-demo` | 登记餐车和餐垫、封收垫单、发起折边判读、安排装筐 |
| `admin` | `admin-wangxu-demo` | 操作员工作、录入经人工复核的参考读数、按运单签收发车 |
| `viewer` | `viewer-wangxu-demo` | 查餐垫、分值、筐况和点收凭证 |

使用 `POST /auth/login` 登录并在后续请求带上 `Authorization: Bearer <access_token>`。角色存于 `001_core.sql`，由 `core/access.py` 和领域路由限制。材质和路线枚举声明在 `contracts.py` 与三个领域迁移，业务路由根据 `kde.py` 与 `sorting.py` 处理分流。

## 11 月 28 日的收车记录

1. 21:10 核对二号餐车 `LANTERN-1128` 签上应还 6 张，系统已有 5 张。此时封单会被拒绝。
2. 21:20 在车内取回 `CT-105`，录折边暗度 20.1、残留 0.40 mg，核对六个标签后封单。
3. 21:25 提交 `POST /handovers/{id}/screen`，从 `GET /jobs/{id}` 读棉质和硅胶的独立参考。结果为 3 张候选净筐、2 张干洗待分和 1 张湿洗待分。
4. 21:30 给六张垫逐一分筐。湿垫 `CT-102` 走湿洗；有可见污迹的 `CT-103` 和分值偏低的 `CT-104` 进干洗筐。棉垫 A 筐只收 1 张，另一张同类垫转 B 筐。
5. 21:45 班长核对五只筐、六张垫，逐筐登记实点件数、承接方和 `VAN-1128-A` 到 `VAN-1128-E` 运单。
6. 21:50 最后一筐发走后交接单关闭。后场人员从 `GET /handovers/{id}/bins` 读取每筐点收件数和签收记录。

## 折边估计与分筐

模拟 seed 包含棉布和硅胶各 24 条人工确认的参考读数。项目对每种材质保留最新 40 条参考，每种至少 12 条。暗度除以 4，残留量除以 0.15 mg，用不同带宽拟合二维高斯核密度，按留一验证的平均对数密度选带宽，以留一分值第 10 百分位做分流界线。任务固定用于拟合的参考读数及其编号。有湿渍或可见污迹的垫子即使密度得分较高也会走回洗分流。

模型仅支持餐垫分拣演练。工位按材质、路线和筐容量安排装筐。全单配齐后才能发车，实际点收必须和系统中的当前筐载量一致。发车记录带有运单和经手人，发车后的箱内垫位冻结。

## 折边分流线盲检试用

想把分流界线放宽、少洗一些其实干净的垫时，不能直接改线，而是按材质开一轮盲检。系统对每种材质同时只保留一轮进行中的盲检，试用通过前生产筛选不受影响。

1. **开检定名单、新旧线和共用模型**：`POST /fold-line-trials` 按材质开检。可显式给 `mat_ids`，或由系统从已封单筛选、无湿渍且无可见污迹的干垫里按默认 12 张取一批。开检时冻结该材质当时的参考读数，用同一组带宽拟合出一个共用折边模型，只在留一分值上切两条线——旧线仍是第 10 百分位（`q10`），试用线放宽到第 5 百分位（`q05`），并记录模型指纹。
2. **收齐前藏住两边预判**：盲检处于 `collecting` 时，接口只回名单和实检进度，新旧两条线的判读、阈值和模型参数全部隐藏；数据库里仍保留预判，只是不对外返回。
3. **迟到实检补回原批、重试不重复计数**：`PUT /fold-line-trials/{id}/inspections` 按垫 upsert 实检结论（`clean`/`rewash`），重复提交同一张垫只更新不新增；名单全部录齐后状态转 `ready`，这时才公开两边预判。
4. **核对两边误洗与错放**：`GET /fold-line-trials/{id}/evaluation` 对比两条线对同一批复核结论的表现——`mis_washed_clean` 是把实检干净的垫误送去回洗（误洗），`dirty_placed_clean` 是把实检要洗的脏垫错放进净筐（错放）。
5. **启用门槛**：`POST /fold-line-trials/{id}/activate` 仅 admin 可用，只有当试用线的误洗严格少于旧线、且错放不增加（`gate_passed=true`）时才准启用；不达标只能 `reject`。启用时把当时的指标、阈值、模型指纹和实检版本冻结成决策依据。
6. **更正与启用的先后**：更正实检和启用是两个事务，谁先提交按谁算——先更正就用新结果重新判门槛，先启用则决策依据永久定格，之后的迟到更正仍补在同一批上并推高实检版本，但不会改写已冻结的依据，也不能对已决试用再次决策。
7. **封单认当时启用的线和模型**：试用线启用后写入 `active_fold_lines`。此后 `POST /handovers/{id}/screen` 对该材质改用冻结参考、固定带宽和 `q05` 阈值，并在每条 `fold_screenings` 与作业结果里记下 `model_fingerprint` 和 `threshold_rule`；没有启用线的材质仍走实时 `q10` 校准。历史排队作业仍兼容旧载荷。

| 方法 | 路径 | 角色 | 作用 |
|---|---|---|---|
| POST | `/fold-line-trials` | admin/operator | 开盲检，定名单、新旧线和共用模型 |
| GET | `/fold-line-trials` | 全部 | 列盲检（可按材质过滤） |
| GET | `/fold-line-trials/{id}` | 全部 | 盲检详情，收齐前隐藏预判 |
| PUT | `/fold-line-trials/{id}/inspections` | admin/operator | 补录/更正实检，重试不重复计数 |
| GET | `/fold-line-trials/{id}/evaluation` | 全部 | 核对两边误洗与错放件数 |
| POST | `/fold-line-trials/{id}/activate` | admin | 达标后启用试用线 |
| POST | `/fold-line-trials/{id}/reject` | admin | 不达标则驳回，启用线不变 |
| GET | `/fold-line-trials/active-lines` | 全部 | 查各材质当前启用的线和模型 |

