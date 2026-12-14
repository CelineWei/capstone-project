"""後台「掛號總覽」頁面。"""
import html as html_lib
from typing import Dict

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse

import db
from auth import verify_admin
from clinic_config import CLINIC_NAME, category_label
from db import db_error_message
from triage_summary import _qa_label, effective_answers

router = APIRouter()

# 管理者專用，帶有網頁介面的掛號總覽 API（需登入）
@router.get("/api/admin/all_bookings", response_class=HTMLResponse)
def get_all_bookings(admin_username: str = Depends(verify_admin)):
    if db.supabase is None:
        return HTMLResponse(content="<h2 style='text-align:center; color:red; margin-top:50px;'>Supabase 尚未設定</h2>")

    try:
        res = (
            db.supabase.table("appointments")
            .select("id, appointment_no, department, doctor, appointment_date, time_slot, status, created_at, patients(patient_no, name, id_number)")
            .order("created_at", desc=True)
            .execute()
        )
        rows = res.data or []

        # 累計看診次數：以身分證字號為準，取消的掛號不算一次看診
        visit_counts: Dict[str, int] = {}
        for r in rows:
            if r.get("status") == "cancelled":
                continue
            id_number = (r.get("patients") or {}).get("id_number")
            if id_number:
                visit_counts[id_number] = visit_counts.get(id_number, 0) + 1

        triage_res = (
            db.supabase.table("triage_records")
            .select("appointment_id, body_part, main_complaint, qa_answers, ai_suggestion")
            .execute()
        )
        triage_by_appointment = {
            t["appointment_id"]: t for t in (triage_res.data or []) if t.get("appointment_id")
        }

        def esc(value):
            return html_lib.escape(str(value)) if value is not None else ""

        tr_html = ""
        for r in rows:
            patient = r.get("patients") or {}
            triage = triage_by_appointment.get(r.get("id"))
            is_cancelled = r.get("status") == "cancelled"
            status_html = (
                '<span style="color:#c0392b;font-weight:600;">已取消</span>'
                if is_cancelled
                else '<span style="color:#27ae60;font-weight:600;">正常</span>'
            )
            visit_count = visit_counts.get(patient.get("id_number"), 0)

            if triage:
                qa_answers = triage.get("qa_answers") or {}
                qa_lines = "".join(
                    f"<li>{esc(_qa_label(qa_answers, k, k))}：{esc(v)}</li>"
                    for k, v in effective_answers(qa_answers).items()
                    if k != "mainComplaint" and not k.endswith("__q")
                )
                # 醫師看診前不用點開就能先掃過重點：部位＋主訴的一行摘要，
                # 完整問答與 AI 建議還是收在展開區塊裡，需要細節再點開
                summary_text = f"{triage.get('body_part') or '未提供部位'}／{triage.get('main_complaint') or '未提供主訴'}"
                if len(summary_text) > 40:
                    summary_text = summary_text[:40] + "…"
                triage_html = f"""
                    <div class="triage-summary">📋 {esc(summary_text)}</div>
                    <details>
                        <summary>查看完整 AI 問診紀錄</summary>
                        <div class="triage-detail">
                            <p><strong>部位：</strong>{esc(triage.get('body_part'))}</p>
                            <p><strong>主訴：</strong>{esc(triage.get('main_complaint'))}</p>
                            {f'<ul>{qa_lines}</ul>' if qa_lines else ''}
                            <p><strong>AI 建議：</strong>{esc(triage.get('ai_suggestion'))}</p>
                        </div>
                    </details>
                """
            else:
                triage_html = '<span style="color:#999;">－（略過問診直接掛號）</span>'

            tr_html += (
                f"<tr><td>{esc(r.get('appointment_no'))}</td><td>{esc(patient.get('patient_no'))}</td>"
                f"<td>{esc(patient.get('name'))}</td><td>{esc(patient.get('id_number'))}</td>"
                f"<td>{esc(category_label(r['department']))}</td><td>{esc(r['doctor'])}</td>"
                f"<td>{esc(r['appointment_date'])} {esc(r['time_slot'])}</td><td>{esc(r['created_at'])}</td>"
                f"<td>{status_html}</td><td style=\"text-align:center;\">{visit_count}</td>"
                f"<td>{triage_html}</td></tr>"
            )

        html_content = f"""
        <!DOCTYPE html>
        <html lang="zh-Hant">
        <head>
            <meta charset="UTF-8">
            <title>骨科診所掛號管理系統</title>
            <style>
                body {{ font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background-color: #f4f7f6; padding: 40px; color: #333; }}
                .admin-nav {{ max-width: 1100px; margin: 0 auto 18px; display: flex; gap: 8px; flex-wrap: wrap; }}
                .admin-nav a {{ padding: 8px 14px; border-radius: 999px; background: #fff; border: 1px solid #e2e8f0; color: #2563eb; text-decoration: none; font-weight: 700; font-size: 14px; }}
                .admin-nav a.active {{ background: #2563eb; color: #fff; border-color: transparent; }}
                h2 {{ text-align: center; color: #2c3e50; font-size: 28px; margin-bottom: 5px; }}
                .subtitle {{ text-align: center; color: #7f8c8d; margin-bottom: 30px; }}
                .container {{ max-width: 1100px; margin: auto; background: white; padding: 30px; border-radius: 12px; box-shadow: 0 5px 15px rgba(0,0,0,0.08); }}
                table {{ width: 100%; border-collapse: collapse; margin-top: 10px; }}
                th, td {{ padding: 15px; text-align: left; border-bottom: 1px solid #e0e0e0; vertical-align: top; }}
                th {{ background-color: #007bff; color: white; font-weight: 600; font-size: 15px; }}
                th:first-child {{ border-top-left-radius: 8px; }}
                th:last-child {{ border-top-right-radius: 8px; }}
                tr:hover {{ background-color: #f8f9fa; }}
                td {{ font-size: 14px; color: #555; }}
                .empty {{ text-align: center; color: #999; padding: 40px; font-size: 16px; border: 2px dashed #ddd; border-radius: 8px; margin-top: 20px; }}
                details summary {{ cursor: pointer; color: #007bff; font-weight: 600; }}
                .triage-detail {{ margin-top: 10px; padding: 10px 12px; background: #f4f7fb; border-radius: 8px; }}
                .triage-detail p {{ margin: 4px 0; }}
                .triage-detail ul {{ margin: 4px 0; padding-left: 18px; }}
                .triage-summary {{ font-size: 13.5px; color: #444; margin-bottom: 6px; font-weight: 600; }}
            </style>
        </head>
        <body>
            <nav class="admin-nav">
                <a href="/staff">🏠 後台首頁</a>
      <a href="/">👤 病人掛號頁面</a>
                <a href="/api/admin/all_bookings" class="active">📋 掛號總覽</a>
                <a href="/api/admin/today">🩺 今日看診清單</a>
                <a href="/api/admin/clinic">⚙️ 診所設定（問診題目／知識庫）</a>
            </nav>
            <div class="container">
                <h2>🦴 {esc(CLINIC_NAME)}掛號總覽後台</h2>
                <div class="subtitle">目前系統內共有 <strong>{len(rows)}</strong> 筆掛號紀錄</div>

                {f'''
                <table>
                    <thead>
                        <tr>
                            <th>掛號序號</th>
                            <th>病歷號</th>
                            <th>病患姓名</th>
                            <th>身分證字號</th>
                            <th>問題類型</th>
                            <th>看診醫師</th>
                            <th>預約時段</th>
                            <th>掛號建立時間</th>
                            <th>狀態</th>
                            <th>累計看診次數</th>
                            <th>AI 問診紀錄</th>
                        </tr>
                    </thead>
                    <tbody>
                        {tr_html}
                    </tbody>
                </table>
                ''' if rows else '<div class="empty">目前系統中尚無任何掛號紀錄。</div>'}
            </div>
        </body>
        </html>
        """
        return HTMLResponse(content=html_content)
    except Exception as e:
        return HTMLResponse(content=f"<h2 style='text-align:center; color:red; margin-top:50px;'>{html_lib.escape(db_error_message('發生錯誤', e))}</h2>")
