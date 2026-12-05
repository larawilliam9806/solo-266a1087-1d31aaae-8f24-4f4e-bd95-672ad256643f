# 跨主机时钟复盘台（Flask）

网关重试日志与下游断连日志来自**不同主机**。本工具让值班员上传带主机名和本地毫秒时刻的
事件日志与往返探测记录，可反复任选两条事件核对先后；基于
**“单程耗时非负 + 每台主机在本次复盘内时钟偏差固定”** 的差分约束模型，结合多跳探测
推算两事件真实时间差范围；范围包含零时提示无法判定严格先后，探测不连通时提示缺证；
补交探测须经校验，校验期间仍可用原记录核查，通过后才合并；出现矛盾时列出相互冲突的
探测并保留原结论。

## 快速启动（Docker Compose，推荐）

```bash
docker compose up --build
# 打开 http://localhost:8000
```

- 镜像内已包含 `samples/` 下的可直接载入样例；Compose 还把宿主机 `./samples` 只读挂载进容器。
- 点击页面上的 **「📦 一键载入内置样例（多跳）」** 即可开始；默认选中的
  `evt-gw-retry-01`（gateway-01 重试）与 `evt-ds-disconnect-01`（downstream-02 断连）
  会自动给出结论：**下游断连严格早于网关重试，真实差 D=T_B−T_A ∈ [−1050, −930] ms**。
- 页面⑤区提供一键补交样例：
  - `supplement_ok`：直连紧区间探测，校验通过后范围收紧到 `[−1010, −988] ms`；
  - `supplement_peer_bad`：单独与原记录一致，但与 `supplement_ok` 合起来矛盾；
    两批同时校验时只并入一批，另一批列出两批的冲突探测；
  - `supplement_bad`：与原两跳记录矛盾，校验拦截并列出冲突探测；
  - `supplement_invalid`：单条探测区间为空的非法记录。

> 并发语义：补交处于「待校验 / 校验中」时，核对**无需等待**，始终使用已生效的探测；
> 每次核对的时间差范围、所用探测、批次状态与 `using` 取自同一状态快照（响应里的
> `snapshot.revision` 标明版本），不会把旧范围标成合并结果；校验通过后新发起的核对
> 才使用合并记录。两批同时校验且相容时两批都并入；分开可行、合起来矛盾时只并入
> 先完成的一批，另一批被拒绝并列出相互冲突的探测。

端口可用 `PORT=8080 docker compose up --build` 覆盖；生产环境请设置
`FLASK_SECRET_KEY`。

## 本地直接运行（无 Docker）

```bash
python3 -m pip install -r requirements.txt   # 或 pip install --target .vendor -r requirements.txt
python3 -m gunicorn -w 1 --threads 8 -b 0.0.0.0:8000 app:app
# 开发态也可：python3 -c "from app import app; app.run(host='0.0.0.0', port=8000)"
```

> 工作区保存在进程内存中（按浏览器会话/`X-Workspace-Id` 隔离），因此 Compose/Gunicorn
> 固定使用 **1 个 worker**；重启进程后重新载入样例或上传即可。

## 自测

```bash
bash scripts/selftest.sh          # 32 项 unittest（求解器 + API 全流程 + 并发交错）
bash scripts/e2e_smoke.sh         # 对已启动的服务做 45 项 curl/jq 端到端断言
```

`selftest.sh` 会自动把 `$ROOT/.vendor` 或 `/tmp/pyvendor` 加入 `PYTHONPATH`
（沙箱中用 `pip install --target` 准备依赖时）。

> `tests/test_concurrency.py` 用 Flask 配置 `VERIFY_STARTED_HOOK` 在「批次已进入
> verifying、求解尚未开始」的窗口注入同步点，验证核对不等待校验、快照时点一致、
> 两批同时校验的并入/拒绝规则。生产路径不设置该钩子；本地演示也可用环境变量
> `VERIFY_DELAY_MS=600`（毫秒，上限 5s）人为放大校验窗口后再跑 `e2e_smoke.sh`。

## 数据格式

所有时刻为**本地毫秒整数**（epoch ms 或相对毫秒均可，差值不受基准影响）。

### 事件日志（JSON 数组，或合并包中的 `events`）

```json
[
  {
    "id": "evt-gw-retry-01",
    "host": "gateway-01",
    "ts_ms": 1730000015120,
    "type": "gateway_retry",
    "message": "POST /api/pay 第 2 次重试"
  }
]
```

`id` 缺失会自动编号并给出提示；`host`/`ts_ms` 缺失或不可解析的条目会被跳过并在页面提示。
字段名兼容 `event_id / hostname / timestamp_ms / time_ms` 等别名。

### 往返探测记录（JSON 数组，或合并包中的 `probes`）

每条探测记录请求与应答在两端的**四个时刻**：

| 字段 | 含义 | 所在时钟 |
|---|---|---|
| `src_host` | 发起端主机（请求发出、应答接收） | — |
| `dst_host` | 应答端主机（请求接收、应答发出） | — |
| `t_req_send_src` (`s_a`) | 请求在 src 发出 | src 本地钟 |
| `t_req_recv_dst` (`r_b`) | 请求在 dst 收到 | dst 本地钟 |
| `t_resp_send_dst` (`s_b`) | 应答在 dst 发出 | dst 本地钟 |
| `t_resp_recv_src` (`r_a`) | 应答在 src 收到 | src 本地钟 |

```json
[
  {
    "id": "probe-gw-relay-01",
    "src_host": "gateway-01",
    "dst_host": "mesh-relay-03",
    "t_req_send_src": 1730000010120,
    "t_req_recv_dst": 1730000009990,
    "t_resp_send_dst": 1730000009995,
    "t_resp_recv_src": 1730000010200
  }
]
```

也接受 `src/dst`、`source_host/destination_host`、`t1..t4` 以及
`{"a": {"host": ..., "req_send_ms": ..., "resp_recv_ms": ...}, "b": {...}}` 嵌套写法。

合并包：`{"name": "...", "events": [...], "probes": [...]}`，可在页面直接上传或拖入。

## 推算原理

设主机 `h` 的固定偏差为 `o_h`（`本地时刻 = 真实时刻 + o_h`）。对探测
`a=src, b=dst`，两段单程时延 `d_ab, d_ba ≥ 0`：

```
r_b - s_a = d_ab + (o_b - o_a)  ⇒  o_b - o_a ≤ U := r_b - s_a
r_a - s_b = d_ba - (o_b - o_a)  ⇒  o_b - o_a ≥ L := s_b - r_a
```

每条探测转化为两条差分约束边：`a→b` 权 `U`、`b→a` 权 `-L`。多跳路径即约束图上的
最短路：对事件主机 `i,j`，`X = o_j - o_i` 的可行范围为

```
lo = -dist(j → i)，hi = dist(i → j)
```

事件 A（主机 i，本地 `t_A`）与 B（主机 j，本地 `t_B`）的真实差
`D = T_B - T_A = (t_B - t_A) - X`，故

```
D ∈ [ (t_B - t_A) - hi, (t_B - t_A) - lo ]
```

判定：

- `D 下界 > 0` → **B 严格晚于 A**；`D 上界 < 0` → **B 严格早于 A**；
- 区间包含 `0`（含端点）→ **无法判定严格先后**；
- `i,j` 间任一方向无路径 → **探测不连通，提示缺证**（同主机事件偏差抵消，可直接比较）；
- 约束图存在负环 → **记录矛盾**：Bellman-Ford 抽取负环边与涉及的探测，并用留一法标出
  移除后可消除矛盾的探测，页面列出冲突清单。

## 补交校验状态机

```
上传补交 probes → pending（不参与推算；核对仍用 原记录 + 已通过批次）
                      │  点击「执行校验」→ verifying（求解在锁外进行，核对无需等待）
                      ├─ 结构/全局一致 → verified（并入有效记录，之后新发起的核对用合并记录）
                      └─ 矛盾/非法     → rejected（列出冲突探测；有效记录不变，原结论保留）
```

并发约定：

- `state_lock` 只保护短临界区；校验的求解在锁外执行，因此核对不会被校验阻塞。
- 每次核对在单一临界区抓取快照（`snapshot()`），范围、所用探测、批次状态、
  `using` 与 `snapshot.revision` 均对应该时点；校验完成前发起的核对即使计算较慢，
  也只返回该时点的原记录结论，不会标成合并结果。
- 同一工作区的校验由 `verify_lock` 串行提交：后一批在构造候选集时能看到前一批
  已通过的结果。因此两批相容时都并入；分开可行、合起来矛盾时只并入先完成的一批，
  后一批被拒绝并在 `verification.conflicts` 中列出两批的冲突探测（含 `batch_id`）。
- `verifying` 中的批次不可丢弃（HTTP 409）；校验请求幂等，重复调用返回已提交结果。

## HTTP API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 复盘页 |
| GET | `/api/health` | 健康检查 |
| GET | `/api/samples` / `/api/samples/<key>` | 样例清单 / 样例内容 |
| POST | `/api/workspace/load` | JSON 建工作区，body 为合并包或 `{"sample":"incident"}` |
| POST | `/api/workspace/upload` | multipart：`bundle` 或 `events`+`probes` 文件 |
| GET / POST | `/api/state` | 当前工作区（cookie 会话或 `X-Workspace-Id`）；POST 原地刷新 |
| POST | `/api/check` | `{event_a, event_b}` → 同快照结论 + `base_result` 原记录锚点 + `snapshot` |
| POST | `/api/supplements` | JSON `{probes}`/`{sample}` 或 multipart `probes` 文件 → pending 批次 |
| POST | `/api/supplements/<id>/verify` | 执行校验（verifying→verified/rejected），返回 `check_basis` |
| POST | `/api/supplements/<id>/discard` | 丢弃批次（verifying 中返回 409） |

## 目录结构

```
app/
  __init__.py      # Flask 工厂 + gunicorn 入口 app:app
  api.py           # HTTP 路由与工作区装配
  solver.py        # 解析、差分约束/最短路、负环冲突定位、事件对推算
  store.py         # 工作区与补交批次状态机（线程安全内存存储）
  templates/index.html
  static/app.js, styles.css
samples/           # incident 主样例 + 5 个补交样例（由 scripts/build_sample.py 生成）
tests/             # 32 项 unittest（含 test_concurrency.py）
scripts/           # build_sample.py / selftest.sh / e2e_smoke.sh
Dockerfile, docker-compose.yml, requirements.txt
```
