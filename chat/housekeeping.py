"""Keeping chat storage small and cheap (owner's rules, Dec 2026):

- Photos, voice messages and files are **kept forever** by default (owner: clients scroll back like on Telegram).
  The Boss can pick a keep time on the Storage page, separately for client chats and Support chats; older media is
  then removed (the text stays; the bubble says "Photo no longer available"). A file shared by a newer copy is kept.
- When messages are deleted for good (a group deleted, a chat with nobody left), their files go too.
- Per person per day: at most 50 photos + voice messages and 20 documents.
The clean-up runs by itself at most every 30 minutes, started by the pages' background checks; the Boss can also run
it from the Storage page or with `python manage.py chat_cleanup`.
"""
from datetime import timedelta

from django.db.models import Count, F, Q, Sum
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone

from .models import ChatProfile, Conversation, Housekeeping, Message

EVERY = timedelta(minutes=30)
DAILY_MEDIA, DAILY_FILES = 50, 20
MEDIA_KINDS = (Message.IMAGE, Message.AUDIO, Message.FILE)
PHOTO_GUESS = 150 * 1024   # photos saved before sizes were recorded
WARN_DAYS = 7              # the client is told this many days before an away-too-long chat account is deleted


def state():
    row, _ = Housekeeping.objects.get_or_create(pk=1)
    return row


def expire_old_media(limit=300):
    """Remove the files of old messages (keep the text). Returns how many messages were cleaned."""
    from . import services as S
    now = timezone.now()
    row = state()
    old = Q(pk__in=[])
    if row.support_days:
        old |= Q(conversation__kind=Conversation.SUPPORT, created_at__lt=now - timedelta(days=row.support_days))
    if row.client_days:
        old |= ~Q(conversation__kind=Conversation.SUPPORT) & Q(created_at__lt=now - timedelta(days=row.client_days))
    if not (row.support_days or row.client_days):
        return 0                        # keep forever
    rows = list(Message.objects.filter(old, media_expired=False, kind__in=MEDIA_KINDS).order_by("id")[:limit])
    convs = set()
    for m in rows:
        files = [m.image, m.thumb, m.file]
        Message.objects.filter(pk=m.pk).update(image=None, thumb=None, file=None, media_expired=True, changed_at=now)
        for f in files:
            S._drop_file(f)
        convs.add(m.conversation_id)
    for cid in convs:
        S.bump(cid)
    return len(rows)


def drop_empty_chats():
    """Chats nobody is in any more (every member's account deleted): delete them, their files go with them."""
    gone = Conversation.objects.annotate(n=Count("memberships")).filter(n=0)
    count = gone.count()
    for c in gone[:50]:
        c.delete()
    return count


def away_label(days):
    return dict(Housekeeping.INACTIVE_CHOICES).get(days, f"{days} days")


def _away_since(cut):
    """Chat accounts of clients not seen on the site since `cut` (chat pages, any client page's background check, or login)."""
    return (ChatProfile.objects.filter(user__is_staff=False, user__is_superuser=False, is_official=False)   # official: never
            .filter(Q(last_seen__lt=cut) | Q(last_seen__isnull=True, created_at__lt=cut))
            .filter(Q(user__last_login__isnull=True) | Q(user__last_login__lt=cut)))


def delete_away_accounts(limit=50):
    """Like Telegram: a client away for the Boss's chosen time (owner: 3 months) loses the chat account; a message in their
    Support chat warns them WARN_DAYS before. Coming back online clears the warning. Returns (warned, deleted)."""
    from . import services as S
    from . import support as SUP
    days = state().inactive_days
    if not days:
        return 0, 0
    now = timezone.now()
    # a warning older than the client's last visit no longer counts (they came back, then went away again)
    (ChatProfile.objects.filter(delete_warned_at__isnull=False)
     .filter(Q(last_seen__gt=F("delete_warned_at")) | Q(user__last_login__gt=F("delete_warned_at")))
     .update(delete_warned_at=None))
    warned = 0
    for p in _away_since(now - timedelta(days=days - WARN_DAYS)).filter(delete_warned_at__isnull=True).select_related("user")[:limit]:
        day = timezone.localtime(now + timedelta(days=WARN_DAYS))
        on = f"{day:%B} {day.day}"
        first = (p.display_name or "").split(" ")[0] or "there"
        conv = S.support_conversation(p.user)
        SUP._bot(conv, f"Hi {first}! You haven't been online for {away_label(days)}. To keep the chat tidy, your chat account "
                       f"(your chat name, @{p.handle}, chat photo, and your private and group chats) will be deleted on {on}.\n"
                       f"Your loan account, your money and this Support chat are NOT affected.\n"
                       f"To keep your chat account, just open the app before then.")
        ChatProfile.objects.filter(pk=p.pk).update(delete_warned_at=now)
        warned += 1
    deleted = 0
    for p in (_away_since(now - timedelta(days=days)).filter(delete_warned_at__lte=now - timedelta(days=WARN_DAYS))
              .select_related("user")[:limit]):
        if S.delete_chat_account(p.user, note=f"Chat account deleted after {away_label(days)} away. Loan account not affected."):
            deleted += 1
    if deleted:
        Housekeeping.objects.filter(pk=1).update(accounts_deleted=F("accounts_deleted") + deleted)
    return warned, deleted


def run(limit=300):
    from . import services as S
    n = expire_old_media(limit)
    delete_away_accounts()
    drop_empty_chats()
    S.purge_old_scans()
    Housekeeping.objects.filter(pk=1).update(last_run=timezone.now())
    if n:
        row = state()
        Housekeeping.objects.filter(pk=1).update(expired_total=row.expired_total + n)
    return n


def maybe_run():
    """Called by background checks: runs the clean-up when it is due; only one server process wins the turn."""
    now = timezone.now()
    row = state()
    if row.last_run and now - row.last_run < EVERY:
        return
    claimed = Housekeeping.objects.filter(pk=1).filter(Q(last_run__isnull=True) | Q(last_run__lt=now - EVERY)).update(last_run=now)
    if claimed:
        try:
            run(limit=200)
        except Exception:
            pass                        # never break a page because of the clean-up


@receiver(post_delete, sender=Message)
def _files_follow_the_message(sender, instance, **kwargs):
    """A message deleted for good (group deleted, account deleted…) takes its photo / file with it,
    unless a copy elsewhere still uses it."""
    from . import services as S
    for f in (instance.image, instance.thumb, instance.file):
        try:
            S._drop_file(f)
        except Exception:
            pass


def daily_limit_error(user, kind):
    """None, or why this person cannot send another photo / voice message / document today."""
    start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    qs = Message.objects.filter(sender=user, from_staff=False, created_at__gte=start)
    if kind == Message.FILE:
        if qs.filter(kind=Message.FILE).count() >= DAILY_FILES:
            return f"You can send up to {DAILY_FILES} documents a day. Please try again tomorrow."
    elif kind in (Message.IMAGE, Message.AUDIO):
        if qs.filter(kind__in=(Message.IMAGE, Message.AUDIO)).count() >= DAILY_MEDIA:
            return f"You can send up to {DAILY_MEDIA} photos and voice messages a day. Please try again tomorrow."
    return None


def usage():
    """Numbers for the Boss's Storage page."""
    month = timezone.localtime().replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    def kind_stats(kind, qs):
        live = qs.filter(kind=kind, media_expired=False)
        if kind == Message.IMAGE:
            known = live.filter(image_size__gt=0).aggregate(n=Count("id"), b=Sum("image_size"))
            unknown = live.filter(image_size=0).exclude(image="").exclude(image__isnull=True).count()
            return (known["n"] or 0) + unknown, (known["b"] or 0) + unknown * PHOTO_GUESS
        agg = live.exclude(file="").exclude(file__isnull=True).aggregate(n=Count("id"), b=Sum("file_size"))
        return agg["n"] or 0, agg["b"] or 0

    out = {}
    for label, qs in (("total", Message.objects.all()), ("month", Message.objects.filter(created_at__gte=month))):
        photos, voice, files = (kind_stats(k, qs) for k in (Message.IMAGE, Message.AUDIO, Message.FILE))
        msgs = qs.exclude(kind=Message.DELETED).count()
        out[label] = {"messages": msgs, "photos": photos, "voice": voice, "files": files,
                      "media_bytes": photos[1] + voice[1] + files[1]}
    out["expired"] = Message.objects.filter(media_expired=True).count()
    out["db_bytes"] = database_bytes()
    return out


def database_bytes():
    from django.db import connection
    try:
        with connection.cursor() as cur:
            if connection.vendor == "postgresql":
                cur.execute("SELECT pg_database_size(current_database())")
                return cur.fetchone()[0]
            if connection.vendor == "sqlite":
                import os
                return os.path.getsize(connection.settings_dict["NAME"])
    except Exception:
        return None
    return None
