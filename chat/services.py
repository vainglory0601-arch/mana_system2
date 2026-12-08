"""Chat helpers shared by the client pages, the JSON API and the staff inbox."""
import hashlib
import re
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Count, F, OuterRef, Q, Subquery
from django.utils import timezone

from .models import Call, CallbackRequest, ChatProfile, Conversation, FaceScan, Follow, JoinRequest, Membership, Message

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
    if user is None:                       # sender account deleted (Message.sender is SET_NULL)
        return None
    try:
        return user.chat_profile
    except ChatProfile.DoesNotExist:
        return None


def clean_handle(raw):
    return re.sub(r"[^a-z0-9_.]", "", (raw or "").strip().lstrip("@").lower())[:24]


# Names that look official are never given to clients (nobody may pose as the company).
RESERVED_PARTS = ("support", "loanportal", "official", "admin", "staff", "moderator", "customerservice")


def handle_problem(handle, user=None, official=False):
    """Why this username cannot be used (None = free). Look-alikes count as taken:
    @maria.santos, @mariasantos and @maria_santos are the same name. Official accounts (made in /admin) may use the
    reserved words."""
    if not HANDLE_RE.match(handle or ""):
        return "Use 3–24 characters: letters, numbers, dot or underscore."
    if handle[0] in "._" or handle[-1] in "._":
        return "It can’t start or end with a dot or underscore."
    key = ChatProfile.key_of(handle)
    if len(key) < 3:
        return "Use at least 3 letters or numbers."
    if not official and any(part in key for part in RESERVED_PARTS):
        return "That username is reserved."
    clash = ChatProfile.objects.filter(handle_key=key)
    if user is not None:
        clash = clash.exclude(user=user)
    clash = clash.values_list("handle", flat=True).first()
    if clash:
        return "That username is taken." if clash == handle else f"Too close to @{clash}, which is taken."
    return None


def suggest_free(handle, user=None, count=3):
    """Free usernames with a number added, like Telegram: @maria.santos2, @maria.santos7 …"""
    import random
    base = (handle or "").strip("._")[:20] or "member"
    if any(part in ChatProfile.key_of(base) for part in RESERVED_PARTS):
        base = "member"
    out, tried = [], set()
    candidates = [f"{base}{i}" for i in range(1, 10)] + [f"{base}{random.randint(10, 99)}" for _ in range(6)] \
        + [f"{base}{random.randint(100, 999)}" for _ in range(6)]
    for cand in candidates:
        cand = cand[:24]
        if cand in tried:
            continue
        tried.add(cand)
        if handle_problem(cand, user) is None:
            out.append(cand)
            if len(out) == count:
                break
    return out


def suggest_handle(name, user_id):
    """A free username to prefill the setup form (from the first name)."""
    base = clean_handle(re.sub(r"\s+", ".", (name or "").strip().lower())).strip("._") or "member"
    base = base[:18]
    if handle_problem(base) is None:
        return base
    return (suggest_free(base, count=1) or [f"member{user_id}"])[0]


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
    parts = [p for p in re.split(r"\s+", (name or "").strip()) if p and p[0].isalnum()]   # "Emily · Support" → ES
    initials = "".join(p[0] for p in parts[:2]).upper() or "?"
    tone = int(hashlib.md5(str(seed).encode()).hexdigest(), 16) % _TONES
    return {"initials": initials, "tone": tone}


def mutual_ids(viewer):
    """Ids of clients who follow `viewer` and are followed back (cached on the user for one request)."""
    cache = getattr(viewer, "_chat_mutual", None)
    if cache is None:
        following = set(Follow.objects.filter(follower=viewer).values_list("following_id", flat=True))
        followers = set(Follow.objects.filter(following=viewer).values_list("follower_id", flat=True))
        cache = viewer._chat_mutual = following & followers
    return cache


def name_problem(name):
    """Clients may not take a chat name that looks like the company (the real Official badge only comes from /admin)."""
    key = re.sub(r"[^a-z0-9]", "", (name or "").lower())
    if any(part in key for part in RESERVED_PARTS):
        return "That name is kept for the company’s official accounts. Please use your own name."
    try:
        from accounts.models import CompanyInfo
        co = re.sub(r"[^a-z0-9]", "", (CompanyInfo.objects.values_list("company_name", flat=True).first() or "").lower())
    except Exception:
        co = ""
    if len(co) >= 4 and co in key:
        return "That name is kept for the company’s official accounts. Please use your own name."
    return None


def can_see_photo(viewer, owner_id):
    """A chat photo is shown to its owner, to staff, and to people who follow each other with the owner."""
    if viewer is None or not getattr(viewer, "is_authenticated", False):
        return False
    if viewer.pk == owner_id or viewer.is_staff or viewer.is_superuser:
        return True
    return owner_id in mutual_ids(viewer)


def photo_of(p, viewer):
    """Official accounts show their photo to everyone (like the Support Team)."""
    return _url(p.photo) if p.photo and (p.is_official or can_see_photo(viewer, p.user_id)) else ""


def person(user, viewer=None, rel=False):
    """Public card of a client as `viewer` sees it: only chat-profile fields; the photo only when allowed."""
    p = profile_of(user)
    if p is None:
        return None
    d = {
        "id": user.pk, "name": p.display_name, "handle": p.handle, "bio": p.bio,
        "photo": photo_of(p, viewer), "photo_locked": bool(p.photo) and not p.is_official and not can_see_photo(viewer, user.pk),
        "verified": p.is_verified, "official": p.is_official, "online": is_online(p), "last_seen": p.last_seen,
        **avatar_of(p.display_name, f"u{user.pk}"),
    }
    if rel and viewer is not None and viewer.pk != user.pk:
        d["i_follow"] = Follow.objects.filter(follower=viewer, following=user).exists()
        d["follows_me"] = Follow.objects.filter(follower=user, following=viewer).exists()
    return d


def is_online(p):
    return bool(p and p.last_seen and timezone.now() - p.last_seen < timedelta(seconds=ONLINE_SECONDS))


def touch(user):
    """Update last_seen at most every 30 s (cheap enough for polling)."""
    p = profile_of(user)
    if p and (not p.last_seen or timezone.now() - p.last_seen > timedelta(seconds=30) or p.delete_warned_at):
        p.last_seen = timezone.now()
        p.delete_warned_at = None          # back online: the "away too long" warning no longer applies
        p.save(update_fields=["last_seen", "delete_warned_at"])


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
        from .support import welcome
        welcome(conv, user)                # the assistant greets with its topic buttons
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


def create_group(owner, title, members, description="", photo=None):
    conv = Conversation.objects.create(kind=Conversation.GROUP, title=title[:40], created_by=owner,
                                       description=(description or "")[:255], photo=photo)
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
        return {"name": SUPPORT_NAME, "service": True, "initials": "", "tone": 0, "photo": "",
                "sub": "Customer service", "other": None}
    if conv.kind == Conversation.GROUP:
        n = conv.memberships.count()
        online = ChatProfile.objects.filter(user__chat_memberships__conversation=conv,
                                            last_seen__gte=timezone.now() - timedelta(seconds=ONLINE_SECONDS)).count()
        sub = f"{n} member{'s' if n != 1 else ''}" + (f", {online} online" if online else "")
        return {"name": conv.title or "Group", "group": True, "photo": _url(conv.photo), "other": None,
                "sub": sub, "members": n, "online_n": online, **avatar_of(conv.title, f"g{conv.pk}")}
    other = other_member(conv, me)
    pd = person(other, me) if other else None
    if not pd:
        return {"name": DELETED_NAME, "initials": "?", "tone": 0, "photo": "", "sub": "", "other": None, "deleted": True}
    return {"name": pd["name"], "photo": pd["photo"], "initials": pd["initials"], "tone": pd["tone"], "verified": pd["verified"],
            "official": pd["official"], "handle": pd["handle"], "online": pd["online"], "other": other,
            "sub": "Online" if pd["online"] else ("Official account" if pd["official"] else "@" + pd["handle"])}


def inbox(me, kind=None):
    """Conversations of `me`, newest first, with last message and unread count."""
    last = Message.objects.filter(conversation=OuterRef("pk")).exclude(kind=Message.DELETED).order_by("-id")
    my_read = Membership.objects.filter(conversation=OuterRef("pk"), user=me).values("last_read_id")[:1]
    mine = Membership.objects.filter(conversation=OuterRef("pk"), user=me)
    my_mute = mine.values("muted")[:1]
    qs = (Conversation.objects.filter(memberships__user=me)
          .annotate(last_id=Subquery(last.values("id")[:1]), my_read=Subquery(my_read), my_mute=Subquery(my_mute),
                    my_pin=Subquery(mine.values("pinned_at")[:1]), my_mark=Subquery(mine.values("marked_unread")[:1]),
                    my_hidden=Subquery(mine.values("hidden_upto")[:1]))
          .order_by("-last_message_at", "-id"))
    if kind:
        qs = qs.filter(kind=kind)
    convs = list(qs[:200])
    ids = [c.pk for c in convs]
    lasts = {m.conversation_id: m for m in Message.objects.filter(id__in=[c.last_id for c in convs if c.last_id])}
    unread = dict(Message.objects.filter(conversation_id__in=ids)
                  .exclude(sender=me).exclude(kind=Message.DELETED)
                  .filter(id__gt=Subquery(Membership.objects.filter(conversation=OuterRef("conversation"), user=me)
                                          .values("last_read_id")[:1]))
                  .values_list("conversation").annotate(n=Count("id")))
    rows = []
    for c in convs:
        if c.my_hidden and (not c.last_id or c.last_id <= c.my_hidden):
            continue                       # "Delete chat": gone from the list until a new message arrives
        h = header_of(c, me)
        m = lasts.get(c.pk)
        rows.append({
            "id": c.pk, "kind": c.kind, "name": h["name"], "photo": h.get("photo", ""),
            "initials": h.get("initials", ""), "tone": h.get("tone", 0), "official": h.get("official", False),
            "service": h.get("service", False),
            "group": c.kind == Conversation.GROUP, "online": h.get("online", False), "verified": h.get("verified", False),
            "preview": preview_of(m, me) if m else "No messages yet",
            "at": m.created_at if m else c.created_at, "unread": unread.get(c.pk, 0), "muted": bool(c.my_mute),
            "pinned": c.my_pin is not None, "pinned_at": c.my_pin, "marked": bool(c.my_mark),
        })
    # chats pinned to the top come first (last pinned on top), like Telegram
    pinned = sorted((r for r in rows if r["pinned"]), key=lambda r: r["pinned_at"], reverse=True)
    return pinned + [r for r in rows if not r["pinned"]]


def unread_total(me):
    """Unread messages for the badge; muted chats do not count (one join: user AND not muted)."""
    return (Message.objects.filter(conversation__memberships__user=me, conversation__memberships__muted=False)
            .exclude(sender=me).exclude(kind=Message.DELETED)
            .filter(id__gt=Subquery(Membership.objects.filter(conversation=OuterRef("conversation"), user=me)
                                    .values("last_read_id")[:1]))
            .count())


MARK_RES = [re.compile(r"\*\*([^\s*](?:.*?[^\s*])?)\*\*", re.S),     # **bold**
            re.compile(r"__([^\s_](?:.*?[^\s_])?)__", re.S),            # __italic__
            re.compile(r"\+\+([^\s+](?:.*?[^\s+])?)\+\+", re.S)]        # ++underline++


def plain(text):
    """Message text without the formatting marks (chat list, quotes, pinned bar, search)."""
    text = text or ""
    for rx in MARK_RES:
        text = rx.sub(r"\1", text)
    return text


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
        if m.album:              # several photos sent together: "📷 4 photos · caption"
            same = Message.objects.filter(conversation_id=m.conversation_id, album=m.album, sender_id=m.sender_id, kind=Message.IMAGE)
            n = same.count()
            cap = plain(m.body) or plain(same.exclude(body="").values_list("body", flat=True).first() or "")
            if n > 1:
                return (who + f"📷 {n} photos" + (f" · {cap}" if cap else ""))[:90]
        return (who + "📷 " + (plain(m.body) or "Photo"))[:90]
    if m.kind == Message.CALL:
        return "📞 " + m.body
    if m.kind == Message.AUDIO:
        return who + f"🎤 Voice message ({m.duration // 60}:{m.duration % 60:02d})"
    if m.kind == Message.FILE:
        return who + "📎 " + (m.file_name or "File")
    if m.kind == Message.STICKER:
        return who + (STICKERS.get(m.body, ("🙂", ""))[0]) + " Sticker"
    if m.kind == Message.LOCATION:
        return who + "📍 Location"
    return (who + plain(m.body))[:90]


# ── messages ────────────────────────────────────────────────────────────────
def post(conv, sender, kind, body="", image=None, from_staff=False, **extra):
    """extra: file, file_name, file_size, duration (voice messages and documents)."""
    m = Message.objects.create(conversation=conv, sender=sender, kind=kind, body=(body or "")[:MAX_BODY],
                               image=image, from_staff=from_staff, **extra)
    Conversation.objects.filter(pk=conv.pk).update(last_message_at=m.created_at, stamp=F("stamp") + 1)
    if sender is not None and not from_staff:
        Membership.objects.filter(conversation=conv, user=sender).update(last_read_id=m.pk, typing_at=None)
    if from_staff and not extra.get("is_bot"):
        Conversation.objects.filter(pk=conv.pk).update(staff_last_read_id=m.pk)
    if not extra.get("is_bot") and (kind != Message.SYSTEM or conv.kind == Conversation.SUPPORT) \
            and (kind != Message.CALL or m.body.startswith(("Missed", "Cancelled"))):
        from push import notify            # phone notifications for members who are not reading this chat
        notify.later(notify.message_alert, m.pk)
    return m


def messages_of(conv, deleted=False, mem=None):
    """Messages of a chat with what serialize() needs already joined (one query per page).
    With `mem`: without the messages this member removed with "Delete chat"."""
    qs = conv.messages.select_related("sender__chat_profile", "reply_to__sender__chat_profile")
    if mem is not None and mem.hidden_upto:
        qs = qs.filter(id__gt=mem.hidden_upto)
    return qs if deleted else qs.exclude(kind=Message.DELETED)


def quote_of(r, me, staff_view=False):
    """The small quote above a reply: who wrote the original and its first words."""
    if r.kind == Message.DELETED:
        return {"id": r.id, "who": "", "text": "Deleted message", "gone": True}
    if r.is_bot:
        who = "Assistant"
    elif r.from_staff:
        who = r.agent_name or SUPPORT_NAME
    elif r.sender_id and r.sender_id == me.pk and not staff_view:
        who = "You"
    else:
        who = name_of(r.sender) if r.sender_id else ""
    if r.kind == Message.TEXT or (r.kind == Message.IMAGE and r.body):
        text = ("📷 " if r.kind == Message.IMAGE else "") + plain(r.body)[:120]
    elif r.sender_id:
        text = preview_of(r, r.sender).replace("You: ", "", 1)
    else:
        text = r.body[:120]
    return {"id": r.id, "who": who, "text": text}


def serialize(m, me, staff_view=False):
    if m.kind == Message.DELETED:
        return {"id": m.id, "kind": m.kind}
    mine = (m.from_staff if staff_view else (m.sender_id == me.pk and not m.from_staff))
    d = {"id": m.id, "kind": m.kind, "body": m.body, "image": _url(m.image), "thumb": _url(m.thumb) or _url(m.image),
         "expired": m.media_expired, "mine": mine,
         "at": timezone.localtime(m.created_at).isoformat(), "from_staff": m.from_staff, "sender": None,
         "sid": None if m.from_staff else m.sender_id,   # Support replies never show which staff member wrote them
         "edited": bool(m.edited_at), "fwd": m.fwd_name, "bot": m.is_bot, "buttons": m.buttons if m.is_bot else [],
         "agent": m.agent_name, "album": m.album,
         "reply": quote_of(m.reply_to, me, staff_view) if m.reply_to_id and m.reply_to else None}
    if m.kind in (Message.AUDIO, Message.FILE):
        d.update(file=_url(m.file), file_name=m.file_name, file_size=m.file_size, duration=m.duration)
    if m.kind != Message.SYSTEM and not mine:
        if m.is_bot:
            d["sender"] = {"name": "Assistant", "service": True, "bot": True, "initials": "", "tone": 0, "photo": ""}
        elif m.from_staff:
            d["sender"] = {"name": (m.agent_name + " · Support") if m.agent_name else SUPPORT_NAME, "service": True,
                           "initials": "", "tone": 0, "photo": ""}
        elif p := (profile_of(m.sender) if m.sender_id else None):
            d["sender"] = {"name": p.display_name, "handle": p.handle, "photo": photo_of(p, me),
                           "verified": p.is_verified, "official": p.is_official, **avatar_of(p.display_name, f"u{m.sender_id}")}
        elif m.kind not in (Message.SYSTEM, Message.CALL):
            d["sender"] = {"name": DELETED_NAME, "deleted": True, "initials": "?", "tone": 0, "photo": ""}
    return d


def bump(conv_id):
    """Something changed in this chat: open chats load it on their next 1-second check."""
    Conversation.objects.filter(pk=conv_id).update(stamp=F("stamp") + 1)


def mark_read(conv, me, upto):
    if Membership.objects.filter(conversation=conv, user=me, last_read_id__lt=upto).update(last_read_id=upto):
        bump(conv.pk)                      # the sender's ticks turn gold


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
    caller_is_staff = c.caller.is_staff or c.caller.is_superuser
    post(c.conversation, c.caller, Message.CALL, text, from_staff=caller_is_staff)
    return call


def ringing_support_calls():
    """Clients' calls to Support that no staff member has answered yet (oldest first)."""
    out = []
    for c in (Call.objects.filter(status=Call.RINGING, callee__isnull=True, conversation__kind=Conversation.SUPPORT)
              .select_related("caller__chat_profile").order_by("id")[:10]):
        tidy_call(c)
        if c.status == Call.RINGING:
            out.append(c)
    return out


def open_callbacks(user=None):
    qs = CallbackRequest.objects.filter(status__in=(CallbackRequest.OPEN, CallbackRequest.TAKEN)).select_related("user", "user__chat_profile").order_by("created_at")
    return list(qs.filter(user=user) if user is not None else qs[:100])


def request_callback(user):
    """Kept for older callers: a call request with the default topic and time (see support.request_call)."""
    from .support import request_call
    return request_call(user)


def open_call_of(user):
    for c in Call.objects.filter(Q(caller=user) | Q(callee=user), status__in=Call.OPEN).order_by("-id")[:3]:
        tidy_call(c)
        if c.status in Call.OPEN:
            return c
    return None


# ── verified badge (face scan, reviewed by staff) ──────────────────────────
SCAN_DAYS = 7
REJECT_REASONS = [
    "Your face does not match the ID card on your loan application",
    "The photos were too dark or blurry",
    "The ID card on file is not valid or not readable",
    "It did not look like a live person in front of the camera",
]


def id_on_file(user):
    """Latest loan application that has an ID card photo (the badge needs a real ID)."""
    from accounts.models import LoanApplication
    return (LoanApplication.objects.filter(user=user).exclude(id_front="").exclude(id_front__isnull=True)
            .order_by("-id").first())


def purge_old_scans():
    """Scans nobody reviewed within SCAN_DAYS are deleted; the client is asked to scan again."""
    old = FaceScan.objects.filter(created_at__lt=timezone.now() - timedelta(days=SCAN_DAYS))
    users = list(old.values_list("user_id", flat=True))
    if users:
        old.delete()
        ChatProfile.objects.filter(user_id__in=users, verify_status=ChatProfile.PENDING).update(
            verify_status=ChatProfile.REJECTED, verify_updated_at=timezone.now(),
            verify_note="Your scan expired before our team could check it. Please scan again.")


def decide_scan(scan, staff, approve, reason=""):
    """Staff decision: update the badge, delete the face photos at once, tell the client in Support."""
    with transaction.atomic():
        p = ChatProfile.objects.select_for_update().get(user_id=scan.user_id)
        now = timezone.now()
        p.verify_updated_at = now
        if approve:
            p.verify_status, p.verify_note, p.verified_at, p.verified_by = ChatProfile.VERIFIED, "", now, staff
        else:
            p.verify_status, p.verify_note = ChatProfile.REJECTED, (reason or REJECT_REASONS[0])[:240]
        p.save(update_fields=["verify_status", "verify_note", "verify_updated_at", "verified_at", "verified_by"])
        FaceScan.objects.filter(pk=scan.pk).delete()
    conv = support_conversation(p.user)
    if approve:
        post(conv, staff, Message.TEXT, "🎉 Your account is now verified! A ✓ badge shows next to your name in chat.",
             from_staff=True)
    else:
        post(conv, staff, Message.TEXT, f"Your face scan was not approved: {p.verify_note}. "
             "You can try again any time from your chat profile.", from_staff=True)
    return p


def remove_badge(user, staff):
    ChatProfile.objects.filter(user=user).update(verify_status=ChatProfile.NONE, verified_at=None, verified_by=None,
                                                 verify_updated_at=timezone.now(),
                                                 verify_note="Your badge was removed by our team.")


# ── rich messages ──────────────────────────────────────────────────────────
# Sticker set (code -> emoji, label, style). The page draws them in the Loan Portal navy / gold style.
STICKERS = {
    "hello": ("👋", "Hello!", "navy"), "salamat": ("🙏", "Salamat po!", "gold"), "thanks": ("💛", "Thank you!", "navy"),
    "ok": ("👌", "OK!", "gold"), "yes": ("✅", "Yes!", "navy"), "wait": ("⏳", "Wait lang", "gold"),
    "congrats": ("🎉", "Congrats!", "navy"), "love": ("❤️", "Love it", "gold"), "haha": ("😂", "Haha", "navy"),
    "money": ("💰", "Approved!", "gold"), "home": ("🏠", "At home", "navy"), "onmyway": ("🛵", "On my way", "gold"),
    "goodnight": ("🌙", "Good night", "navy"), "ingat": ("🤗", "Ingat!", "gold"), "sorry": ("🥺", "Sorry po", "navy"),
    "fighting": ("💪", "Kaya natin!", "gold"),
}
# Files (owner, Dec 2026: "support all files like Telegram"): every document, picture, video, music and archive file can be
# sent, up to 50 MB. Only program files are refused: they can install malware on a phone or computer, and a fake "app" or
# "invoice.exe" is a common scam. A program renamed to something harmless is caught by its first bytes.
BLOCKED_EXT = {
    # Windows programs / scripts
    "exe", "msi", "msix", "msp", "bat", "cmd", "com", "scr", "pif", "cpl", "dll", "sys", "drv", "ocx", "msc", "gadget", "inf",
    "vbs", "vbe", "js", "jse", "wsf", "wsh", "wsc", "hta", "ps1", "psm1", "psd1", "reg", "lnk", "url", "scf", "appx",
    "appxbundle", "application", "appref-ms", "xll", "xbap", "iso", "img", "vhd", "vhdx",
    # Android / iPhone / Mac / Linux apps and scripts
    "apk", "xapk", "apks", "apkm", "aab", "ipa", "dmg", "pkg", "mpkg", "app", "command", "workflow", "action", "sh", "bash",
    "csh", "ksh", "run", "bin", "elf", "deb", "rpm", "appimage", "jar", "jnlp",
    # web pages (would open as a page on the storage's address: a ready-made fake login page)
    "html", "htm", "xhtml", "shtml", "mht", "mhtml", "svgz", "xht",
}
MAX_FILE = 50 * 1024 * 1024          # through the website server (DigitalOcean cuts a request after ~100 s)
MAX_BIG = 1024 * 1024 * 1024         # straight from the phone to the private Space (videos and big files, like Telegram)
INLINE_EXT = {"pdf", "txt", "jpg", "jpeg", "png", "gif", "webp", "avif", "bmp", "mp4", "m4v", "webm", "mov", "mp3", "m4a",
              "aac", "wav", "ogg", "oga", "opus", "flac"}      # open in the browser; everything else is downloaded


def _is_program(head, f):
    if head.startswith(b"MZ") or head.startswith(b"\x7fELF") or head[:4] in (b"\xca\xfe\xba\xbe", b"\xcf\xfa\xed\xfe",
                                                                         b"\xce\xfa\xed\xfe", b"dex\n"):
        return True        # Windows .exe / Linux / Mac program, Android code
    if head.startswith(b"PK\x03\x04"):            # a zip: an Android app (.apk) renamed to .zip / .pdf / .docx …
        import zipfile
        try:
            with zipfile.ZipFile(f) as z:
                names = set(z.namelist()[:5000])
            return "AndroidManifest.xml" in names and any(n.endswith(".dex") for n in names)
        except Exception:
            return False
        finally:
            f.seek(0)
    return False


def check_name(raw_name, size, limit=MAX_FILE):
    """Return (safe display name, extension) or raise ValueError: program files, empty or too big files are refused."""
    import os
    import re as _re
    name = os.path.basename((raw_name or "file").replace("\\", "/")).strip().lstrip(".") or "file"
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if not _re.fullmatch(r"[a-z0-9]{1,10}", ext or "x"):
        ext = ""
    if ext in BLOCKED_EXT:
        raise ValueError(f"For everyone's safety, program and app files (.{ext}) cannot be sent.")
    if not size:
        raise ValueError("This file is empty.")
    if size > limit:
        raise ValueError(f"Files can be up to {limit // (1024 * 1024)} MB." if limit < 1024 ** 3 else
                         f"Files can be up to {limit // 1024 ** 3} GB.")
    clean = _re.sub(r"[^\w .,()\[\]&+'@!#=~-]", "", name).strip()[:120] or (f"file.{ext}" if ext else "file")
    if ext and not clean.lower().endswith("." + ext):
        clean = (clean[: 110] + "." + ext)
    return clean, ext


def check_file(f):
    """Return (safe display name, extension) or raise ValueError. Any file up to 50 MB except program files."""
    clean, ext = check_name(f.name, f.size)
    head = f.read(8)
    f.seek(0)
    if _is_program(head, f):
        raise ValueError("For everyone's safety, program and app files cannot be sent.")
    return clean, ext


def zip_tail_is_app(tail):
    """The last bytes of a zip (its list of names): an Android app has AndroidManifest.xml and .dex files."""
    return b"AndroidManifest.xml" in tail and b".dex" in tail


def file_disposition(name, ext):
    """Content-Disposition for the private storage: the real file name when it is saved, and only safe types open in the
    browser (PDF, pictures, video, music); everything else is downloaded."""
    from urllib.parse import quote
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\;' else "_" for c in name) or "file"
    kind = "inline" if ext in INLINE_EXT else "attachment"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"


MAX_VOICE_SECONDS = 120


MP3_KBPS = {3: [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],          # MPEG-1 layer III
            2: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],               # MPEG-2
            0: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]}               # MPEG-2.5


def check_voice(f):
    """A recording from the page: MP3 (about 4 KB a second; the page encodes it) or, from older pages / browsers
    without the encoder, WAV. Returns (seconds, file extension) or raises ValueError."""
    import struct
    if f.size > 6 * 1024 * 1024:
        raise ValueError("Voice message is too long.")
    head = f.read(44)
    f.seek(0)
    if len(head) >= 44 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        byte_rate = struct.unpack("<I", head[28:32])[0]
        if not byte_rate:
            raise ValueError("Voice message could not be read.")
        secs, ext = round((f.size - 44) / byte_rate), "wav"
    elif len(head) >= 4 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0 and (head[1] >> 1) & 3 == 1:   # MP3 frame, layer III
        kbps = MP3_KBPS.get((head[1] >> 3) & 3, [0] * 15)[head[2] >> 4] if head[2] >> 4 < 15 else 0
        if not kbps:
            raise ValueError("Voice message could not be read.")
        secs, ext = round(f.size * 8 / (kbps * 1000)), "mp3"
    else:
        raise ValueError("Voice message could not be read.")
    if secs < 1 or secs > MAX_VOICE_SECONDS + 5:
        raise ValueError("Voice messages can be 1 second to 2 minutes long.")
    return secs, ext


def parse_location(raw):
    """'lat,lng,accuracy' from the browser -> cleaned string, or ValueError."""
    try:
        lat, lng, acc = (float(x) for x in (raw or "").split(",")[:3])
    except ValueError:
        raise ValueError("Location could not be read.")
    if not (-90 <= lat <= 90 and -180 <= lng <= 180 and 0 <= acc < 100000):
        raise ValueError("Location could not be read.")
    return f"{lat:.6f},{lng:.6f},{int(acc)}"


# ── Telegram-style groups ───────────────────────────────────────────────────
PERMS = {"send": "perm_send", "media": "perm_media", "add": "perm_add", "pin": "perm_pin", "info": "perm_info"}
SLOW_MODES = [0, 10, 30, 60, 300]


def can(conv, mem, what):
    """May this member do `what` (send / media / add / pin / info)? Owner and admins always may.
    Direct and Support chats: anyone in the chat may send messages and media and pin messages."""
    if conv.kind != Conversation.GROUP:     # like Telegram: both people may pin in a private chat (and Support)
        if conv.kind == Conversation.DIRECT and what in ("send", "media") and conv.memberships.count() < 2:
            return False                   # the other person's chat account was deleted
        return what in ("send", "media", "pin") and mem is not None
    if mem is None:
        return False
    if mem.is_admin:
        return True
    if mem.restricted:                     # an admin made this member read-only
        return False
    return getattr(conv, PERMS[what])


ALBUM_MAX = 10                  # photos in one album (like Telegram)
ALBUM_RE = re.compile(r"^[A-Za-z0-9]{6,24}$")


def album_started(conv, user, album):
    """True when this album already has a photo from this client (the next photos of the same send)."""
    if not album:
        return False
    return Message.objects.filter(conversation=conv, sender=user, album=album,
                                  created_at__gte=timezone.now() - timedelta(minutes=30)).exists()


def slow_wait(conv, mem, album=""):
    """Seconds this member must still wait in slow mode (0 = may send now). The rest of an album counts as one send."""
    if conv.kind != Conversation.GROUP or not conv.slow_mode or mem is None or mem.is_admin:
        return 0
    if album and album_started(conv, mem.user, album):
        return 0
    last = (Message.objects.filter(conversation=conv, sender_id=mem.user_id)
            .exclude(kind__in=[Message.SYSTEM, Message.CALL]).order_by("-id").values_list("created_at", flat=True).first())
    if not last:
        return 0
    left = conv.slow_mode - int((timezone.now() - last).total_seconds())
    return max(left, 0)


def slow_label(secs):
    return {0: "Off", 10: "10 seconds", 30: "30 seconds", 60: "1 minute", 300: "5 minutes"}.get(secs, f"{secs} s")


DELETED_NAME = "Deleted Account"


def name_of(user):
    p = profile_of(user)
    return p.display_name if p else DELETED_NAME


def delete_chat_account(user, note=""):
    """Like Telegram: remove a client's chat account. Their name, @username, chat photo, follows and badge go; they leave
    their groups and private chats (the other people keep the messages, shown as "Deleted Account"). Their website
    account, loans and money are never touched, and the Support chat stays for the company's record."""
    from .models import FaceScan, JoinRequest
    p = profile_of(user)
    if p is None:
        return False
    for mem in (Membership.objects.filter(user=user).exclude(conversation__kind=Conversation.SUPPORT)
                .select_related("conversation")):
        conv = mem.conversation
        if conv.kind == Conversation.GROUP:
            leave_group(conv, mem)
        else:
            mem.delete()
            if conv.key:                   # a later chat between the same two people starts fresh
                Conversation.objects.filter(pk=conv.pk).update(key=f"x{conv.pk}"[:40])
            bump(conv.pk)
    Message.objects.filter(sender=user).exclude(conversation__kind=Conversation.SUPPORT).update(sender=None)
    Follow.objects.filter(Q(follower=user) | Q(following=user)).delete()
    JoinRequest.objects.filter(user=user).delete()
    FaceScan.objects.filter(user=user).delete()
    if p.photo:
        try:
            p.photo.delete(save=False)
        except Exception:
            pass
    p.delete()
    sup = Conversation.objects.filter(key=f"s:{user.pk}").first()
    if sup and note:
        post(sup, None, Message.SYSTEM, note)
    return True


def new_invite(conv):
    import secrets
    conv.invite_token = secrets.token_urlsafe(12)
    conv.save(update_fields=["invite_token"])
    return conv.invite_token


def add_member(conv, user, by=None, how=""):
    _m, made = Membership.objects.get_or_create(conversation=conv, user=user)
    if made:
        JoinRequest.objects.filter(conversation=conv, user=user).delete()
        text = (f"{name_of(by)} added {name_of(user)}" if by and by.pk != user.pk
                else f"{name_of(user)} joined the group{how}")
        post(conv, None, Message.SYSTEM, text)
    return made


def join_by_link(conv, user):
    """'joined' | 'member' | 'requested' | 'full'"""
    if Membership.objects.filter(conversation=conv, user=user).exists():
        return "member"
    if conv.memberships.count() >= MAX_GROUP:
        return "full"
    if conv.invite_approval:
        JoinRequest.objects.get_or_create(conversation=conv, user=user)
        return "requested"
    add_member(conv, user, how=" via invite link")
    return "joined"


def leave_group(conv, mem):
    """Leaving: the owner's role passes to the oldest admin, else the oldest member."""
    was_owner = mem.role == Membership.OWNER
    name = name_of(mem.user)
    mem.delete()
    post(conv, None, Message.SYSTEM, f"{name} left the group")
    if was_owner:
        nxt = (conv.memberships.filter(role=Membership.ADMIN).order_by("joined_at").first()
               or conv.memberships.order_by("joined_at").first())
        if nxt:
            nxt.role = Membership.OWNER
            nxt.save(update_fields=["role"])
            post(conv, None, Message.SYSTEM, f"{name_of(nxt.user)} is now the group owner")


def pin(conv, msg, by):
    conv.pinned = msg
    conv.save(update_fields=["pinned"])
    bump(conv.pk)
    if msg is not None:
        post(conv, None, Message.SYSTEM, f"{name_of(by)} pinned a message")


def pinned_of(conv, me):
    m = conv.pinned
    if m is None or m.conversation_id != conv.pk:
        return None
    # the sender is shown separately ("who"), so the text never repeats the name
    text = plain(m.body)[:120] if m.kind == Message.TEXT else preview_of(m, m.sender).replace("You: ", "")
    return {"id": m.id, "text": text, "who": name_of(m.sender) if m.sender_id else ""}


# ── Telegram-style message tools: reply, edit, delete, forward, search, typing ──────────────
EDIT_HOURS = 48          # like Telegram: your own messages can be edited for 2 days
TYPING_SECONDS = 6
FORWARDABLE = (Message.TEXT, Message.IMAGE, Message.AUDIO, Message.FILE, Message.STICKER, Message.LOCATION)


def can_edit(conv, m, user):
    """Own text / photo caption, within 48 h. Not in the Support chat (the company keeps that record as it was)."""
    # never a forwarded copy: its "Forwarded from <name>" label must always show that person's real words
    return (conv.kind != Conversation.SUPPORT and m.sender_id == user.pk and not m.from_staff and not m.fwd_name
            and m.kind in (Message.TEXT, Message.IMAGE)
            and timezone.now() - m.created_at < timedelta(hours=EDIT_HOURS))


def group_admin_ids(conv):
    return list(conv.memberships.filter(role__in=(Membership.OWNER, Membership.ADMIN)).values_list("user_id", flat=True))


def group_roles(conv):
    """{user id: [role, restricted]} of everyone in a group (max 50) for the message menu."""
    return {str(uid): [role, bool(r)] for uid, role, r in conv.memberships.values_list("user_id", "role", "restricted")}


def deletable_senders(conv, mem):
    """Whose messages this member may delete for everyone: always their own; the group owner anyone's;
    admins the messages of plain members (and of people who left)."""
    if conv.kind != Conversation.GROUP or not mem.is_admin:
        return "own"
    if mem.role == Membership.OWNER:
        return "all"
    return "members"


def can_delete(conv, m, user, mem=None):
    if m.kind in (Message.SYSTEM, Message.CALL, Message.DELETED) or conv.kind == Conversation.SUPPORT:
        return False
    if m.sender_id == user.pk and not m.from_staff:
        return True
    mem = mem or membership(conv, user)
    rule = deletable_senders(conv, mem) if mem else "own"
    if rule == "all":
        return True
    if rule == "members":
        role = conv.memberships.filter(user_id=m.sender_id).values_list("role", flat=True).first()
        return role in (None, Membership.MEMBER)
    return False


def edit_message(m, body):
    body = (body or "").replace("\r\n", "\n").strip()
    if m.kind == Message.TEXT and not body:
        raise ValueError("A message cannot be empty. Delete it instead.")
    if len(body) > MAX_BODY:
        raise ValueError(f"Messages can be up to {MAX_BODY} characters.")
    if body == m.body:
        return m
    now = timezone.now()
    m.body, m.edited_at, m.changed_at = body, now, now
    m.save(update_fields=["body", "edited_at", "changed_at"])
    bump(m.conversation_id)
    return m


def _drop_file(field):
    """Delete a stored photo / file unless a forwarded copy still uses it."""
    name = field.name if field else ""
    if not name:
        return
    if Message.objects.filter(Q(image=name) | Q(thumb=name) | Q(file=name)).exists():
        return
    try:
        field.storage.delete(name)
    except Exception:
        pass


def delete_message(m):
    conv = m.conversation
    image, thumb, file = m.image, m.thumb, m.file
    m.kind, m.body, m.image, m.thumb, m.file = Message.DELETED, "", None, None, None
    m.file_name, m.file_size, m.duration, m.fwd_name, m.reply_to = "", 0, 0, "", None
    m.changed_at = timezone.now()
    m.save()
    _drop_file(image)
    _drop_file(thumb)
    _drop_file(file)
    if conv.pinned_id == m.pk:
        Conversation.objects.filter(pk=conv.pk).update(pinned=None)
    bump(conv.pk)


def forward(m, user, target):
    """Copy a message into another chat with "Forwarded from <name>" (photos and files are shared, not re-uploaded)."""
    if m.kind not in FORWARDABLE:
        raise ValueError("This message cannot be forwarded.")
    if m.media_expired:
        raise ValueError("This photo or file is no longer available.")
    if m.kind == Message.LOCATION and target.kind != Conversation.SUPPORT:
        raise ValueError("A location can only be sent to our Support team.")
    who = m.fwd_name or (SUPPORT_NAME if m.from_staff else name_of(m.sender))
    return post(target, user, m.kind, m.body, image=m.image.name or None, thumb=m.thumb.name or None,
                image_size=m.image_size, fwd_name=who[:80],
                file=m.file.name or None, file_name=m.file_name, file_size=m.file_size, duration=m.duration)


def search_messages(conv, q, me):
    q = (q or "").strip()[:60]
    if len(q) < 2:
        return []
    qs = (messages_of(conv, mem=membership(conv, me)).filter(Q(kind__in=(Message.TEXT, Message.IMAGE), body__icontains=q)
                                   | Q(kind=Message.FILE, file_name__icontains=q)).order_by("-id")[:40])
    out = []
    for m in qs:
        who = "You" if m.sender_id == me.pk and not m.from_staff else (SUPPORT_NAME if m.from_staff else name_of(m.sender))
        out.append({"id": m.id, "who": who, "text": (m.body or m.file_name)[:140],
                    "at": timezone.localtime(m.created_at).isoformat()})
    return out


def typing_text(conv, me):
    since = timezone.now() - timedelta(seconds=TYPING_SECONDS)
    names = [name_of(x.user) for x in conv.memberships.filter(typing_at__gte=since).exclude(user=me)
             .select_related("user__chat_profile")[:3]]
    if not names:
        return ""
    if conv.kind != Conversation.GROUP:
        return "typing…"
    if len(names) == 1:
        return f"{names[0]} is typing…"
    if len(names) == 2:
        return f"{names[0]} and {names[1]} are typing…"
    return "Several people are typing…"


# ── chat list menu (right-click on a computer, hold on a phone) ──────────────────────────────────
PIN_LIMIT = 5


def list_action(conv, mem, action):
    """Pin to top / unpin, mark as read / unread, mute / unmute, delete chat (private, for me), leave group.
    Returns an error text, or "" when done."""
    if action == "pin":
        if mem.pinned_at is None:
            if Membership.objects.filter(user=mem.user, pinned_at__isnull=False).count() >= PIN_LIMIT:
                return f"You can pin up to {PIN_LIMIT} chats."
            mem.pinned_at = timezone.now()
            mem.save(update_fields=["pinned_at"])
    elif action == "unpin":
        mem.pinned_at = None
        mem.save(update_fields=["pinned_at"])
    elif action == "read":
        last = conv.messages.order_by("-id").values_list("id", flat=True).first() or 0
        mark_read(conv, mem.user, last)
        Membership.objects.filter(pk=mem.pk).update(marked_unread=False)
    elif action == "unread":
        Membership.objects.filter(pk=mem.pk).update(marked_unread=True)
    elif action in ("mute", "unmute"):
        Membership.objects.filter(pk=mem.pk).update(muted=action == "mute")
    elif action == "delete":
        if conv.kind != Conversation.DIRECT:
            return "Only private chats can be deleted. Leave a group instead."
        last = conv.messages.order_by("-id").values_list("id", flat=True).first() or 0
        Membership.objects.filter(pk=mem.pk).update(hidden_upto=last, last_read_id=max(mem.last_read_id, last),
                                                    pinned_at=None, marked_unread=False)
    elif action == "leave":
        if conv.kind != Conversation.GROUP:
            return "This chat cannot be left."
        leave_group(conv, mem)
    else:
        return "Unknown action."
    return ""


# ── chat folders (Telegram) ───────────────────────────────────────────────
FOLDER_ICONS = ["📁", "💼", "👤", "👥", "⭐", "❤️", "💰", "🏦", "🏠", "👨‍👩‍👧", "🤝", "🛒", "📌", "🔔", "💬", "🎓", "✈️", "🎉",
                "⚽", "🐶", "📊", "🧾", "🌴", "🔥"]


def folders_of(user):
    """The client's folders as data for the page (only chats they still belong to)."""
    from .models import ChatFolder
    mine = set(Membership.objects.filter(user=user).values_list("conversation_id", flat=True))
    out = []
    for f in ChatFolder.objects.filter(user=user).prefetch_related("chats"):
        out.append({"id": f.pk, "name": f.name, "icon": f.icon, "chats": [c.pk for c in f.chats.all() if c.pk in mine],
                    "priv": f.with_private, "grp": f.with_groups, "sup": f.with_support, "xm": f.skip_muted, "xr": f.skip_read})
    return out


def folder_summary(f):
    """"3 chats · Groups · no muted" for the folder list."""
    parts = []
    n = len(f["chats"])
    if n:
        parts.append(f"{n} chat{'s' if n != 1 else ''}")
    parts += [t for k, t in (("priv", "Private chats"), ("grp", "Groups"), ("sup", "Support")) if f[k]]
    if f["xm"]:
        parts.append("no muted")
    if f["xr"]:
        parts.append("unread only")
    return " · ".join(parts) or "Empty"


def folder_toggle(user, folder, conv, on=None):
    """Put a chat in a folder or take it out (on=None flips). Returns (in_folder, error)."""
    from .models import ChatFolder
    if not Membership.objects.filter(conversation=conv, user=user).exists():
        return False, "Chat not found."
    has = folder.chats.filter(pk=conv.pk).exists()
    want = (not has) if on is None else bool(on)
    if want and not has:
        if folder.chats.count() >= ChatFolder.MAX_CHATS:
            return False, f"A folder can hold up to {ChatFolder.MAX_CHATS} chats."
        folder.chats.add(conv)
    elif not want and has:
        folder.chats.remove(conv)
    return want, None


def folder_move(user, folder, step):
    from .models import ChatFolder
    rows = list(ChatFolder.objects.filter(user=user))
    i = next((k for k, r in enumerate(rows) if r.pk == folder.pk), None)
    j = (i or 0) + step
    if i is None or not 0 <= j < len(rows):
        return
    rows[i], rows[j] = rows[j], rows[i]
    for k, r in enumerate(rows):
        if r.position != k:
            ChatFolder.objects.filter(pk=r.pk).update(position=k)
