# 交付说明：跨主机时钟复盘台（Flask + Docker Compose）

## 一、需求与实现对照

| 需求 | 实现 |
|---|---|
| 网关重试与下游断连日志来自不同主机 | 内置样例即 `gateway-01`（重试/超时）与 `downstream-02`（断连/重连），中间经 `mesh-relay-03` 两跳探测，另有无探测覆盖的 `billing-04` 演示缺证 |
| Flask 复盘页 | `app/`  Flask 应用工厂 + 原生 JS 单页（`app/templates/index.html`、`app/static/`），无前端构建步骤 |
| 上传带主机名和本地毫秒时刻的事件日志及往返探测 | 页面两个文件选择器（events/probes）、合并包上传、JSON 拖拽；API 支持 JSON 与 multipart；字段兼容多种别名与 `a/b` 嵌套写法；非法条目逐条提示 |
| 可反复选两条事件核对先后 | 两个下拉框 + 事件表「设为 A/设为 B」+ 交换按钮；客户端留存最近 20 次核对历史，可一键重核 |
| 每条探测记请求和应答在两端的四个时刻 | 规范字段 `t_req_send_src / t_req_recv_dst / t_resp_send_dst / t_resp_recv_src`，探测表完整展示四时刻（格式化时间 + 原始毫秒） |
| 单程耗时非负、每主机偏差固定 | 模型 `L=T+o_h`；每条探测推出 `L=s_b−r_a ≤ o_dst−o_src ≤ U=r_b−s_a`，转化为差分约束边 `a→b:U`、`b→a:−L` |
| 结合多跳探测给出时间差范围 | Bellman-Ford 最短路求 `X=o_B−o_A∈[−dist(B→A), dist(A→B)]`，再得 `D=T_B−T_A=(t_B−t_A)−X` 的区间；页面画出含零数轴与上下界链 |
| 范围包含零时无法判定严格先后 | 端点触零也算包含：`d_lo>0` 才判 B 晚于 A，`d_hi<0` 才判 B 早于 A，否则「无法判定」（样例 E01/E06 得 `[−50,70]`） |
| 探测不连通时提示缺证 | 无向/有向不可达时返回 `missing_evidence`，页面提示并列出各主机可达集合（样例 billing 事件） |
| 补交探测校验期间仍可用原记录核查 | 补交批次 `pending`/`verifying` 不进入有效集；核对在单一锁临界区抓取快照（`store.py: Workspace.snapshot`），`result`、`using`、有效探测、批次状态与 `snapshot.revision` 对应同一时点；校验计算在状态锁之外，核对不排队等待 |
| 校验通过才用合并后的记录 | `POST /api/supplements/<id>/verify` 先置 `verifying`、锁外做结构 + 全局一致性校验，再锁内原子提交；通过后批次 `verified`，`effective_probes = 原记录 + 已通过批次`，此后**新发起**的核对用合并集（样例范围 `[−1050,−930]` 收紧到 `[−1010,−988]`） |
| 两批补交同时校验 | 同一工作区的校验由 `verify_lock` 串行提交，后一批构造候选集时包含前一批已通过结果：相容的两批都并入（`[−1008,−990]`）；分开可行、合起来矛盾时只并入先完成的一批，另一批 `rejected` 且 `verification.conflicts` 同时列出两批探测（含 `batch_id`） |
| 若有矛盾，列出相互冲突的探测，保留原结论 | 负环检测抽取环上约束边与探测，留一法标出可消除矛盾的探测，冲突面板展示探测明细/来源（原记录/补交批次）/负环边；校验失败批次 `rejected` 不合并；check 端对合并集冲突做防御性兜底并返回 `preserved_result` |
| Docker Compose 启动，附可直接载入的样例 | `Dockerfile`（python:3.12-slim + gunicorn，含 healthcheck）、`docker-compose.yml`（端口 8000、密钥环境变量、样例只读挂载）；`samples/incident.json` 可一键载入，另有 5 个补交样例（含相容/互斥两批场景） |
| 交付前核对改动并自测定序和补交 | 见下方「已验证」；`scripts/selftest.sh`（32 项单测）、`scripts/e2e_smoke.sh`（45 项 HTTP 断言）、jsdom 20 项页面交互断言全部通过 |

## 二、样例的预期结论（均可手算复核）

构造参数（`local = true + offset`，偏移 ms）：`gateway-01 +120`、`mesh-relay-03 −40`、
`downstream-02 +250`。两跳探测推出 `o_downstream−o_gateway ∈ [60,180]`。

| 事件对（A → B） | 真实差 D=T_B−T_A 范围 | 判定 |
|---|---|---|
| `evt-gw-retry-01`（网关重试，真 15000）→ `evt-ds-disconnect-01`（下游断连，真 14000） | **[−1050, −930] ms** | **B（断连）严格早于 A（重试）**，即断连先于重试约 0.93–1.05 s |
| `evt-gw-retry-01` → `evt-ds-reconnect-01`（真 15000） | [−50, 70] ms | 包含 0，无法判定严格先后 |
| `evt-gw-retry-01` → `evt-billing-job-01`（billing-04 无探测） | — | 探测不连通，缺证 |
| `evt-gw-timeout-01` → `evt-gw-retry-01`（同主机） | [2000, 2000] ms | 同时钟偏差抵消，重试晚于超时 2 s |
| 一致补交 P3（直连紧区间 [118,140]）校验通过后，头条对 | **[−1010, −988] ms** | 结论不变，不确定度从 120 ms 收窄到 22 ms |
| 相容两批 P3 + P5（[118,140] 与 [120,138]）同时校验 | **[−1008, −990] ms** | 两批都并入，取交集 [120,138] |
| 互斥两批 P3 + P6（[118,140] 与 [150,170]）同时校验 | 只并入先完成的一批 | 另一批拒绝，冲突含 `probe-gw-ds-direct-ok` 与 `probe-gw-ds-peer-conflict` |
| 矛盾补交 P4（声称区间 [500,600]）校验时 | 负环，冲突探测含 `probe-gw-ds-conflict` | 批次拒绝、不合并，原结论 [−1050,−930] 保留 |

## 三、已实现的内容（文件清单）

```
/workspace
├── app/
│   ├── __init__.py        # Flask 工厂、JSON UTF-8、gunicorn 入口 app:app
│   ├── api.py             # 全部 HTTP 路由、样例读取、上传解析、会话/工作区定位
│   ├── solver.py          # 记录解析与别名兼容；差分约束图；Bellman-Ford 最短路；
│   │                      #   负环抽取 + 留一法冲突定位；事件对区间推算与判定
│   ├── store.py           # WorkspaceStore（线程安全）+ 批次 pending/verifying/verified/rejected
│   │                      #   状态机；state_lock/verify_lock；核对一致性快照 snapshot()
│   ├── templates/index.html
│   └── static/app.js, styles.css
├── samples/
│   ├── incident.json              # 主样例：6 事件 + 2 跳探测（页面一键载入）
│   ├── supplement_ok.json         # 一致补交：直连紧区间，通过后收紧
│   ├── supplement_peer_ok.json    # 相容第二批次：与 supplement_ok 可同时并入
│   ├── supplement_peer_bad.json   # 互斥第二批次：单独可行、与 supplement_ok 合起来矛盾
│   ├── supplement_bad.json        # 矛盾补交：与原记录负环，应被拦截
│   └── supplement_invalid.json    # 非法补交：单探测 L>U 空区间
├── tests/test_solver.py   # 17 项：区间/零界/同主机/缺证/多跳/收紧/负环/解析
├── tests/test_api.py      # 10 项：样例、三类判定、反复核对、补交三态、multipart、会话
├── tests/test_concurrency.py # 5 项：核对与校验交错、慢核对快照、两批同并/互斥、丢弃互斥
├── scripts/build_sample.py  # 按物理模型生成全部样例（数值可复算）
├── scripts/selftest.sh       # 生成样例 + 32 项 unittest
├── scripts/e2e_smoke.sh      # 对运行中服务的 45 项 curl/jq 端到端断言
├── Dockerfile, docker-compose.yml, requirements.txt, .dockerignore, .gitignore
├── README.md
└── DELIVERY.md
```

## 四、已验证（本沙箱实际执行）

环境：Debian 12 / Python 3.11.2（无系统 Flask、无 Docker、非 root）；
为自测在 `/tmp/pyvendor` 用 wheel 引导 pip 并安装 `Flask==3.1.3`、`gunicorn==27.0.1`
（与 `requirements.txt` 锁定版本一致）。

1. **单元/API 测试**：`bash scripts/selftest.sh` → `Ran 32 tests … OK`，32/32 通过，
   覆盖定序三种结论、零端点、同主机、缺证、两跳手算值、补交收紧、两类矛盾、解析兼容、
   multipart 上传、会话保持与 404/400 错误路径；另加 5 项并发测试
   （核对在校验进行中不等待、慢核对不混用旧快照、两批相容同时校验都并入、
   两批互斥同时校验只并一批并列出两批冲突、校验中丢弃返回 409）。
2. **真实 WSGI 服务**：用与 Docker CMD 相同的
   `python3 -m gunicorn -w 1 --threads 8 -b 127.0.0.1:8000 app:app` 启动，
   `bash scripts/e2e_smoke.sh` → **PASS=45 FAIL=0**，包含首页/静态资源 200、
   一键样例、头条 `[−1050,−930]`、歧义/缺证、补交待校验期间范围不变、
   校验通过后 `[−1010,−988]`、矛盾补交 rejected 且冲突含新探测、
   全新工作区矛盾拦截后原结论 `[−1050,−930]` 保留；以及交错场景
   （校验中核对 11–13 ms 返回、快照自洽、校验后才 merged）、
   两批相容同时校验都并入 `[−1008,−990]`、两批互斥同时校验恰好一批通过且冲突含两批探测。
   另以 `VERIFY_DELAY_MS=600` 放大校验窗口复跑同一套件，同样 **PASS=45 FAIL=0**。
3. **前端运行时**：`node --check app.js` 语法通过；用 jsdom 24 加载真实服务页面并模拟
   点击（载入样例→核对→待校验时核对→校验合并→互斥补交拦截→非法补交），
   **20 项断言全部通过、无未捕获页面错误**；验证了区间 SVG、事件/探测表、
   历史表新增「状态版本」列、待校验/校验中提示、合并依据徽标、冲突卡片
   （实际负环为 `probe-gw-ds-peer-conflict` + 已合并的 `probe-gw-ds-direct-ok`）。
4. **缺陷对照复现**：用修复前的调用顺序重放可得
   «`using=merged` 但范围仍是 `[−1050,−930]`»（旧范围被标成合并结果）；
   用修复前的候选集构造重放两批同时校验可得两批都 verified、合并集却不可行
   （`merged_feasible=False`）。修复后上述场景分别得到同一快照的原记录结论、
   恰好一批并入一批拒绝。
5. **制品校验**：全部 Python 文件 `py_compile` 通过；`docker-compose.yml` 经 PyYAML
   解析成功；6 个样例 JSON 均合法；样例数值由 `scripts/build_sample.py` 按
   真实时刻+固定偏移+非负时延生成，并经求解器独立复算一致（含新增两批场景的
   `[120,138]`、`[150,170]` 区间与并集/交集结果）。

## 五、未完成 / 限制（如实说明）

1. **未在本沙箱实际执行 `docker compose up --build`**：环境中没有 `docker`/`podman`
   等任何容器运行时，也无 root 权限安装（无法创建用户命名空间，`unshare` 被拒绝）。
   Dockerfile/compose 已按标准编写并通过 YAML 解析，且镜像内启动命令（gunicorn
   `app:app`）与依赖版本已在本机用相同版本实际跑通；但镜像构建本身（基础镜像拉取、
   pip 安装层）未在此处验证。在有 Docker 的环境中执行 `docker compose up --build`
   应可直接启动；本次新增的并发语义不依赖容器特性，单进程多线程即已覆盖。
2. **未做真实浏览器人工视觉验收**：沙箱无 Chromium/Firefox；改用 jsdom 完成了真实
   DOM 交互与渲染断言（无运行时错误），但 CSS 视觉效果、SVG 数轴外观未人工截图核对。
3. **工作区为进程内内存存储**：按会话 cookie / `X-Workspace-Id` 隔离，重启进程丢失
   （样例与上传文件可随时重新载入）。因此 Compose 固定 1 个 gunicorn worker；
   多副本/持久化需要再加数据库或卷存储，当前未做。
4. **校验串行粒度是“同一工作区”**：不同工作区可并行校验；同一工作区内的两批
   校验按进入顺序串行提交（这正是“只并入一批”判定所需）。若未来需要多 worker
   部署，`verify_lock`/`state_lock` 需换成 Redis 锁或数据库事务。
5. **冲突定位给出一条负环 + 留一法关键方**，未枚举图中全部负环（负环枚举本身复杂）；
   对值班复盘场景，返回的冲突探测集合足以定位相互矛盾的记录，且批次校验失败时整批不合并、
   原结论不受影响。两批互斥时，哪一批先完成由并发调度决定，不按提交时间排序。
6. 工具面向单次复盘的可信内网场景，未做登录鉴权与多用户权限；`FLASK_SECRET_KEY`
   已支持环境变量覆盖，生产部署应设置强密钥并置于反向代理之后。
7. 时间模型按整数毫秒、主机钟在复盘窗口内偏差恒定、单程时延非负（含零）；
   若主机钟在复盘期间发生跳变/漂移，需先做时钟稳定性质检，本工具不处理该情形。

## 六、交付后快速操作

```bash
cd /workspace
docker compose up --build        # 或：bash scripts/selftest.sh && bash scripts/e2e_smoke.sh
# 浏览器打开 http://localhost:8000 → 点「一键载入内置样例」→ 查看默认头条核对结论
# 依次点页面⑤的补交样例按钮并「执行校验」，观察 收紧 / 拦截冲突 / 非法提示。
# 两批同时校验：先载入 supplement_ok 与 supplement_peer_bad（不要逐个校验），
# 在批次区快速连点两次「执行校验」→ 恰好一批并入、另一批列出两批冲突探测；
# 换成 supplement_ok + supplement_peer_ok 则是两批都并入。
# 想稳定观察“校验中核对无需等待”：VERIFY_DELAY_MS=600 docker compose up --build
```
