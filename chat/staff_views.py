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
