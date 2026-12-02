# 练桨 · 室内划船教室拉桨节拍诊断

松湄社区划船教室有两组匿名练习班。教练以前按模拟测力和滑座位置抄写动作段，漏掉一个时间点就可能把未传完的段当成抢拍，动作相近的片段难以按整圈比较，补练卡也缺少签收记录。练桨接收合成练习波形，按圈区分回位时间过短、正常划程和未完成划程，再把补练卡交给另一位教练签收。接口记录组号和台架数值，没有参与者身份字段。

## 启动

```sh
cp .env.example .env
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:18472/health
docker compose exec -T backend python -m scripts.seed_demo
```

HTTP 网关、直连 API、数据库宿主端口分别为 `18472`、`19472` 和 `17972`。通过 `/openapi.json` 查看接口。Nginx、FastAPI、Python worker、PostgreSQL、Redis 均有健康检查。宿主端口、`JWT_SECRET`、`DB_PASSWORD` 和 `SEED_DEMO` 在 `.env` 配置。

| 角色 | 演示密码 | 业务权限 |
|---|---|---|
| operator | `operator-hexin-demo` | 建训练段、登记波形、提交诊断、派发补练卡 |
| admin | `admin-hexin-demo` | 验证并签收待办补练 |
| viewer | `viewer-hexin-demo` | 查看组号、动作序列、划程判定和签收 |

## 练习段剧本

1. 09:00，查看 `GROUP-PINE`，回位基准为两刻。
2. 09:10，登记训练段 `SIM-PINE-043` 的 16 个模拟时间点。第 5 刻漏传，封段接口会列出缺点。
3. 09:11，补齐缺点后封段。worker 从 48 个标注波形拟合转移和发射表。
4. 09:12，动作路径包含短回位、正常划程和断开的抓桨。正常划程无法派发补练。
5. 09:14，给短回位窗口开“回位等待”补练卡，由另一位账号核对并签收。
6. 09:24，另一段样本数量完整但只包含拉力中段，无法形成起止上下文，留档为不可诊断。

## 模型与接口

`POST /segments` 固定长度，`/segments/{id}/ticks` 追加唯一时刻，`/seal` 拒绝任何缺编号的训练段。两个模拟通道离散成 6 类，五态离散隐马尔可夫模型从标注序列计数、加平滑并估计初始分布、转移概率和发射概率。Viterbi 在对数域求完整最优路径，不用阈值直接指派动作。每次解码保存参考 SHA-256、最优路径对数似然和按圈结论。相关阈值只用于教室模拟和补练登记。

`GET /groups/{code}` 和 `GET /segments/{id}` 查看分组、动作路径、补练卡与签收。补练由 `/lesson` 绑定异常划程起点，`/acknowledge` 记独立账号。状态与枚举在 010 至 050 的 SQL 迁移和 `backend/domain/`，角色使用 `core/access.py`。可安装 `backend/requirements.txt`，配置数据库和 Redis 后从 `backend/` 启动 `uvicorn main:app` 和 `python -m core.queue_worker`。许可证见 `LICENSE`。

## 波形更正与补练卡重算

补练卡开出后才发现测力/滑座读数录错时，operator 可更正**已封段**波形并按最新波形重新诊断（迁移 `050_waveform_corrections.sql`）：

- 更正接口：`POST /segments/{id}/corrections`，请求体同 `TicksIn`（`{"samples":[{"tick","load_value","slide_value"},...]}`，每刻读数在合法区间且刻号唯一）。兼容入口：`PATCH/PUT /segments/{id}/ticks`、`PUT/PATCH /segments/{id}/ticks/{tick}`（体为 `{"load_value","slide_value"}`）、`POST /segments/{id}/correction`（单个带 `tick` 的读数）、`POST /segments/{id}/correct`；对已封段调用 `POST /segments/{id}/ticks` 也按更正处理，开放段仍为追加采集。
- 每次更正先对 `rowing_segments` 行加锁再覆盖 `sensor_ticks`，并在 `waveform_corrections` 留痕（旧值/新值/revision/操作人）。并发更正不同刻的请求在行锁上串行提交、所有读数都纳入；`waveform_revision` 逐代递增，重算任务携带 revision 栅栏，旧一代任务晚到时返回 `superseded`，不写窗口、不动卡片，旧波形结论不可能覆盖新结论。
- 更正提交后段状态为 `correcting` 并入队 `redecode_synthetic_rowing` 任务；重算期间 `POST /segments/{id}/acknowledge` 一律 409（签收暂停）。任务失败时 jobs 置 `failed`、段停在 `correcting`，可 `POST /segments/{id}/recompute`（别名 `/redecode`、`/retry`）或 `POST /jobs/{job_id}/retry` 重试；重试仍读取并判定当前最新波形。
- 重算整体替换 `decoded_ticks`/`stroke_windows` 后核对原待签卡绑定的划程：`start_tick/end_tick` 与故障枚举（`early_catch↔recovery_pause`、`incomplete↔catch_connection`）都没变，同一张卡恢复为 `assigned`（原卡 id 不变），签收重新放行；起止或故障变了、或新波形无法形成诊断上下文，则撤卡（卡置 `withdrawn` 并写 `drill_card_events`，段回到 `diagnosed`/`unsupported`），之后可按新结论重新派卡。
- 签收瞬间把当时的 `end_tick/verdict` 固化到 `drill_cards`（`GET /segments/{id}` 的 `drill_card` 另附 `receipt`）。已签收卡是历史凭据：之后即便再次更正重算、实时窗口被替换，`drill_card`/`card_history`/`card_events`/`corrections` 仍能查到签收时的划程起止与故障。`GET /segments/{id}/card-events` 与 `GET /segments/{id}/corrections` 分别返回流转事件与更正留痕。
