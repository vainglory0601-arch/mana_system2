import json

from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import HttpResponse, JsonResponse
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET, require_POST, require_safe

from chat.services import is_client

from . import notify, webpush
from .models import PushSubscription

MAX_DEVICES = 10


def _client_only(view):
    def wrap(request, *a, **kw):
        if not is_client(request.user):
            return JsonResponse({"ok": False, "error": "Not available for this account."}, status=403)
        return view(request, *a, **kw)
    wrap.__name__ = view.__name__
    return login_required(wrap)


@require_GET
@_client_only
def api_key(request):
    return JsonResponse({"ok": True, "key": webpush.public_key()})


def _body(request):
    try:
        return json.loads(request.body.decode() or "{}")
    except (ValueError, UnicodeDecodeError):
        return {}


@require_POST
@_client_only
def api_subscribe(request):
    d = _body(request)
    ep = str(d.get("endpoint") or "")
    keys = d.get("keys") or {}
    p256dh, auth = str(keys.get("p256dh") or ""), str(keys.get("auth") or "")
    if not webpush.endpoint_ok(ep) or len(ep) > 1000:
        return JsonResponse({"ok": False, "error": "This browser's push service is not supported."}, status=400)
    try:
        if len(webpush.unb64u(p256dh)) != 65 or len(webpush.unb64u(auth)) != 16:
            raise ValueError
    except (ValueError, TypeError):
        return JsonResponse({"ok": False, "error": "Bad subscription."}, status=400)
    sub, _ = PushSubscription.objects.update_or_create(endpoint=ep, defaults={
        "user": request.user, "p256dh": p256dh, "auth": auth, "host": request.get_host().split(":")[0][:200],
        "user_agent": request.META.get("HTTP_USER_AGENT", "")[:255], "fail_count": 0})
    old = list(PushSubscription.objects.filter(user=request.user).order_by("-created_at").values_list("pk", flat=True)[MAX_DEVICES:])
    if old:
        PushSubscription.objects.filter(pk__in=old).delete()
    request.session["push_ep"] = sub.pk
    return JsonResponse({"ok": True})


@require_POST
@login_required
def api_unsubscribe(request):
    ep = str(_body(request).get("endpoint") or "")
    PushSubscription.objects.filter(user=request.user, endpoint=ep).delete()
    request.session.pop("push_ep", None)
    return JsonResponse({"ok": True})


@require_POST
@_client_only
def api_test(request):
    ep = str(_body(request).get("endpoint") or "")
    sub = PushSubscription.objects.filter(user=request.user, endpoint=ep).first()
    if sub is None:
        return JsonResponse({"ok": False, "error": "Notifications are not on for this phone yet."}, status=400)
    key = f"push_test:{request.user.pk}"
    if cache.get(key):
        return JsonResponse({"ok": False, "error": "Please wait a moment before sending another test."}, status=429)
    cache.set(key, 1, 20)
    code = notify.test_alert(sub.pk)
    if 200 <= code < 300:
        return JsonResponse({"ok": True})
    return JsonResponse({"ok": False, "error": "The test could not be sent. Please turn notifications off and on again."}, status=502)


@require_safe
@cache_control(no_cache=True)
def service_worker(request):
    js = render_to_string("push/sw.js", {"icon": static("img/brand-icon-192.png")})
    r = HttpResponse(js, content_type="application/javascript; charset=utf-8")
    r["Service-Worker-Allowed"] = "/"
    return r


@require_safe
@cache_control(max_age=3600)
def manifest(request):
    from accounts.models import CompanyInfo
    try:
        info = CompanyInfo.objects.first()
        name = (getattr(info, "company_name", "") or "").strip() or "Loan Portal"
    except Exception:
        name = "Loan Portal"
    data = {
        "id": "/", "name": name, "short_name": name if len(name) <= 12 else name.split()[0][:12], "start_url": "/?source=homescreen", "scope": "/",
        "display": "standalone", "orientation": "portrait", "background_color": "#061A4F", "theme_color": "#0A2470",
        "icons": [
            {"src": static("img/brand-icon-192.png"), "sizes": "192x192", "type": "image/png"},
            {"src": static("img/brand-icon-512.png"), "sizes": "512x512", "type": "image/png"},
            {"src": static("img/brand-icon-maskable-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    return HttpResponse(json.dumps(data), content_type="application/manifest+json")
