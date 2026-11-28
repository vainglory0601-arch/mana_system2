"""Demo clients, chats, a group and a support thread for previewing the chat locally.

    python manage.py seed_chat_demo

Only runs with DEBUG=True (never on the live site). Safe to run twice.
"""
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from chat import services as S
from chat.models import ChatProfile, Follow, Message

PASSWORD = "demo1234"
PEOPLE = [
    ("09170000001", "Maria Santos", "maria", "Small sari-sari store owner in Cebu 🛒"),
    ("09170000002", "Juan Dela Cruz", "juan", "OFW in Dubai · saving for our house"),
    ("09170000003", "Ana Reyes", "ana.reyes", ""),
    ("09170000004", "Ben Lim", "benlim", "Tricycle driver, Quezon City"),
    ("09170000005", "Carla Mendoza", "carla_m", "Nurse 💉"),
]


class Command(BaseCommand):
    help = "Create demo chat data for a local preview (DEBUG only)."

    def handle(self, *args, **opts):
        if not settings.DEBUG:
            raise CommandError("seed_chat_demo only runs with DEBUG=True.")
        User = get_user_model()
        users = {}
        for phone, name, handle, bio in PEOPLE:
            u, made = User.objects.get_or_create(phone=phone)
            if made:
                u.set_password(PASSWORD)
                u.save()
            ChatProfile.objects.update_or_create(user=u, defaults={"display_name": name, "handle": handle, "bio": bio,
                                                                   "last_seen": timezone.now()})
            users[handle] = u
        staff, made = User.objects.get_or_create(phone="09990000000", defaults={"is_staff": True})
        if made:
            staff.set_password("staff1234")
            staff.save()
        m, j, a, b, c = (users[h] for h in ("maria", "juan", "ana.reyes", "benlim", "carla_m"))
        for x, y in [(m, j), (m, a), (j, m), (a, m), (b, m), (m, c)]:
            Follow.objects.get_or_create(follower=x, following=y)
        ChatProfile.objects.filter(user__in=[a, b]).update(last_seen=timezone.now() - timedelta(hours=3))

        d = S.direct_conversation(m, j)
        if not d.messages.exists():
            for who, text in [(j, "Hi Maria! Did your loan get approved? 😊"), (m, "Yes! Approved yesterday. The money is in my wallet already."),
                              (j, "Congrats!! What will you use it for?"), (m, "New stock for the store and a small freezer."),
                              (j, "Nice. I applied for 12 months too, waiting for review."), (m, "Good luck! Support replied to me fast, just message them.")]:
                S.post(d, who, Message.TEXT, text)
        d2 = S.direct_conversation(m, a)
        if not d2.messages.exists():
            S.post(d2, a, Message.TEXT, "Hello po, are you coming to the meeting on Saturday?")
        g = None
        if not m.chat_memberships.filter(conversation__kind="GROUP").exists():
            g = S.create_group(m, "Cebu Business Club", [j, a, c])
            for who, text in [(c, "Welcome everyone 👋"), (a, "Thanks for adding me!"), (j, "Let's share tips for growing our stores."),
                              (m, "First tip: keep your receipts, it helps when you apply for a bigger loan.")]:
                S.post(g, who, Message.TEXT, text)
        sup = S.support_conversation(m)
        if sup.messages.count() == 1:
            S.post(sup, m, Message.TEXT, "Hi, how long does a withdrawal take?")
            S.post(sup, staff, Message.TEXT, "Hello Maria! Withdrawals usually arrive within 24 hours. "
                                             "We'll message you here if we need anything else.", from_staff=True)
        S.support_conversation(j)
        sj = S.support_conversation(j)
        if sj.messages.count() == 1:
            S.post(sj, j, Message.TEXT, "Good day, my application says In Review. Is anything missing?")
        self.stdout.write(self.style.SUCCESS(
            "Demo ready. Clients (password demo1234): " + ", ".join(p for p, *_ in PEOPLE)
            + " · Staff: 09990000000 / staff1234"))
