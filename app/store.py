"""复盘工作区与补交探测的状态管理（进程内存储，单 worker 部署）。

状态机
------
* 初始上传的事件与探测构成 ``base_probes``，即“原记录”。
* 每次补交生成一个 ``pending`` 批次：校验完成前，核对始终使用
  ``base_probes`` + 已 ``verified`` 的历史批次，pending 批次不参与推算。
* 执行校验时，先把批次置为 ``verifying``，在**不持有状态锁**的情况下对候选
  合并集（原记录 + 已通过批次 + 本批次）做全局一致性检查：
    - 通过 => 批次 ``verified``，此后核对使用合并记录；
    - 失败 => 批次 ``rejected``，返回相互冲突的探测，有效记录保持不变，
      原结论继续保留。

并发约定
--------
* ``state_lock`` 只保护工作区状态的读写，临界区都很短；补交批次进入
  ``verifying`` 后，求解在锁外进行。因此校验再慢也不会让核对排队等待。
* ``verify_lock`` 只串行化同一工作区的多次“校验计算”。两批同时校验时，
  后进入者在先进入者提交后重新构造候选集，因而：
    - 相容的两批都能并入；
    - 分开可行、合起来矛盾时只并入先完成的一批，另一批被拒绝并列出
      冲突探测（含两批自己的探测）。
* 核对用 ``snapshot()`` 在 ``state_lock`` 内一次性复制“有效探测 + 批次状态
  + 修订号”，之后所有计算都基于该快照。响应里的时间差范围、所用探测、
  批次状态和 ``using`` 均来自同一快照，不会把旧范围标成合并结果。
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from . import solver


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


@dataclass
class SupplementBatch:
    id: str
    filename: str
    probes: list[solver.Probe]
    issues: list[dict[str, str]]
    created_at: str
    status: str = "pending"          # pending | verifying | verified | rejected
    verified_at: str | None = None
    verifying_since: str | None = None
    verification: dict[str, Any] | None = None

    def to_view(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "filename": self.filename,
            "status": self.status,
            "created_at": self.created_at,
            "verified_at": self.verified_at,
            "verifying_since": self.verifying_since,
            "probe_count": len(self.probes),
            "probe_ids": [p.id for p in self.probes],
            "probes": [p.to_view() for p in self.probes],
            "issues": self.issues,
            "verification": self.verification,
        }


@dataclass
class Workspace:
    id: str
    name: str
    created_at: str
    events: list[solver.Event]
    base_probes: list[solver.Probe]
    parse_issues: list[dict[str, str]] = field(default_factory=list)
    source_kind: str = "upload"      # sample | upload
    batches: list[SupplementBatch] = field(default_factory=list)
    # state_lock：短临界区，保护 events/probes/batches/status/revision 的一致性；
    # verify_lock：串行化校验计算（可较慢），但绝不与 state_lock 的短临界区混用。
    state_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    verify_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    revision: int = 0                # 每次状态迁移 +1，用于快照时点审计

    def events_by_id(self) -> dict[str, solver.Event]:
        return {e.id: e for e in self.events}

    def effective_probes(self) -> list[solver.Probe]:
        """当前核对应使用的探测：原记录 + 所有校验通过的补交批次。"""
        with self.state_lock:
            probes = list(self.base_probes)
            for b in self.batches:
                if b.status == "verified":
                    probes.extend(b.probes)
            return probes

    def pending_batches(self) -> list[SupplementBatch]:
        with self.state_lock:
            return [b for b in self.batches if b.status in ("pending", "verifying")]

    def snapshot(self) -> dict[str, Any]:
        """在单一锁临界区内抓取核对所需的一致状态。

        返回的 ``base_probes`` / ``effective_probes`` 都是列表副本；批次状态、
        有效探测 id 与 ``revision`` 全部对应该时点。调用方在锁外计算，响应
        不再混入之后提交的校验结果。
        """
        with self.state_lock:
            verified = [b for b in self.batches if b.status == "verified"]
            pending = [b for b in self.batches if b.status in ("pending", "verifying")]
            base = list(self.base_probes)
            effective = list(base)
            for b in verified:
                effective.extend(b.probes)
            return {
                "revision": self.revision,
                "captured_at": _now(),
                "using": "merged" if verified else "original",
                "base_probes": base,
                "effective_probes": effective,
                "base_probe_ids": [p.id for p in base],
                "effective_probe_ids": [p.id for p in effective],
                "pending_batches": [{
                    "id": b.id,
                    "filename": b.filename,
                    "status": b.status,
                    "created_at": b.created_at,
                    "verifying_since": b.verifying_since,
                } for b in pending],
                "verified_batches": [{
                    "id": b.id,
                    "filename": b.filename,
                    "status": b.status,
                    "verified_at": b.verified_at,
                } for b in verified],
            }

    def to_view(self) -> dict[str, Any]:
        # 只在状态锁内复制，图摘要（可能触发负环/留一法计算）放到锁外，
        # 避免页面刷新把正在进行的核对或校验堵在状态锁上。
        with self.state_lock:
            revision = self.revision
            events_view = [e.to_view() for e in self.events]
            probes_view = [p.to_view() for p in self.base_probes]
            batches_view = [b.to_view() for b in self.batches]
            base = list(self.base_probes)
            effective = list(base)
            for b in self.batches:
                if b.status == "verified":
                    effective.extend(b.probes)
            effective_ids = [p.id for p in effective]
        return {
            "id": self.id,
            "name": self.name,
            "created_at": self.created_at,
            "source_kind": self.source_kind,
            "revision": revision,
            "events": events_view,
            "probes": probes_view,
            "parse_issues": list(self.parse_issues),
            "batches": batches_view,
            "effective_probe_ids": effective_ids,
            "graph": solver.summarize_probe_graph(effective),
            "base_graph": solver.summarize_probe_graph(base),
        }


class WorkspaceStore:
    def __init__(self) -> None:
        self._workspaces: dict[str, Workspace] = {}
        self._lock = threading.RLock()

    def create(self, *, name: str, events: list[solver.Event],
               probes: list[solver.Probe], parse_issues: list[dict[str, str]] | None = None,
               source_kind: str = "upload") -> Workspace:
        ws = Workspace(
            id=_new_id("ws"),
            name=name or "未命名复盘",
            created_at=_now(),
            events=events,
            base_probes=probes,
            parse_issues=parse_issues or [],
            source_kind=source_kind,
        )
        with self._lock:
            self._workspaces[ws.id] = ws
        return ws

    def get(self, wid: str | None) -> Workspace | None:
        if not wid:
            return None
        with self._lock:
            return self._workspaces.get(wid)

    def add_batch(self, ws: Workspace, *, filename: str,
                  raw_probes: list[Any]) -> SupplementBatch:
        probes, issues = solver.parse_probes(
            raw_probes, source="supplement",
        )
        # 重新打上批次 id（parse 时还没有批次号）。
        batch_id = _new_id("sup")
        probes = [
            solver.Probe(
                id=p.id, src=p.src, dst=p.dst,
                t_req_send_src=p.t_req_send_src,
                t_req_recv_dst=p.t_req_recv_dst,
                t_resp_send_dst=p.t_resp_send_dst,
                t_resp_recv_src=p.t_resp_recv_src,
                source="supplement", batch_id=batch_id,
            )
            for p in probes
        ]
        batch = SupplementBatch(
            id=batch_id, filename=filename or "补交探测",
            probes=probes, issues=issues, created_at=_now(),
        )
        with ws.state_lock:
            ws.batches.append(batch)
            ws.revision += 1
        return batch

    @staticmethod
    def _blocking_issues(batch: SupplementBatch) -> list[dict[str, str]]:
        return [i for i in batch.issues
                if i.get("code") in ("probe_not_object", "probe_host_missing",
                                     "probe_time_invalid")]

    def verify_batch(self, ws: Workspace, batch_id: str, *,
                     compute_hook: Any = None) -> SupplementBatch | None:
        """执行补交校验；计算在状态锁之外，提交在状态锁内原子完成。

        ``compute_hook`` 为可选的演示/测试钩子，在候选集确定、批次已进入
        ``verifying`` 之后、求解之前调用；生产路径不设置。
        """
        with ws.verify_lock:
            # 1) 短临界区：占位为 verifying，并构造候选集。
            #    同一批次的并发校验请求会在 verify_lock 上排队；先到者提交后，
            #    后到者在此看到 verified/rejected 并直接返回该结果。
            with ws.state_lock:
                batch = next((b for b in ws.batches if b.id == batch_id), None)
                if batch is None:
                    return None
                if batch.status in ("verified", "rejected"):
                    return batch
                if batch.status != "verifying":
                    batch.status = "verifying"
                    batch.verifying_since = _now()
                    ws.revision += 1
                candidate = list(ws.base_probes) + [
                    p for b in ws.batches if b.status == "verified" for p in b.probes
                ] + list(batch.probes)
                revision_before = ws.revision
                started_at = batch.verifying_since or _now()

            # 2) 锁外做可能较慢的全局一致性检查；核对仍可并发读取状态。
            #    若该批次在排队期间已被丢弃，则放弃本次校验。
            with ws.state_lock:
                alive = batch in ws.batches
            if alive and compute_hook is not None:
                compute_hook(ws.id, batch.id, len(candidate))
            report = solver.find_conflicts(candidate)

            # 3) 原子提交。verify_lock 保证期间没有其他批次提交；add/discard 只会
            #    减少候选集（子集仍可行），不会让“已判可行”的结果变成矛盾。
            with ws.state_lock:
                if batch not in ws.batches:
                    return None
                batch.verifying_since = None
                blocking_issues = self._blocking_issues(batch)
                if not report["feasible"] or blocking_issues:
                    batch.status = "rejected"
                    batch.verified_at = _now()
                    batch.verification = {
                        "ok": False,
                        "reason": "conflict" if not report["feasible"] else "invalid_records",
                        "message": ("校验未通过：合并后的探测记录存在矛盾，"
                                    "未并入有效记录；原结论继续保留。"
                                    if not report["feasible"]
                                    else "校验未通过：补交探测存在无法解析或关键字段缺失的记录。"),
                        "conflicts": report["conflicts"],
                        "structural_issues": report["structural_issues"],
                        "blocking_issues": blocking_issues,
                        "candidate_probe_ids": [p.id for p in candidate],
                        "merged_probe_count": len(candidate),
                        "started_at": started_at,
                        "finished_at": batch.verified_at,
                        "state_revision_before": revision_before,
                    }
                else:
                    batch.status = "verified"
                    batch.verified_at = _now()
                    batch.verification = {
                        "ok": True,
                        "message": "校验通过：补交探测与原记录及已通过的补交记录一致，"
                                    "已合并，后续核对使用合并后的记录。",
                        "conflicts": [],
                        "candidate_probe_ids": [p.id for p in candidate],
                        "merged_probe_count": len(candidate),
                        "started_at": started_at,
                        "finished_at": batch.verified_at,
                        "state_revision_before": revision_before,
                    }
                ws.revision += 1
                batch.verification["state_revision_after"] = ws.revision
                return batch

    def discard_batch(self, ws: Workspace, batch_id: str) -> str:
        """丢弃批次。返回 ``ok`` / ``not_found`` / ``verifying``。

        正在校验的批次不允许丢弃，避免校验提交时状态已被删除。
        """
        with ws.state_lock:
            batch = next((b for b in ws.batches if b.id == batch_id), None)
            if batch is None:
                return "not_found"
            if batch.status == "verifying":
                return "verifying"
            ws.batches = [b for b in ws.batches if b.id != batch_id]
            ws.revision += 1
            return "ok"
