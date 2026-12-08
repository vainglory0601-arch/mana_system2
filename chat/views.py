"""Client chat pages and their JSON API (polling; the site has no websocket server)."""
import json
from datetime import datetime, timedelta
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

from push import notify as push_notify

from . import services as S
from . import support as SUP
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
    """Profile / group photo: any picture type, as a 1280 px WebP with a random name."""
    from .media import make_photo, NotAPhoto
    try:
        return make_photo(f)
    except NotAPhoto as e:
        raise ValueError("That file is not a photo.") from e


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
    official = bool(prof and prof.is_official)      # officials change name / photo / about here; @username (in the contact link) only in /admin
    if request.method == "POST":
        name = " ".join((request.POST.get("display_name") or "").split())[:40]
        handle = S.clean_handle(request.POST.get("handle"))
        bio = " ".join((request.POST.get("bio") or "").split())[:140]
        if official:
            handle = prof.handle
        if len(name) < 2:
            errors["display_name"] = "Please enter at least 2 characters."
        elif not official and S.name_problem(name):
            errors["display_name"] = S.name_problem(name)
        problem = None if official else S.handle_problem(handle, request.user)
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
        "away": "" if official else _away_rule(), "official": official,
    })


def _away_rule():
    """'3 months' when chat accounts of clients who stay away are deleted, else '' (shown on the profile page)."""
    from . import housekeeping as H
    days = H.state().inactive_days
    return H.away_label(days) if days else ""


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
    html = render_to_string("chat/_rows.html", {"rows": rows, "side": request.GET.get("side") == "1"}, request=request)
    return JsonResponse({"ok": True, "html": html, "unread": sum(r["unread"] for r in rows)})


@require_GET
@api
def api_pulse(request):
    """Polled on every client page: unread count + an incoming call to show the banner."""
    from .housekeeping import maybe_run
    maybe_run()                                     # old photos / voice / files: removed when due (cheap check)
    data = {"ok": True, "unread": S.unread_total(request.user), "call": None}
    c = S.open_call_of(request.user)
    if c and c.status == Call.RINGING and c.callee_id == request.user.pk:
        if c.conversation.kind == Conversation.SUPPORT:
            data["call"] = {"id": c.pk, "name": S.SUPPORT_NAME, "service": True, "url": reverse("chat_call", args=[c.pk]),
                            "photo": "", "initials": "", "tone": 0}
        else:
            p = S.person(c.caller, request.user)
            data["call"] = {"id": c.pk, "name": p["name"] if p else "Someone", "url": reverse("chat_call", args=[c.pk]),
                            "photo": p["photo"] if p else "", "initials": p["initials"] if p else "?",
                            "tone": p["tone"] if p else 0}
    return JsonResponse(data)


# ── a conversation ─────────────────────────────────────────────────────────
def _prefetch(request):
    """Desktop browsers fetch a chat ahead when the mouse rests on it: that must not mark it read."""
    return "prefetch" in (request.headers.get("Sec-Purpose", "") + request.headers.get("Purpose", "")).lower()


@client_page
def room(request, conv_id):
    conv = my_conversation(request, conv_id)
    head = S.header_of(conv, request.user)
    mem = Membership.objects.get(conversation=conv, user=request.user)
    msgs = list(S.messages_of(conv, mem=mem).order_by("-id")[:PAGE])[::-1]
    unread_from = next((m.id for m in msgs if m.id > mem.last_read_id and m.sender_id != request.user.pk
                        and m.kind not in (Message.SYSTEM,) and not m.is_bot), 0)
    if not _prefetch(request):
        if msgs:
            S.mark_read(conv, request.user, msgs[-1].id)
        if mem.marked_unread:
            Membership.objects.filter(pk=mem.pk).update(marked_unread=False)
    data = {
        "conv": conv.pk, "kind": conv.kind, "me": request.user.pk,
        "messages": [S.serialize(m, request.user) for m in msgs],
        "more": len(msgs) == PAGE, "read_upto": S.others_read_upto(conv, request.user),
        "unread_from": unread_from, "now": timezone.now().isoformat(),
        "edit": conv.kind != Conversation.SUPPORT, "edit_hours": S.EDIT_HOURS,
    }
    rule = S.deletable_senders(conv, mem)
    if rule == "members":       # admins delete anyone's messages except the owner's and other admins'
        data["admins"] = S.group_admin_ids(conv)
    if conv.kind == Conversation.GROUP:     # the message menu also offers member actions (promote, restrict, remove)
        data.update(members=S.group_roles(conv), my_role=mem.role)
    if conv.kind == Conversation.SUPPORT:
        if not _prefetch(request) and not conv.messages.filter(is_bot=True).exists():
            SUP.welcome(conv, request.user)                  # chats from before the assistant existed
            msgs = list(S.messages_of(conv, mem=mem).order_by("-id")[:PAGE])[::-1]
            data.update(messages=[S.serialize(m, request.user) for m in msgs], more=len(msgs) == PAGE)
        data.update(support=SUP.state_of(conv), call=SUP.call_state(request.user),
                    topics=SUP.SupportTicket.TOPICS, whens=SUP.CallbackRequest.WHENS)
    data.update(del_rule=rule, pinned=S.pinned_of(conv, request.user),
                can_pin=S.can(conv, mem, "pin"),
                slow=conv.slow_mode if conv.kind == Conversation.GROUP and not mem.is_admin else 0)
    return render(request, "chat/room.html", {
        "conv": conv, "head": head, "data": data, "can_send": S.can(conv, mem, "send"), "can_media": S.can(conv, mem, "media"),
        "blocked_ext": ",".join(sorted(S.BLOCKED_EXT)), "max_file_mb": S.MAX_FILE // (1024 * 1024), "max_big_mb": S.MAX_BIG // (1024 * 1024),
        "can_call": conv.kind == Conversation.DIRECT and head.get("other") is not None,
        "stickers": S.STICKERS, "max_voice": S.MAX_VOICE_SECONDS, "active_conv": conv.pk, "restricted": mem.restricted and not mem.is_admin,
    })


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


@require_GET
@api
def api_messages(request, conv_id):
    """?after=N new messages · ?before=N older page · ?before=N&from=M everything from M up to N (jump to a quote)
    · ?since=<time> edits and deletes since the last poll · ?seen=N mark read · ?typing=1 "typing…" signal."""
    mem = Membership.objects.select_related("conversation").filter(conversation_id=conv_id, user=request.user).first()
    if mem is None:
        raise Http404
    conv = mem.conversation                # one query for the chat and my membership (this runs every second)
    qs = S.messages_of(conv, mem=mem)
    before, start = _int(request.GET.get("before")), _int(request.GET.get("from"))
    now = timezone.now()
    if mem.seen_at is None or now - mem.seen_at > timedelta(seconds=3):
        Membership.objects.filter(pk=mem.pk).update(seen_at=now)    # reading this chat: no phone alerts for it
    if before and start:
        msgs = list(qs.filter(id__gte=start, id__lt=before).order_by("-id")[:501])[::-1]
        if len(msgs) > 500:
            return JsonResponse({"ok": False, "error": "far"})
        older = qs.filter(id__lt=start).exists()
        return JsonResponse({"ok": True, "messages": [S.serialize(m, request.user) for m in msgs], "more": older})
    if before:
        msgs = list(qs.filter(id__lt=before).order_by("-id")[:PAGE])[::-1]
        return JsonResponse({"ok": True, "messages": [S.serialize(m, request.user) for m in msgs], "more": len(msgs) == PAGE})
    after = _int(request.GET.get("after"))
    st = request.GET.get("st")
    if st is not None and st == str(conv.stamp) and request.GET.get("typing") != "1":
        return JsonResponse({"ok": True, "same": True})        # nothing changed: answer at once, load nothing
    msgs = list(qs.filter(id__gt=after).order_by("id")[:200])
    seen = _int(request.GET.get("seen"))
    upto = msgs[-1].id if msgs else 0
    if seen:
        upto = max(upto, min(seen, after))
    if upto:
        S.mark_read(conv, request.user, upto)
    if seen and mem.marked_unread:
        Membership.objects.filter(pk=mem.pk).update(marked_unread=False)
    if request.GET.get("typing") == "1" and S.can(conv, mem, "send"):
        fresh = mem.typing_at is None or now - mem.typing_at > timedelta(seconds=3)
        Membership.objects.filter(pk=mem.pk).update(typing_at=now)
        if fresh:
            S.bump(conv.pk)                # the others see "typing…" on their next check
    changed, upto_time = [], now
    since = request.GET.get("since")
    if since:
        try:
            t = datetime.fromisoformat(since)
        except (ValueError, TypeError):
            t = None
        if t is not None:
            rows = list(S.messages_of(conv, deleted=True, mem=mem).filter(changed_at__gt=t - timedelta(seconds=2), id__lte=after)
                        .order_by("changed_at")[:200])
            if len(rows) == 200:            # more to come: the next poll continues from the last one sent
                upto_time = rows[-1].changed_at
            changed = [S.serialize(m, request.user) for m in rows]
    head = S.header_of(conv, request.user)
    return JsonResponse({"ok": True, "messages": [S.serialize(m, request.user) for m in msgs], "more": None, "st": conv.stamp,
                         "changed": changed, "now": upto_time.isoformat(), "typing": S.typing_text(conv, request.user),
                         "admins": S.group_admin_ids(conv) if conv.kind == Conversation.GROUP else None,
                         "members": S.group_roles(conv) if conv.kind == Conversation.GROUP else None,
                         "support": SUP.state_of(conv) if conv.kind == Conversation.SUPPORT else None,
                         "call": SUP.call_state(request.user) if conv.kind == Conversation.SUPPORT else None,
                         "read_upto": S.others_read_upto(conv, request.user), "sub": head["sub"],
                         "online": head.get("online", False), "pinned": S.pinned_of(conv, request.user)})


@require_POST
@api
def api_send(request, conv_id):
    conv = my_conversation(request, conv_id)
    if throttled(request.user, "send", 30, 60):
        return JsonResponse({"ok": False, "error": "Slow down a little — too many messages."}, status=429)
    body = (request.POST.get("body") or "").replace("\r\n", "\n").strip()
    img = request.FILES.get("image")
    kind = request.POST.get("kind", "")
    mem = Membership.objects.get(conversation=conv, user=request.user)
    if not S.can(conv, mem, "send"):
        text = ("An admin restricted you: you can read messages only." if mem.restricted and not mem.is_admin
                else "Only admins can send messages in this group.")
        return JsonResponse({"ok": False, "error": text}, status=403)
    if (img or kind in (Message.AUDIO, Message.FILE, Message.STICKER)) and not S.can(conv, mem, "media"):
        return JsonResponse({"ok": False, "error": "Only admins can send photos, files, voice messages or stickers here."}, status=403)
    from .housekeeping import daily_limit_error
    limit = daily_limit_error(request.user, Message.IMAGE if img else kind)
    if limit:
        return JsonResponse({"ok": False, "error": limit}, status=429)
    album = request.POST.get("album") or ""
    album = album if (img and S.ALBUM_RE.match(album)) else ""
    more_of_album = S.album_started(conv, request.user, album)
    if more_of_album and conv.messages.filter(sender=request.user, album=album).count() >= S.ALBUM_MAX:
        album, more_of_album = "", False             # an 11th photo is sent on its own
    wait = S.slow_wait(conv, mem, album)
    if wait:
        return JsonResponse({"ok": False, "error": f"Slow mode is on. You can send again in {wait} s.", "wait": wait}, status=429)
    reply = _int(request.POST.get("reply_to"))
    if reply:
        reply = conv.messages.filter(pk=reply).exclude(kind__in=(Message.DELETED, Message.SYSTEM)).first()
    if kind in (Message.AUDIO, Message.FILE, Message.STICKER, Message.LOCATION):
        try:
            m = _send_rich(conv, request.user, kind, request)
        except ValueError as e:
            return JsonResponse({"ok": False, "error": str(e)}, status=400)
        except Exception as e:
            from .storage import note_problem
            note_problem(f"A {kind.lower()} message could not be sent: {type(e).__name__}: {str(e)[:300]}")
            return JsonResponse({"ok": False, "error": "Could not send that. Please try again in a minute."}, status=400)
        if conv.kind == Conversation.SUPPORT:
            SUP.client_text(conv, request.user, m)
        return JsonResponse({"ok": True, "message": S.serialize(_with_reply(m, reply), request.user)})
    if img:
        from .media import NotAPhoto, photo_and_preview
        from .storage import note_problem
        try:
            photo, thumb, size, _anim = photo_and_preview(img)
        except NotAPhoto as e:
            # not a picture we can show (SVG, camera RAW, a very large file …): like Telegram, send it as a file instead
            note_problem(f"A photo was sent as a file instead: {str(e)[:200]} (type {img.content_type}, {img.size} bytes)")
            limit = daily_limit_error(request.user, Message.FILE)
            if limit:
                return JsonResponse({"ok": False, "error": limit}, status=429)
            try:
                m = _send_file(conv, request.user, img)
            except ValueError as e2:
                return JsonResponse({"ok": False, "error": str(e2)}, status=400)
            except Exception as e2:
                note_problem(f"A photo could not be sent: {type(e2).__name__}: {str(e2)[:300]}")
                return JsonResponse({"ok": False, "error": "Could not send that photo. Please try again in a minute."}, status=400)
            if body:      # the caption goes right after it
                S.post(conv, request.user, Message.TEXT, body[:S.MAX_BODY])
            if conv.kind == Conversation.SUPPORT:
                SUP.client_text(conv, request.user, m)
            return JsonResponse({"ok": True, "message": S.serialize(_with_reply(m, reply), request.user)})
        except Exception as e:
            note_problem(f"A photo could not be read: {type(e).__name__}: {str(e)[:300]} (type {img.content_type}, {img.size} bytes)")
            return JsonResponse({"ok": False, "error": "Could not send that photo. Please try again in a minute."}, status=400)
        try:
            m = S.post(conv, request.user, Message.IMAGE, body[:S.MAX_BODY], image=photo, thumb=thumb, image_size=size,
                       album=album)
        except Exception as e:
            note_problem(f"A photo could not be saved: {type(e).__name__}: {str(e)[:300]}")
            return JsonResponse({"ok": False, "error": "Could not send that photo. Please try again in a minute."}, status=400)
    else:
        if not body:
            return JsonResponse({"ok": False, "error": "Empty message."}, status=400)
        if len(body) > S.MAX_BODY:
            return JsonResponse({"ok": False, "error": f"Messages can be up to {S.MAX_BODY} characters."}, status=400)
        m = S.post(conv, request.user, Message.TEXT, body)
    if conv.kind == Conversation.SUPPORT and not (more_of_album and not body):
        SUP.client_text(conv, request.user, m)        # the assistant answers while no person is on the chat (once per album)
    return JsonResponse({"ok": True, "message": S.serialize(_with_reply(m, reply), request.user)})


def _with_reply(m, reply):
    if reply:
        m.reply_to = reply
        m.save(update_fields=["reply_to"])
    return m


def _my_message(request, conv, mid):
    return get_object_or_404(conv.messages.select_related("sender"), pk=_int(mid))


@require_POST
@api
def api_edit(request, conv_id):
    conv = my_conversation(request, conv_id)
    m = _my_message(request, conv, request.POST.get("message"))
    if not S.can_edit(conv, m, request.user):
        return JsonResponse({"ok": False, "error": f"You can edit your own messages for {S.EDIT_HOURS} hours."}, status=403)
    try:
        S.edit_message(m, request.POST.get("body"))
    except ValueError as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=400)
    return JsonResponse({"ok": True, "message": S.serialize(m, request.user)})


@require_POST
@api
def api_delete(request, conv_id):
    conv = my_conversation(request, conv_id)
    m = _my_message(request, conv, request.POST.get("message"))
    if m.kind == Message.DELETED:
        return JsonResponse({"ok": True})
    if not S.can_delete(conv, m, request.user):
        return JsonResponse({"ok": False, "error": "You cannot delete this message."}, status=403)
    S.delete_message(m)
    return JsonResponse({"ok": True})


@require_POST
@api
def api_forward(request, conv_id):
    conv = my_conversation(request, conv_id)
    m = _my_message(request, conv, request.POST.get("message"))
    if throttled(request.user, "send", 30, 60):
        return JsonResponse({"ok": False, "error": "Slow down a little — too many messages."}, status=429)
    sent, errors = [], []
    for tid in list(dict.fromkeys(_int(t) for t in request.POST.getlist("to")))[:10]:   # each chat once
        mem = Membership.objects.filter(conversation_id=tid, user=request.user).select_related("conversation").first()
        if not mem:
            continue
        if sent and throttled(request.user, "send", 30, 60):    # every copy counts as a message sent
            errors.append("Slow down a little — too many messages.")
            break
        target = mem.conversation
        name = S.header_of(target, request.user)["name"]
        media = m.kind in (Message.IMAGE, Message.AUDIO, Message.FILE, Message.STICKER)
        if not S.can(target, mem, "send") or (media and not S.can(target, mem, "media")):
            errors.append(f"{name}: not allowed to send here.")
            continue
        if S.slow_wait(target, mem):
            errors.append(f"{name}: slow mode is on.")
            continue
        from .housekeeping import daily_limit_error
        limit = daily_limit_error(request.user, m.kind)
        if limit:
            errors.append(limit)
            break
        try:
            S.forward(m, request.user, target)
            sent.append(target.pk)
        except ValueError as e:
            errors.append(f"{name}: {e}")
    return JsonResponse({"ok": bool(sent), "sent": sent, "errors": errors,
                         "error": errors[0] if errors and not sent else ""})


@require_GET
@api
def api_search(request, conv_id):
    conv = my_conversation(request, conv_id)
    return JsonResponse({"ok": True, "results": S.search_messages(conv, request.GET.get("q"), request.user)})


@require_POST
@api
def api_list(request, conv_id):
    """Chat list menu (right-click / hold): pin, unpin, read, unread, mute, unmute, delete (private chat), leave (group)."""
    conv = my_conversation(request, conv_id)
    mem = Membership.objects.get(conversation=conv, user=request.user)
    error = S.list_action(conv, mem, request.POST.get("action", ""))
    if error:
        return JsonResponse({"ok": False, "error": error}, status=400)
    return JsonResponse({"ok": True})


@require_GET
@api
def api_targets(request):
    """Chats to forward to (the chat list, as data)."""
    rows = S.inbox(request.user)
    return JsonResponse({"ok": True, "rows": [{k: r[k] for k in ("id", "kind", "name", "photo", "initials", "tone", "official",
                                                                  "service", "group", "verified")} for r in rows]})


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
    if kind == Message.FILE and request.POST.get("upload"):
        return _send_uploaded(conv, user, request.POST["upload"])
    f = request.FILES.get("file")
    if not f:
        raise ValueError("Nothing to send.")
    if kind == Message.AUDIO:
        secs, ext = S.check_voice(f)
        size = f.size
        f.name = f"{uuid.uuid4().hex}.{ext}"
        return S.post(conv, user, Message.AUDIO, file=f, file_name="Voice message", file_size=size, duration=secs)
    return _send_file(conv, user, f)


def _send_file(conv, user, f):
    """Any document, video, music, archive or picture file (dangerous program files are refused by check_file)."""
    name, ext = S.check_file(f)
    size = f.size
    f.disposition = S.file_disposition(name, ext)      # private storage: right name when saved, PDFs / videos open in the browser
    f.name = f"{uuid.uuid4().hex}.{ext}" if ext else uuid.uuid4().hex
    return S.post(conv, user, Message.FILE, file=f, file_name=name, file_size=size)


@require_POST
@api
def api_upload_start(request, conv_id):
    """Before a big file / video: a one-time link to upload it straight to the private Space (with a progress bar on the
    phone), so it never has to pass the website server and its ~100 s limit. {"direct": false} = send it the normal way."""
    from django.core import signing
    from . import storage as ST
    from .housekeeping import daily_limit_error
    conv = my_conversation(request, conv_id)
    if throttled(request.user, "upload", 40, 600):
        return JsonResponse({"ok": False, "error": "Slow down a little — too many files."}, status=429)
    mem = Membership.objects.get(conversation=conv, user=request.user)
    if not (S.can(conv, mem, "send") and S.can(conv, mem, "media")):
        return JsonResponse({"ok": False, "error": "Only admins can send files here."}, status=403)
    limit = daily_limit_error(request.user, Message.FILE)
    if limit:
        return JsonResponse({"ok": False, "error": limit}, status=429)
    size = _int(request.POST.get("size")) or 0
    if not ST.s3_ready():
        return JsonResponse({"ok": True, "direct": False, "max": S.MAX_FILE})
    try:
        name, ext = S.check_name(request.POST.get("name"), size, S.MAX_BIG)
    except ValueError as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=400)
    host = request.get_host()
    origin = request.headers.get("Origin") or ""
    if not origin.split("://", 1)[-1] == host:
        origin = f"{request.scheme}://{host}"
    try:
        if not ST.ensure_cors(origin):
            return JsonResponse({"ok": True, "direct": False, "max": S.MAX_FILE})
        key = f"chat_files/{uuid.uuid4().hex}" + (f".{ext}" if ext else "")
        import mimetypes
        url, headers = ST.upload_link(key, size, mimetypes.guess_type(key)[0] or "application/octet-stream",
                                      S.file_disposition(name, ext))
    except Exception as e:
        ST.note_problem("Could not prepare a big-file upload: " + ST.explain(e))
        return JsonResponse({"ok": True, "direct": False, "max": S.MAX_FILE})
    token = signing.dumps({"c": conv.pk, "u": request.user.pk, "k": key, "n": name, "s": size}, salt="chat-upload")
    return JsonResponse({"ok": True, "direct": True, "url": url, "headers": headers, "token": token})


def _send_uploaded(conv, user, token):
    """The phone finished uploading a file straight to the Space: check what arrived, then post it."""
    from django.core import signing
    from . import storage as ST
    try:
        d = signing.loads(token, salt="chat-upload", max_age=ST.UPLOAD_SECONDS + 1800)
    except signing.BadSignature:
        raise ValueError("This upload has expired. Please send the file again.")
    if d.get("u") != user.pk or d.get("c") != conv.pk:
        raise ValueError("Upload not found.")
    key = d["k"]
    name = ST.S3_PREFIX + key
    done = Message.objects.filter(conversation=conv, file=name).first()
    if done is not None:
        return done                                   # the same upload sent twice (a retry): one message
    size = ST.object_size(key)
    if not size:
        raise ValueError("The file did not arrive. Please send it again.")
    if size != d["s"]:
        ST.delete_key(key)
        raise ValueError("The file did not arrive complete. Please send it again.")
    head = ST.read_bytes(key, "bytes=0-7")
    bad = S.zip_tail_is_app(ST.read_bytes(key, "bytes=-1048576")) if head.startswith(b"PK\x03\x04") else S._is_program(head, None)
    if bad:
        ST.delete_key(key)
        raise ValueError("For everyone's safety, program and app files cannot be sent.")
    return S.post(conv, user, Message.FILE, file=name, file_name=d["n"], file_size=size)


@require_POST
@api
def api_callback(request):
    """Request a call (topic + time + note), or cancel the open request."""
    if request.POST.get("action") == "cancel":
        return JsonResponse({"ok": SUP.cancel_call(request.user), "call": None})
    if throttled(request.user, "callback", 6, 3600):
        return JsonResponse({"ok": False, "error": "Too many requests. Please try again later."}, status=429)
    _req, made = SUP.request_call(request.user, request.POST.get("topic", "other"), request.POST.get("when", "ASAP"),
                                  request.POST.get("note", ""))
    return JsonResponse({"ok": True, "new": made, "call": SUP.call_state(request.user)})


@require_POST
@api
def api_support(request):
    """The client tapped an assistant button in their Support chat."""
    conv = S.support_conversation(request.user)
    if throttled(request.user, "support", 40, 60):
        return JsonResponse({"ok": False, "error": "Slow down a little."}, status=429)
    error = SUP.press(conv, request.user, request.POST.get("key", ""))
    if error:
        return JsonResponse({"ok": False, "error": error}, status=400)
    return JsonResponse({"ok": True, "support": SUP.state_of(conv)})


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
    link = request.build_absolute_uri(p.contact_path) if p.is_official else ""
    return render(request, "chat/profile.html", {"card": card, "stats": stats, "mine": mine, "shared": shared,
                                                 "contact_link": link})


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
def official_link(request, handle):
    """Contact link of an official account (/chat/o/<username>/), sent to clients by the company: opens the private
    chat with it (after logging in, and after making a chat profile if the client has none yet)."""
    p = get_object_or_404(ChatProfile.objects.select_related("user"), handle=handle.lower(), is_official=True)
    if p.user_id == request.user.pk or not p.user.is_active or not S.is_client(p.user):
        return redirect("chat_inbox")
    return redirect("chat_room", S.direct_conversation(request.user, p.user).pk)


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
        description = " ".join((request.POST.get("description") or "").split())[:255]
        members = _users_from_handles(me, request.POST.getlist("members"))
        if len(title) < 2:
            error = "Give your group a name (at least 2 characters)."
        elif not members:
            error = "Pick at least one person to add."
        elif throttled(me, "group", 10, 3600):
            error = "You created many groups just now. Please try again later."
        else:
            photo = None
            if request.FILES.get("photo"):
                try:
                    photo = _clean_image(request.FILES["photo"])
                except Exception:
                    photo = None
            conv = S.create_group(me, title, members, description, photo)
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


def _member_cards(conv, viewer):
    out = []
    order = {Membership.OWNER: 0, Membership.ADMIN: 1, Membership.MEMBER: 2}
    mems = sorted(conv.memberships.select_related("user__chat_profile"), key=lambda m: (order.get(m.role, 3), m.joined_at))
    for m in mems:
        p = S.person(m.user, viewer)
        if p:
            p.update(role=m.role, me=m.user_id == viewer.pk, admin=m.is_admin, restricted=m.restricted and not m.is_admin)
            out.append(p)
    return out


def _following_for_picker(user):
    following = [S.person(f.following, user) for f in Follow.objects.filter(follower=user)
                 .select_related("following__chat_profile").order_by("-id")[:200]]
    return [{k: v for k, v in p.items() if k != "last_seen"} for p in following if p]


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
    members = _member_cards(conv, request.user)
    can_add = S.can(conv, mine, "add")
    return render(request, "chat/group_info.html", {"active_conv": conv.pk,
        "conv": conv, "mine": mine, "members": members, "head": S.header_of(conv, request.user), "max": S.MAX_GROUP,
        "can_add": can_add, "can_info": S.can(conv, mine, "info"), "is_admin": mine.is_admin,
        "is_owner": mine.role == Membership.OWNER, "pinned": S.pinned_of(conv, request.user),
        "invite_url": request.build_absolute_uri(reverse("chat_join", args=[conv.invite_token])) if conv.invite_token and mine.is_admin else "",
        "requests": conv.join_requests.count() if mine.is_admin else 0,
        "following": _following_for_picker(request.user) if can_add else [],
        "member_handles": ",".join(p["handle"] for p in members), "room_left": max(S.MAX_GROUP - len(members), 0),
    })


@require_POST
@client_page
def group_action(request, conv_id):
    """Member actions from the group info page: leave, mute, add, remove, make / remove admin, restrict."""
    conv = my_conversation(request, conv_id)
    if conv.kind != Conversation.GROUP:
        return redirect("chat_room", conv.pk)
    me = request.user
    mine = Membership.objects.get(conversation=conv, user=me)
    action = request.POST.get("action")
    xhr = request.headers.get("x-requested-with") == "XMLHttpRequest"     # from the message menu inside the chat
    back = JsonResponse({"ok": True}) if xhr else redirect("chat_group_info", conv.pk)

    def refuse(text):
        return JsonResponse({"ok": False, "error": text}, status=403) if xhr else HttpResponseForbidden(text)
    if action == "leave":
        S.leave_group(conv, mine)
        return redirect("chat_inbox")
    if action == "mute":
        mine.muted = not mine.muted
        mine.save(update_fields=["muted"])
        return back
    if action == "add":
        if not S.can(conv, mine, "add"):
            return refuse("Only admins can add members to this group.")
        room_left = S.MAX_GROUP - conv.memberships.count()
        for u in _users_from_handles(me, request.POST.getlist("members"))[:max(room_left, 0)]:
            S.add_member(conv, u, by=me)
        return back
    target = conv.memberships.filter(user_id=request.POST.get("user")).exclude(user=me).select_related("user__chat_profile").first()
    if target is None:
        return JsonResponse({"ok": False, "error": "This person is no longer in the group."}, status=400) if xhr else back
    if action == "remove":
        # admins remove members; only the owner removes admins; nobody removes the owner
        if not mine.is_admin or target.role == Membership.OWNER or (target.role == Membership.ADMIN and mine.role != Membership.OWNER):
            return refuse("You can't remove this member.")
        target.delete()
        S.post(conv, None, Message.SYSTEM, f"{S.name_of(me)} removed {S.name_of(target.user)}")
    elif action in ("restrict", "unrestrict"):
        # like Telegram "Restrict user": admins make a plain member read-only (admins and the owner cannot be restricted)
        if not mine.is_admin or target.role != Membership.MEMBER:
            return refuse("You can't restrict this member.")
        target.restricted = action == "restrict"
        target.save(update_fields=["restricted"])
    elif action in ("promote", "demote"):
        if mine.role != Membership.OWNER:
            return refuse("Only the group owner can change admins.")
        target.role = Membership.ADMIN if action == "promote" else Membership.MEMBER
        if action == "promote":
            target.restricted = False
        target.save(update_fields=["role", "restricted"])
        S.post(conv, None, Message.SYSTEM, f"{S.name_of(target.user)} is {'now an admin' if action == 'promote' else 'no longer an admin'}")
    S.bump(conv.pk)                        # open chats pick up the new roles at once
    return back


@client_page
def group_settings(request, conv_id):
    """Edit group (Telegram "Edit"): info for admins (or members when allowed); permissions, slow mode,
    invite link, join requests and delete for admins / the owner."""
    conv = my_conversation(request, conv_id)
    if conv.kind != Conversation.GROUP:
        return redirect("chat_room", conv.pk)
    mine = Membership.objects.get(conversation=conv, user=request.user)
    if not S.can(conv, mine, "info"):
        return redirect("chat_group_info", conv.pk)
    error = ""
    if request.method == "POST":
        action = request.POST.get("action")
        name = S.name_of(request.user)
        if action == "info":
            title = " ".join((request.POST.get("title") or "").split())[:40]
            desc = " ".join((request.POST.get("description") or "").split())[:255]
            if len(title) < 2:
                error = "The group name needs at least 2 characters."
            else:
                changed = []
                if title != conv.title:
                    conv.title = title
                    changed.append("title")
                    S.post(conv, None, Message.SYSTEM, f"{name} renamed the group to “{title}”")
                if desc != conv.description:
                    conv.description = desc
                    changed.append("description")
                if request.FILES.get("photo"):
                    try:
                        conv.photo = _clean_image(request.FILES["photo"])
                        changed.append("photo")
                        S.post(conv, None, Message.SYSTEM, f"{name} changed the group photo")
                    except Exception:
                        error = "Could not use that photo. Please try another one."
                elif request.POST.get("remove_photo") == "1" and conv.photo:
                    conv.photo = None
                    changed.append("photo")
                    S.post(conv, None, Message.SYSTEM, f"{name} removed the group photo")
                if changed:
                    conv.save(update_fields=changed)
        elif not mine.is_admin:
            return HttpResponseForbidden("Only admins can change these settings.")
        elif action == "perms":
            for key, field in S.PERMS.items():
                setattr(conv, field, request.POST.get(key) == "1")
            slow = int(request.POST.get("slow_mode") or 0)
            conv.slow_mode = slow if slow in S.SLOW_MODES else 0
            conv.save(update_fields=list(S.PERMS.values()) + ["slow_mode"])
        elif action == "invite_new":
            S.new_invite(conv)
        elif action == "invite_off":
            conv.invite_token = None
            conv.save(update_fields=["invite_token"])
        elif action == "approval":
            conv.invite_approval = request.POST.get("on") == "1"
            conv.save(update_fields=["invite_approval"])
        elif action in ("approve", "decline"):
            jr = conv.join_requests.filter(pk=request.POST.get("req")).select_related("user").first()
            if jr:
                if action == "approve" and conv.memberships.count() < S.MAX_GROUP:
                    S.add_member(conv, jr.user, by=request.user)
                jr.delete()
        elif action == "delete":
            if mine.role != Membership.OWNER:
                return HttpResponseForbidden("Only the group owner can delete the group.")
            conv.delete()
            return redirect("chat_inbox")
        if not error:
            return redirect(f"{reverse('chat_group_settings', args=[conv.pk])}#{request.POST.get('anchor', '')}")
    reqs = [{"id": jr.pk, **(S.person(jr.user, request.user) or {}), "at": jr.created_at}
            for jr in conv.join_requests.select_related("user__chat_profile").order_by("created_at")] if mine.is_admin else []
    return render(request, "chat/group_settings.html", {"active_conv": conv.pk,
        "conv": conv, "mine": mine, "head": S.header_of(conv, request.user), "error": error, "is_admin": mine.is_admin,
        "is_owner": mine.role == Membership.OWNER, "requests": reqs, "slow_modes": [(s, S.slow_label(s)) for s in S.SLOW_MODES],
        "perm_rows": [("send", "Send messages", conv.perm_send), ("media", "Send photos, files, voice and stickers", conv.perm_media),
                      ("add", "Add members", conv.perm_add), ("pin", "Pin messages", conv.perm_pin),
                      ("info", "Change group name, photo and description", conv.perm_info)],
        "invite_url": request.build_absolute_uri(reverse("chat_join", args=[conv.invite_token])) if conv.invite_token else "",
    })


@client_page
def join(request, token):
    """Invite link: preview the group, then join (or ask to join when approval is on)."""
    conv = Conversation.objects.filter(invite_token=token, kind=Conversation.GROUP).first()
    if conv is None:
        return render(request, "chat/join.html", {"gone": True}, status=404)
    member = Membership.objects.filter(conversation=conv, user=request.user).exists()
    if member:
        return redirect("chat_room", conv.pk)
    state = "requested" if conv.join_requests.filter(user=request.user).exists() else ""
    if request.method == "POST":
        if throttled(request.user, "join", 20, 3600):
            return HttpResponseForbidden("Too many tries. Please try again later.")
        state = S.join_by_link(conv, request.user)
        if state == "joined":
            return redirect("chat_room", conv.pk)
    return render(request, "chat/join.html", {"conv": conv, "head": S.header_of(conv, request.user), "state": state,
                                              "max": S.MAX_GROUP})


@require_POST
@api
def api_pin(request, conv_id):
    conv = my_conversation(request, conv_id)
    mine = Membership.objects.get(conversation=conv, user=request.user)
    if not S.can(conv, mine, "pin"):
        return JsonResponse({"ok": False, "error": "Only admins can pin messages here."}, status=403)
    mid = request.POST.get("message")
    msg = (conv.messages.filter(pk=_int(mid)).exclude(kind__in=(Message.SYSTEM, Message.CALL, Message.DELETED)).first()
           if mid else None)
    if mid and msg is None:
        return JsonResponse({"ok": False, "error": "That message cannot be pinned."}, status=400)
    S.pin(conv, msg, request.user)
    return JsonResponse({"ok": True, "pinned": S.pinned_of(conv, request.user)})


# ── voice calls (one to one) ───────────────────────────────────────────────
@client_page
def call_start_page(request, conv_id):
    conv = my_conversation(request, conv_id)
    if conv.kind != Conversation.DIRECT:       # Support: clients request a call instead (owner's rule)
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
    if conv.kind == Conversation.SUPPORT:
        return JsonResponse({"ok": False, "error": "Please request a call: our team will call you."}, status=400)
    if conv.kind != Conversation.DIRECT:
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
    push_notify.later(push_notify.call_alert, call.pk)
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


# ── chat folders (Telegram) ───────────────────────────────────────────────
@client_page
def folders(request):
    """Chat folders: list, reorder (↑ ↓), suggestions."""
    from .models import ChatFolder
    if request.method == "POST":
        f = ChatFolder.objects.filter(user=request.user, pk=_int(request.POST.get("folder"))).first()
        act = request.POST.get("action")
        if act == "suggest" and ChatFolder.objects.filter(user=request.user).count() < ChatFolder.MAX_PER_USER:
            ChatFolder.objects.create(user=request.user, name="Personal", icon="👤", with_private=True,
                                      position=ChatFolder.objects.filter(user=request.user).count())
        elif f and act in ("up", "down"):
            S.folder_move(request.user, f, -1 if act == "up" else 1)
        elif f and act == "delete":
            f.delete()
        return redirect("chat_folders")
    rows = S.folders_of(request.user)
    for r in rows:
        r["summary"] = S.folder_summary(r)
    has_personal = any(r["priv"] and not r["grp"] and not r["sup"] for r in rows)
    return render(request, "chat/folders.html", {"folders": rows, "max": ChatFolder.MAX_PER_USER,
                                                 "suggest": not has_personal and len(rows) < ChatFolder.MAX_PER_USER})


@client_page
def folder_edit(request, folder_id=None):
    """New folder / edit folder: icon, name, chat kinds, chosen chats, hide muted / read."""
    from .models import ChatFolder
    f = get_object_or_404(ChatFolder, pk=folder_id, user=request.user) if folder_id else None
    if f is None and ChatFolder.objects.filter(user=request.user).count() >= ChatFolder.MAX_PER_USER:
        return redirect("chat_folders")
    rows = S.inbox(request.user)
    mine = {r["id"] for r in rows}
    error = ""
    if request.method == "POST":
        name = " ".join((request.POST.get("name") or "").split())[:20]
        icon = request.POST.get("icon") or "📁"
        if icon not in S.FOLDER_ICONS:
            icon = "📁"
        kinds = {k: request.POST.get(k) == "1" for k in ("with_private", "with_groups", "with_support", "skip_muted", "skip_read")}
        picked = [i for i in (_int(x) for x in request.POST.getlist("chat")) if i in mine][:ChatFolder.MAX_CHATS]
        if not name:
            error = "Please give the folder a name."
        elif not (picked or kinds["with_private"] or kinds["with_groups"] or kinds["with_support"]):
            error = "Add at least one chat or one kind of chat."
        else:
            if f is None:
                f = ChatFolder(user=request.user, position=ChatFolder.objects.filter(user=request.user).count())
            f.name, f.icon = name, icon
            for k, v in kinds.items():
                setattr(f, k, v)
            f.save()
            f.chats.set(Conversation.objects.filter(pk__in=picked))
            nxt = request.POST.get("next") or ""
            return redirect(nxt if nxt.startswith("/chat/") and not nxt.startswith("//") else reverse("chat_folders"))
        chosen = set(picked)
        values = {"name": name, "icon": icon, **kinds}
    else:
        add = _int(request.GET.get("add"))
        chosen = set(f.chats.values_list("pk", flat=True)) if f else ({add} if add in mine else set())
        values = {"name": f.name if f else "", "icon": f.icon if f else "📁",
                  **{k: getattr(f, k) if f else False for k in ("with_private", "with_groups", "with_support", "skip_muted", "skip_read")}}
    for r in rows:
        r["on"] = r["id"] in chosen
    rows.sort(key=lambda r: not r["on"])                     # chosen chats first
    return render(request, "chat/folder_edit.html", {"f": f, "v": values, "rows": rows, "icons": S.FOLDER_ICONS,
                                                     "error": error, "next": request.GET.get("next", "")})


@require_POST
@api
def api_folders(request):
    """From the chat list: put a chat in a folder / take it out, delete a folder. Answers with all folders."""
    from .models import ChatFolder
    f = ChatFolder.objects.filter(user=request.user, pk=_int(request.POST.get("folder"))).first()
    if f is None:
        return JsonResponse({"ok": False, "error": "Folder not found."}, status=404)
    act = request.POST.get("action")
    if act == "toggle":
        conv = Conversation.objects.filter(pk=_int(request.POST.get("conv"))).first()
        if conv is None:
            return JsonResponse({"ok": False, "error": "Chat not found."}, status=404)
        on, err = S.folder_toggle(request.user, f, conv)
        if err:
            return JsonResponse({"ok": False, "error": err}, status=400)
        return JsonResponse({"ok": True, "on": on, "folders": S.folders_of(request.user)})
    if act == "delete":
        f.delete()
        return JsonResponse({"ok": True, "folders": S.folders_of(request.user)})
    return JsonResponse({"ok": False, "error": "Unknown action."}, status=400)
