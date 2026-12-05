"""跨主机时钟偏差推算核心。

模型（同一次复盘内，每台主机的时钟偏差固定）
------------------------------------------------
设主机 h 的本地毫秒时刻为 L，真实时刻为 T，则
    L = T + o_h
其中 o_h 是该主机在本次复盘内固定的时钟偏差（本地相对真实）。

一条往返探测 p 记录请求与应答在两端的四个本地毫秒时刻：

    s_a  请求在发起端 a 发出（a 本地钟）
    r_b  请求在应答端 b 收到（b 本地钟）
    s_b  应答在 b 发出（b 本地钟）
    r_a  应答在 a 收到（a 本地钟）

两段单程耗时 d_ab（a->b 请求）与 d_ba（b->a 应答）均非负。令
x = o_b - o_a，则

    r_b - s_a = d_ab + x   >= x   =>  x <= U := r_b - s_a
    r_a - s_b = d_ba - x   >= 0   =>  x >= L := s_b - r_a

因此每条探测给出相对偏差区间 ``L <= o_b - o_a <= U``，等价于两条
差分约束边（权值为毫秒）：

    a -> b  权 U       表示 o_b - o_a <= U
    b -> a  权 -L      表示 o_a - o_b <= -L

多跳探测组成一张有向约束图：任意两主机间的最短路给出偏差差的最紧
上界；若图中存在负环，则“单程耗时非负 + 偏差固定”的假设下记录
自相矛盾，需要列出相互冲突的探测。

事件 E 位于主机 h、本地时刻 t_e，其真实时刻为 T_e = t_e - o_h。
对事件 A（主机 i，本地时刻 t_A）与事件 B（主机 j，本地时刻 t_B），
令 D = T_B - T_A（B 相对 A 的真实时间差），则

    D = (t_B - t_A) - (o_j - o_i)

若 X = o_j - o_i 的可行范围为 [lo, hi]，则

    D ∈ [ (t_B - t_A) - hi,  (t_B - t_A) - lo ]

区间下界 > 0  =>  B 严格晚于 A；上界 < 0 => B 严格早于 A；
区间包含 0（含端点）=> 无法判定严格先后；两主机在探测图上不连通
=> 缺少探测证据。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable

# 所有时间均为整数毫秒；用一个足够大的数表示无穷远。
INF = 10**30

# 结论代码（前端负责中文文案）
DECISIVE_B_BEFORE_A = "strict_b_before_a"   # D 上界 < 0：B 严格早于 A
DECISIVE_B_AFTER_A = "strict_b_after_a"    # D 下界 > 0：B 严格晚于 A
UNDETERMINED = "undetermined"              # 范围包含零，无法判定严格先后
MISSING_EVIDENCE = "missing_evidence"      # 探测不连通，缺证
CONFLICT = "conflict"                       # 探测相互矛盾，无可行偏差


# ---------------------------------------------------------------------------
# 数据记录
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Event:
    id: str
    host: str
    ts_ms: int
    type: str = "event"
    message: str = ""
    level: str = "info"

    def to_view(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "host": self.host,
            "ts_ms": self.ts_ms,
            "type": self.type,
            "message": self.message,
            "level": self.level,
        }


@dataclass(frozen=True)
class Probe:
    """一条往返探测的四个本地毫秒时刻。

    src 为发起探测的一端（请求发出 / 应答接收），
    dst 为应答的一端（请求接收 / 应答发出）。
    """

    id: str
    src: str
    dst: str
    t_req_send_src: int
    t_req_recv_dst: int
    t_resp_send_dst: int
    t_resp_recv_src: int
    source: str = "original"        # original / supplement
    batch_id: str | None = None

    @property
    def upper(self) -> int:
        """U = r_b - s_a：o_dst - o_src 的上界。"""
        return self.t_req_recv_dst - self.t_req_send_src

    @property
    def lower(self) -> int:
        """L = s_b - r_a：o_dst - o_src 的下界。"""
        return self.t_resp_send_dst - self.t_resp_recv_src

    def interval(self) -> tuple[int, int]:
        return (self.lower, self.upper)

    def structural_issues(self) -> list[dict[str, str]]:
        """同一主机时钟先后与区间非空等不依赖其他探测的矛盾。"""
        issues: list[dict[str, str]] = []
        if self.src == self.dst:
            issues.append({
                "code": "same_host",
                "message": f"探测 {self.id} 的发起端与应答端都是 {self.src}，"
                           "往返探测需要两个不同主机",
            })
        if self.t_resp_recv_src < self.t_req_send_src:
            issues.append({
                "code": "source_clock_reversed",
                "message": f"探测 {self.id} 在 {self.src} 上应答到达时刻早于请求发出时刻"
                           f"（{self.t_resp_recv_src} < {self.t_req_send_src}），同一时钟顺序矛盾",
            })
        if self.t_resp_send_dst < self.t_req_recv_dst:
            issues.append({
                "code": "responder_clock_reversed",
                "message": f"探测 {self.id} 在 {self.dst} 上应答发出时刻早于请求接收时刻"
                           f"（{self.t_resp_send_dst} < {self.t_req_recv_dst}），同一时钟顺序矛盾",
            })
        if self.lower > self.upper:
            issues.append({
                "code": "empty_interval",
                "message": f"探测 {self.id} 推出的偏差区间为空 "
                           f"[{self.lower}, {self.upper}]（下界 > 上界），"
                           "与单程耗时非负矛盾",
            })
        return issues

    def to_view(self) -> dict[str, Any]:
        issues = self.structural_issues()
        return {
            "id": self.id,
            "src": self.src,
            "dst": self.dst,
            "t_req_send_src": self.t_req_send_src,
            "t_req_recv_dst": self.t_req_recv_dst,
            "t_resp_send_dst": self.t_resp_send_dst,
            "t_resp_recv_src": self.t_resp_recv_src,
            "lower": self.lower,
            "upper": self.upper,
            "interval": [self.lower, self.upper],
            "source": self.source,
            "batch_id": self.batch_id,
            "structural_issues": issues,
            "consistent": not issues,
        }


# ---------------------------------------------------------------------------
# 上传解析（兼容常见字段别名与嵌套写法）
# ---------------------------------------------------------------------------

_TIME_KEYS = {
    "t_req_send_src": ("t_req_send_src", "req_send_src", "req_send", "request_send_ms",
                       "request_send", "req_sent_at_src", "t1", "send_ms"),
    "t_req_recv_dst": ("t_req_recv_dst", "req_recv_dst", "req_recv", "request_recv_ms",
                       "request_received_ms", "request_recv", "req_received_at_dst", "t2",
                       "recv_ms"),
    "t_resp_send_dst": ("t_resp_send_dst", "resp_send_dst", "resp_send", "response_send_ms",
                         "response_send", "resp_sent_at_dst", "t3"),
    "t_resp_recv_src": ("t_resp_recv_src", "resp_recv_src", "resp_recv", "response_recv_ms",
                         "response_received_ms", "response_recv", "resp_received_at_src", "t4"),
}
_HOST_KEYS = {
    "src": ("src_host", "source_host", "origin_host", "src", "source", "origin",
            "client_host", "a_host", "a"),
    "dst": ("dst_host", "dest_host", "destination_host", "dst", "dest", "destination",
            "server_host", "b_host", "b"),
    "id": ("id", "probe_id", "name", "probe"),
}
_EVENT_KEYS = {
    "id": ("id", "event_id", "name"),
    "host": ("host", "hostname", "host_name", "source_host"),
    "ts_ms": ("ts_ms", "timestamp_ms", "ts", "time_ms", "local_ms", "local_timestamp_ms",
              "timestamp", "time"),
    "type": ("type", "kind", "event_type", "category"),
    "message": ("message", "msg", "detail", "description", "text"),
    "level": ("level", "severity"),
}


def _coerce_ms(value: Any) -> int | None:
    """把毫秒时刻规整为 int；接受整数、整值浮点与纯数字字符串。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return int(value)
        return None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            return int(s)
        except ValueError:
            try:
                f = float(s)
            except ValueError:
                return None
            if math.isfinite(f) and f.is_integer():
                return int(f)
    return None


def _pick(raw: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for k in keys:
        if k in raw and raw[k] is not None:
            return raw[k]
    return None


def _extract_endpoint_times(raw: dict[str, Any]) -> dict[str, Any]:
    """兼容 {"a": {"host":..., "req_send_ms":...}, "b": {...}} 嵌套写法。"""
    out: dict[str, Any] = {}
    a = raw.get("a") if isinstance(raw.get("a"), dict) else None
    b = raw.get("b") if isinstance(raw.get("b"), dict) else None
    if a is not None:
        out["src_nested_host"] = _pick(a, ("host", "hostname", "name"))
        for key, aliases in (
            ("t_req_send_src", ("req_send_ms", "request_send_ms", "send_ms", "req_send")),
            ("t_resp_recv_src", ("resp_recv_ms", "response_recv_ms", "recv_ms", "resp_recv")),
        ):
            v = _pick(a, aliases)
            if v is not None:
                out[key] = v
    if b is not None:
        out["dst_nested_host"] = _pick(b, ("host", "hostname", "name"))
        for key, aliases in (
            ("t_req_recv_dst", ("req_recv_ms", "request_recv_ms", "recv_ms", "req_recv")),
            ("t_resp_send_dst", ("resp_send_ms", "response_send_ms", "send_ms", "resp_send")),
        ):
            v = _pick(b, aliases)
            if v is not None:
                out[key] = v
    return out


def parse_event(raw: Any, index: int) -> tuple[Event | None, list[dict[str, str]]]:
    issues: list[dict[str, str]] = []
    if not isinstance(raw, dict):
        return None, [{"code": "event_not_object",
                       "message": f"第 {index + 1} 条事件不是对象：{type(raw).__name__}"}]
    eid = _pick(raw, _EVENT_KEYS["id"])
    if eid is None or str(eid).strip() == "":
        eid = f"event-{index + 1}"
        issues.append({"code": "event_id_generated",
                       "message": f"第 {index + 1} 条事件缺少 id，已自动编号为 {eid}"})
    host = _pick(raw, _EVENT_KEYS["host"])
    if host is None or str(host).strip() == "":
        issues.append({"code": "event_host_missing",
                       "message": f"事件 {eid} 缺少主机名，已跳过"})
        return None, issues
    ts = _coerce_ms(_pick(raw, _EVENT_KEYS["ts_ms"]))
    if ts is None:
        issues.append({"code": "event_ts_invalid",
                       "message": f"事件 {eid}（主机 {host}）的本地毫秒时刻无法解析，已跳过"})
        return None, issues
    etype = _pick(raw, _EVENT_KEYS["type"]) or "event"
    message = _pick(raw, _EVENT_KEYS["message"]) or ""
    level = _pick(raw, _EVENT_KEYS["level"]) or "info"
    return Event(id=str(eid), host=str(host), ts_ms=ts, type=str(etype),
                 message=str(message), level=str(level)), issues


def parse_probe(raw: Any, index: int, *, source: str = "original",
                batch_id: str | None = None) -> tuple[Probe | None, list[dict[str, str]]]:
    issues: list[dict[str, str]] = []
    if not isinstance(raw, dict):
        return None, [{"code": "probe_not_object",
                       "message": f"第 {index + 1} 条探测不是对象：{type(raw).__name__}"}]

    nested = _extract_endpoint_times(raw)

    pid = _pick(raw, _HOST_KEYS["id"])
    if pid is None or str(pid).strip() == "":
        pid = f"probe-{index + 1}"
        issues.append({"code": "probe_id_generated",
                       "message": f"第 {index + 1} 条探测缺少 id，已自动编号为 {pid}"})

    src = _pick(raw, _HOST_KEYS["src"])
    dst = _pick(raw, _HOST_KEYS["dst"])
    # 兼容 {"a": {"host": ...}} 嵌套写法：别名 "a"/"b" 可能取到对象本身。
    if isinstance(src, dict):
        src = _pick(src, ("host", "hostname", "name"))
    if isinstance(dst, dict):
        dst = _pick(dst, ("host", "hostname", "name"))
    if src is None:
        src = nested.get("src_nested_host")
    if dst is None:
        dst = nested.get("dst_nested_host")
    if src is None or str(src).strip() == "" or dst is None or str(dst).strip() == "":
        issues.append({"code": "probe_host_missing",
                       "message": f"探测 {pid} 缺少两端主机名（src/dst），已跳过"})
        return None, issues

    values: dict[str, int] = {}
    for field_name, aliases in _TIME_KEYS.items():
        v = _pick(raw, aliases)
        if v is None and field_name in nested:
            v = nested[field_name]
        ms = _coerce_ms(v)
        if ms is None:
            issues.append({"code": "probe_time_invalid",
                           "message": f"探测 {pid} 的四个时刻之一（{field_name}）"
                                      "缺失或不是毫秒整数，已跳过该探测"})
            return None, issues
        values[field_name] = ms

    probe = Probe(
        id=str(pid), src=str(src), dst=str(dst), source=source, batch_id=batch_id,
        **values,
    )
    # 结构性矛盾作为问题带回，但仍保留探测参与负环定位。
    issues.extend(probe.structural_issues())
    return probe, issues


def parse_events(raw_list: Iterable[Any]) -> tuple[list[Event], list[dict[str, str]]]:
    events: list[Event] = []
    issues: list[dict[str, str]] = []
    for i, raw in enumerate(raw_list):
        ev, iss = parse_event(raw, i)
        issues.extend(iss)
        if ev is not None:
            events.append(ev)
    return events, issues


def parse_probes(raw_list: Iterable[Any], *, source: str = "original",
                 batch_id: str | None = None) -> tuple[list[Probe], list[dict[str, str]]]:
    probes: list[Probe] = []
    issues: list[dict[str, str]] = []
    for i, raw in enumerate(raw_list):
        pr, iss = parse_probe(raw, i, source=source, batch_id=batch_id)
        issues.extend(iss)
        if pr is not None:
            probes.append(pr)
    return probes, issues


def extract_records(payload: Any) -> tuple[list[Any], list[Any]]:
    """从上传 JSON 中取出 (events_raw, probes_raw)。

    支持：
      * {"events": [...], "probes": [...]} 合并包；
      * 单独的事件数组 / 探测数组（调用方按场景指定类型）；
      * 顶层就是数组。
    """
    if isinstance(payload, list):
        return list(payload), []
    if isinstance(payload, dict):
        ev = payload.get("events")
        pr = payload.get("probes")
        if ev is None and isinstance(payload.get("event_logs"), list):
            ev = payload["event_logs"]
        if pr is None and isinstance(payload.get("probe_records"), list):
            pr = payload["probe_records"]
        return (list(ev) if isinstance(ev, list) else []), \
               (list(pr) if isinstance(pr, list) else [])
    return [], []


# ---------------------------------------------------------------------------
# 约束图、负环与冲突定位
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Edge:
    u: str
    v: str
    weight: int
    probe_id: str
    constraint: str   # "upper:o_dst-o_src<=U" / "lower:o_dst-o_src>=L"

    def to_view(self) -> dict[str, Any]:
        return {"from": self.u, "to": self.v, "weight": self.weight,
                "probe_id": self.probe_id, "constraint": self.constraint}


def build_edges(probes: Iterable[Probe]) -> list[Edge]:
    edges: list[Edge] = []
    for p in probes:
        edges.append(Edge(
            p.src, p.dst, p.upper, p.id,
            f"o_{p.dst} - o_{p.src} <= U={p.upper}",
        ))
        edges.append(Edge(
            p.dst, p.src, -p.lower, p.id,
            f"o_{p.dst} - o_{p.src} >= L={p.lower}  (即 o_{p.src}-o_{p.dst}<={-p.lower})",
        ))
    return edges


def all_hosts(probes: Iterable[Probe], events: Iterable[Event] | None = None) -> list[str]:
    hosts: set[str] = set()
    for p in probes:
        hosts.add(p.src)
        hosts.add(p.dst)
    for e in events or []:
        hosts.add(e.host)
    return sorted(hosts)


def _negative_cycle_edges(hosts: list[str], edges: list[Edge]) -> list[Edge] | None:
    """Bellman-Ford（超级源向所有节点连权 0 边）抽取一条负环上的边。"""
    n = len(hosts)
    if n == 0 or not edges:
        return None
    dist = {h: 0 for h in hosts}
    pred: dict[str, tuple[str, Edge]] = {}
    for _ in range(n):
        changed = False
        for e in edges:
            nd = dist[e.u] + e.weight
            if nd < dist[e.v]:
                dist[e.v] = nd
                pred[e.v] = (e.u, e)
                changed = True
        if not changed:
            return None  # 没有负环
    # 第 n 轮仍可松弛 => 存在负环；找一个可继续松弛的节点。
    trigger: str | None = None
    for e in edges:
        if dist[e.u] + e.weight < dist[e.v]:
            trigger = e.v
            break
    if trigger is None:
        return None
    # 沿前驱走 n 步，必进入环。
    y = trigger
    for _ in range(n):
        if y in pred:
            y = pred[y][0]
    cycle: list[Edge] = []
    cur = y
    while True:
        if cur not in pred:
            return None
        u, e = pred[cur]
        cycle.append(e)
        cur = u
        if cur == y:
            break
    return cycle


def find_conflicts(probes: list[Probe]) -> dict[str, Any]:
    """检测矛盾并返回相互冲突的探测清单。

    返回 ``feasible``、``conflicts``（冲突组列表）与结构性问题汇总。
    """
    structural = [
        {"probe_id": p.id, "batch_id": p.batch_id, "source": p.source,
         "issues": p.structural_issues()}
        for p in probes if p.structural_issues()
    ]
    edges = build_edges(probes)
    hosts = all_hosts(probes)
    cycle = _negative_cycle_edges(hosts, edges)

    if cycle is None:
        return {
            "feasible": True,
            "conflicts": [],
            "structural_issues": structural,
            "edge_count": len(edges),
        }

    cycle_probe_ids: list[str] = []
    for e in cycle:
        if e.probe_id not in cycle_probe_ids:
            cycle_probe_ids.append(e.probe_id)

    probe_by_id = {p.id: p for p in probes}

    # 留一法：逐个移除环上探测，若图恢复可行，则该探测是关键冲突方。
    resolving: list[str] = []
    for pid in cycle_probe_ids:
        remaining = [p for p in probes if p.id != pid]
        if _negative_cycle_edges(all_hosts(remaining), build_edges(remaining)) is None:
            resolving.append(pid)

    conflict_probes = []
    for pid in cycle_probe_ids:
        p = probe_by_id.get(pid)
        if p is None:
            continue
        conflict_probes.append({
            "probe_id": pid,
            "source": p.source,
            "batch_id": p.batch_id,
            "src": p.src,
            "dst": p.dst,
            "interval": [p.lower, p.upper],
            "structural_issues": [i["message"] for i in p.structural_issues()],
            "is_resolving": pid in resolving,
        })

    cycle_steps = [e.to_view() for e in cycle]
    group = {
        "code": "negative_cycle",
        "summary": "探测约束构成负环：在“单程耗时非负、各主机偏差固定”的模型下"
                   "不存在满足全部探测的时钟偏差，下列探测相互冲突。",
        "probe_ids": cycle_probe_ids,
        "resolving_probe_ids": resolving,
        "probes": conflict_probes,
        "cycle": cycle_steps,
        "structural_issues": structural,
    }
    return {
        "feasible": False,
        "conflicts": [group],
        "structural_issues": structural,
        "edge_count": len(edges),
    }


def shortest_paths_from(source: str, hosts: list[str], edges: list[Edge]
                        ) -> tuple[dict[str, int], dict[str, list[dict[str, Any]]]]:
    """Bellman-Ford 求 source 到各主机最短距离，并返回边链（仅在可行图上调用）。"""
    dist = {h: INF for h in hosts}
    dist[source] = 0
    pred: dict[str, tuple[str, Edge]] = {}
    for _ in range(max(0, len(hosts) - 1)):
        changed = False
        for e in edges:
            if dist[e.u] == INF:
                continue
            nd = dist[e.u] + e.weight
            if nd < dist[e.v]:
                dist[e.v] = nd
                pred[e.v] = (e.u, e)
                changed = True
        if not changed:
            break

    def chain(target: str) -> list[dict[str, Any]] | None:
        if target == source:
            return []
        if target not in pred:
            return None
        steps: list[dict[str, Any]] = []
        cur = target
        guard = 0
        while cur != source:
            if cur not in pred or guard > len(hosts) + 2:
                return None
            u, e = pred[cur]
            steps.append({
                "from": u, "to": cur, "weight": e.weight,
                "probe_id": e.probe_id, "constraint": e.constraint,
            })
            cur = u
            guard += 1
        steps.reverse()
        return steps

    chains = {h: chain(h) for h in hosts}
    return dist, chains


# ---------------------------------------------------------------------------
# 事件对核对
# ---------------------------------------------------------------------------

def _verdict_label(code: str) -> str:
    return {
        DECISIVE_B_BEFORE_A: "B 严格早于 A",
        DECISIVE_B_AFTER_A: "B 严格晚于 A",
        UNDETERMINED: "范围包含零，无法判定严格先后",
        MISSING_EVIDENCE: "探测不连通，缺少时钟证据",
        CONFLICT: "探测矛盾，无法推算",
    }[code]


def evaluate_pair(events_by_id: dict[str, Event], probes: list[Probe],
                   event_a_id: str, event_b_id: str) -> dict[str, Any]:
    """计算两条事件在给定探测集合下的真实时间差范围。"""
    a = events_by_id.get(event_a_id)
    b = events_by_id.get(event_b_id)
    if a is None or b is None:
        return {"status": "error", "message": "所选事件不存在"}

    base: dict[str, Any] = {
        "event_a": a.to_view(),
        "event_b": b.to_view(),
        "raw_local_diff_ms": b.ts_ms - a.ts_ms,
        "verdict_label": "",
    }

    # 同一主机：固定偏差在差值中完全抵消，本地毫秒差就是真实差，无需探测。
    if a.host == b.host:
        d = b.ts_ms - a.ts_ms
        status = _classify(d, d)
        base.update({
            "status": status,
            "verdict_label": _verdict_label(status),
            "same_host": True,
            "offset_diff_range": [0, 0],
            "true_diff_range": [d, d],
            "method": "同一主机，时钟偏差抵消，直接比较本地毫秒时刻",
            "bound_chains": {"upper": [], "lower": []},
            "conflicts": [],
            "feasible": True,
        })
        return base

    conflict_report = find_conflicts(probes)
    if not conflict_report["feasible"]:
        base.update({
            "status": CONFLICT,
            "verdict_label": _verdict_label(CONFLICT),
            "same_host": False,
            "offset_diff_range": None,
            "true_diff_range": None,
            "method": "探测集合存在矛盾，约束无解",
            "bound_chains": {"upper": [], "lower": []},
            "conflicts": conflict_report["conflicts"],
            "structural_issues": conflict_report["structural_issues"],
            "feasible": False,
        })
        return base

    hosts = all_hosts(probes, [a, b])
    edges = build_edges(probes)
    ha, hb = a.host, b.host

    dist_from_a, chains_a = shortest_paths_from(ha, hosts, edges)
    dist_from_b, chains_b = shortest_paths_from(hb, hosts, edges)

    hi_x = dist_from_a.get(hb, INF)          # X = o_b - o_a <= hi
    w_ba = dist_from_b.get(ha, INF)          # o_a - o_b <= w_ba
    if hi_x == INF or w_ba == INF:
        reachable_from_a = sorted(h for h, d in dist_from_a.items() if d != INF)
        reachable_from_b = sorted(h for h, d in dist_from_b.items() if d != INF)
        base.update({
            "status": MISSING_EVIDENCE,
            "verdict_label": _verdict_label(MISSING_EVIDENCE),
            "same_host": False,
            "offset_diff_range": None,
            "true_diff_range": None,
            "method": f"事件主机 {ha} 与 {hb} 之间没有可用的探测连通路径",
            "host_reachability": {
                "from_a_host": ha, "reachable": reachable_from_a,
                "from_b_host": hb, "reachable": reachable_from_b,
            },
            "bound_chains": {"upper": [], "lower": []},
            "conflicts": [],
            "feasible": True,
        })
        return base

    lo_x = -w_ba                             # X >= -dist(b->a)
    raw = b.ts_ms - a.ts_ms
    d_lo = raw - hi_x                        # D = raw - X，X 最大时 D 最小
    d_hi = raw - lo_x                        # X 最小时 D 最大
    status = _classify(d_lo, d_hi)

    base.update({
        "status": status,
        "verdict_label": _verdict_label(status),
        "same_host": False,
        "offset_diff_range": [lo_x, hi_x],
        "true_diff_range": [d_lo, d_hi],
        "method": (
            f"由探测约束得 {lo_x} <= o_{hb} - o_{ha} <= {hi_x} ms；"
            f"真实差 D = (t_B-t_A) - (o_{hb}-o_{ha}) = {raw} - X，"
            f"故 D ∈ [{d_lo}, {d_hi}] ms（D = T_B - T_A）"
        ),
        "bound_chains": {
            # 上界链：ha -> hb 的最短路，给出 X 的上界 hi_x
            "upper": chains_a.get(hb) or [],
            # 下界链：hb -> ha 的最短路，权和 w_ba，给出 X 的下界 -w_ba
            "lower": chains_b.get(ha) or [],
        },
        "conflicts": [],
        "feasible": True,
    })
    return base


def _classify(d_lo: int, d_hi: int) -> str:
    if d_lo > 0:
        return DECISIVE_B_AFTER_A
    if d_hi < 0:
        return DECISIVE_B_BEFORE_A
    return UNDETERMINED


def summarize_probe_graph(probes: list[Probe]) -> dict[str, Any]:
    """给页面的探测图概览：主机、连通分量、冲突状态。"""
    report = find_conflicts(probes)
    hosts = all_hosts(probes)
    # 无向连通分量（每条探测两端连通）。
    adj: dict[str, set[str]] = {h: set() for h in hosts}
    for p in probes:
        if p.src in adj and p.dst in adj:
            adj[p.src].add(p.dst)
            adj[p.dst].add(p.src)
    seen: set[str] = set()
    components: list[list[str]] = []
    for h in hosts:
        if h in seen:
            continue
        stack = [h]
        comp: list[str] = []
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            comp.append(cur)
            stack.extend(adj[cur] - seen)
        components.append(sorted(comp))
    return {
        "hosts": hosts,
        "components": components,
        "probe_count": len(probes),
        "feasible": report["feasible"],
        "conflict_count": len(report["conflicts"]),
    }
