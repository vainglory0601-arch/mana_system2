"""Who gets which phone notification. Everything is sent after the database change is saved, from a small
background pool, so a chat message or a staff click never waits for Google / Apple."""
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from django.conf import settings
from django.db import close_old_connections, connection, transaction
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone

from . import webpush

log = logging.getLogger(__name__)
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="push")   # few extra database connections
VIEWING_SECONDS = 6          # a client whose open chat polled this recently is reading it: no alert for that chat
MAX_FAILS = 5


def _run(fn, *args):
    if getattr(settings, "PUSH_INLINE", False):     # tests
        fn(*args)
        return
    _pool.submit(_job, fn, *args)


def _job(fn, *args):
    close_old_connections()
    try:
        fn(*args)
    except Exception:                  # never let a notification problem reach the site
        log.exception("[push] failed")
    finally:
        connection.close()


def later(fn, *args):
    """Run fn(*args) in the background once the current database transaction is saved."""
    transaction.on_commit(lambda: _run(fn, *args))


def deliver(user_ids, payload, ttl=86400, urgency="normal", topic=""):
    """Send `payload` to every saved phone of these users. Dead subscriptions are removed."""
    from .models import PushSubscription
    if not getattr(settings, "PUSH_ENABLED", True):
        return 0
    payload.setdefault("ts", int(timezone.now().timestamp() * 1000))
    payload.setdefault("i", static("img/brand-icon-192.png"))
    payload.setdefault("bd", static("img/push-badge.png"))
    sent = 0
    for sub in PushSubscription.objects.filter(user_id__in=list(user_ids)):
        try:
            code = webpush.send(sub, payload, ttl=ttl, urgency=urgency, topic=topic)
        except Exception as e:      # network trouble: count it, try again next time
            log.warning("[push] %s: %s", sub.endpoint[:60], e)
            code = 0
        if code in (404, 410):
            sub.delete()
        elif 200 <= code < 300:
            sent += 1
            if sub.fail_count or not sub.last_ok or timezone.now() - sub.last_ok > timedelta(hours=1):
                PushSubscription.objects.filter(pk=sub.pk).update(fail_count=0, last_ok=timezone.now())
        else:
            if code:
                log.warning("[push] %s answered %s", sub.endpoint[:60], code)
            if sub.fail_count + 1 >= MAX_FAILS:
                sub.delete()
            else:
                PushSubscription.objects.filter(pk=sub.pk).update(fail_count=sub.fail_count + 1)
    return sent


# ── chat ──────────────────────────────────────────────────────────────────
def _short(text, n=140):
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _what(m):
    from chat import services as S
    from chat.models import Message
    k = m.kind
    if k == Message.IMAGE:
        return "📷 " + (_short(S.plain(m.body), 120) or ("Photos" if m.album else "Photo"))
    if k == Message.AUDIO:
        return "🎤 Voice message"
    if k == Message.FILE:
        return "📎 " + (m.file_name or "File")
    if k == Message.STICKER:
        return S.STICKERS.get(m.body, ("🙂", ""))[0] + " Sticker"
    if k == Message.LOCATION:
        return "📍 Location"
    return _short(S.plain(m.body))


def message_alert(msg_id):
    from chat import services as S
    from chat.models import Conversation, Membership, Message
    m = (Message.objects.select_related("conversation", "sender__chat_profile").filter(pk=msg_id).first())
    if m is None or m.is_bot or m.kind == Message.DELETED:
        return
    conv = m.conversation
    missed = m.kind == Message.CALL and m.body.startswith(("Missed", "Cancelled"))
    if m.kind == Message.CALL and not missed:
        return                         # the call itself was answered / declined in the page
    if m.kind == Message.SYSTEM and conv.kind != Conversation.SUPPORT:
        return                         # "X joined the group" and the like
    if m.album and Message.objects.filter(conversation=conv, album=m.album, sender_id=m.sender_id, id__lt=m.pk).exists():
        return                         # several photos sent together: one alert (the first photo)
    mems = Membership.objects.filter(conversation=conv, muted=False).exclude(user_id=m.sender_id)
    if not missed:
        recent = timezone.now() - timedelta(seconds=VIEWING_SECONDS)
        mems = mems.exclude(seen_at__gte=recent)
    ids = list(mems.values_list("user_id", flat=True))
    if not ids:
        return
    if conv.kind == Conversation.SUPPORT:
        title = (m.agent_name + " · Support") if (m.from_staff and m.agent_name) else S.SUPPORT_NAME
        body = _what(m) if m.kind != Message.SYSTEM else _short(m.body)
    elif conv.kind == Conversation.GROUP:
        title = conv.title or "Group"
        who = S.name_of(m.sender) if m.sender_id else ""
        body = (who + ": " if who else "") + _what(m)
    else:
        title = S.name_of(m.sender) if m.sender_id else S.DELETED_NAME
        body = _what(m)
    if missed:
        caller = S.SUPPORT_NAME if m.from_staff else (S.name_of(m.sender) if m.sender_id else "")
        payload = {"t": "Missed voice call", "b": caller, "g": f"call-{conv.pk}",
                   "u": reverse("chat_room", args=[conv.pk])}
    else:
        payload = {"t": title, "b": body, "g": f"chat-{conv.pk}", "u": reverse("chat_room", args=[conv.pk])}
    deliver(ids, payload, ttl=3 * 86400, urgency="high", topic=f"chat-{conv.pk}")


def call_alert(call_id):
    from chat import services as S
    from chat.models import Call
    c = Call.objects.select_related("caller__chat_profile").filter(pk=call_id).first()
    if c is None or c.status != Call.RINGING or not c.callee_id:
        return
    staff = c.caller.is_staff or c.caller.is_superuser
    payload = {"t": S.SUPPORT_NAME if staff else S.name_of(c.caller), "b": "📞 Incoming voice call",
               "g": f"call-{c.conversation_id}", "u": reverse("chat_call", args=[c.pk]), "c": 1}
    deliver([c.callee_id], payload, ttl=40, urgency="high", topic=f"call-{c.conversation_id}")


# ── loan, withdrawals, notices ───────────────────────────────────────────────
LOAN_TEXT = {
    "REVIEW": ("Loan application", "Your loan application is now being reviewed."),
    "APPROVED": ("Loan approved 🎉", "Good news: your loan application was approved. Tap to see the details."),
    "REJECTED": ("Loan application", "There is an update on your loan application. Tap to see it."),
}
WITHDRAW_TEXT = {
    "waiting": "Your withdrawal is waiting for approval.",
    "reviewed": "Your withdrawal was reviewed.",
    "paid": "Your withdrawal was sent. Tap to see it in your wallet.",
    "rejected": "There is an update on your withdrawal. Tap to see it.",
    "withdrawal_fail": "There is an update on your withdrawal. Tap to see it.",
}


def loan_alert(user_id, status):
    title, body = LOAN_TEXT[status]
    deliver([user_id], {"t": title, "b": body, "g": "loan", "u": reverse("dashboard")},
            ttl=7 * 86400, topic="loan")


def withdraw_alert(user_id, wd_id, status):
    title = "Withdrawal sent" if status == "paid" else "Withdrawal"
    deliver([user_id], {"t": title, "b": WITHDRAW_TEXT[status], "g": f"wd-{wd_id}", "u": reverse("wallet")}, ttl=7 * 86400, topic=f"wd-{wd_id}")


def notice_alert(user_id):
    # the notice text itself stays in the app (lock screens are seen by others)
    deliver([user_id], {"t": "New notice", "b": "You have a new notice on your account. Tap to read it.",
                        "g": "notice", "u": reverse("notifications")}, ttl=7 * 86400, topic="notice")


def test_alert(sub_id):
    from .models import PushSubscription
    sub = PushSubscription.objects.filter(pk=sub_id).first()
    if sub is None:
        return 0
    payload = {"t": "Notifications are on ✅", "b": "This is how messages, calls and loan updates will reach you.",
               "g": "test", "u": reverse("profile"),
               "i": static("img/brand-icon-192.png"), "bd": static("img/push-badge.png"),
               "ts": int(timezone.now().timestamp() * 1000)}
    try:
        code = webpush.send(sub, payload, ttl=600, urgency="high")
    except Exception as e:
        log.warning("[push] test: %s", e)
        return 0
    if code in (404, 410):
        sub.delete()
    return code
