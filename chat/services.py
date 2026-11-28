"""Chat helpers shared by the client pages, the JSON API and the staff inbox."""
import hashlib
import re
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Count, OuterRef, Q, Subquery
from django.utils import timezone

from .models import Call, ChatProfile, Conversation, Follow, Membership, Message

SUPPORT_NAME = "Support Team"
MAX_BODY = 2000
MAX_GROUP = 50
RING_SECONDS = 45          # unanswered call -> missed
CALL_STALE_SECONDS = 25    # a side that stops polling for this long ends the call
ONLINE_SECONDS = 90
HANDLE_RE = re.compile(r"^[a-z0-9_.]{3,24}$")


# ── who may chat ────────────────────────────────────────────────────────────
def is_client(user):
    """Clients only: staff use the staff inbox, control/view portals have no chat."""
    return bool(
        user and user.is_authenticated and user.is_active
        and not (user.is_staff or user.is_superuser or getattr(user, "is_control", False)
                 or getattr(user, "is_view", False))
    )


def client_users():
    from django.contrib.auth import get_user_model
    return get_user_model().objects.filter(is_active=True, is_staff=False, is_superuser=False,
                                           is_control=False, is_view=False)


# ── profiles ────────────────────────────────────────────────────────────────
def profile_of(user):
    try:
        return user.chat_profile
    except ChatProfile.DoesNotExist:
        return None


def clean_handle(raw):
    return re.sub(r"[^a-z0-9_.]", "", (raw or "").strip().lstrip("@").lower())[:24]


def suggest_handle(name, user_id):
    base = clean_handle(re.sub(r"\s+", ".", (name or "").strip().lower())).strip("._") or "member"
    base = base[:18]
    cand = base if len(base) >= 3 else f"{base}{user_id}"
    n = 0
    while ChatProfile.objects.filter(handle=cand).exists():
        n += 1
        cand = f"{base[:18]}{user_id}" if n == 1 else f"{base[:16]}{user_id}{n}"
    return cand


def suggested_name(user):
    """First name from the client's latest loan application (they can change it)."""
    from accounts.models import LoanApplication
    loan = LoanApplication.objects.filter(user=user).exclude(full_name="").order_by("-id").first()
    if loan and loan.full_name:
        return loan.full_name.strip().split()[0].title()[:40]
    return ""


_TONES = 6


def avatar_of(name, seed):
    """Initials + one of 6 brand tones (stable per user / conversation)."""
    parts = [p for p in re.split(r"\s+", (name or "").strip()) if p]
    initials = "".join(p[0] for p in parts[:2]).upper() or "?"
    tone = int(hashlib.md5(str(seed).encode()).hexdigest(), 16) % _TONES
    return {"initials": initials, "tone": tone}


def person(user, me=None):
    """Public card of a client: only chat-profile fields."""
    p = profile_of(user)
    if p is None:
        return None
    d = {
        "id": user.pk, "name": p.display_name, "handle": p.handle, "bio": p.bio,
        "photo": _url(p.photo), "online": is_online(p), "last_seen": p.last_seen,
        **avatar_of(p.display_name, f"u{user.pk}"),
    }
    if me is not None and me.pk != user.pk:
        d["i_follow"] = Follow.objects.filter(follower=me, following=user).exists()
        d["follows_me"] = Follow.objects.filter(follower=user, following=me).exists()
    return d


def is_online(p):
    return bool(p and p.last_seen and timezone.now() - p.last_seen < timedelta(seconds=ONLINE_SECONDS))


def touch(user):
    """Update last_seen at most every 30 s (cheap enough for polling)."""
    p = profile_of(user)
    if p and (not p.last_seen or timezone.now() - p.last_seen > timedelta(seconds=30)):
        p.last_seen = timezone.now()
        p.save(update_fields=["last_seen"])


def _url(f):
    try:
        return f.url if f else ""
    except Exception:
        return ""


# ── conversations ──────────────────────────────────────────────────────────
def membership(conv, user):
    return Membership.objects.filter(conversation=conv, user=user).first()


def support_conversation(user):
    conv, _ = Conversation.objects.get_or_create(key=f"s:{user.pk}", defaults={"kind": Conversation.SUPPORT,
                                                                               "created_by": user})
    Membership.objects.get_or_create(conversation=conv, user=user)
    if not conv.messages.exists():
        post(conv, None, Message.SYSTEM,
             "Hi! Ask us anything about your loan, wallet or account. We usually reply within 24 hours.")
    return conv


def direct_conversation(a, b):
    lo, hi = sorted([a.pk, b.pk])
    key = f"{lo}:{hi}"
    try:
        with transaction.atomic():
            conv, created = Conversation.objects.get_or_create(key=key, defaults={"kind": Conversation.DIRECT,
                                                                                  "created_by": a})
    except IntegrityError:
        conv, created = Conversation.objects.get(key=key), False
    for u in (a, b):
        Membership.objects.get_or_create(conversation=conv, user=u)
    return conv


def create_group(owner, title, members):
    conv = Conversation.objects.create(kind=Conversation.GROUP, title=title[:40], created_by=owner)
    Membership.objects.create(conversation=conv, user=owner, role=Membership.OWNER)
    for u in members:
        if u.pk != owner.pk:
            Membership.objects.get_or_create(conversation=conv, user=u)
    post(conv, None, Message.SYSTEM, f"{profile_of(owner).display_name} created the group")
    return conv


def other_member(conv, me):
    m = conv.memberships.exclude(user=me).select_related("user__chat_profile").first()
    return m.user if m else None


def header_of(conv, me):
    """Name / avatar / subtitle of a conversation as `me` sees it."""
    if conv.kind == Conversation.SUPPORT:
        return {"name": SUPPORT_NAME, "official": True, "initials": "", "tone": 0, "photo": "",
                "sub": "Official · replies within 24h", "other": None}
    if conv.kind == Conversation.GROUP:
        n = conv.memberships.count()
        return {"name": conv.title or "Group", "group": True, "photo": "", "other": None,
                "sub": f"{n} member{'s' if n != 1 else ''}", **avatar_of(conv.title, f"g{conv.pk}")}
    other = other_member(conv, me)
    pd = person(other) if other else None
    if not pd:
        return {"name": "Deleted user", "initials": "?", "tone": 0, "photo": "", "sub": "", "other": None}
    return {"name": pd["name"], "photo": pd["photo"], "initials": pd["initials"], "tone": pd["tone"],
            "handle": pd["handle"], "online": pd["online"], "other": other,
            "sub": "Online" if pd["online"] else "@" + pd["handle"]}


def inbox(me, kind=None):
    """Conversations of `me`, newest first, with last message and unread count."""
    last = Message.objects.filter(conversation=OuterRef("pk")).order_by("-id")
    my_read = Membership.objects.filter(conversation=OuterRef("pk"), user=me).values("last_read_id")[:1]
    qs = (Conversation.objects.filter(memberships__user=me)
          .annotate(last_id=Subquery(last.values("id")[:1]), my_read=Subquery(my_read))
          .order_by("-last_message_at", "-id"))
    if kind:
        qs = qs.filter(kind=kind)
    convs = list(qs[:200])
    ids = [c.pk for c in convs]
    lasts = {m.conversation_id: m for m in Message.objects.filter(id__in=[c.last_id for c in convs if c.last_id])}
    unread = dict(Message.objects.filter(conversation_id__in=ids)
                  .exclude(sender=me)
                  .filter(id__gt=Subquery(Membership.objects.filter(conversation=OuterRef("conversation"), user=me)
                                          .values("last_read_id")[:1]))
                  .values_list("conversation").annotate(n=Count("id")))
    rows = []
    for c in convs:
        h = header_of(c, me)
        m = lasts.get(c.pk)
        rows.append({
            "id": c.pk, "kind": c.kind, "name": h["name"], "photo": h.get("photo", ""),
            "initials": h.get("initials", ""), "tone": h.get("tone", 0), "official": h.get("official", False),
            "group": c.kind == Conversation.GROUP, "online": h.get("online", False),
            "preview": preview_of(m, me) if m else "No messages yet",
            "at": m.created_at if m else c.created_at, "unread": unread.get(c.pk, 0),
        })
    return rows


def unread_total(me):
    return (Message.objects.filter(conversation__memberships__user=me)
            .exclude(sender=me)
            .filter(id__gt=Subquery(Membership.objects.filter(conversation=OuterRef("conversation"), user=me)
                                    .values("last_read_id")[:1]))
            .count())


def preview_of(m, me):
    who = ""
    if m.sender_id == me.pk:
        who = "You: "
    elif m.from_staff:
        who = ""
    elif m.conversation.kind == Conversation.GROUP and m.sender_id:
        p = profile_of(m.sender)
        who = f"{p.display_name}: " if p else ""
    if m.kind == Message.IMAGE:
        return who + "📷 Photo"
    if m.kind == Message.CALL:
        return "📞 " + m.body
    return (who + m.body)[:90]


# ── messages ────────────────────────────────────────────────────────────────
def post(conv, sender, kind, body="", image=None, from_staff=False):
    m = Message.objects.create(conversation=conv, sender=sender, kind=kind, body=(body or "")[:MAX_BODY],
                               image=image, from_staff=from_staff)
    Conversation.objects.filter(pk=conv.pk).update(last_message_at=m.created_at)
    if sender is not None and not from_staff:
        Membership.objects.filter(conversation=conv, user=sender).update(last_read_id=m.pk)
    if from_staff:
        Conversation.objects.filter(pk=conv.pk).update(staff_last_read_id=m.pk)
    return m


def serialize(m, me, staff_view=False):
    mine = (m.from_staff if staff_view else (m.sender_id == me.pk and not m.from_staff))
    d = {"id": m.id, "kind": m.kind, "body": m.body, "image": _url(m.image), "mine": mine,
         "at": timezone.localtime(m.created_at).isoformat(), "from_staff": m.from_staff, "sender": None}
    if m.kind != Message.SYSTEM and not mine:
        if m.from_staff:
            d["sender"] = {"name": SUPPORT_NAME, "official": True, "initials": "", "tone": 0, "photo": ""}
        elif m.sender_id:
            p = profile_of(m.sender)
            if p:
                d["sender"] = {"name": p.display_name, "handle": p.handle, "photo": _url(p.photo),
                               **avatar_of(p.display_name, f"u{m.sender_id}")}
    return d


def mark_read(conv, me, upto):
    Membership.objects.filter(conversation=conv, user=me, last_read_id__lt=upto).update(last_read_id=upto)


def others_read_upto(conv, me):
    """Highest message id every other member has read (for the double tick)."""
    vals = list(conv.memberships.exclude(user=me).values_list("last_read_id", flat=True))
    if conv.kind == Conversation.SUPPORT:
        vals = [conv.staff_last_read_id]
    return min(vals) if vals else 0


# ── calls ──────────────────────────────────────────────────────────────────
def tidy_call(call):
    """Ring timeout and stale active calls are ended lazily, whenever someone looks."""
    now = timezone.now()
    if call.status == Call.RINGING and now - call.created_at > timedelta(seconds=RING_SECONDS):
        finish_call(call, Call.MISSED)
    elif call.status == Call.RINGING and call.caller_seen and now - call.caller_seen > timedelta(seconds=CALL_STALE_SECONDS):
        finish_call(call, Call.CANCELLED)
    elif call.status == Call.ACTIVE:
        stale = [s for s in (call.caller_seen, call.callee_seen) if s and now - s > timedelta(seconds=CALL_STALE_SECONDS)]
        if stale:
            finish_call(call, Call.ENDED)
    return call


def finish_call(call, status):
    with transaction.atomic():
        c = Call.objects.select_for_update().get(pk=call.pk)
        if c.status not in Call.OPEN:
            call.status = c.status
            return call
        c.status = status
        c.ended_at = timezone.now()
        c.offer = c.answer = ""        # SDP holds network addresses: do not keep it
        c.save(update_fields=["status", "ended_at", "offer", "answer"])
    call.status, call.ended_at = c.status, c.ended_at
    if status == Call.ENDED and c.answered_at:
        secs = int((c.ended_at - c.answered_at).total_seconds())
        text = f"Voice call · {secs // 60}:{secs % 60:02d}"
    else:
        text = {Call.MISSED: "Missed voice call", Call.DECLINED: "Declined voice call",
                Call.CANCELLED: "Cancelled voice call", Call.ENDED: "Voice call"}[status]
    post(c.conversation, c.caller, Message.CALL, text)
    return call


def open_call_of(user):
    for c in Call.objects.filter(Q(caller=user) | Q(callee=user), status__in=Call.OPEN).order_by("-id")[:3]:
        tidy_call(c)
        if c.status in Call.OPEN:
            return c
    return None
