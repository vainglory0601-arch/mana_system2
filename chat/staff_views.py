"""Staff inbox for the clients' Support chats. Staff reply as "Support Team"."""
from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Count, F, OuterRef, Q, Subquery
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_GET, require_POST

from accounts.models import LoanApplication

from . import services as S
from .models import Conversation, Message

staff = staff_member_required(login_url="/staff/login/")
PAGE = 60


def _client_of(conv):
    m = conv.memberships.select_related("user", "user__chat_profile").first()
    return m.user if m else None


@staff
def inbox(request):
    q = (request.GET.get("q") or "").strip()[:40]
    last = Message.objects.filter(conversation=OuterRef("pk")).order_by("-id")
    qs = (Conversation.objects.filter(kind=Conversation.SUPPORT)
          .annotate(last_id=Subquery(last.values("id")[:1]),
                    unread=Count("messages", filter=Q(messages__id__gt=F("staff_last_read_id"),
                                                      messages__from_staff=False,
                                                      messages__sender__isnull=False)))
          .filter(last_id__isnull=False))
    if q:
        qs = qs.filter(Q(memberships__user__phone__icontains=q)
                       | Q(memberships__user__chat_profile__display_name__icontains=q)
                       | Q(memberships__user__chat_profile__handle__icontains=q.lstrip("@").lower()))
    show = request.GET.get("show", "all")
    if show == "unread":
        qs = qs.filter(unread__gt=0)
    convs = list(qs.order_by("-last_message_at")[:200])
    lasts = {m.conversation_id: m for m in Message.objects.filter(id__in=[c.last_id for c in convs])}
    rows = []
    for c in convs:
        u = _client_of(c)
        if u is None:
            continue
        p = S.profile_of(u)
        m = lasts.get(c.pk)
        if m and m.kind == Message.SYSTEM and not c.unread and c.messages.count() == 1:
            continue                       # only the welcome note: client never wrote
        name = p.display_name if p else u.phone
        rows.append({"id": c.pk, "name": name, "phone": u.phone, "handle": p.handle if p else "",
                     **S.avatar_of(name, f"u{u.pk}"),
                     "preview": ("You: " if m.from_staff else "") + (("📷 Photo" if m.kind == Message.IMAGE else m.body)[:90]),
                     "at": m.created_at, "unread": c.unread})
    callbacks = []
    for req in S.open_callbacks():
        p = S.profile_of(req.user)
        conv = Conversation.objects.filter(key=f"s:{req.user_id}").values_list("pk", flat=True).first()
        callbacks.append({"req": req, "user": req.user, "name": p.display_name if p else req.user.phone, "conv": conv})
    return render(request, "staff/chat_inbox.html", {"rows": rows, "q": q, "show": show, "callbacks": callbacks})


@staff
def room(request, conv_id):
    conv = get_object_or_404(Conversation, pk=conv_id, kind=Conversation.SUPPORT)
    client = _client_of(conv)
    p = S.profile_of(client) if client else None
    msgs = list(S.messages_of(conv).order_by("-id")[:PAGE])[::-1]
    if msgs and msgs[-1].id > conv.staff_last_read_id:
        Conversation.objects.filter(pk=conv.pk).update(staff_last_read_id=msgs[-1].id, stamp=F("stamp") + 1)
    loan = LoanApplication.objects.filter(user=client).order_by("-id").first() if client else None
    name = p.display_name if p else (client.phone if client else "Client")
    return render(request, "staff/chat_room.html", {
        "conv": conv, "client": client, "prof": p, "loan": loan, "name": name, **S.avatar_of(name, f"u{client.pk if client else 0}"),
        "data": {"conv": conv.pk, "messages": [S.serialize(m, request.user, staff_view=True) for m in msgs],
                 "more": len(msgs) == PAGE},
        "stickers": S.STICKERS, "callbacks": S.open_callbacks(client) if client else [],
    })


@require_GET
@staff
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
@staff
def api_send(request, conv_id):
    conv = get_object_or_404(Conversation, pk=conv_id, kind=Conversation.SUPPORT)
    body = (request.POST.get("body") or "").replace("\r\n", "\n").strip()
    if not body or len(body) > S.MAX_BODY:
        return JsonResponse({"ok": False, "error": "Message is empty or too long."}, status=400)
    m = S.post(conv, request.user, Message.TEXT, body, from_staff=True)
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


@staff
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


@staff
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


@staff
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
@staff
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
@staff
def api_pulse(request):
    calls = []
    for c in S.ringing_support_calls():
        _client, h = _call_head(c.conversation)
        calls.append({"id": c.pk, "name": h["name"], "phone": h["phone"], "url": reverse("staff_chat_call", args=[c.pk])})
    return JsonResponse({"ok": True, "calls": calls, "callbacks": CallbackRequest.objects.filter(status=CallbackRequest.OPEN).count()})


@staff
def call_page(request, call_id):
    call = _support_call(request, call_id)
    S.tidy_call(call)
    role = "caller" if call.caller_id == request.user.pk else "callee"
    client, head = _call_head(call.conversation)
    return render(request, "staff/chat_call.html", {"conv": call.conversation, "client": client, "head": head, "role": role,
                                                     "cfg": _staff_cfg(role, call, call.conversation, head["name"])})


@staff
def call_start_page(request, conv_id):
    conv = get_object_or_404(Conversation, pk=conv_id, kind=Conversation.SUPPORT)
    client, head = _call_head(conv)
    return render(request, "staff/chat_call.html", {"conv": conv, "client": client, "head": head, "role": "caller",
                                                     "cfg": _staff_cfg("caller", None, conv, head["name"])})


@require_POST
@staff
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
    return JsonResponse({"ok": True, "id": call.pk, "url": reverse("staff_chat_call", args=[call.pk])})


@require_GET
@staff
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
@staff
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
@staff
def api_call_end(request, call_id):
    call = _support_call(request, call_id)
    S.tidy_call(call)
    me = request.user.pk
    if call.status in Call.OPEN and me in (call.caller_id, call.callee_id):
        S.finish_call(call, Call.CANCELLED if (call.status == Call.RINGING and call.caller_id == me)
                      else (Call.DECLINED if call.status == Call.RINGING else Call.ENDED))
    # a ringing client call that this staff member only dismissed keeps ringing for the others
    return JsonResponse({"ok": True, "status": call.status})


@require_POST
@staff
def callback_done(request, req_id):
    CallbackRequest.objects.filter(pk=req_id, status=CallbackRequest.OPEN).update(
        status=CallbackRequest.DONE, done_at=timezone.now(), done_by=request.user)
    nxt = request.POST.get("next") or ""
    return redirect(nxt if nxt.startswith("/staff/") else reverse("staff_chat"))
