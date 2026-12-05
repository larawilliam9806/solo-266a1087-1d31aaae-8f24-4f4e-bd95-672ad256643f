"""HTTP API：载入数据、反复核对事件对、补交探测与校验。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from flask import Blueprint, current_app, jsonify, request, session

from . import solver
from .store import WorkspaceStore

bp = Blueprint("api", __name__, url_prefix="/api")

SAMPLES_DIR = Path(__file__).resolve().parent.parent / "samples"
SAMPLE_FILES = {
    "incident": ("incident.json", "主样例：网关重试 vs 下游断连（含两跳探测）"),
    "supplement_ok": ("supplement_ok.json", "补交样例：直连探测，校验通过后收紧范围"),
    "supplement_bad": ("supplement_bad.json", "补交样例：与原记录矛盾，校验应拦截"),
    "supplement_invalid": ("supplement_invalid.json", "补交样例：单条探测区间为空"),
}


def store() -> WorkspaceStore:
    return current_app.extensions["workspace_store"]


def load_sample_payload(name: str) -> dict[str, Any]:
    fname, _ = SAMPLE_FILES[name]
    path = SAMPLES_DIR / fname
    if not path.exists():
        raise FileNotFoundError(f"样例文件不存在: {fname}")
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def resolve_wid(payload: dict[str, Any] | None = None) -> str | None:
    wid = request.headers.get("X-Workspace-Id")
    if not wid and payload:
        wid = payload.get("wid")
    if not wid:
        wid = session.get("wid")
    return wid


def get_workspace_or_404(wid: str | None):
    ws = store().get(wid)
    if ws is None:
        return None, (jsonify({"error": "工作区不存在或已过期，请重新载入数据"}), 404)
    return ws, None


def parse_json_body() -> dict[str, Any]:
    data = request.get_json(silent=True)
    if data is None:
        return {}
    if not isinstance(data, dict):
        return {"_raw": data}
    return data


def create_workspace_from_payload(payload: dict[str, Any], *, source_kind: str = "upload",
                                  name: str | None = None):
    """从 JSON 载荷创建工作区；支持 sample 快捷方式与多种包结构。"""
    if payload.get("sample"):
        sample_name = str(payload["sample"])
        if sample_name not in SAMPLE_FILES:
            raise FileNotFoundError(f"未知样例: {sample_name}")
        payload = load_sample_payload(sample_name)
        source_kind = "sample"
        name = name or payload.get("name") or SAMPLE_FILES[sample_name][1]

    events_raw, probes_raw = solver.extract_records(payload)
    events, event_issues = solver.parse_events(events_raw)
    probes, probe_issues = solver.parse_probes(probes_raw)
    issues = event_issues + probe_issues

    if not events:
        raise ValueError("没有解析到任何有效事件：事件需包含 id、host、ts_ms（本地毫秒时刻）")
    # 探测允许为空（此时任何跨主机核对都会提示缺证）。
    ws = store().create(
        name=name or str(payload.get("name") or "值班复盘"),
        events=events, probes=probes, parse_issues=issues, source_kind=source_kind,
    )
    session["wid"] = ws.id
    return ws, issues


@bp.get("/health")
def health():
    return jsonify({"ok": True, "service": "clock-order-review", "model": "fixed-offset-diff-constraints"})


@bp.get("/samples")
def list_samples():
    return jsonify({
        "samples": [{"key": k, "file": v[0], "description": v[1]}
                    for k, v in SAMPLE_FILES.items()],
    })


@bp.get("/samples/<name>")
def get_sample(name: str):
    if name not in SAMPLE_FILES:
        return jsonify({"error": f"未知样例: {name}"}), 404
    return jsonify(load_sample_payload(name))


@bp.post("/workspace/load")
def workspace_load():
    try:
        payload = parse_json_body()
        ws, issues = create_workspace_from_payload(payload)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except FileNotFoundError as e:
        return jsonify({"error": str(e)}), 404
    return jsonify({"wid": ws.id, "issues": issues, "workspace": ws.to_view()})


@bp.post("/workspace/upload")
def workspace_upload():
    """multipart 上传：bundle（合并 JSON）或 events/probes 两个文件。"""
    try:
        bundle_file = request.files.get("bundle")
        events_file = request.files.get("events")
        probes_file = request.files.get("probes")

        payload: dict[str, Any] = {}
        if bundle_file is not None:
            try:
                payload = json.loads(bundle_file.read().decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as e:
                return jsonify({"error": f"合并包 JSON 解析失败: {e}"}), 400
            if not isinstance(payload, dict):
                return jsonify({"error": "合并包必须是 JSON 对象，含 events 与 probes"}), 400
        else:
            if events_file is not None:
                try:
                    ev_data = json.loads(events_file.read().decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError) as e:
                    return jsonify({"error": f"事件日志 JSON 解析失败: {e}"}), 400
                payload["events"] = ev_data if isinstance(ev_data, list) else ev_data.get("events", [])
            if probes_file is not None:
                try:
                    pr_data = json.loads(probes_file.read().decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError) as e:
                    return jsonify({"error": f"探测记录 JSON 解析失败: {e}"}), 400
                payload["probes"] = pr_data if isinstance(pr_data, list) else pr_data.get("probes", [])

        if not payload:
            return jsonify({"error": "请上传 bundle 合并包，或分别上传 events 与 probes 文件"}), 400

        ws, issues = create_workspace_from_payload(
            payload, source_kind="upload",
            name=request.form.get("name") or "上传的复盘数据",
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"wid": ws.id, "issues": issues, "workspace": ws.to_view()})


@bp.get("/state")
def get_state():
    payload = parse_json_body() if request.method == "POST" else {}
    ws, err = get_workspace_or_404(resolve_wid(payload))
    if err is not None:
        # 首次访问时前端允许 workspace 为 null。
        return jsonify({"workspace": None})
    return jsonify({"wid": ws.id, "workspace": ws.to_view()})


@bp.post("/check")
def check_pair():
    payload = parse_json_body()
    wid = resolve_wid(payload)
    ws, err = get_workspace_or_404(wid)
    if err is not None:
        return err
    a_id = payload.get("event_a") or payload.get("event_a_id")
    b_id = payload.get("event_b") or payload.get("event_b_id")
    if not a_id or not b_id:
        return jsonify({"error": "请提供 event_a 与 event_b"}), 400
    if a_id == b_id:
        return jsonify({"error": "请选择两条不同的事件"}), 400
    if a_id not in ws.events_by_id() or b_id not in ws.events_by_id():
        return jsonify({"error": "选择的事件不存在"}), 400

    by_id = ws.events_by_id()
    base_result = solver.evaluate_pair(by_id, ws.base_probes, a_id, b_id)
    effective = ws.effective_probes()
    result = solver.evaluate_pair(by_id, effective, a_id, b_id)

    using_merged = any(b.status == "verified" for b in ws.batches)
    response = {
        "wid": ws.id,
        "event_a_id": a_id,
        "event_b_id": b_id,
        "result": result,
        "base_result": base_result,
        "using": "merged" if using_merged else "original",
        "effective_probe_ids": [p.id for p in effective],
        "pending_batches": [{"id": b.id, "filename": b.filename}
                            for b in ws.pending_batches()],
        "verified_batches": [{"id": b.id, "filename": b.filename,
                              "verified_at": b.verified_at}
                             for b in ws.batches if b.status == "verified"],
    }
    # 合并记录若出现矛盾（理论上校验已拦截，此处为防御性兜底），
    # 明确给出保留的原结论。
    if result.get("status") == solver.CONFLICT:
        response["preserved_result"] = base_result
        response["preserved_note"] = "合并记录存在矛盾，已列出相互冲突的探测；当前保留原记录结论。"
    return jsonify(response)


@bp.post("/supplements")
def add_supplement():
    wid = request.headers.get("X-Workspace-Id") or session.get("wid")
    payload: dict[str, Any] = {}
    raw_probes: list[Any] | None = None
    filename = "补交探测.json"

    if request.files.get("probes") is not None:
        f = request.files["probes"]
        filename = f.filename or filename
        try:
            data = json.loads(f.read().decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            return jsonify({"error": f"补交探测 JSON 解析失败: {e}"}), 400
        raw_probes = data if isinstance(data, list) else data.get("probes", [])
        wid = request.form.get("wid") or wid
    else:
        payload = parse_json_body()
        wid = payload.get("wid") or wid
        if payload.get("sample"):
            try:
                sample = load_sample_payload(str(payload["sample"]))
            except (KeyError, FileNotFoundError) as e:
                return jsonify({"error": f"未知补交样例: {payload.get('sample')}"}), 404
            raw_probes = sample.get("probes", [])
            filename = SAMPLE_FILES.get(str(payload["sample"]), ("", ""))[0]
        else:
            raw_probes = payload.get("probes")
            filename = payload.get("filename") or filename

    ws, err = get_workspace_or_404(wid)
    if err is not None:
        return err
    if not isinstance(raw_probes, list) or not raw_probes:
        return jsonify({"error": "补交探测需要是非空的 probes 数组"}), 400

    batch = store().add_batch(ws, filename=filename, raw_probes=raw_probes)
    return jsonify({
        "wid": ws.id,
        "batch": batch.to_view(),
        "workspace": ws.to_view(),
        "notice": "补交探测已提交，状态为待校验；校验完成前核对仍使用原记录。",
    })


@bp.post("/supplements/<batch_id>/verify")
def verify_supplement(batch_id: str):
    payload = parse_json_body()
    ws, err = get_workspace_or_404(resolve_wid(payload))
    if err is not None:
        return err
    batch = store().verify_batch(ws, batch_id)
    if batch is None:
        return jsonify({"error": "补交批次不存在"}), 404
    return jsonify({
        "wid": ws.id,
        "batch": batch.to_view(),
        "workspace": ws.to_view(),
    })


@bp.post("/supplements/<batch_id>/discard")
def discard_supplement(batch_id: str):
    payload = parse_json_body()
    ws, err = get_workspace_or_404(resolve_wid(payload))
    if err is not None:
        return err
    if not store().discard_batch(ws, batch_id):
        return jsonify({"error": "补交批次不存在"}), 404
    return jsonify({"wid": ws.id, "workspace": ws.to_view()})
