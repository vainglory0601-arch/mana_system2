"""Loan / withdrawal status changes and new staff notices → phone notification (whichever page or admin changed them)."""
from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_out
from django.db.models.signals import post_save, pre_save

from . import notify

NOTICE_FIELDS = ("notification_message", "success_message", "notification_is_read", "success_is_read")
NOTICES = (("notification_message", "notification_is_read"), ("success_message", "success_is_read"))


def _old(sender, instance, fields, update_fields):
    if not instance.pk or (update_fields is not None and not set(update_fields) & set(fields)):
        return None
    return sender.objects.filter(pk=instance.pk).values(*fields).first()


def loan_before(sender, instance, raw=False, update_fields=None, **kw):
    instance._push_old = None if raw else _old(sender, instance, ("status",), update_fields)


def loan_after(sender, instance, created, raw=False, **kw):
    old = getattr(instance, "_push_old", None)
    new = instance.status
    if raw or created or old is None or old["status"] == new or new not in notify.LOAN_TEXT:
        return
    notify.later(notify.loan_alert, instance.user_id, new)


def wd_before(sender, instance, raw=False, update_fields=None, **kw):
    instance._push_old = None if raw else _old(sender, instance, ("status",), update_fields)


def wd_after(sender, instance, created, raw=False, **kw):
    old = getattr(instance, "_push_old", None)
    new = instance.status
    if raw or created or old is None or old["status"] == new or new not in notify.WITHDRAW_TEXT:
        return
    notify.later(notify.withdraw_alert, instance.user_id, instance.pk, new)


def user_before(sender, instance, raw=False, update_fields=None, **kw):
    instance._push_old = None if raw else _old(sender, instance, NOTICE_FIELDS, update_fields)


def user_after(sender, instance, created, raw=False, **kw):
    old = getattr(instance, "_push_old", None)
    if raw or created or old is None:
        return
    for f, read in NOTICES:
        val = (getattr(instance, f) or "").strip()
        resent = old[read] and not getattr(instance, read)          # staff marked it unread again
        if val and (val != (old[f] or "").strip() or resent):
            notify.later(notify.notice_alert, instance.pk)
            return


def forget_device(sender, request=None, user=None, **kw):
    """Log out: this phone stops getting the account's alerts (phones are shared)."""
    from .models import PushSubscription
    pk = request.session.get("push_ep") if request is not None and hasattr(request, "session") else None
    if pk and user is not None:
        PushSubscription.objects.filter(pk=pk, user=user).delete()


def connect():
    from accounts.models import LoanApplication, WithdrawalRequest
    User = get_user_model()
    pre_save.connect(loan_before, sender=LoanApplication, dispatch_uid="push_loan_before")
    post_save.connect(loan_after, sender=LoanApplication, dispatch_uid="push_loan_after")
    pre_save.connect(wd_before, sender=WithdrawalRequest, dispatch_uid="push_wd_before")
    post_save.connect(wd_after, sender=WithdrawalRequest, dispatch_uid="push_wd_after")
    pre_save.connect(user_before, sender=User, dispatch_uid="push_user_before")
    post_save.connect(user_after, sender=User, dispatch_uid="push_user_after")
    user_logged_out.connect(forget_device, dispatch_uid="push_forget_device")
