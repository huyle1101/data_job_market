"""Email a summary of a pipeline run through Gmail.

    python shared/email_report.py              email the latest run
    python shared/email_report.py --preview    write the email to report_preview.html instead of sending it

A report the pipeline could not send is marked with a file in the folder of its run, and the next
run sends it.

Settings in .env: EMAIL_ADDRESS, EMAIL_APP_PASSWORD (a Gmail app password, not the
account password), EMAIL_TO (optional, EMAIL_ADDRESS by default), GOOGLE_SHEETS_ID
(optional, adds a link to the sheet)
"""
import os
import smtplib
import ssl
import sys
from email.message import EmailMessage
from html import escape
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from shared.run_report import parse_run, run_dirs
from shared.crawl_health import check as check_crawlers

load_dotenv(ROOT / ".env")

RESULTS = {
    "success": ("✅", "Thành công"),
    "warning": ("⚠️", "Xong, nhưng có crawler lỗi"),
    "failed": ("❌", "Có bước bị lỗi"),
    "incomplete": ("❌", "Dừng giữa chừng"),
}
STATUSES = {
    "success": "✅ xong", "timeout": "⏱️ hết giờ", "failed": "❌ lỗi", "incomplete": "❌ dừng giữa chừng",
    "skipped": "⏭️ bỏ qua",
}
UNSENT_FILE = "unsent_email.txt"  # holds the error that stopped that run, usually empty
CELL = "padding:6px 10px;border-bottom:1px solid #ddd;text-align:left"


def _number(value) -> str:
    return f"{value:,}".replace(",", ".") if isinstance(value, int) else "–"


def _table(headers: list[str], rows: list[list]) -> str:
    head = "".join(f'<th style="{CELL}">{escape(h)}</th>' for h in headers)
    body = "".join("<tr>" + "".join(f'<td style="{CELL}">{escape(str(c))}</td>' for c in row) + "</tr>" for row in rows)
    return f'<table style="border-collapse:collapse;font-size:14px"><tr>{head}</tr>{body}</table>'


def crawler_alerts(run: dict) -> list[dict]:
    """Warnings of shared/crawl_health.py. A broken check must not stop the email, so it becomes a warning too."""
    try:
        return check_crawlers(run)
    except Exception as e:
        return [{"platform": "crawl_health", "message": f"không kiểm tra được dữ liệu cào: {e}"}]


def build_email(run: dict, error: str = "", alerts: list[dict] | None = None) -> tuple[str, str]:
    """(subject, html). `error` is the exception that stopped the flow, if any.
    `alerts`: warnings about broken crawlers, from crawler_alerts()."""
    alerts = alerts or []
    result = "incomplete" if error else run["result"]
    icon, label = RESULTS[result]
    day, time = run["started"].split(" ")
    when = f"{day[8:]}/{day[5:7]} {time[:5]}"
    detail = f" ({run['problems']})" if run["problems"] else ""
    jobs = f" - {_number(run['jobs_saved'])} job" if run["crawl"] else ""  # a resumed run crawls nothing
    broken = sorted({a["platform"] for a in alerts})
    warning = f" ⚠️ crawler hỏng: {', '.join(broken)} -" if broken else ""
    subject = f"[Pipeline]{warning} {icon} {label}{detail}{jobs} - {when}"

    parts = [
        f"<h2>{icon} {escape(label)}</h2>",
        f"<p>Bắt đầu {when}, chạy {run['minutes']:.0f} phút.<br>"
        + (f"Job cào được: <b>{_number(run['jobs_saved'])}</b><br>" if run["crawl"] else "")
        + f"Dòng mới vào database: <b>{_number(run['rows_loaded'])}</b></p>",
    ]
    if alerts:
        items = "".join(f"<li><b>{escape(a['platform'])}</b>: {escape(a['message'])}</li>" for a in alerts)
        parts.append('<div style="background:#fff4e5;border-left:4px solid #f2a600;padding:8px 14px;margin:10px 0">'
                     f"<h3 style=\"margin:4px 0\">⚠️ Crawler có thể đã hỏng</h3><ul>{items}</ul>"
                     '<p style="color:#666;font-size:13px">Nếu trang web cố ý bỏ một trường không dùng tới, thêm trường đó vào '
                     "FIELD_ALERT_IGNORE trong shared/config.py để thôi nhắc.</p></div>")
    if error:
        parts.append(f'<p style="color:#b00020"><b>Pipeline dừng vì:</b> {escape(error[:1000])}</p>')
    if run["crawl"]:
        parts.append("<h3>Crawler</h3>" + _table(
            ["Nền tảng", "Trạng thái", "Job", "Phút", "Lỗi trong log"],
            [[c["platform"], STATUSES.get(c["status"], c["status"]), _number(c["jobs_saved"]), c["minutes"], c["errors"]]
             for c in run["crawl"]]))
    # the six *_process steps only matter when one of them breaks
    steps = [s for s in run["steps"] if not s["step"].endswith("_process") or s["status"] != "success"]
    if steps:
        parts.append("<h3>Các bước sau khi cào</h3>" + _table(
            ["Bước", "Trạng thái", "Phút", "Ghi chú"],
            [[s["step"], STATUSES.get(s["status"], s["status"]), s["minutes"], s["note"]] for s in steps]))
    errors = [l for l in run["logs"] if l["errors"]]
    if errors:
        parts.append("<h3>Lỗi cuối cùng trong từng log</h3>" + _table(
            ["Log", "Số lỗi", "Lỗi cuối"], [[f"{l['group']}/{l['log']}", l["errors"], l["last_error"]] for l in errors]))
    if os.getenv("GOOGLE_SHEETS_ID"):
        parts.append(f'<p><a href="https://docs.google.com/spreadsheets/d/{escape(os.environ["GOOGLE_SHEETS_ID"])}">'
                     "Xem biểu đồ trên Google Sheets</a></p>")
    return subject, '<div style="font-family:Arial,sans-serif">' + "".join(parts) + "</div>"


def send_email(run: dict, error: str = "") -> bool:
    """Returns False if email is not set up in .env."""
    address, password = os.getenv("EMAIL_ADDRESS"), os.getenv("EMAIL_APP_PASSWORD")
    if not address or not password:
        return False
    subject, html = build_email(run, error, crawler_alerts(run))
    message = EmailMessage()
    message["Subject"] = " ".join(subject.split())
    message["From"] = address
    message["To"] = os.getenv("EMAIL_TO") or address
    message.set_content("Mở email ở chế độ HTML để xem báo cáo.")
    message.add_alternative(html, subtype="html")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30, context=ssl.create_default_context()) as smtp:
        smtp.login(address, password.replace(" ", ""))  # Google shows the app password with spaces
        smtp.send_message(message)
    return True


def mark_unsent(run_dir: Path, error: str = "") -> None:
    (run_dir / UNSENT_FILE).write_text(error, encoding="utf-8")


def send_unsent() -> int:
    """Send the reports of earlier runs that could not be sent. Returns how many were sent."""
    sent = 0
    for run_dir in run_dirs():
        marker = run_dir / UNSENT_FILE
        if not marker.exists():
            continue
        run = parse_run(run_dir)
        if run and not send_email(run, marker.read_text(encoding="utf-8")):
            break  # email is not set up
        marker.unlink()
        sent += bool(run)
    return sent


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    latest = next(run for d in reversed(run_dirs()) if (run := parse_run(d)))
    if "--preview" in sys.argv:
        subject, html = build_email(latest, alerts=crawler_alerts(latest))
        Path("report_preview.html").write_text(f'<meta charset="utf-8"><p>{escape(subject)}</p>{html}', encoding="utf-8")
        print(subject)
    else:
        if send_email(latest):
            (ROOT / "logs" / latest["run_id"] / UNSENT_FILE).unlink(missing_ok=True)
            print("Sent")
        else:
            print("EMAIL_ADDRESS or EMAIL_APP_PASSWORD is missing in .env")
