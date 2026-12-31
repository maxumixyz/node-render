"""Portable, local job receipts and readable performance reports."""

from datetime import datetime, timezone
from html import escape
from pathlib import Path
import json
import math
import uuid

from state import atomic_json, read_json, replace_file, transaction


def utc_stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds")


def _number(value, suffix="s"):
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        return "—"
    return f"{value:.2f}{suffix}"


def write_submission(metadata_root, cfg, root, status, *, error=None):
    token = cfg.get("submission_token")
    if not token:
        return
    try:
        token = str(uuid.UUID(token))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid submission token") from exc
    value = {
        "schema": 2, "version": cfg.get("version", "0.4.4"),
        "submission_token": token, "job_id": cfg["job_id"],
        "project_key": cfg["project_key"], "status": status,
        "relative_job_root": cfg.get("output_relative_root", ""),
        "output_relative": "frames", "report_relative": "report.html",
        "job_root": str(root), "output": str(root / "frames"),
    }
    if error:
        value["error"] = str(error)[:2048]
    directory = Path(metadata_root) / "submissions"
    directory.mkdir(parents=True, exist_ok=True)
    # A finishing late no-op task must not change a completed job back to running.
    with transaction(directory / token) as marker:
        if marker.get("status") == "completed" and status != "completed":
            return
        marker.update(value)
        atomic_json(directory / (token + ".json"), marker)


def contribution_nodes(receipts):
    """Attribute reused intervals to their original producer, not its retry."""
    groups = {}
    for receipt in receipts:
        for part in receipt.get("parts", []):
            producer = part.get("producer_id", receipt.get("node_id"))
            profile_key = part.get("history_context", {}).get("profile_key", receipt.get("profile_key"))
            same = producer == receipt.get("node_id") and profile_key == receipt.get("profile_key")
            key = (producer, profile_key)
            if key not in groups:
                groups[key] = {"node_id": producer,
                    "node_name": part.get("producer_name", receipt.get("node_name", producer)),
                    "profile_key": profile_key,
                    "profile": part.get("producer_profile") or (receipt.get("profile", {}) if same else {"backend": "Unrecorded configuration"}),
                    "parts": [], "planning_seconds": receipt.get("planning_seconds") if same else None,
                    "calibration_wait_seconds": receipt.get("calibration_wait_seconds", 0) if same else None,
                    "production_prediction_seconds": (receipt.get("allocation") or {}).get("predicted_seconds") if same else None,
                    "attempts": receipt.get("attempts", 1) if same else 1}
            groups[key]["parts"].append(part)
        if not receipt.get("parts"):
            groups.setdefault((receipt.get("node_id"), receipt.get("profile_key")), dict(receipt))
    return list(groups.values())


def write_report(root, report):
    """Publish JSON and self-contained HTML without external scripts or fonts."""
    root = Path(root)
    report = dict(report)
    nodes = report.get("nodes", [])
    if report.get("mode") == "samples":
        nodes = contribution_nodes(nodes)
        report["contributors"] = nodes
    atomic_json(root / "report.json", report)
    total = report.get("requested_samples", 0)
    native = report.get("mode") in {"whole", "sequence"}
    rows = []
    for node in nodes:
        parts = node.get("parts", [])
        samples = sum(part.get("length", 0) for part in parts)
        percent = f"{samples / total:.1%}" if total else "—"
        sampling = (sum(part["sampling_seconds"] for part in parts)
                    if parts and all(part.get("sampling_seconds") is not None for part in parts) else None)
        render = sum(part.get("seconds", 0) for part in parts)
        io = sum(part.get("save_seconds", 0) + part.get("validation_seconds", 0) + part.get("transfer_seconds", 0)
                 for part in parts)
        profile = node.get("profile", {})
        devices = ", ".join(device.get("name", "") for device in profile.get("devices", []))
        hardware = profile.get("backend", "Not recorded") + (": " + devices if devices else "")
        whole_seconds = node.get("render_seconds", node.get("whole", {}).get("seconds"))
        native_frames = node.get("frames", 1 if node.get("whole") else 0)
        rows.append("<tr>" + "".join("<td>" + escape(str(value)) + "</td>" for value in (
            node.get("node_name", node.get("node_id", "")), hardware,
            str(native_frames) + " frame(s)" if native else f"{samples} ({percent})" if total else node.get("frames", "—"),
            _number(sampling) if parts else _number(whole_seconds),
            _number(max(0, render - sampling)) if sampling is not None else "—", _number(io) if parts else "—",
            _number(node.get("planning_seconds")), _number(node.get("calibration_wait_seconds")),
            _number(node.get("production_prediction_seconds")), node.get("attempts", 1),
        )) + "</tr>")
    plan = report.get("plan", {})
    reasons = plan.get("reasons", report.get("reasons", []))
    reason_items = []
    for reason in reasons:
        message = reason.get("message", reason.get("code", str(reason))) if isinstance(reason, dict) else str(reason)
        reason_items.append("<li>" + escape(message) + "</li>")
    source_names = {"history": "历史记录 / History", "calibration": "本次学习 / Calibration",
                    "balanced": "小任务直接分配 / Direct allocation", "native": "完整帧 / Whole frame"}
    source = source_names.get(plan.get("source"), plan.get("source", report.get("mode", "")))
    files = []
    for item in report.get("outputs", []):
        relative = item.get("output", "")
        if relative and not Path(relative).is_absolute() and ".." not in Path(relative).parts:
            files.append('<li><a href="' + escape(relative, quote=True) + '">' + escape(relative) + '</a></li>')
    if report.get("mode") == "sequence":
        files.append('<li><a href="frames/">frames/</a></li>')
    title = escape(str(report.get("label") or "Node Render " + str(report.get("job_id", ""))))
    detail = escape(json.dumps(report, ensure_ascii=False, indent=2))
    work_summary = ("原生完整帧 / Native full-frame output; per-pixel sample counts may vary with scene settings."
                    if native else f"目标采样 / Requested: {total or '—'} · 已合并 / Contributed: {report.get('contributed_samples', '—')}")
    if report.get("requested_frames"):
        work_summary += f" · Frames: {report.get('completed_frames', 0)}/{report['requested_frames']}"
    body = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
<style>body{{font:15px/1.6 system-ui,sans-serif;max-width:1160px;margin:40px auto;padding:0 24px;color:#24313c;background:#f6f8fa}}h1{{font-size:30px}}.card{{background:white;padding:22px;border:1px solid #dbe2e9;border-radius:12px;margin:18px 0;overflow:auto}}table{{border-collapse:collapse;width:100%;min-width:800px}}td,th{{text-align:left;padding:10px;border-bottom:1px solid #e2e7ed}}th{{font-weight:600}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}}a{{color:#126f9c}}small{{color:#56636e}}</style>
<h1>{title}</h1><p>{escape(str(report.get("status", "")))} · Node Render {escape(str(report.get("version", "")))}</p>
<section class="card"><h2>本次执行 / Execution</h2><p>计划来源 / Plan: <strong>{escape(str(source))}</strong></p>
<p>{escape(work_summary)}</p>
<ul>{''.join(reason_items)}</ul><ul>{''.join(files)}</ul></section>
<section class="card"><h2>实际工作量 / Actual work</h2><table><thead><tr><th>节点 / Computer</th><th>已启用设备 / Enabled devices</th><th>完成量 / Work</th><th>Cycles 渲染 / Render</th><th>调用其他时间 / Other</th><th>保存、校验与传输 / I/O</th><th>就绪与计划 / Planning</th><th>测速后等待 / Pilot barrier</th><th>预计正式阶段 / Predicted production</th><th>尝试 / Attempts</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
<p><small>Cycles 时间来自 EXR 的 render_time，排除同步时间，精度为每视图层 0.01 秒；并非 GPU 内核独占时间。其余时间包括场景同步和调用开销。设备列表是后台 Blender 核对的启用配置，不是硬件利用率监测。</small></p></section>
<section class="card"><h2>统计边界 / Measurement</h2><p>各阶段耗时使用本机单调时钟。跨机 UTC 时间仅用于关联事件，未将其当成经过同步验证的端到端基准。完整速度对比应使用 Manager 的同一时钟，并包含提交、启动、渲染、合并与写盘。</p>
<p>这些数据描述本次任务；没有把模型预测写成实测加速。</p></section>
<section class="card"><details><summary>完整记录 / Full report</summary><pre>{detail}</pre></details></section></html>'''
    temporary = root / ("report-" + uuid.uuid4().hex + ".tmp")
    temporary.write_text(body, encoding="utf-8")
    replace_file(temporary, root / "report.html")


def refresh_job_report(root, cfg):
    root = Path(root)
    reports = []
    for file in sorted(root.glob("frame_*/performance.json")):
        try:
            report = read_json(file)
            if report.get("job_id") == cfg["job_id"] and report.get("status") == "completed":
                reports.append(report)
        except (OSError, ValueError, TypeError):
            continue
    if not reports:
        return
    if len(reports) == 1:
        report = dict(reports[0], label=cfg.get("output_label", "Node Render"))
    else:
        report = {"schema": 2, "version": cfg.get("version", "0.4.4"),
                  "job_id": cfg["job_id"], "label": cfg.get("output_label", "Node Render"),
                  "mode": "cooperative-animation", "status": "completed",
                  "completed_frames": len(reports), "frames": reports,
                  "outputs": [item for frame in reports for item in frame.get("outputs", [])]}
    requested = cfg.get("frame_count", 1)
    report.update(requested_frames=requested, completed_frames=len(reports),
                  status="completed" if len(reports) >= requested else "running")
    write_report(root, report)
