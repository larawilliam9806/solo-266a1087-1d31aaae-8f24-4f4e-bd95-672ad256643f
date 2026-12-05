#!/usr/bin/env python3
"""生成可直接载入的复盘样例（samples/incident.json 等）。

所有时间差均由显式的“真实时刻 + 固定主机偏差 + 非负单程时延”构造，
因此样例的预期结论可以手算复核：

  主机偏差 o（本地 = 真实 + o，毫秒）：
      gateway-01    +120
      mesh-relay-03  -40
      downstream-02 +250
      billing-04    +500（无任何探测覆盖 -> 用于演示“缺证”）

  探测 P1：gateway-01 <-> mesh-relay-03（两跳中的第一跳）
  探测 P2：mesh-relay-03 <-> downstream-02（第二跳）
  => 事件 E01(gateway 重试, 真实 15000) 与 E02(下游断连, 真实 14000)
     的真实差 D = T_E02 - T_E01 = -1000 ms。
     推算区间约 [-1050, -930]，确定“下游断连严格早于网关重试”。

  E06(下游重连, 真实 15000) 与 E01 真实同时，但多跳给出的偏差范围
  不足以排除 ±，故 E01/E06 的范围包含 0，演示“无法判定严格先后”。

  supplement_ok：gateway-01 <-> downstream-02 直连紧区间探测，
     校验通过后把 E01/E02 范围收紧到 [-1010, -988]。
  supplement_peer_ok：再来一条直连探测，单独与主样例一致，且与
     supplement_ok 相容；两批同时校验时应都并入（范围进一步收紧到
     [-1005, -995]）。
  supplement_peer_bad：直连探测声称 [150,170]，单独与主样例一致，
     但与 supplement_ok 的 [118,140] 互斥；两批同时校验时只并入先完成
     的一批，另一批被拒绝并列出两批各自的探测。
  supplement_bad：声称 gateway-01/downstream-02 偏差差在 [500,600]，
     与原多跳约束 [60,180] 形成负环，校验应拦截并列出冲突探测。
  supplement_invalid：单条探测自身 L > U（空区间）。

运行：python3 scripts/build_sample.py
"""

from __future__ import annotations

import json
from pathlib import Path

BASE = 1_730_000_000_000  # 2024-10-28 附近的 epoch 毫秒，仅为让时刻像真实日志

OFFSET = {
    "gateway-01": 120,
    "mesh-relay-03": -40,
    "downstream-02": 250,
    "billing-04": 500,
}


def probe(pid, src, dst, t_req_send_true, d_ab, proc_dst, d_ba, note=""):
    """按物理模型生成一条探测的四个本地毫秒时刻。"""
    t1 = t_req_send_true                 # 请求在 src 真实发出
    t2 = t1 + d_ab                       # 请求在 dst 真实到达（单程 d_ab）
    t3 = t2 + proc_dst                   # 应答在 dst 真实发出（处理耗时）
    t4 = t3 + d_ba                       # 应答在 src 真实到达（单程 d_ba）
    oa, ob = OFFSET[src], OFFSET[dst]
    return {
        "id": pid,
        "src_host": src,
        "dst_host": dst,
        "t_req_send_src": BASE + t1 + oa,
        "t_req_recv_dst": BASE + t2 + ob,
        "t_resp_send_dst": BASE + t3 + ob,
        "t_resp_recv_src": BASE + t4 + oa,
        "note": note,
    }


def event(eid, host, true_t, etype, message, level="info"):
    return {
        "id": eid,
        "host": host,
        "ts_ms": BASE + true_t + OFFSET[host],
        "type": etype,
        "message": message,
        "level": level,
    }


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    out = root / "samples"
    out.mkdir(parents=True, exist_ok=True)

    p1 = probe(
        "probe-gw-relay-01", "gateway-01", "mesh-relay-03",
        t_req_send_true=10_000, d_ab=30, proc_dst=5, d_ba=45,
        note="网关到网格中继的往返探测（第一跳）",
    )
    p2 = probe(
        "probe-relay-ds-01", "mesh-relay-03", "downstream-02",
        t_req_send_true=20_000, d_ab=20, proc_dst=8, d_ba=25,
        note="网格中继到下游支付服务的往返探测（第二跳）",
    )

    events = [
        event("evt-gw-timeout-01", "gateway-01", 13_000, "gateway_timeout",
              "调用 payment-svc /pay 响应超时（timeout=800ms），开始重试", "warning"),
        event("evt-ds-disconnect-01", "downstream-02", 14_000, "downstream_disconnect",
              "与 gateway-01 的 TCP 连接被对端重置（RST），连接池摘除 10.20.0.8:8080",
              "critical"),
        event("evt-relay-pool-01", "mesh-relay-03", 14_500, "relay_pool_exhausted",
              "到 downstream-02 的连接池可用连接数降为 0", "warning"),
        event("evt-gw-retry-01", "gateway-01", 15_000, "gateway_retry",
              "POST /api/pay 第 2 次重试（retry_count=2），随后返回 502", "error"),
        event("evt-ds-reconnect-01", "downstream-02", 15_000, "downstream_reconnect",
              "支付通道重连成功，重新注册到服务网格", "info"),
        event("evt-billing-job-01", "billing-04", 14_800, "billing_job_start",
              "账单对账批处理开始（billing-04 上无任何探测覆盖）", "info"),
    ]

    incident = {
        "name": "GSB 复盘样例：网关重试与下游断连（跨主机多跳探测）",
        "description": (
            "网关 gateway-01 的重试日志与下游 downstream-02 的断连日志来自不同主机；"
            "两台主机之间没有直连探测，需经 mesh-relay-03 的两跳探测推算时间差。"
            "建议默认核对 evt-gw-retry-01（A）与 evt-ds-disconnect-01（B）。"
        ),
        "time_unit": "millisecond",
        "clock_offset_model": "每台主机在本次复盘内偏差固定，local_ms = true_ms + offset",
        "events": events,
        "probes": [p1, p2],
    }
    (out / "incident.json").write_text(
        json.dumps(incident, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 补交一致样例：直连紧区间探测，真实偏差 o_ds-o_gw = 130。
    p3 = probe(
        "probe-gw-ds-direct-ok", "gateway-01", "downstream-02",
        t_req_send_true=30_000, d_ab=10, proc_dst=10, d_ba=12,
        note="值班员补交的 gateway-01<->downstream-02 直连探测（紧区间）",
    )
    supplement_ok = {
        "name": "补交探测样例（一致）：网关与下游直连",
        "description": "校验通过后与原两跳记录合并，E01/E02 时间差范围将收紧到约 [-1010,-988] ms。",
        "probes": [p3],
    }
    (out / "supplement_ok.json").write_text(
        json.dumps(supplement_ok, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 补交相互相容样例：另一条直连探测，偏差真实 130，区间 [120,138]。
    # 单独与主样例可行；与 supplement_ok 的 [118,140] 交集非空，故两批可同时并入，
    # 合并后 X ∈ [120,138]，E01/E02 范围收紧到 [-1008, -990]。
    p4 = probe(
        "probe-gw-ds-direct-peer", "gateway-01", "downstream-02",
        t_req_send_true=60_000, d_ab=8, proc_dst=9, d_ba=10,
        note="第二批复交的直连探测（与第一批相容，可同时并入）",
    )
    supplement_peer_ok = {
        "name": "补交探测样例（相容第二批次）：与直连紧区间探测不矛盾",
        "description": "单独与主样例一致，且与 supplement_ok 相容；两批同时校验应都并入。",
        "probes": [p4],
    }
    (out / "supplement_peer_ok.json").write_text(
        json.dumps(supplement_peer_ok, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")

    # 补交两批互斥样例：声称偏差 [150,170]。
    # 单独与主样例 [60,180] 有交集（可行）；与 supplement_ok 的 [118,140] 无交集，
    # 故两批同时校验时只能并入一批，另一批应被拒绝并列出两批的探测。
    peer_bad = {
        "id": "probe-gw-ds-peer-conflict",
        "src_host": "gateway-01",
        "dst_host": "downstream-02",
        "t_req_send_src": BASE + 70_000,
        "t_req_recv_dst": BASE + 70_170,   # U = 170
        "t_resp_send_dst": BASE + 70_310,
        "t_resp_recv_src": BASE + 70_160,  # L = 150
        "note": "单独与主样例一致，但与 probe-gw-ds-direct-ok 的 [118,140] 互斥",
    }
    supplement_peer_bad = {
        "name": "补交探测样例（互斥第二批次）：单独可行、与第一批合起来矛盾",
        "description": "该探测声称 o_downstream-02 - o_gateway-01 ∈ [150,170] ms；"
                       "单独与原两跳记录 [60,180] 一致，但与 supplement_ok 的 "
                       "[118,140] 无交集。两批同时校验时只并入先完成的一批。",
        "probes": [peer_bad],
    }
    (out / "supplement_peer_bad.json").write_text(
        json.dumps(supplement_peer_bad, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")

    # 补交矛盾样例：手工构造区间 [500,600]，与原约束 X∈[60,180] 冲突。
    bad = {
        "id": "probe-gw-ds-conflict",
        "src_host": "gateway-01",
        "dst_host": "downstream-02",
        "t_req_send_src": BASE + 40_000,
        "t_req_recv_dst": BASE + 40_600,   # U = 600
        "t_resp_send_dst": BASE + 40_700,
        "t_resp_recv_src": BASE + 40_200,  # L = 500
        "note": "与原多跳探测推出的偏差范围矛盾（构造的冲突补交）",
    }
    supplement_bad = {
        "name": "补交探测样例（矛盾）：应被校验拦截并列出冲突探测",
        "description": "该探测声称 o_downstream-02 - o_gateway-01 ∈ [500,600] ms，"
                       "而原两跳记录给出 [60,180] ms，合并后出现负环。",
        "probes": [bad],
    }
    (out / "supplement_bad.json").write_text(
        json.dumps(supplement_bad, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 结构非法样例：同应答端顺序正常但 L > U（单程非负假设下不可能）。
    invalid = {
        "id": "probe-self-empty-interval",
        "src_host": "gateway-01",
        "dst_host": "billing-04",
        "t_req_send_src": BASE + 50_000,
        "t_req_recv_dst": BASE + 50_100,   # U = 100
        "t_resp_send_dst": BASE + 50_300,
        "t_resp_recv_src": BASE + 50_150,   # L = 150 > U
        "note": "区间下界大于上界的非法探测",
    }
    supplement_invalid = {
        "name": "补交探测样例（非法）：空偏差区间",
        "probes": [invalid],
    }
    (out / "supplement_invalid.json").write_text(
        json.dumps(supplement_invalid, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("generated:")
    for p in sorted(out.glob("*.json")):
        print(" -", p.relative_to(root), p.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
