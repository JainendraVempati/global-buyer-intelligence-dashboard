"""Automated dark-theme standalone analytics_report.html generator."""

from __future__ import annotations

import html
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from modules.auth.profile_manager import get_user_with_profile
from modules.services.activity_service import (
    get_user_dashboard_metrics,
    get_user_search_history,
)
from modules.validation.validation_manager import get_validation_summary

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data"


def _esc(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _safe_count(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> int:
    try:
        return int(conn.execute(sql, params).fetchone()[0])
    except sqlite3.Error:
        return 0


def collect_analytics_snapshot(conn: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """Collect user-scoped outreach metrics and shared pipeline counts."""
    user = get_user_with_profile(conn, user_id) or {"full_name": "RecruitIQ User", "email": ""}
    metrics = get_user_dashboard_metrics(conn, user_id)
    validation = get_validation_summary(conn)
    searches = get_user_search_history(conn, user_id, limit=15)

    sent_count = int(metrics.get("emails_sent") or 0)
    reply_count = int(metrics.get("replies_received") or 0)
    reply_rate = round((reply_count / sent_count) * 100, 1) if sent_count > 0 else 0.0

    jobs_count = _safe_count(conn, "SELECT COUNT(*) FROM job_requirements")
    recruiters_count = _safe_count(conn, "SELECT COUNT(*) FROM recruiters")
    leads_count = _safe_count(conn, "SELECT COUNT(*) FROM business_leads")
    buyers_count = _safe_count(conn, "SELECT COUNT(*) FROM business_leads WHERE UPPER(COALESCE(business_role, '')) = 'BUYER'")
    sellers_count = _safe_count(conn, "SELECT COUNT(*) FROM business_leads WHERE UPPER(COALESCE(business_role, '')) = 'SELLER'")
    posts_count = _safe_count(conn, "SELECT COUNT(*) FROM post_sources")

    outreach_rows = [
        dict(r)
        for r in conn.execute(
            """SELECT o.recipient_email, o.delivery_status, o.reply_status, o.sent_at,
                      d.recipient_name, d.subject, d.activity_type,
                      (SELECT r.reply_content_ref FROM email_replies r
                       WHERE r.outreach_id = o.outreach_id AND r.user_id = o.user_id
                       ORDER BY r.reply_id DESC LIMIT 1) AS latest_reply_ref
               FROM outreach_tracking o
               LEFT JOIN email_drafts d ON d.draft_id = o.draft_id
               WHERE o.user_id = ?
               ORDER BY o.outreach_id DESC
               LIMIT 25""",
            (user_id,),
        ).fetchall()
    ]
    for row in outreach_rows:
        raw_ref = row.pop("latest_reply_ref", None)
        if raw_ref:
            try:
                parsed = json.loads(raw_ref)
                row["reply_category"] = parsed.get("category") or row.get("reply_status")
            except (TypeError, ValueError):
                row["reply_category"] = row.get("reply_status")
        else:
            row["reply_category"] = None

    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "user": user,
        "metrics": metrics,
        "reply_rate": reply_rate,
        "validation": validation,
        "pipeline": {
            "jobs": jobs_count,
            "recruiters": recruiters_count,
            "leads": leads_count,
            "buyers": buyers_count,
            "sellers": sellers_count,
            "posts": posts_count,
        },
        "outreach": outreach_rows,
        "searches": searches,
    }


def render_analytics_report_html(snapshot: dict[str, Any]) -> str:
    """Render a standalone dark-themed HTML analytics report."""
    u = snapshot["user"]
    m = snapshot["metrics"]
    p = snapshot["pipeline"]
    v = snapshot["validation"]
    reply_rate = snapshot["reply_rate"]

    val_total = max(1, int(v.get("total") or 0))
    val_valid_pct = round((int(v.get("valid") or 0) / val_total) * 100)
    val_review_pct = round((int(v.get("needs_review") or 0) / val_total) * 100)
    val_invalid_pct = max(0, 100 - val_valid_pct - val_review_pct) if v.get("total") else 0

    outreach_rows_html = (
        "\n".join(
            f"""<tr>
                <td><strong>{_esc(o.get('recipient_name') or '—')}</strong><br><span class="muted">{_esc(o.get('recipient_email'))}</span></td>
                <td><span class="pill">{_esc(o.get('activity_type') or 'OUTREACH')}</span></td>
                <td>{_esc(o.get('subject') or '(No subject)')}</td>
                <td><span class="pill ok">{_esc(o.get('delivery_status'))}</span></td>
                <td><span class="pill {'accent' if o.get('reply_status') not in (None, 'NONE') else 'muted-pill'}">{_esc(o.get('reply_category') or o.get('reply_status') or 'NO RESPONSE')}</span></td>
                <td class="muted">{_esc(o.get('sent_at') or '—')}</td>
            </tr>"""
            for o in snapshot["outreach"]
        )
        or '<tr><td colspan="6" class="empty">No outreach emails sent yet.</td></tr>'
    )

    search_rows_html = (
        "\n".join(
            f"""<tr>
                <td><strong>{_esc(s.get('search_query'))}</strong></td>
                <td><span class="pill">{_esc(s.get('search_mode'))}</span></td>
                <td>{_esc(s.get('result_count', 0))}</td>
                <td class="muted">{_esc(s.get('created_at') or '—')}</td>
            </tr>"""
            for s in snapshot["searches"]
        )
        or '<tr><td colspan="4" class="empty">No searches recorded yet.</td></tr>'
    )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>RecruitIQ Analytics Report — {_esc(u.get('full_name') or 'Workspace')}</title>
  <style>
    :root {{
      --bg: #070b14;
      --panel: #0f172a;
      --panel-2: #162033;
      --border: #1e293b;
      --ink: #f1f5f9;
      --muted: #94a3b8;
      --blue: #60a5fa;
      --indigo: #818cf8;
      --emerald: #34d399;
      --amber: #fbbf24;
      --rose: #fb7185;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 28px 22px 60px;
      background: radial-gradient(circle at top right, #172554 0%, var(--bg) 45%);
      color: var(--ink);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      line-height: 1.5;
    }}
    .shell {{ max-width: 1180px; margin: 0 auto; }}
    .header {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 16px;
      padding: 22px 24px; border-radius: 16px;
      background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%);
      border: 1px solid var(--border); margin-bottom: 20px;
    }}
    .eyebrow {{ font-size: 11px; font-weight: 700; letter-spacing: 0.14em; text-transform: uppercase; color: var(--blue); }}
    h1 {{ margin: 4px 0 4px; font-size: 26px; font-weight: 800; }}
    .muted {{ color: var(--muted); font-size: 12.5px; }}
    .grid-kpi {{
      display: grid; grid-template-columns: repeat(auto-fit, minmax(155px, 1fr)); gap: 12px; margin-bottom: 20px;
    }}
    .kpi {{
      background: var(--panel); border: 1px solid var(--border); border-radius: 14px; padding: 16px;
    }}
    .kpi small {{ display: block; font-size: 10.5px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: var(--muted); }}
    .kpi strong {{ display: block; font-size: 28px; font-weight: 800; margin-top: 6px; color: var(--ink); }}
    .kpi span {{ font-size: 11.5px; color: var(--blue); }}
    .two-col {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 16px; margin-bottom: 20px; }}
    .panel {{
      background: var(--panel); border: 1px solid var(--border); border-radius: 14px; padding: 20px; margin-bottom: 18px;
    }}
    .panel h2 {{ margin: 0 0 12px; font-size: 16px; font-weight: 700; }}
    .stat-row {{ display: flex; justify-content: space-between; padding: 8px 0; border-bottom: 1px solid var(--border); font-size: 13.5px; }}
    .stat-row:last-child {{ border-bottom: 0; }}
    .bar-track {{ height: 10px; border-radius: 999px; background: var(--panel-2); overflow: hidden; display: flex; margin: 12px 0; }}
    .bar-valid {{ background: var(--emerald); }}
    .bar-review {{ background: var(--amber); }}
    .bar-invalid {{ background: var(--rose); }}
    .table-wrap {{ overflow-x: auto; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th {{ text-align: left; font-size: 11px; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); padding: 10px 12px; border-bottom: 1px solid var(--border); }}
    td {{ padding: 11px 12px; border-bottom: 1px solid var(--border); vertical-align: top; }}
    .pill {{
      display: inline-block; padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 700;
      background: rgba(96, 165, 250, 0.14); color: var(--blue); border: 1px solid rgba(96, 165, 250, 0.25);
    }}
    .pill.ok {{ background: rgba(52, 211, 153, 0.14); color: var(--emerald); border-color: rgba(52, 211, 153, 0.25); }}
    .pill.accent {{ background: rgba(129, 140, 248, 0.18); color: var(--indigo); border-color: rgba(129, 140, 248, 0.35); }}
    .pill.muted-pill {{ background: rgba(148, 163, 184, 0.12); color: var(--muted); border-color: rgba(148, 163, 184, 0.2); }}
    .empty {{ text-align: center; color: var(--muted); padding: 20px; }}
  </style>
</head>
<body>
  <div class="shell">
    <header class="header">
      <div>
        <div class="eyebrow">RECRUITIQ · ANALYTICS REPORT</div>
        <h1>Outreach &amp; Pipeline Intelligence</h1>
        <div class="muted">{_esc(u.get('full_name') or 'User')} · {_esc(u.get('email') or '')}</div>
      </div>
      <div style="text-align:right">
        <div class="pill ok">DARK THEME EXPORT</div>
        <div class="muted" style="margin-top:6px">Generated {_esc(snapshot['generated_at'])}</div>
      </div>
    </header>

    <section class="grid-kpi">
      <div class="kpi"><small>Searches</small><strong>{m.get('total_searches', 0)}</strong><span>User discovery runs</span></div>
      <div class="kpi"><small>Selected</small><strong>{m.get('selected_opportunities', 0)}</strong><span>{m.get('selected_jobs', 0)} jobs · {m.get('selected_leads', 0)} leads</span></div>
      <div class="kpi"><small>Drafts Pending</small><strong>{m.get('drafts_pending', 0)}</strong><span>Awaiting review/send</span></div>
      <div class="kpi"><small>Emails Sent</small><strong>{m.get('emails_sent', 0)}</strong><span>Tracked via Gmail API</span></div>
      <div class="kpi"><small>Replies</small><strong>{m.get('replies_received', 0)}</strong><span>{reply_rate}% reply rate</span></div>
      <div class="kpi"><small>Follow-ups</small><strong>{m.get('followups_pending', 0)}</strong><span>Scheduled / pending</span></div>
    </section>

    <section class="two-col">
      <div class="panel">
        <h2>Pipeline Inventory</h2>
        <div class="stat-row"><span>Job Requirements</span><strong>{p['jobs']}</strong></div>
        <div class="stat-row"><span>Recruiter Contacts</span><strong>{p['recruiters']}</strong></div>
        <div class="stat-row"><span>B2B Business Leads</span><strong>{p['leads']}</strong></div>
        <div class="stat-row"><span>B2B Buyers / Sellers</span><strong>{p['buyers']} / {p['sellers']}</strong></div>
        <div class="stat-row"><span>Indexed Source Posts</span><strong>{p['posts']}</strong></div>
      </div>
      <div class="panel">
        <h2>Match Validator Health</h2>
        <div class="bar-track">
          <div class="bar-valid" style="width:{val_valid_pct}%"></div>
          <div class="bar-review" style="width:{val_review_pct}%"></div>
          <div class="bar-invalid" style="width:{val_invalid_pct}%"></div>
        </div>
        <div class="stat-row"><span>Valid Matches</span><strong style="color:var(--emerald)">{v.get('valid', 0)}</strong></div>
        <div class="stat-row"><span>Needs Human Review</span><strong style="color:var(--amber)">{v.get('needs_review', 0)}</strong></div>
        <div class="stat-row"><span>Rejected / Invalid</span><strong style="color:var(--rose)">{v.get('invalid', 0)}</strong></div>
        <div class="stat-row"><span>Total Validated Posts</span><strong>{v.get('total', 0)}</strong></div>
      </div>
    </section>

    <section class="panel">
      <h2>Recent Outreach &amp; Reply Tracking</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Recipient</th><th>Type</th><th>Subject</th><th>Delivery</th><th>Reply</th><th>Sent At</th></tr></thead>
          <tbody>{outreach_rows_html}</tbody>
        </table>
      </div>
    </section>

    <section class="panel">
      <h2>Recent Search History</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Query</th><th>Mode</th><th>Results</th><th>Created At</th></tr></thead>
          <tbody>{search_rows_html}</tbody>
        </table>
      </div>
    </section>
  </div>
</body>
</html>"""


def export_analytics_report(
    conn: sqlite3.Connection,
    user_id: int,
    *,
    output_dir: Path | None = None,
) -> tuple[str, Path]:
    """Generate and persist standalone dark-theme analytics_report.html."""
    target_dir = output_dir or DATA_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    snapshot = collect_analytics_snapshot(conn, user_id)
    html_text = render_analytics_report_html(snapshot)

    user_report = target_dir / f"analytics_report_u{user_id}.html"
    latest_report = target_dir / "analytics_report.html"
    user_report.write_text(html_text, encoding="utf-8")
    latest_report.write_text(html_text, encoding="utf-8")
    return html_text, user_report
