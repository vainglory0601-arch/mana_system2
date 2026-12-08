from django import template
from django.utils.html import format_html

from chat.icons import ICONS

register = template.Library()


@register.simple_tag
def icon(name, cls=""):
    """Inline Font Awesome SVG: {% icon "phone" %} (see chat/icons.py)."""
    vb, d = ICONS[name]
    return format_html('<svg class="{}" viewBox="{}" aria-hidden="true" focusable="false"><path d="{}"/></svg>', cls, vb, d)


@register.filter
def chat_when(dt):
    """13:25 today, "Yesterday", weekday within a week, else "Nov 3"."""
    from django.utils import timezone
    if not dt:
        return ""
    local = timezone.localtime(dt)
    today = timezone.localdate()
    days = (today - local.date()).days
    if days <= 0:
        return local.strftime("%H:%M")
    if days == 1:
        return "Yesterday"
    if days < 7:
        return local.strftime("%a")
    return f"{local:%b} {local.day}"      # "%-d" does not work on Windows


@register.inclusion_tag("chat/_side.html", takes_context=True)
def chat_side(context):
    """Desktop chat list on the left of every chat page (Telegram-style two columns).
    The rows are only built on the server when this browser is wide (cookie ch_wide=1, set by the page);
    phones never pay for it, and a wide browser without the cookie fills the list right after loading."""
    from chat import services as S
    request = context.get("request")
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated or not S.is_client(user) or S.profile_of(user) is None:
        return {"show": False}
    wide = request.COOKIES.get("ch_wide") == "1"
    return {"show": True, "request": request, "rows": S.inbox(user) if wide else None, "folders": chat_folders(context),
            "me": S.person(user, user), "active": context.get("active_conv"), "csrf_token": context.get("csrf_token")}


@register.simple_tag(takes_context=True)
def chat_folders(context):
    """The signed-in client's chat folders (Telegram), worked out once per page."""
    from chat import services as S
    request = context.get("request")
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated or not S.is_client(user):
        return []
    if not hasattr(request, "_ch_folders"):
        request._ch_folders = S.folders_of(user)
    return request._ch_folders
