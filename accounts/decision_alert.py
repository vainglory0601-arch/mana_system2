"""Loan decisions -> the owner's own Telegram (owner, Dec 2026).

Every time a staff account approves or declines a client's loan, the bot sends the owner a private message with that
staff member's decisions of the day, e.g.

    Staff : Linda
    CS : 09525422451 / John Mery / Approved
    CS : 095245645 / Madam Da / Declined

The list is built from StaffActivityLog (LOAN_STATUS rows), so it covers every page that can change a loan
(staff loans page, control / view pages, the admin, auto-approve from the account status). Sent after the database
commit, from a background thread (telegram_alert._send), so a Telegram problem never slows or breaks an approval.
Goes to TELEGRAM_OWNER_CHAT_ID (several ids allowed, comma-separated).
"""
import html
import logging
from datetime import datetime, time

from django.db import transaction

log = logging.getLogger(__name__)

WORD = {"APPROVED": "Approved", "REJECTED": "Declined"}
MAX_LINES = 40          # Telegram allows 4096 characters per message


def is_staff_account(user) -> bool:
    return bool(user is not None and getattr(user, "pk", None) and (
        user.is_staff or user.is_superuser or getattr(user, "is_control", False) or getattr(user, "is_view", False)))


def staff_name(user) -> str:
    """The name the Boss gave this staff account (/admin → Staff accounts → "Name shown to clients"), else its phone."""
    try:
        name = (user.agent_profile.name or "").strip()
    except Exception:
        name = ""
    return name or str(getattr(user, "phone", "") or user.pk)


def _client_name(user) -> str:
    try:
        return (user.loan_applications.order_by("-created_at").values_list("full_name", flat=True).first() or "").strip()
    except Exception:
        return ""


def build_message(actor) -> str:
    """This staff member's approvals / declines today (owner's time zone), one line per client, latest decision wins."""
    from .models import StaffActivityLog
    from .watchdog import WATCH_TZ
    now = datetime.now(WATCH_TZ)
    start = datetime.combine(now.date(), time.min, tzinfo=WATCH_TZ)
    rows = (StaffActivityLog.objects.filter(actor=actor, action="LOAN_STATUS", created_at__gte=start,
                                            new_value__in=list(WORD)).select_related("target").order_by("created_at"))
    latest = {}                                    # client -> decision; a changed decision moves to the end
    for r in rows:
        key = r.target_id or r.target_label
        latest.pop(key, None)
        latest[key] = r
    items = []
    for r in latest.values():
        u = r.target
        phone = str(u.phone) if u is not None else (r.target_label or "—")
        items.append((phone, _client_name(u) if u is not None else "", r.new_value))
    return format_message(staff_name(actor), items)


def format_message(staff, items) -> str:
    """items = [(client phone, client name, "APPROVED" | "REJECTED"), ...] oldest first."""
    from .watchdog import _now_str
    lines = [f"CS : {html.escape(phone)}" + (f" / {html.escape(name)}" if name else "") + f" / <b>{WORD[st]}</b>"
             for phone, name, st in items]
    ok = sum(1 for _p, _n, st in items if st == "APPROVED")
    no = len(items) - ok
    more = len(lines) - MAX_LINES
    if more > 0:
        lines = [f"… {more} earlier today"] + lines[-MAX_LINES:]
    return "\n".join([f"👤 <b>Staff : {html.escape(staff)}</b>", "━━━━━━━━━━━━━━"] + lines + [
        "━━━━━━━━━━━━━━", f"Today: ✅ {ok} approved · ❌ {no} declined", f"🕒 {_now_str()}"])


def loan_decided(actor, loan, new_status) -> None:
    """Called by the watchdog when a loan's status changes. Only staff approvals / declines are sent."""
    if str(new_status or "").upper() not in WORD or not is_staff_account(actor):
        return

    def send():
        from .telegram_alert import send_owner_dm
        try:
            send_owner_dm(build_message(actor))
        except Exception as e:
            log.warning("loan decision alert failed: %s", e)
    transaction.on_commit(send)
