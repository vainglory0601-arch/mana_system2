from django.contrib import admin

from .models import PushSubscription


@admin.register(PushSubscription)
class PushSubscriptionAdmin(admin.ModelAdmin):
    """Phones that allowed notifications (read only; a client turns them off on their Profile page)."""
    list_display = ("user", "device", "created_at", "last_ok")
    search_fields = ("user__phone",)
    readonly_fields = ("user", "device", "created_at", "last_ok", "fail_count")
    exclude = ("endpoint", "p256dh", "auth", "host", "user_agent")

    @admin.display(description="Phone / browser")
    def device(self, obj):
        ua = obj.user_agent
        os_ = "iPhone" if "iPhone" in ua else "iPad" if "iPad" in ua else "Android" if "Android" in ua else \
            "Windows" if "Windows" in ua else "Mac" if "Mac OS" in ua else "Other"
        br = "Edge" if "Edg/" in ua else "Samsung" if "SamsungBrowser" in ua else "Chrome" if "Chrome" in ua else \
            "Firefox" if "Firefox" in ua else "Safari" if "Safari" in ua else ""
        return f"{os_} · {br}".strip(" ·")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
