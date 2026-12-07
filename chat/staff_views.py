"""Staff side of the chat: the Support desk and the Verifications page (each needs its own permission)."""
from functools import wraps
from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Count, F, OuterRef, Q, Subquery
from django.http import JsonResponse
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.models import LoanApplication
from push import notify as push_notify

from . import services as S
from . import assistant as A
from . import support as SUP
from .models import (AgentProfile, AssistantText, CallbackRequest, Conversation, FaqTopic, Message, SavedReply,
                     SupportTicket, TicketNote)

staff = staff_member_required(login_url="/staff/login/")
DESK_PERM, VERIFY_PERM = "chat.use_support_desk", "chat.review_verifications"
STORAGE_PERM = "chat.manage_storage"


def _needs(perm, area):
    """Staff pages the Boss allows per staff account (/admin → Staff accounts). Others get a clear "no permission"
    page (or a JSON error for the page's background requests)."""
    def deco(view):
        @wraps(view)
        def inner(request, *a, **kw):
            if request.user.has_perm(perm):
                return view(request, *a, **kw)
            if "/api/" in request.path or request.headers.get("x-requested-with") == "XMLHttpRequest":
                return JsonResponse({"ok": False, "error": f"You don't have permission to use the {area}."}, status=403)
            return render(request, "staff/no_permission.html", {"area": area}, status=403)
        return staff(inner)
    return deco


desk = _needs(DESK_PERM, "Support desk")
verifier = _needs(VERIFY_PERM, "Verifications page")
PAGE = 60


def _client_of(conv):
    m = conv.memberships.select_related("user", "user__chat_profile").first()
    return m.user if m else None


def _who(user):
    p = S.profile_of(user)
    name = p.display_name if p else user.phone
    return {"name": name, "phone": user.phone, "handle": p.handle if p else "", **S.avatar_of(name, f"u{user.pk}")}


def _me(request):
    """This staff member's desk profile (created on first visit)."""
    me, _ = AgentProfile.objects.get_or_create(user=request.user, defaults={"name": "", "status": AgentProfile.OFFLINE})
    return me


def _ago(dt):
    mins = int((timezone.now() - dt).total_seconds() // 60)
    return "just now" if mins < 1 else (f"{mins} min" if mins < 60 else f"{mins // 60} h {mins % 60} min")


@desk
def inbox(request):
    """The Support desk: Waiting queue (staff pick who to help), My chats, All chats, Call requests, Saved replies."""
    me = _me(request)
    tab = request.GET.get("tab", "queue")
    ctx = {"tab": tab, "me": me, "q": "", "show": "all"}
    open_t = SupportTicket.objects.filter(status__in=(SupportTicket.WAITING, SupportTicket.ACTIVE))
    ctx["counts"] = {"queue": open_t.filter(status=SupportTicket.WAITING).count(),
                     "mine": open_t.filter(status=SupportTicket.ACTIVE, agent=request.user).count(),
                     "calls": CallbackRequest.objects.filter(status__in=(CallbackRequest.OPEN, CallbackRequest.TAKEN)).count()}
    # who is on the desk now, and today's numbers
    since = timezone.now() - SUP.ONLINE_WINDOW
    today = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    active = dict(open_t.filter(status=SupportTicket.ACTIVE).values_list("agent").annotate(n=Count("id")))
    ctx["team"] = [{"name": a.name or a.user.phone, "status": a.status if a.last_seen and a.last_seen >= since else "OFFLINE",
                    "chats": active.get(a.user_id, 0), "me": a.user_id == request.user.pk}
                   for a in AgentProfile.objects.select_related("user").order_by("name")]
    done = SupportTicket.objects.filter(taken_at__gte=today)
    waits = [(t.taken_at - t.created_at).total_seconds() for t in done.only("taken_at", "created_at")[:500]]
    rates = [r for r in SupportTicket.objects.filter(closed_at__gte=today, rating__isnull=False).values_list("rating", flat=True)]
    ctx["stats"] = {"helped": done.count(), "wait": f"{round(sum(waits) / len(waits) / 60, 1)} min" if waits else "–",
                    "rating": f"{sum(rates) / len(rates):.1f} ★" if rates else "–"}
    if tab in ("queue", "mine"):
        qs = (open_t.filter(status=SupportTicket.WAITING).order_by("created_at") if tab == "queue"
              else open_t.filter(status=SupportTicket.ACTIVE, agent=request.user).order_by("taken_at"))
        rows = []
        for t in qs.select_related("client__chat_profile", "conversation")[:200]:
            last = t.conversation.messages.exclude(kind=Message.DELETED).order_by("-id").first()
            rows.append({"t": t, **_who(t.client), "topic": SUP.TOPIC_LABELS.get(t.topic, "Other"), "waited": _ago(t.created_at),
                         "long": (timezone.now() - t.created_at).total_seconds() > 600,
                         "last": S.preview_of(last, t.client) if last else "",
                         "unread": t.conversation.messages.filter(from_staff=False, sender__isnull=False,
                                                                  id__gt=t.conversation.staff_last_read_id).count()})
        ctx["tickets"] = rows
    elif tab == "calls":
        ctx["calls"] = [{"req": r, **_who(r.user), "topic": SUP.TOPIC_LABELS.get(r.topic, "Other"),
                         "when": SUP.WHEN_LABELS.get(r.when, ""), "asked": _ago(r.created_at),
                         "by": SUP.agent_name(r.taken_by) if r.taken_by else "",
                         "conv": Conversation.objects.filter(key=f"s:{r.user_id}").values_list("pk", flat=True).first()}
                        for r in CallbackRequest.objects.filter(status__in=(CallbackRequest.OPEN, CallbackRequest.TAKEN))
                        .select_related("user__chat_profile", "taken_by").order_by("created_at")[:200]]
    elif tab == "replies":
        ctx["replies"] = SavedReply.objects.order_by("shortcut")
    elif tab == "assistant":
        A.ensure_defaults()
        rows = {r.key: r for r in AssistantText.objects.select_related("updated_by__agent_profile")}
        ctx.update(topics=FaqTopic.objects.select_related("updated_by__agent_profile").all(), can_edit=request.user.has_perm(DESK_PERM),
                   texts=[{"key": k, "label": l, "text": A.text(k), "row": rows.get(k)} for k, l, _d in A.TEXTS])
    else:
        ctx["tab"] = "all"
        q = (request.GET.get("q") or "").strip()[:40]
        last = Message.objects.filter(conversation=OuterRef("pk")).exclude(kind=Message.DELETED).order_by("-id")
        qs = (Conversation.objects.filter(kind=Conversation.SUPPORT)
              .annotate(last_id=Subquery(last.values("id")[:1]),
                        unread=Count("messages", filter=Q(messages__id__gt=F("staff_last_read_id"),
                                                          messages__from_staff=False, messages__sender__isnull=False)))
              .filter(last_id__isnull=False))
        if q:
            qs = qs.filter(Q(memberships__user__phone__icontains=q)
                           | Q(memberships__user__chat_profile__display_name__icontains=q)
                           | Q(memberships__user__chat_profile__handle__icontains=q.lstrip("@").lower()))
        convs = list(qs.order_by("-last_message_at")[:200])
        lasts = {m.conversation_id: m for m in Message.objects.filter(id__in=[c.last_id for c in convs])}
        states = {t.conversation_id: t for t in open_t.filter(conversation__in=convs).select_related("agent__agent_profile")}
        rows = []
        for c in convs:
            u = _client_of(c)
            if u is None:
                continue
            m = lasts.get(c.pk)
            t = states.get(c.pk)
            state = ("Waiting" if t.status == SupportTicket.WAITING else f"With {SUP.agent_name(t.agent) or 'staff'}") if t else "Assistant"
            rows.append({"id": c.pk, **_who(u), "state": state, "at": m.created_at,
                         "preview": ("Assistant: " if m.is_bot else ("You: " if m.from_staff else "")) + S.preview_of(m, u).replace("You: ", ""),
                         "unread": c.unread})
        ctx.update(rows=rows, q=q)
    return render(request, "staff/chat_inbox.html", ctx)


@require_POST
@desk
def desk_me(request):
    """My name on the desk (clients see it) and my status: Online (I take chats) / Busy / Offline."""
    me = _me(request)
    name = " ".join((request.POST.get("name") or me.name).split())[:20]
    status = request.POST.get("status", me.status)
    me.name = name
    me.status = status if status in (AgentProfile.ONLINE, AgentProfile.BUSY, AgentProfile.OFFLINE) else me.status
    try:
        me.max_chats = max(1, min(20, int(request.POST.get("max_chats") or me.max_chats)))
    except ValueError:
        pass
    me.last_seen = timezone.now()
    me.save()
    return _back(request, reverse("staff_chat"))


@desk
def room(request, conv_id):
    conv = get_object_or_404(Conversation, pk=conv_id, kind=Conversation.SUPPORT)
    client = _client_of(conv)
    p = S.profile_of(client) if client else None
    msgs = list(S.messages_of(conv).order_by("-id")[:PAGE])[::-1]
    if msgs and msgs[-1].id > conv.staff_last_read_id:
        Conversation.objects.filter(pk=conv.pk).update(staff_last_read_id=msgs[-1].id, stamp=F("stamp") + 1)
    loan = LoanApplication.objects.filter(user=client).order_by("-id").first() if client else None
    name = p.display_name if p else (client.phone if client else "Client")
    me = _me(request)
    t = SUP.open_ticket(conv)
    from accounts.models import WithdrawalRequest
    agents = [a for a in SUP.online_agents() if a.user_id != request.user.pk]
    return render(request, "staff/chat_room.html", {
        "conv": conv, "client": client, "prof": p, "loan": loan, "name": name, **S.avatar_of(name, f"u{client.pk if client else 0}"),
        "data": {"conv": conv.pk, "messages": [S.serialize(m, request.user, staff_view=True) for m in msgs],
                 "more": len(msgs) == PAGE, "me": me.name, "mine": bool(t and t.agent_id == request.user.pk), "replies": list(SavedReply.objects.order_by("shortcut")
                                                                         .values("shortcut", "title", "body"))},
        "stickers": S.STICKERS, "callbacks": S.open_callbacks(client) if client else [],
        "me": me, "ticket": t, "mine": bool(t and t.agent_id == request.user.pk),
        "ticket_agent": SUP.agent_name(t.agent) if t and t.agent else "", "topic": SUP.TOPIC_LABELS.get(t.topic, "") if t else "",
        "waited": _ago(t.created_at) if t else "", "agents": agents,
        "notes": conv.staff_notes.select_related("author__agent_profile").order_by("-id")[:30],
        "withdrawal": WithdrawalRequest.objects.filter(user=client).order_by("-created_at").first() if client else None,
        "past": conv.tickets.filter(status=SupportTicket.CLOSED).select_related("agent__agent_profile").order_by("-closed_at")[:5],
    })


@require_POST
@desk
def ticket_action(request, conv_id):
    """take / take_over / transfer (to=user id) / release / close on the client's open "talk to a person" request."""
    conv = get_object_or_404(Conversation, pk=conv_id, kind=Conversation.SUPPORT)
    t = SUP.open_ticket(conv)
    action = request.POST.get("action")
    back = redirect("staff_chat_room", conv.pk)
    if t is None:
        messages.info(request, "This client is with the assistant now: just write to open a chat with them.")
        return back
    if action == "take":
        error = SUP.take(t, request.user)
        if error:
            messages.error(request, error)
    elif action == "take_over":
        SUP.take_over(t, request.user)
    elif action == "transfer":
        to = AgentProfile.objects.filter(user_id=request.POST.get("to")).select_related("user").first()
        if to is None:
            messages.error(request, "Choose a team member.")
        else:
            SUP.transfer(t, to.user)
            messages.success(request, f"Transferred to {to.name or to.user.phone}.")
            return redirect("staff_chat")
    elif action == "release":
        SUP.release(t)
        return redirect("staff_chat")
    elif action == "close":
        SUP.close(t, by="staff", staff=request.user)
        messages.success(request, "Chat closed. The client was asked to rate it.")
        return redirect(reverse("staff_chat") + "?tab=mine")
    return back


@require_POST
@desk
def note_add(request, conv_id):
    conv = get_object_or_404(Conversation, pk=conv_id, kind=Conversation.SUPPORT)
    body = (request.POST.get("body") or "").strip()[:1000]
    if body:
        TicketNote.objects.create(conversation=conv, author=request.user, body=body)
    return redirect("staff_chat_room", conv.pk)


@require_POST
@desk
def reply_save(request):
    """Add or change a saved reply (shortcut + title + text); action=delete removes it."""
    from django.utils.text import slugify
    if request.POST.get("action") == "delete":
        SavedReply.objects.filter(pk=request.POST.get("id")).delete()
        return redirect(reverse("staff_chat") + "?tab=replies")
    shortcut = slugify(request.POST.get("shortcut") or "")[:30]
    title = (request.POST.get("title") or "").strip()[:80]
    body = (request.POST.get("body") or "").replace("\r\n", "\n").strip()[:2000]
    if not shortcut or not title or not body:
        messages.error(request, "Fill in the shortcut, the title and the text.")
    else:
        SavedReply.objects.update_or_create(shortcut=shortcut, defaults={"title": title, "body": body, "created_by": request.user})
        messages.success(request, f"Saved reply /{shortcut} is ready.")
    return redirect(reverse("staff_chat") + "?tab=replies")


@require_GET
@desk
def api_messages(request, conv_id):
    conv = get_object_or_404(Conversation, pk=conv_id, kind=Conversation.SUPPORT)
    qs = S.messages_of(conv)
    before = request.GET.get("before")
    if before:
        msgs = list(qs.filter(id__lt=int(before)).order_by("-id")[:PAGE])[::-1]
        return JsonResponse({"ok": True, "messages": [S.serialize(m, request.user, staff_view=True) for m in msgs],
                             "more": len(msgs) == PAGE})
    if request.GET.get("st") == str(conv.stamp):
        return JsonResponse({"ok": True, "same": True})        # nothing changed since the last look
    msgs = list(qs.filter(id__gt=int(request.GET.get("after") or 0)).order_by("id")[:200])
    if msgs and msgs[-1].id > conv.staff_last_read_id:
        Conversation.objects.filter(pk=conv.pk).update(staff_last_read_id=msgs[-1].id, stamp=F("stamp") + 1)
    client = _client_of(conv)
    read = conv.memberships.filter(user=client).values_list("last_read_id", flat=True).first() or 0
    return JsonResponse({"ok": True, "messages": [S.serialize(m, request.user, staff_view=True) for m in msgs],
                         "read_upto": read, "st": conv.stamp})


@require_POST
@desk
def api_send(request, conv_id):
    conv = get_object_or_404(Conversation, pk=conv_id, kind=Conversation.SUPPORT)
    body = (request.POST.get("body") or "").replace("\r\n", "\n").strip()
    if not body or len(body) > S.MAX_BODY:
        return JsonResponse({"ok": False, "error": "Message is empty or too long."}, status=400)
    m, error = SUP.staff_message(conv, request.user, body)
    if error:
        return JsonResponse({"ok": False, "error": error}, status=409)
    return JsonResponse({"ok": True, "message": S.serialize(m, request.user, staff_view=True)})


def unread_support_count():
    return (Message.objects.filter(conversation__kind=Conversation.SUPPORT, from_staff=False, sender__isnull=False)
            .filter(id__gt=F("conversation__staff_last_read_id")).values("conversation").distinct().count())


# ── face scan review ────────────────────────────────────────────────────────
from django.http import Http404, HttpResponse  # noqa: E402
from django.shortcuts import redirect  # noqa: E402
from django.urls import reverse  # noqa: E402
from django.contrib import messages  # noqa: E402
from django.utils import timezone  # noqa: E402

from .models import ChatProfile, FaceScan  # noqa: E402


@verifier
def verify_list(request):
    S.purge_old_scans()
    tab = request.GET.get("tab", "pending")
    if tab == "verified":
        rows = [{"user": p.user, "name": p.display_name, "handle": p.handle, "at": p.verified_at,
                 "by": p.verified_by.phone if p.verified_by else "", **S.avatar_of(p.display_name, f"u{p.user_id}")}
                for p in ChatProfile.objects.filter(verify_status=ChatProfile.VERIFIED)
                .select_related("user", "verified_by").order_by("-verified_at")[:300]]
    else:
        rows = []
        for sc in FaceScan.objects.select_related("user", "user__chat_profile").order_by("created_at").defer("front", "turn", "smile")[:300]:
            p = S.profile_of(sc.user)
            name = p.display_name if p else sc.user.phone
            rows.append({"scan": sc, "user": sc.user, "name": name, "handle": p.handle if p else "", "at": sc.created_at,
                         "left": max(S.SCAN_DAYS - (timezone.now() - sc.created_at).days, 0), **S.avatar_of(name, f"u{sc.user_id}")})
    return render(request, "staff/chat_verify_list.html", {"rows": rows, "tab": tab,
                                                           "pending": FaceScan.objects.count()})


@verifier
def verify_detail(request, scan_id):
    sc = FaceScan.objects.filter(pk=scan_id).select_related("user", "user__chat_profile").defer("front", "turn", "smile").first()
    if sc is None:
        messages.info(request, "That scan was already reviewed or has expired.")
        return redirect("staff_verify")
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "approve":
            S.decide_scan(sc, request.user, True)
            messages.success(request, "Approved. The face photos were deleted and the client now has the badge.")
        elif action == "reject":
            reason = (request.POST.get("other") or "").strip() if request.POST.get("reason") == "other" else request.POST.get("reason", "")
            S.decide_scan(sc, request.user, False, reason or S.REJECT_REASONS[0])
            messages.success(request, "Rejected. The face photos were deleted and the client was told why.")
        return redirect("staff_verify")
    p = S.profile_of(sc.user)
    return render(request, "staff/chat_verify_detail.html", {
        "scan": sc, "client": sc.user, "prof": p, "loan": S.id_on_file(sc.user), "reasons": S.REJECT_REASONS,
        "name": p.display_name if p else sc.user.phone, "left": max(S.SCAN_DAYS - (timezone.now() - sc.created_at).days, 0),
    })


@verifier
def verify_image(request, scan_id, shot):
    if shot not in ("front", "turn", "smile"):
        raise Http404
    data = FaceScan.objects.filter(pk=scan_id).values_list(shot, flat=True).first()
    if data is None:
        raise Http404
    resp = HttpResponse(bytes(data), content_type="image/jpeg")
    resp["Cache-Control"] = "no-store, private"
    return resp


@require_POST
@verifier
def verify_remove(request, user_id):
    from django.contrib.auth import get_user_model
    u = get_object_or_404(get_user_model(), pk=user_id)
    S.remove_badge(u, request.user)
    messages.success(request, "Badge removed.")
    return redirect(reverse("staff_verify") + "?tab=verified")


def pending_scan_count():
    return FaceScan.objects.count()


# ── Support voice calls (staff side) ───────────────────────────────────────
from .models import Call, CallbackRequest  # noqa: E402


def _support_call(request, call_id):
    # Any staff member may see a Support call's state (all staff can read Support chats); answering is
    # first-come (api_call_answer) and hanging up is for the staff member in the call (api_call_end).
    return get_object_or_404(Call.objects.select_related("conversation", "caller"), pk=call_id,
                             conversation__kind=Conversation.SUPPORT)


def _staff_cfg(role, call, conv, name):
    return {"role": role, "call": call.pk if call else None, "name": name,
            "start": reverse("staff_chat_api_call_start", args=[conv.pk]),
            "state": reverse("staff_chat_api_call", args=[0])[:-2], "open": bool(call and call.status in Call.OPEN)}


def _call_head(conv):
    client = _client_of(conv)
    p = S.profile_of(client) if client else None
    name = p.display_name if p else (client.phone if client else "Client")
    return client, {"name": name, "phone": client.phone if client else "", **S.avatar_of(name, f"u{client.pk if client else 0}")}


@require_GET
@desk
def api_pulse(request):
    calls = []
    for c in S.ringing_support_calls():
        _client, h = _call_head(c.conversation)
        calls.append({"id": c.pk, "name": h["name"], "phone": h["phone"], "url": reverse("staff_chat_call", args=[c.pk])})
    SUP.seen(request.user)
    from .housekeeping import maybe_run
    maybe_run()
    waiting = list(SupportTicket.objects.filter(status=SupportTicket.WAITING).select_related("client__chat_profile")
                   .order_by("-created_at")[:1])
    newest = None
    if waiting:
        t = waiting[0]
        p = S.profile_of(t.client)
        newest = {"id": t.pk, "name": p.display_name if p else t.client.phone, "topic": SUP.TOPIC_LABELS.get(t.topic, ""),
                  "url": reverse("staff_chat_room", args=[t.conversation_id])}
    me = SUP.agent_of(request.user)
    return JsonResponse({"ok": True, "calls": calls, "queue": SupportTicket.objects.filter(status=SupportTicket.WAITING).count(),
                         "newest": newest, "online": bool(me and me.status == me.ONLINE),
                         "callbacks": CallbackRequest.objects.filter(status=CallbackRequest.OPEN).count()})


@desk
def call_page(request, call_id):
    call = _support_call(request, call_id)
    S.tidy_call(call)
    role = "caller" if call.caller_id == request.user.pk else "callee"
    client, head = _call_head(call.conversation)
    return render(request, "staff/chat_call.html", {"conv": call.conversation, "client": client, "head": head, "role": role,
                                                     "cfg": _staff_cfg(role, call, call.conversation, head["name"])})


@desk
def call_start_page(request, conv_id):
    conv = get_object_or_404(Conversation, pk=conv_id, kind=Conversation.SUPPORT)
    client, head = _call_head(conv)
    return render(request, "staff/chat_call.html", {"conv": conv, "client": client, "head": head, "role": "caller",
                                                     "cfg": _staff_cfg("caller", None, conv, head["name"])})


@require_POST
@desk
def api_call_start(request, conv_id):
    conv = get_object_or_404(Conversation, pk=conv_id, kind=Conversation.SUPPORT)
    client = _client_of(conv)
    offer = request.POST.get("offer") or ""
    if client is None or not offer or len(offer) > 20000:
        return JsonResponse({"ok": False, "error": "Call setup failed."}, status=400)
    if S.open_call_of(request.user):
        return JsonResponse({"ok": False, "error": "You are already in a call."}, status=409)
    if S.open_call_of(client):
        return JsonResponse({"ok": False, "error": "busy"}, status=409)
    call = Call.objects.create(conversation=conv, caller=request.user, callee=client, offer=offer, caller_seen=timezone.now())
    push_notify.later(push_notify.call_alert, call.pk)
    return JsonResponse({"ok": True, "id": call.pk, "url": reverse("staff_chat_call", args=[call.pk])})


@require_GET
@desk
def api_call_state(request, call_id):
    call = _support_call(request, call_id)
    me, now = request.user.pk, timezone.now()
    if call.status in Call.OPEN and me in (call.caller_id, call.callee_id):
        field = "caller_seen" if call.caller_id == me else "callee_seen"
        Call.objects.filter(pk=call.pk).update(**{field: now})
        setattr(call, field, now)
    S.tidy_call(call)
    d = {"ok": True, "id": call.pk, "status": call.status,
         "answered_at": call.answered_at.isoformat() if call.answered_at else None}
    if call.status == Call.RINGING and call.callee_id is None:
        d["offer"] = call.offer
    if call.caller_id == me and call.status == Call.ACTIVE:
        d["answer"] = call.answer
    if call.status == Call.ACTIVE and me not in (call.caller_id, call.callee_id):
        d["status"] = "TAKEN"
    return JsonResponse(d)


@require_POST
@desk
def api_call_answer(request, call_id):
    call = _support_call(request, call_id)
    answer = request.POST.get("answer") or ""
    if not answer or len(answer) > 20000:
        return JsonResponse({"ok": False, "status": call.status}, status=400)
    now = timezone.now()
    n = Call.objects.filter(pk=call.pk, status=Call.RINGING, callee__isnull=True).update(
        status=Call.ACTIVE, callee=request.user, answer=answer, answered_at=now, callee_seen=now)
    if not n:
        return JsonResponse({"ok": False, "status": "TAKEN"}, status=409)
    CallbackRequest.objects.filter(user=call.caller, status=CallbackRequest.OPEN).update(
        status=CallbackRequest.DONE, done_at=now, done_by=request.user)
    return JsonResponse({"ok": True})


@require_POST
@desk
def api_call_end(request, call_id):
    call = _support_call(request, call_id)
    S.tidy_call(call)
    me = request.user.pk
    if call.status in Call.OPEN and me in (call.caller_id, call.callee_id):
        S.finish_call(call, Call.CANCELLED if (call.status == Call.RINGING and call.caller_id == me)
                      else (Call.DECLINED if call.status == Call.RINGING else Call.ENDED))
    # a ringing client call that this staff member only dismissed keeps ringing for the others
    return JsonResponse({"ok": True, "status": call.status})


def _back(request, default):
    nxt = request.POST.get("next") or ""
    return redirect(nxt if nxt.startswith("/staff/") else default)


@require_POST
@desk
def callback_done(request, req_id):
    """Finish a call request: outcome APP / PHONE (reached) or NO_ANSWER (back to the list)."""
    req = get_object_or_404(CallbackRequest, pk=req_id, status__in=(CallbackRequest.OPEN, CallbackRequest.TAKEN))
    SUP.finish_call(req, request.user, request.POST.get("outcome", "PHONE"))
    return _back(request, reverse("staff_chat") + "?tab=calls")


@require_POST
@desk
def callback_take(request, req_id):
    req = get_object_or_404(CallbackRequest, pk=req_id)
    error = SUP.take_call(req, request.user)
    if error:
        messages.error(request, error)
    return _back(request, reverse("staff_chat") + "?tab=calls")


# ── the assistant's topics and messages (Support desk → Assistant tab; only the Boss can change them) ──────
def _boss_only(request):
    """Owner's rule: everyone the Boss allowed on the Support desk may edit the assistant (each change keeps who
    made it and when). The desk decorator already checked that permission; this stays as the one place to change it."""
    if not request.user.has_perm(DESK_PERM):
        messages.error(request, "You don't have permission to change the assistant.")
        return redirect(reverse("staff_chat") + "?tab=assistant")
    return None


def _clean_link(request, n):
    label = " ".join((request.POST.get(f"link{n}_label") or "").split())[:40]
    page = request.POST.get(f"link{n}_page") or ""
    url = (request.POST.get(f"link{n}_url") or "").strip()[:200] if page == "custom" else page
    if label and not A.link_url(url):
        return label, url, f"Button {n}: choose a page, or type an address that starts with / or https://."
    return (label, url, "") if label else ("", "", "")


@desk
def assistant_topic(request, key=None):
    """Edit (or add) one topic: its button, the words that find it, its answer(s) and up to two link buttons."""
    from django.utils.text import slugify
    A.ensure_defaults()
    topic = get_object_or_404(FaqTopic, key=key) if key else FaqTopic(kind=FaqTopic.CUSTOM, order=80)
    errors = []
    if request.method == "POST":
        stop = _boss_only(request)
        if stop:
            return stop
        action = request.POST.get("action", "save")
        if action == "delete" and topic.pk and topic.kind == FaqTopic.CUSTOM and topic.key not in A.DEFAULT_TOPIC:
            topic.delete()
            messages.success(request, "Topic deleted.")
            return redirect(reverse("staff_chat") + "?tab=assistant")
        if action == "restore" and topic.key in A.DEFAULT_TOPIC:
            d = A.DEFAULT_TOPIC[topic.key]
            for f in ("label", "keywords", "answer", "variants", "link1_label", "link1_url", "link2_label", "link2_url"):
                setattr(topic, f, d.get(f, {} if f == "variants" else ""))
            topic.updated_by = request.user
            topic.save()
            messages.success(request, "The default text is back.")
            return redirect("staff_assistant_topic", topic.key)
        topic.label = " ".join((request.POST.get("label") or "").split())[:40]
        topic.keywords = ", ".join(w.strip() for w in (request.POST.get("keywords") or "").split(",") if w.strip())[:600]
        try:
            topic.order = max(0, min(999, int(request.POST.get("order") or topic.order)))
        except ValueError:
            pass
        topic.in_menu = request.POST.get("in_menu") == "on"
        topic.active = request.POST.get("active") == "on"
        if not topic.label:
            errors.append("The button needs a name.")
        if topic.kind == FaqTopic.CUSTOM:
            topic.answer = (request.POST.get("answer") or "").replace("\r\n", "\n").strip()[:2000]
            if not topic.answer:
                errors.append("Write the answer.")
        elif topic.kind == FaqTopic.SMART:
            topic.variants = {sit: (request.POST.get(f"v_{sit}") or "").replace("\r\n", "\n").strip()[:2000]
                              for sit, _l in A.SITUATIONS.get(topic.key, [])}
        if topic.kind != FaqTopic.ACTION and topic.key not in A.AUTO_LINKS:
            for n in (1, 2):
                label, url, err = _clean_link(request, n)
                setattr(topic, f"link{n}_label", label)
                setattr(topic, f"link{n}_url", url)
                if err:
                    errors.append(err)
        if not errors:
            if not topic.pk:
                base = slugify(topic.label)[:24] or "topic"
                topic.key, i = base, 2
                while FaqTopic.objects.filter(key=topic.key).exists():
                    topic.key, i = f"{base}-{i}", i + 1
            topic.updated_by = request.user
            topic.save()
            messages.success(request, "Saved. Clients see it from their next message.")
            return redirect("staff_assistant_topic", topic.key)
    sits = [{"key": k, "label": l, "text": (topic.variants or {}).get(k, "")} for k, l in A.SITUATIONS.get(topic.key, [])]
    pages = dict(A.PAGES)
    links = []
    for n in (1, 2):
        url = getattr(topic, f"link{n}_url")
        links.append({"n": n, "label": getattr(topic, f"link{n}_label"), "page": url if url in pages else ("custom" if url else ""),
                      "url": "" if url in pages else url})
    return render(request, "staff/chat_assistant_edit.html", {
        "topic": topic, "sits": sits, "links": links, "pages": A.PAGES, "errors": errors, "can_edit": request.user.has_perm(DESK_PERM),
        "auto_links": topic.key in A.AUTO_LINKS, "builtin": topic.key in A.DEFAULT_TOPIC,
        "placeholders": A.PLACEHOLDERS, "sample": A.SAMPLE, "after": A.after(),
    })


@require_POST
@desk
def assistant_texts(request):
    """Save the assistant's other messages; an empty box (or "restore") goes back to the default text."""
    stop = _boss_only(request)
    if stop:
        return stop
    for k, _l, default in A.TEXTS:
        if k not in request.POST:
            continue
        value = (request.POST.get(k) or "").replace("\r\n", "\n").strip()[:1000]
        if not value or value == default or request.POST.get("restore") == k:
            AssistantText.objects.filter(key=k).delete()
        else:
            AssistantText.objects.update_or_create(key=k, defaults={"text": value, "updated_by": request.user})
    messages.success(request, "Assistant messages saved.")
    return redirect(reverse("staff_chat") + "?tab=assistant#texts")


@require_POST
@desk
def assistant_move(request, key):
    """Move a topic up or down in the menu, or switch it on / off."""
    stop = _boss_only(request)
    if stop:
        return stop
    rows = list(FaqTopic.objects.all())
    i = next((n for n, t in enumerate(rows) if t.key == key), None)
    action = request.POST.get("action")
    if i is not None and action in ("up", "down"):
        j = i - 1 if action == "up" else i + 1
        if 0 <= j < len(rows):
            rows[i], rows[j] = rows[j], rows[i]
        for n, t in enumerate(rows):
            FaqTopic.objects.filter(pk=t.pk).update(order=(n + 1) * 10)
    elif i is not None and action == "toggle":
        FaqTopic.objects.filter(pk=rows[i].pk).update(active=not rows[i].active)
    return redirect(reverse("staff_chat") + "?tab=assistant")


# ── storage (Boss only): how much the chat stores, the clean-up, and a warning size ─────────────────────────
def storage_alert():
    """True when chat files + database passed the Boss's warning size (checked at most once an hour)."""
    from django.core.cache import cache
    from . import housekeeping as H
    hit = cache.get("chat:storage_alert")
    if hit is None:
        u = H.usage()
        used = u["total"]["media_bytes"] + (u["db_bytes"] or 0)
        hit = used >= H.state().alert_gb * 1024 ** 3 * 0.8
        cache.set("chat:storage_alert", hit, 3600)
    return hit


@staff
def storage(request):
    from django.core.cache import cache
    from . import housekeeping as H
    from .storage import s3_enabled, check as s3_check, settings_summary
    if not request.user.has_perm(STORAGE_PERM):          # the Boss always has it
        return render(request, "staff/no_permission.html", {"area": "Storage page"}, status=403)
    row = H.state()
    if request.method == "POST":
        if request.POST.get("action") == "check":
            ok, text = s3_check()
            cache.set("chat:s3_status", (ok, text), 120)
            (messages.success if ok else messages.error)(request, ("✓ " if ok else "Not working: ") + text)
        elif request.POST.get("action") == "cleanup":
            n = H.run(limit=5000)
            messages.success(request, f"Clean-up done: removed the files of {n} old message(s).")
        elif request.POST.get("action") == "keep":
            allowed = dict(H.Housekeeping.KEEP_CHOICES)
            try:
                c, s = int(request.POST.get("client_days", -1)), int(request.POST.get("support_days", -1))
            except ValueError:
                c = s = -1
            if c in allowed and s in allowed:
                row.client_days, row.support_days = c, s
                row.save(update_fields=["client_days", "support_days"])
                messages.success(request, f"Saved: client chats — {allowed[c].lower()}, Support — {allowed[s].lower()}.")
            else:
                messages.error(request, "Choose a keep time from the list.")
        elif request.POST.get("action") == "away":
            allowed = dict(H.Housekeeping.INACTIVE_CHOICES)
            try:
                d = int(request.POST.get("inactive_days", -1))
            except ValueError:
                d = -1
            if d in allowed:
                row.inactive_days = d
                row.save(update_fields=["inactive_days"])
                messages.success(request, "Saved: chat accounts are never deleted." if not d else
                                 f"Saved: chat accounts away for {allowed[d]} are deleted (warned {H.WARN_DAYS} days before).")
            else:
                messages.error(request, "Choose a time from the list.")
        elif request.POST.get("action") == "alert":
            try:
                row.alert_gb = max(1, min(100000, int(request.POST.get("alert_gb") or row.alert_gb)))
                row.save(update_fields=["alert_gb"])
                messages.success(request, f"You'll be warned at {row.alert_gb} GB.")
            except ValueError:
                messages.error(request, "Type a number of GB.")
        cache.delete("chat:storage_alert")
        return redirect("staff_storage")
    s3_status = None
    if s3_enabled():
        s3_status = cache.get("chat:s3_status")
        if s3_status is None:                          # a real test upload, at most every 2 minutes
            s3_status = s3_check()
            cache.set("chat:s3_status", s3_status, 120)
    u = H.usage()
    used = u["total"]["media_bytes"] + (u["db_bytes"] or 0)
    limit = row.alert_gb * 1024 ** 3
    from django.conf import settings
    where = ("DigitalOcean Spaces / S3 (private, signed links)" if s3_enabled() else
             "Cloudinary (public links)" if "cloudinary" in settings.STORAGES["default"]["BACKEND"] else "This computer's folder")
    return render(request, "staff/chat_storage.html", {
        "u": u, "row": row, "where": where, "s3": s3_enabled(), "s3_status": s3_status, "s3_cfg": settings_summary(), "used": used, "pct": min(100, round(used * 100 / limit)) if limit else 0,
        "warn": used >= limit * 0.8, "rules": {"media": H.DAILY_MEDIA, "files": H.DAILY_FILES},
        "keep_choices": H.Housekeeping.KEEP_CHOICES, "away_choices": H.Housekeeping.INACTIVE_CHOICES, "warn_days": H.WARN_DAYS,
    })
