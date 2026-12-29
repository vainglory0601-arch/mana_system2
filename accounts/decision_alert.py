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


def _day_rows(day=None, actor=None):
    """Staff approvals / declines on one day (owner's time zone; default today), oldest first."""
    from datetime import timedelta
    from .models import StaffActivityLog
    from .watchdog import WATCH_TZ
    day = day or datetime.now(WATCH_TZ).date()
    start = datetime.combine(day, time.min, tzinfo=WATCH_TZ)
    qs = StaffActivityLog.objects.filter(action="LOAN_STATUS", new_value__in=list(WORD), created_at__gte=start,
                                         created_at__lt=start + timedelta(days=1))
    if actor is not None:
        qs = qs.filter(actor=actor)
    return qs.select_related("target", "actor").order_by("created_at")


def _items(rows):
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
    return items


def build_message(actor, day=None) -> str:
    """This staff member's approvals / declines of the day, one line per client, latest decision wins."""
    return format_message(staff_name(actor), _items(_day_rows(day, actor)), day)


def all_staff_messages(day=None):
    """/loancheck in the owner's bot: one message per staff account that approved or declined a loan that day,
    in the order they made their first decision. Empty list = nobody decided anything."""
    by_staff = {}
    for r in _day_rows(day):
        if r.actor is not None and is_staff_account(r.actor):
            by_staff.setdefault(r.actor_id, (r.actor, []))[1].append(r)
    return [format_message(staff_name(actor), _items(rows), day) for actor, rows in by_staff.values()]


def format_message(staff, items, day=None) -> str:
    """items = [(client phone, client name, "APPROVED" | "REJECTED"), ...] oldest first."""
    from .watchdog import _now_str
    lines = [f"CS : {html.escape(phone)}" + (f" / {html.escape(name)}" if name else "") + f" / <b>{WORD[st]}</b>"
             for phone, name, st in items]
    ok = sum(1 for _p, _n, st in items if st == "APPROVED")
    no = len(items) - ok
    more = len(lines) - MAX_LINES
    if more > 0:
        lines = [f"… {more} earlier"] + lines[-MAX_LINES:]
    return "\n".join([f"👤 <b>Staff : {html.escape(staff)}</b>", "━━━━━━━━━━━━━━"] + lines + [
        "━━━━━━━━━━━━━━", (f"{day:%d %b %Y}" if day else "Today") + f": ✅ {ok} approved · ❌ {no} declined", f"🕒 {_now_str()}"])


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
