"""Create (or reset) a staff login for testing on your own computer.

    python manage.py make_test_staff
    python manage.py make_test_staff --phone 09990000001 --password mypass123

Only runs with DEBUG=True (never on the live site). Safe to run again: it resets
the password and the device lock, so the account always works locally.
"""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Create or reset a staff account for local testing (DEBUG only)."

    def add_arguments(self, parser):
        parser.add_argument("--phone", default="09990000000")
        parser.add_argument("--password", default="staff1234")
        parser.add_argument("--boss", action="store_true", help="make it a Boss (superuser) account, e.g. to edit the assistant")
        parser.add_argument("--basic", action="store_true",
                            help="no Support desk / Verifications / Storage permission (to see the 'no permission' page)")

    def handle(self, *args, phone, password, boss=False, basic=False, **opts):
        if not settings.DEBUG:
            raise CommandError("make_test_staff only runs with DEBUG=True (local testing).")
        phone = phone.strip()
        if len(password) < 6:
            raise CommandError("Use a password of at least 6 characters.")
        User = get_user_model()
        user, made = User.objects.get_or_create(phone=phone)
        if not made and not boss and (user.is_superuser or user.is_control) and not user.is_staff:
            raise CommandError(f"{phone} is already an owner/control account; pick another --phone.")
        if boss:
            user.is_superuser = True
        user.is_staff = True
        user.is_active = True
        user.set_password(password)
        # forget any remembered/pending device so this browser is let in
        user.allowed_device = ""
        user.pending_device = ""
        user.save()
        from django.contrib.auth.models import Permission
        perms = Permission.objects.filter(content_type__app_label="chat", codename__in=("use_support_desk", "review_verifications", "manage_storage"))
        if basic:
            user.user_permissions.remove(*perms)
        else:
            user.user_permissions.add(*perms)
        self.stdout.write(self.style.SUCCESS(
            f"{'Created' if made else 'Reset'} {'Boss' if boss else 'staff'} account\n"
            f"  Login page: http://127.0.0.1:8000/staff/login/\n"
            f"  Phone:      {phone}\n"
            f"  Password:   {password}\n"
            f"  Support desk + Verifications + Storage: {'no' if basic and not boss else 'yes'}"))
