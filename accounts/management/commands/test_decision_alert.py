"""Send a test loan-decision alert to the owner's Telegram (TELEGRAM_OWNER_CHAT_ID) and say whether Telegram took it.

    python manage.py test_decision_alert                 # a sample message (Linda, 4 clients)
    python manage.py test_decision_alert --staff 0999…   # the real list of that staff account for today

Needs TELEGRAM_ALERT_BOT_TOKEN and TELEGRAM_OWNER_CHAT_ID (server settings, or the .env file on a computer).
"""
import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from accounts.decision_alert import build_message, format_message

SAMPLE = [("09525422451", "John Mery", "APPROVED"), ("0567565645", "MongGol", "APPROVED"),
          ("095254545645", "Mery", "APPROVED"), ("095245645", "Madam Da", "REJECTED")]


class Command(BaseCommand):
    help = "Send a test loan-decision alert to the owner's Telegram."

    def add_arguments(self, parser):
        parser.add_argument("--staff", help="Login phone of a staff account: send its real list for today.")

    def handle(self, *args, **opts):
        token = getattr(settings, "TELEGRAM_ALERT_BOT_TOKEN", "")
        ids = [x.strip() for x in str(getattr(settings, "TELEGRAM_OWNER_CHAT_ID", "") or "").replace(";", ",").split(",")
               if x.strip()]
        if not token:
            raise CommandError("TELEGRAM_ALERT_BOT_TOKEN is not set.")
        if not ids:
            raise CommandError("TELEGRAM_OWNER_CHAT_ID is not set.")
        if opts.get("staff"):
            staff = get_user_model().objects.filter(phone=opts["staff"]).first()
            if staff is None:
                raise CommandError(f"No account with phone {opts['staff']}.")
            text = build_message(staff)
        else:
            text = "🧪 <b>TEST</b> (sample, not real clients)\n" + format_message("Linda", SAMPLE)
        failed = False
        for cid in ids:
            try:
                r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                                  data={"chat_id": cid, "text": text, "parse_mode": "HTML"}, timeout=15)
                d = r.json()
            except Exception as e:
                d = {"ok": False, "description": str(e)}
            if d.get("ok"):
                self.stdout.write(self.style.SUCCESS(f"Sent to chat {cid} ✔"))
            else:
                failed = True
                self.stdout.write(self.style.ERROR(f"Chat {cid}: Telegram said: {d.get('description')}"))
        if failed:
            self.stdout.write("Tip: the Boss must open the bot in Telegram and press Start once, or the bot cannot write to them.")
