"""Client chat pages and their JSON API (polling; the site has no websocket server)."""
import json
import uuid
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from . import services as S
from .models import Call, ChatProfile, Conversation, Follow, Membership, Message

PAGE = 40


# ── guards ──────────────────────────────────────────────────────────────────
def client_page(view):
    """Signed-in client with a chat profile (else: setup page). Staff go to the staff inbox."""
    @login_required(login_url="login")
    @wraps(view)
    def inner(request, *a, **kw):
        if not S.is_client(request.user):
            if request.user.is_staff:
                return redirect("staff_chat")
            return redirect("dashboard")
        if S.profile_of(request.user) is None:
            if request.headers.get("x-requested-with") == "XMLHttpRequest" or request.path.startswith("/chat/api/"):
                return JsonResponse({"ok": False, "error": "no_profile"}, status=403)
            return redirect(f"{reverse('chat_setup')}?next={request.get_full_path()}")
        S.touch(request.user)
        return view(request, *a, **kw)
    return inner


def api(view):
    """JSON endpoint: same guard, never redirects."""
    @wraps(view)
    def inner(request, *a, **kw):
        if not request.user.is_authenticated or not S.is_client(request.user):
            return JsonResponse({"ok": False, "error": "auth"}, status=403)
        if S.profile_of(request.user) is None:
            return JsonResponse({"ok": False, "error": "no_profile"}, status=403)
        S.touch(request.user)
        return view(request, *a, **kw)
    return inner


def my_conversation(request, conv_id):
    conv = get_object_or_404(Conversation, pk=conv_id)
    if not Membership.objects.filter(conversation=conv, user=request.user).exists():
        raise Http404
    return conv


def throttled(user, key, limit, seconds):
    k = f"chat:{key}:{user.pk}"
    n = cache.get(k, 0)
    if n >= limit:
        return True
    cache.set(k, n + 1, seconds)
    return False


def _clean_image(f):
    from accounts.views import normalize_upload_image
    if f.size > 8 * 1024 * 1024:
        raise ValueError("Photo is too large (max 8 MB).")
    out = normalize_upload_image(_Sized(f), max_side=1280, quality=75)
    out.name = f"{uuid.uuid4().hex}.webp"      # never keep the phone's file name
    return out


class _Sized:
    """normalize_upload_image refuses files over 2.5 MB; the page already shrinks photos and
    we resize here too, so pass the size check through and keep the 8 MB cap above."""
    def __init__(self, f):
        self._f, self.name, self.size = f, f.name, 0

    def read(self, *a):
        return self._f.read(*a)

    def seek(self, *a):
        return self._f.seek(*a)

    def tell(self):
        return self._f.tell()


# ── profile setup ───────────────────────────────────────────────────────────
@login_required(login_url="login")
def setup(request):
    if not S.is_client(request.user):
        return redirect("staff_chat" if request.user.is_staff else "dashboard")
    prof = S.profile_of(request.user)
    nxt = request.GET.get("next") or request.POST.get("next") or ""
    if not nxt.startswith("/chat/"):
        nxt = reverse("chat_inbox")
    errors, suggestions = {}, []
    name = prof.display_name if prof else S.suggested_name(request.user)
    handle = prof.handle if prof else S.suggest_handle(name or "member", request.user.pk)
    bio = prof.bio if prof else ""
    if request.method == "POST":
        name = " ".join((request.POST.get("display_name") or "").split())[:40]
        handle = S.clean_handle(request.POST.get("handle"))
        bio = " ".join((request.POST.get("bio") or "").split())[:140]
        if len(name) < 2:
            errors["display_name"] = "Please enter at least 2 characters."
        problem = S.handle_problem(handle, request.user)
        if problem:
            errors["handle"] = problem
            suggestions = S.suggest_free(handle, request.user)
        photo = None
        if request.FILES.get("photo"):
            try:
                photo = _clean_image(request.FILES["photo"])
            except Exception:
                errors["photo"] = "Could not use that photo. Please try another one."
        if not errors:
            if prof is None:
                prof = ChatProfile(user=request.user)
            prof.display_name, prof.handle, prof.bio = name, handle, bio
            if photo:
                prof.photo = photo
            if request.POST.get("remove_photo") == "1":
                prof.photo = None
            prof.last_seen = timezone.now()
            try:
                with transaction.atomic():
                    prof.save()
            except IntegrityError:          # someone took the same (or a look-alike) name a moment ago
                errors["handle"] = "That username was just taken. Please choose another one."
                suggestions = S.suggest_free(handle, request.user)
            else:
                return redirect(nxt)
    return render(request, "chat/setup.html", {
        "prof": prof, "name": name, "handle": handle, "bio": bio, "errors": errors, "next": nxt, "suggestions": suggestions,
        "editing": prof is not None, "avatar": S.avatar_of(name or "?", f"u{request.user.pk}"),
    })


@require_GET
@login_required(login_url="login")
def api_handle(request):
    """Live username check on the setup page: free or not, and free suggestions."""
    if not S.is_client(request.user):
        return JsonResponse({"ok": False}, status=403)
    if throttled(request.user, "handle", 120, 60):
        return JsonResponse({"ok": False, "error": "slow"}, status=429)
    handle = S.clean_handle(request.GET.get("h"))
    problem = S.handle_problem(handle, request.user)
    return JsonResponse({"ok": True, "handle": handle, "free": problem is None, "problem": problem or "",
                         "suggestions": S.suggest_free(handle, request.user) if problem and handle else []})


# ── inbox ───────────────────────────────────────────────────────────────────
@client_page
def inbox(request):
    S.support_conversation(request.user)
    rows = S.inbox(request.user)
    me = S.person(request.user, request.user)
    following = [S.person(f.following, request.user) for f in Follow.objects.filter(follower=request.user)
                 .select_related("following__chat_profile").order_by("-id")[:12]]
    return render(request, "chat/inbox.html", {"rows": rows, "me": me, "following": [p for p in following if p]})


@require_GET
@api
def api_inbox(request):
    rows = S.inbox(request.user)
    html = render_to_string("chat/_rows.html", {"rows": rows}, request=request)
    return JsonResponse({"ok": True, "html": html, "unread": sum(r["unread"] for r in rows)})


@require_GET
@api
def api_pulse(request):
    """Polled on every client page: unread count + an incoming call to show the banner."""
    data = {"ok": True, "unread": S.unread_total(request.user), "call": None}
    c = S.open_call_of(request.user)
    if c and c.status == Call.RINGING and c.callee_id == request.user.pk:
        if c.conversation.kind == Conversation.SUPPORT:
            data["call"] = {"id": c.pk, "name": S.SUPPORT_NAME, "official": True, "url": reverse("chat_call", args=[c.pk]),
                            "photo": "", "initials": "", "tone": 0}
        else:
            p = S.person(c.caller, request.user)
            data["call"] = {"id": c.pk, "name": p["name"] if p else "Someone", "url": reverse("chat_call", args=[c.pk]),
                            "photo": p["photo"] if p else "", "initials": p["initials"] if p else "?",
                            "tone": p["tone"] if p else 0}
    return JsonResponse(data)


# ── a conversation ─────────────────────────────────────────────────────────
@client_page
def room(request, conv_id):
    conv = my_conversation(request, conv_id)
    head = S.header_of(conv, request.user)
    msgs = list(conv.messages.select_related("sender__chat_profile").order_by("-id")[:PAGE])[::-1]
    if msgs:
        S.mark_read(conv, request.user, msgs[-1].id)
    data = {
        "conv": conv.pk, "kind": conv.kind, "me": request.user.pk,
        "messages": [S.serialize(m, request.user) for m in msgs],
        "more": len(msgs) == PAGE, "read_upto": S.others_read_upto(conv, request.user),
    }
    return render(request, "chat/room.html", {
        "conv": conv, "head": head, "data": data,
        "can_call": conv.kind == Conversation.SUPPORT or (conv.kind == Conversation.DIRECT and head.get("other") is not None),
        "stickers": S.STICKERS, "max_voice": S.MAX_VOICE_SECONDS,
    })


@require_GET
@api
def api_messages(request, conv_id):
    conv = my_conversation(request, conv_id)
    qs = conv.messages.select_related("sender__chat_profile")
    before = request.GET.get("before")
    if before:
        msgs = list(qs.filter(id__lt=int(before)).order_by("-id")[:PAGE])[::-1]
        more = len(msgs) == PAGE
    else:
        after = int(request.GET.get("after") or 0)
        msgs = list(qs.filter(id__gt=after).order_by("id")[:200])
        more = None
        if msgs:
            S.mark_read(conv, request.user, msgs[-1].id)
    head = S.header_of(conv, request.user)
    return JsonResponse({"ok": True, "messages": [S.serialize(m, request.user) for m in msgs], "more": more,
                         "read_upto": S.others_read_upto(conv, request.user), "sub": head["sub"],
                         "online": head.get("online", False)})


@require_POST
@api
def api_send(request, conv_id):
    conv = my_conversation(request, conv_id)
    if throttled(request.user, "send", 30, 60):
        return JsonResponse({"ok": False, "error": "Slow down a little — too many messages."}, status=429)
    body = (request.POST.get("body") or "").replace("\r\n", "\n").strip()
    img = request.FILES.get("image")
    kind = request.POST.get("kind", "")
    if kind in (Message.AUDIO, Message.FILE, Message.STICKER, Message.LOCATION):
        try:
            m = _send_rich(conv, request.user, kind, request)
        except ValueError as e:
            return JsonResponse({"ok": False, "error": str(e)}, status=400)
        return JsonResponse({"ok": True, "message": S.serialize(m, request.user)})
    if img:
        try:
            m = S.post(conv, request.user, Message.IMAGE, body[:S.MAX_BODY], image=_clean_image(img))
        except Exception:
            return JsonResponse({"ok": False, "error": "Could not send that photo."}, status=400)
    else:
        if not body:
            return JsonResponse({"ok": False, "error": "Empty message."}, status=400)
        if len(body) > S.MAX_BODY:
            return JsonResponse({"ok": False, "error": f"Messages can be up to {S.MAX_BODY} characters."}, status=400)
        m = S.post(conv, request.user, Message.TEXT, body)
    return JsonResponse({"ok": True, "message": S.serialize(m, request.user)})


def _send_rich(conv, user, kind, request):
    """Voice message, document, sticker or location (location: Support chat only)."""
    if kind == Message.STICKER:
        code = request.POST.get("body", "")
        if code not in S.STICKERS:
            raise ValueError("Unknown sticker.")
        return S.post(conv, user, Message.STICKER, code)
    if kind == Message.LOCATION:
        if conv.kind != Conversation.SUPPORT:
            raise ValueError("Location can only be shared with our Support team.")
        return S.post(conv, user, Message.LOCATION, S.parse_location(request.POST.get("body")))
    f = request.FILES.get("file")
    if not f:
        raise ValueError("Nothing to send.")
    if kind == Message.AUDIO:
        secs = S.check_voice(f)
        size = f.size
        f.name = f"{uuid.uuid4().hex}.wav"
        return S.post(conv, user, Message.AUDIO, file=f, file_name="Voice message", file_size=size, duration=secs)
    name, ext = S.check_file(f)
    size = f.size
    f.name = f"{uuid.uuid4().hex}.{ext}"
    return S.post(conv, user, Message.FILE, file=f, file_name=name, file_size=size)


@require_POST
@api
def api_callback(request):
    _req, made = S.request_callback(request.user)
    return JsonResponse({"ok": True, "new": made})


# ── people & follows ───────────────────────────────────────────────────────
@client_page
def people(request):
    tab = request.GET.get("tab", "find")
    q = (request.GET.get("q") or "").strip()[:40]
    me = request.user
    rows = []
    if tab == "following":
        users = [f.following for f in Follow.objects.filter(follower=me).select_related("following__chat_profile")
                 .order_by("-id")[:200]]
    elif tab == "followers":
        users = [f.follower for f in Follow.objects.filter(following=me).select_related("follower__chat_profile")
                 .order_by("-id")[:200]]
    else:
        users = search_users(me, q) if len(q) >= 2 else []
    following = set(Follow.objects.filter(follower=me).values_list("following_id", flat=True))
    for u in users:
        p = S.person(u, me)
        if p:
            p["i_follow"] = u.pk in following
            rows.append(p)
    counts = {"following": Follow.objects.filter(follower=me).count(),
              "followers": Follow.objects.filter(following=me).count()}
    return render(request, "chat/people.html", {"tab": tab, "q": q, "rows": rows, "counts": counts})


def search_users(me, q):
    q = q.lstrip("@")
    ids = (ChatProfile.objects.filter(Q(display_name__icontains=q) | Q(handle__icontains=q.lower()))
           .filter(user__in=S.client_users()).exclude(user=me).values_list("user_id", flat=True)[:30])
    return list(S.client_users().filter(pk__in=list(ids)).select_related("chat_profile"))


@client_page
def profile(request, handle):
    p = get_object_or_404(ChatProfile.objects.select_related("user"), handle=handle.lower())
    if not S.is_client(p.user):
        raise Http404
    card = S.person(p.user, request.user, rel=True)
    stats = {"followers": Follow.objects.filter(following=p.user).count(),
             "following": Follow.objects.filter(follower=p.user).count()}
    mine = p.user_id == request.user.pk
    shared = []
    if not mine:
        shared = [{"id": c.pk, "title": c.title or "Group", **S.avatar_of(c.title, f"g{c.pk}")}
                  for c in Conversation.objects.filter(kind=Conversation.GROUP, memberships__user=request.user)
                  .filter(memberships__user=p.user).distinct()[:10]]
    return render(request, "chat/profile.html", {"card": card, "stats": stats, "mine": mine, "shared": shared})


@require_POST
@api
def api_follow(request, handle):
    p = get_object_or_404(ChatProfile, handle=handle.lower())
    if p.user_id == request.user.pk or not S.is_client(p.user):
        return JsonResponse({"ok": False}, status=400)
    f = Follow.objects.filter(follower=request.user, following=p.user)
    if f.exists():
        f.delete()
        on = False
    else:
        if throttled(request.user, "follow", 60, 60):
            return JsonResponse({"ok": False, "error": "Too many follows, try again in a minute."}, status=429)
        Follow.objects.get_or_create(follower=request.user, following=p.user)
        on = True
    return JsonResponse({"ok": True, "following": on,
                         "followers": Follow.objects.filter(following=p.user).count()})


@require_POST
@client_page
def start_direct(request, handle):
    p = get_object_or_404(ChatProfile, handle=handle.lower())
    if p.user_id == request.user.pk or not S.is_client(p.user):
        return redirect("chat_inbox")
    conv = S.direct_conversation(request.user, p.user)
    if request.POST.get("call") == "1":
        return redirect("chat_call_start", conv.pk)
    return redirect("chat_room", conv.pk)


@client_page
def support(request):
    return redirect("chat_room", S.support_conversation(request.user).pk)


# ── groups ──────────────────────────────────────────────────────────────────
def _users_from_handles(me, handles):
    hs = [S.clean_handle(h) for h in handles if h][:S.MAX_GROUP]
    return list(S.client_users().filter(chat_profile__handle__in=hs).exclude(pk=me.pk).select_related("chat_profile"))


@client_page
def group_new(request):
    me = request.user
    error = ""
    title = ""
    if request.method == "POST":
        title = " ".join((request.POST.get("title") or "").split())[:40]
        members = _users_from_handles(me, request.POST.getlist("members"))
        if len(title) < 2:
            error = "Give your group a name (at least 2 characters)."
        elif not members:
            error = "Pick at least one person to add."
        elif throttled(me, "group", 10, 3600):
            error = "You created many groups just now. Please try again later."
        else:
            conv = S.create_group(me, title, members)
            return redirect("chat_room", conv.pk)
    following = [S.person(f.following, me) for f in Follow.objects.filter(follower=me)
                 .select_related("following__chat_profile").order_by("-id")[:200]]
    following = [{k: v for k, v in p.items() if k != "last_seen"} for p in following if p]
    return render(request, "chat/group_new.html", {"following": following, "error": error, "title": title})


@require_GET
@api
def api_people(request):
    q = (request.GET.get("q") or "").strip()[:40]
    users = search_users(request.user, q) if len(q) >= 2 else []
    return JsonResponse({"ok": True, "people": [{k: v for k, v in S.person(u, request.user).items() if k != "last_seen"}
                                                for u in users if S.profile_of(u)]})


@client_page
def group_info(request, conv_id):
    conv = my_conversation(request, conv_id)
    if conv.kind == Conversation.DIRECT:
        other = S.other_member(conv, request.user)
        p = S.profile_of(other) if other else None
        return redirect("chat_profile", p.handle) if p else redirect("chat_room", conv.pk)
    if conv.kind != Conversation.GROUP:
        return redirect("chat_room", conv.pk)
    mine = Membership.objects.get(conversation=conv, user=request.user)
    members = []
    for m in conv.memberships.select_related("user__chat_profile").order_by("joined_at"):
        p = S.person(m.user, request.user)
        if p:
            p["owner"] = m.role == Membership.OWNER
            p["me"] = m.user_id == request.user.pk
            members.append(p)
    following = []
    if mine.role == Membership.OWNER:
        following = [S.person(f.following, request.user) for f in Follow.objects.filter(follower=request.user)
                     .select_related("following__chat_profile").order_by("-id")[:200]]
        following = [{k: v for k, v in p.items() if k != "last_seen"} for p in following if p]
    return render(request, "chat/group_info.html", {
        "conv": conv, "members": members, "is_owner": mine.role == Membership.OWNER,
        "head": S.header_of(conv, request.user), "max": S.MAX_GROUP, "following": following,
        "member_handles": ",".join(p["handle"] for p in members),
        "room_left": max(S.MAX_GROUP - len(members), 0),
    })


@require_POST
@client_page
def group_action(request, conv_id):
    conv = my_conversation(request, conv_id)
    if conv.kind != Conversation.GROUP:
        return redirect("chat_room", conv.pk)
    me = request.user
    mine = Membership.objects.get(conversation=conv, user=me)
    name = S.profile_of(me).display_name
    action = request.POST.get("action")
    if action == "leave":
        mine.delete()
        S.post(conv, None, Message.SYSTEM, f"{name} left the group")
        if mine.role == Membership.OWNER:
            nxt = conv.memberships.order_by("joined_at").first()
            if nxt:
                nxt.role = Membership.OWNER
                nxt.save(update_fields=["role"])
        return redirect("chat_inbox")
    if mine.role != Membership.OWNER:
        return HttpResponseForbidden("Only the group owner can do that.")
    if action == "rename":
        title = " ".join((request.POST.get("title") or "").split())[:40]
        if len(title) >= 2 and title != conv.title:
            conv.title = title
            conv.save(update_fields=["title"])
            S.post(conv, None, Message.SYSTEM, f"{name} renamed the group to “{title}”")
    elif action == "add":
        room_left = S.MAX_GROUP - conv.memberships.count()
        for u in _users_from_handles(me, request.POST.getlist("members"))[:max(room_left, 0)]:
            _, made = Membership.objects.get_or_create(conversation=conv, user=u)
            if made:
                S.post(conv, None, Message.SYSTEM, f"{name} added {u.chat_profile.display_name}")
    elif action == "remove":
        m = conv.memberships.filter(user_id=request.POST.get("user")).exclude(user=me).select_related("user__chat_profile").first()
        if m:
            m.delete()
            S.post(conv, None, Message.SYSTEM, f"{name} removed {m.user.chat_profile.display_name}")
    return redirect("chat_group_info", conv.pk)


# ── voice calls (one to one) ───────────────────────────────────────────────
@client_page
def call_start_page(request, conv_id):
    conv = my_conversation(request, conv_id)
    if conv.kind not in (Conversation.DIRECT, Conversation.SUPPORT):
        return redirect("chat_room", conv.pk)
    head = S.header_of(conv, request.user)
    return render(request, "chat/call.html", {"conv": conv, "head": head, "role": "caller", "call": None,
                                              "cfg": _call_cfg("caller", None, conv, head)})


@client_page
def call_page(request, call_id):
    call = get_object_or_404(Call, pk=call_id)
    if request.user.pk not in (call.caller_id, call.callee_id):
        raise Http404
    S.tidy_call(call)
    role = "caller" if call.caller_id == request.user.pk else "callee"
    head = S.header_of(call.conversation, request.user)
    return render(request, "chat/call.html", {"conv": call.conversation, "head": head, "role": role, "call": call,
                                              "cfg": _call_cfg(role, call, call.conversation, head)})


def _call_cfg(role, call, conv, head):
    return {"role": role, "call": call.pk if call else None, "name": head["name"],
            "start": reverse("chat_api_call_start", args=[conv.pk]),
            "state": reverse("chat_api_call", args=[0])[:-2], "open": bool(call and call.status in Call.OPEN)}


def _call_json(call, me):
    S.tidy_call(call)
    d = {"ok": True, "id": call.pk, "status": call.status,
         "answered_at": call.answered_at.isoformat() if call.answered_at else None}
    if me.pk == call.callee_id and call.status == Call.RINGING:
        d["offer"] = call.offer
    if me.pk == call.caller_id and call.status == Call.ACTIVE:
        d["answer"] = call.answer
    return d


@require_POST
@api
def api_call_start(request, conv_id):
    conv = my_conversation(request, conv_id)
    if conv.kind not in (Conversation.DIRECT, Conversation.SUPPORT):
        return JsonResponse({"ok": False, "error": "Calls work in one-to-one chats only."}, status=400)
    support = conv.kind == Conversation.SUPPORT
    other = None if support else S.other_member(conv, request.user)
    if not support and (other is None or not S.is_client(other)):
        return JsonResponse({"ok": False, "error": "This person can't be called."}, status=400)
    if throttled(request.user, "call", 10, 600):
        return JsonResponse({"ok": False, "error": "Too many calls. Please wait a few minutes."}, status=429)
    offer = request.POST.get("offer") or ""
    if not offer or len(offer) > 20000:
        return JsonResponse({"ok": False, "error": "Call setup failed."}, status=400)
    if S.open_call_of(request.user):
        return JsonResponse({"ok": False, "error": "You are already in a call."}, status=409)
    if other is not None and S.open_call_of(other):
        S.post(conv, request.user, Message.CALL, "Missed voice call (busy)")
        return JsonResponse({"ok": False, "error": "busy"}, status=409)
    now = timezone.now()
    call = Call.objects.create(conversation=conv, caller=request.user, callee=other, offer=offer, caller_seen=now)
    return JsonResponse({"ok": True, "id": call.pk, "url": reverse("chat_call", args=[call.pk])})


def _my_call(request, call_id):
    call = get_object_or_404(Call, pk=call_id)
    if request.user.pk not in (call.caller_id, call.callee_id):
        raise Http404
    return call


@require_GET
@api
def api_call_state(request, call_id):
    call = _my_call(request, call_id)
    now = timezone.now()
    field = "caller_seen" if call.caller_id == request.user.pk else "callee_seen"
    if call.status in Call.OPEN:
        Call.objects.filter(pk=call.pk).update(**{field: now})
        setattr(call, field, now)
    return JsonResponse(_call_json(call, request.user))


@require_POST
@api
def api_call_answer(request, call_id):
    call = _my_call(request, call_id)
    S.tidy_call(call)
    answer = request.POST.get("answer") or ""
    if call.callee_id != request.user.pk or call.status != Call.RINGING or not answer or len(answer) > 20000:
        return JsonResponse({"ok": False, "status": call.status}, status=409)
    now = timezone.now()
    n = Call.objects.filter(pk=call.pk, status=Call.RINGING).update(status=Call.ACTIVE, answer=answer,
                                                                     answered_at=now, callee_seen=now)
    return JsonResponse({"ok": bool(n)})


@require_POST
@api
def api_call_end(request, call_id):
    call = _my_call(request, call_id)
    S.tidy_call(call)
    if call.status == Call.RINGING:
        status = Call.DECLINED if call.callee_id == request.user.pk else Call.CANCELLED
    else:
        status = Call.ENDED
    if call.status in Call.OPEN:
        S.finish_call(call, status)
    return JsonResponse({"ok": True, "status": call.status})


# ── verified badge: face scan ──────────────────────────────────────────────
def _scan_jpeg(f):
    """Re-encode one camera shot: max 720 px JPEG, no EXIF (location etc. removed)."""
    from io import BytesIO
    from PIL import Image, ImageOps
    if not f or f.size > 4 * 1024 * 1024:
        raise ValueError("photo")
    img = ImageOps.exif_transpose(Image.open(f)).convert("RGB")
    img.thumbnail((720, 720))
    if min(img.size) < 200:
        raise ValueError("small")
    buf = BytesIO()
    img.save(buf, "JPEG", quality=82)
    return buf.getvalue()


@client_page
def verify(request):
    S.purge_old_scans()
    prof = S.profile_of(request.user)
    return render(request, "chat/verify.html", {
        "prof": prof, "has_id": S.id_on_file(request.user) is not None,
        "me": S.person(request.user, request.user), "days": S.SCAN_DAYS,
    })


@require_POST
@api
def api_verify(request):
    from .models import FaceScan
    prof = S.profile_of(request.user)
    if prof.verify_status in (ChatProfile.PENDING, ChatProfile.VERIFIED):
        return JsonResponse({"ok": False, "error": "Your scan is already sent."}, status=409)
    if request.POST.get("consent") != "1":
        return JsonResponse({"ok": False, "error": "Please agree first."}, status=400)
    if S.id_on_file(request.user) is None:
        return JsonResponse({"ok": False, "error": "We need the ID card from your loan application first."}, status=400)
    if throttled(request.user, "verify", 5, 24 * 3600):
        return JsonResponse({"ok": False, "error": "Too many tries today. Please try again tomorrow."}, status=429)
    try:
        shots = {k: _scan_jpeg(request.FILES.get(k)) for k in ("front", "turn", "smile")}
    except Exception:
        return JsonResponse({"ok": False, "error": "The photos could not be read. Please scan again."}, status=400)
    FaceScan.objects.update_or_create(user=request.user, defaults=shots)
    FaceScan.objects.filter(user=request.user).update(created_at=timezone.now())
    prof.verify_status, prof.verify_note, prof.verify_updated_at = ChatProfile.PENDING, "", timezone.now()
    prof.save(update_fields=["verify_status", "verify_note", "verify_updated_at"])
    return JsonResponse({"ok": True})
