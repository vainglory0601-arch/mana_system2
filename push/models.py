from django.conf import settings
from django.db import models


class PushKeys(models.Model):
    """The site's VAPID key pair (one row, made automatically the first time it is needed).
    Browsers tie every subscription to the public key: never change it, or every phone has to turn alerts on again.
    VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY in the environment override this row."""
    public_key = models.CharField(max_length=200)
    private_key = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = verbose_name_plural = "Push keys"


class PushSubscription(models.Model):
    """One phone / browser that allowed notifications for a client."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="push_subscriptions")
    endpoint = models.CharField(max_length=1000, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=64)
    host = models.CharField(max_length=200, blank=True, default="")          # the site address it was made on (VAPID "sub")
    user_agent = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    last_ok = models.DateTimeField(null=True, blank=True)
    fail_count = models.PositiveSmallIntegerField(default=0)

    def __str__(self):
        return f"{self.user} · {self.endpoint[:40]}…"
