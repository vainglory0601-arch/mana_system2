from django.contrib import admin
from django.urls import path, include
from django.shortcuts import redirect
from django.conf import settings
from django.conf.urls.static import static

from accounts.device_api import device_action, loan_check

def home(request):
    if not request.user.is_authenticated:
        return redirect("choose")
    return redirect("/dashboard/")

urlpatterns = [
    path("admin/", admin.site.urls),           # ✅ admin here only
    path("device-action/", device_action, name="device_action"),  # bot-driven device approvals
    path("bot/loancheck/", loan_check, name="bot_loan_check"),     # /loancheck in the owner's bot
    path("", home, name="home"),
    path("", include("push.urls")),            # phone notifications: /sw.js, /manifest.webmanifest, /push/api/…
    path("", include("chat.urls")),            # client chat + staff support inbox
    path("", include("accounts.urls")),        # your main app
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)