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
    return render(request, "staff/chat_inbox.html", {"rows": rows, "q": q, "show": show})


@staff
def room(request, conv_id):
    conv = get_object_or_404(Conversation, pk=conv_id, kind=Conversation.SUPPORT)
    client = _client_of(conv)
    p = S.profile_of(client) if client else None
    msgs = list(conv.messages.select_related("sender__chat_profile").order_by("-id")[:PAGE])[::-1]
    if msgs and msgs[-1].id > conv.staff_last_read_id:
        Conversation.objects.filter(pk=conv.pk).update(staff_last_read_id=msgs[-1].id)
    loan = LoanApplication.objects.filter(user=client).order_by("-id").first() if client else None
    name = p.display_name if p else (client.phone if client else "Client")
    return render(request, "staff/chat_room.html", {
        "conv": conv, "client": client, "prof": p, "loan": loan, "name": name, **S.avatar_of(name, f"u{client.pk if client else 0}"),
        "data": {"conv": conv.pk, "messages": [S.serialize(m, request.user, staff_view=True) for m in msgs],
                 "more": len(msgs) == PAGE},
    })


@require_GET
@staff
def api_messages(request, conv_id):
    conv = get_object_or_404(Conversation, pk=conv_id, kind=Conversation.SUPPORT)
    qs = conv.messages.select_related("sender__chat_profile")
    before = request.GET.get("before")
    if before:
        msgs = list(qs.filter(id__lt=int(before)).order_by("-id")[:PAGE])[::-1]
        return JsonResponse({"ok": True, "messages": [S.serialize(m, request.user, staff_view=True) for m in msgs],
                             "more": len(msgs) == PAGE})
    msgs = list(qs.filter(id__gt=int(request.GET.get("after") or 0)).order_by("id")[:200])
    if msgs and msgs[-1].id > conv.staff_last_read_id:
        Conversation.objects.filter(pk=conv.pk).update(staff_last_read_id=msgs[-1].id)
    client = _client_of(conv)
    read = conv.memberships.filter(user=client).values_list("last_read_id", flat=True).first() or 0
    return JsonResponse({"ok": True, "messages": [S.serialize(m, request.user, staff_view=True) for m in msgs],
                         "read_upto": read})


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
