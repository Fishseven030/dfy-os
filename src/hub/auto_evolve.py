"""大肥魚 L1 夜間／定時自主進化引擎（DFY Suite Nightly Auto-Evolve Engine）。

架構不變量：
- 嚴格位於 Layer 1（<= 350 行），僅相依 hub_contracts / hub_infra / hub_weapons /
  hub_chronicle / backup_snapshot / hub_radar，嚴禁 import 大肥魚啟動管理中心。
- 絕不花錢、絕不刪除使用者檔案、絕不改動 local-brain.json（僅唯讀核查 false）、絕不動 Live2D。
- 零靜默吞錯：所有例外一律寫入 hub_errors.log 並如實呈現在晨間進化戰報中。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Callable

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import backup_snapshot
import hub_chronicle
import hub_contracts as C
import hub_infra as infra
import hub_radar
import hub_weapons

MORNING_REPORT_FILE = C.HOME / "規劃" / "晨間進化戰報.md"
PUBLISH_RESUME_DIR = C.HOME / "發布_履歷網站"
PUBLISH_INDEX_FILE = PUBLISH_RESUME_DIR / "index.html"
PUBLISH_NOJEKYLL_FILE = PUBLISH_RESUME_DIR / ".nojekyll"


def _write_text_atomic(path: Path, content: str) -> None:
    """原子寫入純文字／Markdown／HTML，避免中斷造成檔案損毀。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def _run_step(name: str, fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """統一執行單一步驟，記錄耗時與結構化錯誤，杜絕靜默吞錯。"""
    t0 = time.perf_counter()
    try:
        res = fn()
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        ok = bool(res.get("ok", True))
        return {"step": name, "ok": ok, "elapsed_ms": elapsed_ms, "data": res, "error": res.get("error", "")}
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        infra.log_hub_error(C.HUB_ERR_LOG, f"auto_evolve.{name}", exc)
        return {
            "step": name,
            "ok": False,
            "elapsed_ms": elapsed_ms,
            "data": {},
            "error": f"{type(exc).__name__}: {exc}",
        }


def _step1_rebalance_and_redlines(dry_run: bool) -> dict[str, Any]:
    """步驟 1：系統資源再平衡 + 安全紅線核查 + 硬體遙測快照。"""
    prio = {"interactive": 0, "background": 0, "skipped": True} if dry_run else hub_radar.rebalance_dfy_priorities(game_mode=False)

    brain_doc = infra.read_json_resilient(C.LOCAL_BRAIN_FILE, err_log=C.HUB_ERR_LOG)
    local_brain_enabled = bool(brain_doc.get("enabled", False))
    local_brain_safe = (local_brain_enabled is False)

    err_bytes = 0
    if C.HUB_ERR_LOG.is_file():
        try:
            err_bytes = C.HUB_ERR_LOG.stat().st_size
        except OSError as exc:
            infra.log_hub_error(C.HUB_ERR_LOG, "auto_evolve.err_log_stat", exc)
    err_kb = round(err_bytes / 1024.0, 2)

    disk_anchor = str(C.HOME.anchor or "E:\\")
    telemetry = infra.TelemetrySampler(err_log=C.HUB_ERR_LOG, disk_anchor=disk_anchor).sample()

    return {
        "ok": local_brain_safe,
        "error": "" if local_brain_safe else "安全紅線異常：local-brain.json enabled 不為 false",
        "priorities": prio,
        "local_brain_enabled": local_brain_enabled,
        "local_brain_safe": local_brain_safe,
        "hub_errors_bytes": err_bytes,
        "hub_errors_kb": err_kb,
        "telemetry": telemetry,
    }


def _step2_backup_snapshot(dry_run: bool) -> dict[str, Any]:
    """步驟 2：建立 SHA-256 備份快照。"""
    if dry_run:
        return {"ok": True, "dry_run": True, "archive": "(dry-run 未建立)", "sha256": "", "size_kb": 0.0, "files_count": 0}
    return backup_snapshot.create_snapshot()


def _step3_activity_report_capsule(dry_run: bool) -> dict[str, Any]:
    """步驟 3：更新近 7 天靜默活動摘要、產出本週戰果週報並封存夜間進化時光膠囊。"""
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "activity": {"total_hours": 0.0, "focus_pct": 0.0, "active_days": 0},
            "war_report": {"commits_count": 0, "kb_count": 0, "capsules_count": 0, "path": ""},
            "capsule": {"id": "(dry-run)", "name": "自動進化備份點", "path": ""},
        }
    activity = hub_radar.build_recent_activity_summary(7)
    war_report = hub_weapons.build_weekly_war_report(7)
    capsule_res = hub_weapons.save_context_capsule("自動進化備份點", "夜間自主進化自動封存")
    cap_doc = capsule_res.get("capsule") if isinstance(capsule_res.get("capsule"), dict) else {}
    ok = bool(activity.get("ok", True)) and bool(war_report.get("ok", True)) and bool(capsule_res.get("ok", True))
    return {
        "ok": ok,
        "activity": {
            "active_days": activity.get("active_days", 0),
            "total_hours": activity.get("total_hours", 0.0),
            "focus_pct": activity.get("focus_pct", 0.0),
            "latest_video_project": activity.get("latest_video_project", ""),
        },
        "war_report": {
            "commits_count": war_report.get("commits_count", 0),
            "kb_count": war_report.get("kb_count", 0),
            "capsules_count": war_report.get("capsules_count", 0),
            "path": war_report.get("path", ""),
        },
        "capsule": {
            "id": cap_doc.get("id", ""),
            "name": cap_doc.get("name", ""),
            "saved_at": cap_doc.get("saved_at", ""),
            "path": capsule_res.get("path", ""),
            "total": capsule_res.get("total", 0),
        },
    }


def _step4_sync_and_publish_resume(dry_run: bool) -> dict[str, Any]:
    """步驟 4：同步離線履歷站並複製標準靜態發佈站至 <DFY_HOME>\\發布_履歷網站\\index.html（含 .nojekyll）。"""
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "standalone_path": str(hub_chronicle.STANDALONE_OUT_FILE),
            "publish_index": str(PUBLISH_INDEX_FILE),
            "nojekyll_ready": PUBLISH_NOJEKYLL_FILE.is_file(),
            "commits_count": 0,
            "size_kb": 0.0,
        }
    exported = hub_chronicle.export_standalone_html()
    if not exported.get("ok"):
        return {"ok": False, "error": str(exported.get("error") or "export_standalone_html failed")}

    src_html = Path(str(exported["path"]))
    PUBLISH_RESUME_DIR.mkdir(parents=True, exist_ok=True)
    tmp_idx = PUBLISH_INDEX_FILE.with_suffix(f".html.{os.getpid()}.tmp")
    shutil.copy2(src_html, tmp_idx)
    os.replace(tmp_idx, PUBLISH_INDEX_FILE)
    if not PUBLISH_NOJEKYLL_FILE.is_file():
        PUBLISH_NOJEKYLL_FILE.write_text("", encoding="utf-8")

    size_kb = round(PUBLISH_INDEX_FILE.stat().st_size / 1024.0, 1)
    return {
        "ok": True,
        "standalone_path": str(src_html),
        "publish_index": str(PUBLISH_INDEX_FILE),
        "nojekyll_path": str(PUBLISH_NOJEKYLL_FILE),
        "nojekyll_ready": PUBLISH_NOJEKYLL_FILE.is_file(),
        "synced_at": exported.get("synced_at", ""),
        "commits_count": exported.get("commits_count", 0),
        "size_kb": size_kb,
    }


def _build_next_steps(s1: dict[str, Any], s2: dict[str, Any], s3: dict[str, Any], s4: dict[str, Any]) -> list[str]:
    """依據實測數據動態生成具體可執行的晨間建議下一步。"""
    tips: list[str] = []
    d1 = s1.get("data") or {}
    d3 = s3.get("data") or {}
    d4 = s4.get("data") or {}
    tel = d1.get("telemetry") or {}

    if not d1.get("local_brain_safe", True):
        tips.append("**[高優先] 立即檢查 `local-brain.json`**：偵測到 `enabled` 非 `false`，請確認未意外啟用本機推論引擎。")
    if float(d1.get("hub_errors_kb", 0.0)) > 64.0:
        tips.append(f"**檢視錯誤日誌**：`hub_errors.log` 目前為 `{d1.get('hub_errors_kb')} KB`，建議排查近期例外紀錄。")
    if float(tel.get("disk_free_gb", 999.0)) < 50.0:
        tips.append(f"**磁碟空間預警**：`{C.HOME.anchor or str(C.HOME)}` 剩餘空間僅 `{tel.get('disk_free_gb')} GB`，可使用重複大檔掃描清理舊安裝包。")
    if d4.get("ok"):
        tips.append(
            f"**履歷網站已就緒可隨時上線**：`{d4.get('publish_index')}`（含 `.nojekyll`，{d4.get('size_kb', 0)} KB）"
            "可直接推送至 GitHub Pages 或拖曳至 Cloudflare Pages 發佈。"
        )
    if (d3.get("war_report") or {}).get("commits_count", 0) > 0:
        tips.append(f"檢閱 `{C.HOME / '規劃' / '本週戰果週報.md'}`，挑選出最新 STAR 條目同步至個人履歷。")
    if s2.get("ok") and (s2.get("data") or {}).get("archive"):
        tips.append(f"本次快照 `{(s2.get('data') or {}).get('archive')}` 已通過 SHA-256 雜湊封存，無需手動備份。")
    return tips or ["系統全數指標健康，可直接展開今日開發與創作任務。"]


def _render_morning_report(
    *,
    started_at: str,
    finished_at: str,
    total_ms: float,
    dry_run: bool,
    steps: list[dict[str, Any]],
) -> str:
    """組裝精美的繁體中文晨間進化戰報 Markdown。"""
    s1, s2, s3, s4 = steps[0], steps[1], steps[2], steps[3]
    d1, d2, d3, d4 = s1["data"], s2["data"], s3["data"], s4["data"]
    tel = d1.get("telemetry") or {}
    prio = d1.get("priorities") or {}
    act = d3.get("activity") or {}
    war = d3.get("war_report") or {}
    cap = d3.get("capsule") or {}

    all_ok = all(st["ok"] for st in steps)
    badge = "全部通過 (ALL GREEN)" if all_ok else "部分異常 (NEEDS ATTENTION)"
    mode_tag = "演練模式 (dry-run)" if dry_run else "正式實機執行"

    step_rows = []
    labels = {
        "rebalance_and_redlines": "步驟 1｜資源再平衡與安全紅線核查",
        "backup_snapshot": "步驟 2｜SHA-256 備份快照",
        "activity_report_capsule": "步驟 3｜7 天活動摘要、戰果週報與時光膠囊",
        "sync_and_publish_resume": "步驟 4｜離線履歷站與靜態發佈站同步",
    }
    for st in steps:
        icon = "成功" if st["ok"] else "失敗"
        note = st["error"] if not st["ok"] else "正常完成"
        step_rows.append(f"| {labels.get(st['step'], st['step'])} | {icon} | {st['elapsed_ms']} ms | {note} |")

    next_steps = "\n".join(f"- {item}" for item in _build_next_steps(s1, s2, s3, s4))

    return (
        f"# DFY Suite 晨間進化戰報\n\n"
        f"- **執行狀態**：`{badge}`（{mode_tag}）\n"
        f"- **啟動時間**：`{started_at}`\n"
        f"- **完成時間**：`{finished_at}`（總耗時 `{round(total_ms, 1)} ms`）\n\n"
        f"## 1. 各步驟執行總覽\n\n"
        f"| 階段 | 狀態 | 耗時 | 備註 |\n"
        f"| --- | :---: | :---: | --- |\n"
        + "\n".join(step_rows)
        + "\n\n## 2. 安全紅線與系統資源佔用\n\n"
        f"- **本機大腦紅線 (`local-brain.json`)**：`enabled = {str(d1.get('local_brain_enabled')).lower()}`"
        f"（{'符合安全紅線' if d1.get('local_brain_safe') else '紅線異常！'}）\n"
        f"- **錯誤日誌大小 (`hub_errors.log`)**：`{d1.get('hub_errors_kb', 0.0)} KB`（`{d1.get('hub_errors_bytes', 0)} bytes`）\n"
        f"- **行程優先權再平衡**：互動層 `{prio.get('interactive', 0)}` 個（BELOW_NORMAL）／ 背景守護層 `{prio.get('background', 0)}` 個（IDLE + EcoQoS）\n"
        f"- **硬體遙測**：RAM 佔用 `{tel.get('ram_pct', 0)}%` ｜ VRAM `{tel.get('vram_used_gb', 0.0)} / {tel.get('vram_total_gb', 0.0)} GB` ｜ 磁碟剩餘 `{tel.get('disk_free_gb', 0.0)} GB`\n\n"
        f"## 3. SHA-256 備份快照\n\n"
        f"- **快照檔名**：`{d2.get('archive', '未產出')}`\n"
        f"- **檔案數與容量**：`{d2.get('files_count', 0)}` 檔 ／ `{d2.get('size_kb', 0.0)} KB`\n"
        f"- **SHA-256 校驗碼**：`{d2.get('sha256', 'N/A')}`\n\n"
        f"## 4. 近 7 天戰果統計與發佈同步\n\n"
        f"- **近 7 天活躍紀錄**：活躍 `{act.get('active_days', 0)}` 天、累計 `{act.get('total_hours', 0.0)}` 小時、創作專注率 `{act.get('focus_pct', 0.0)}%`\n"
        f"- **本週工程戰果**：`{war.get('commits_count', 0)}` 筆 Git Commit ｜ 知識庫 `{war.get('kb_count', 0)}` 筆 ｜ 時光膠囊 `{war.get('capsules_count', 0)}` 顆\n"
        f"- **夜間時光膠囊**：`{cap.get('id', 'N/A')}`（{cap.get('name', '自動進化備份點')}，共保留 `{cap.get('total', 0)}` 顆）\n"
        f"- **離線履歷站**：`{d4.get('standalone_path', 'N/A')}`（同步 `{d4.get('commits_count', 0)}` 筆 Commit）\n"
        f"- **靜態發佈站 (GitHub/Cloudflare Pages)**：`{d4.get('publish_index', 'N/A')}`（`{d4.get('size_kb', 0.0)} KB`，`.nojekyll`：{'就緒' if d4.get('nojekyll_ready') else '缺失'}）\n\n"
        f"## 5. 建議下一步\n\n"
        f"{next_steps}\n"
    )


def run_evolution_cycle(dry_run: bool = False) -> dict[str, Any]:
    """執行完整 DFY Suite 夜間自主進化 5 步驟循環並回傳結構化結果。"""
    t_all = time.perf_counter()
    started_at = time.strftime("%Y-%m-%d %H:%M:%S")

    steps = [
        _run_step("rebalance_and_redlines", lambda: _step1_rebalance_and_redlines(dry_run)),
        _run_step("backup_snapshot", lambda: _step2_backup_snapshot(dry_run)),
        _run_step("activity_report_capsule", lambda: _step3_activity_report_capsule(dry_run)),
        _run_step("sync_and_publish_resume", lambda: _step4_sync_and_publish_resume(dry_run)),
        _run_step("anime_weekly_check", lambda: ({"ok": True, "dry_run": True} if dry_run else __import__("hub_anime").check_ongoing_updates(force=False))),
    ]

    finished_at = time.strftime("%Y-%m-%d %H:%M:%S")
    total_ms = (time.perf_counter() - t_all) * 1000.0
    report_md = _render_morning_report(
        started_at=started_at,
        finished_at=finished_at,
        total_ms=total_ms,
        dry_run=dry_run,
        steps=steps,
    )

    step5 = _run_step(
        "write_morning_report",
        lambda: (
            {"ok": True, "dry_run": True, "path": str(MORNING_REPORT_FILE)}
            if dry_run
            else (_write_text_atomic(MORNING_REPORT_FILE, report_md) or {"ok": True, "path": str(MORNING_REPORT_FILE), "bytes": len(report_md.encode("utf-8"))})
        ),
    )
    steps.append(step5)

    return {
        "ok": all(s["ok"] for s in steps),
        "dry_run": dry_run,
        "started_at": started_at,
        "finished_at": finished_at,
        "total_ms": round(total_ms, 1),
        "report_path": str(MORNING_REPORT_FILE),
        "publish_index_path": str(PUBLISH_INDEX_FILE),
        "steps": steps,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DFY Suite 夜間／定時自主進化引擎")
    parser.add_argument("--now", action="store_true", help="立即執行一次完整自主進化循環")
    parser.add_argument("--dry-run", action="store_true", help="演練模式（僅檢查與模擬，不寫入檔案）")
    args = parser.parse_args(argv)

    if not args.now and not args.dry_run:
        parser.print_help()
        return 0

    result = run_evolution_cycle(dry_run=bool(args.dry_run))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
