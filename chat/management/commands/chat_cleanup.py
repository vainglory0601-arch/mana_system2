"""Run the chat media clean-up now (it also runs by itself every 30 minutes while people use the site)."""
from django.core.management.base import BaseCommand

from chat import housekeeping as H


class Command(BaseCommand):
    help = "Remove photos / voice / files older than 6 months (2 years in Support) and leftover chats."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=5000)

    def handle(self, *args, limit, **opts):
        n = H.run(limit=limit)
        self.stdout.write(self.style.SUCCESS(f"Removed the files of {n} old message(s)."))
