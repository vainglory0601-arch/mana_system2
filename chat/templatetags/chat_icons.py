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
