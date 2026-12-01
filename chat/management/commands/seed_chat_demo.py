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
from chat.models import ChatProfile, FaceScan, Follow, Message

PASSWORD = "demo1234"


def _demo_image(text, size=(640, 400), bg=(10, 36, 112)):
    """A plain placeholder picture (demo ID card / demo face scan), no real person."""
    from io import BytesIO
    from PIL import Image, ImageDraw
    img = Image.new("RGB", size, bg)
    d = ImageDraw.Draw(img)
    d.rectangle([12, 12, size[0] - 12, size[1] - 12], outline=(233, 181, 42), width=6)
    d.text((40, size[1] // 2 - 10), text, fill=(252, 226, 122))
    buf = BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def _demo_group_image():
    """A simple demo group picture: three navy people on gold."""
    from io import BytesIO
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (480, 480), (233, 181, 42))
    d = ImageDraw.Draw(img)
    for cx, cy, r in ((150, 210, 48), (330, 210, 48), (240, 180, 60)):
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(10, 36, 112))
        d.ellipse([cx - r * 1.9, cy + r * 1.3, cx + r * 1.9, cy + r * 4.6], fill=(10, 36, 112))
    buf = BytesIO()
    img.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def _demo_loan(user, name):
    """A demo loan application with an ID card photo, so the face scan can be tried."""
    from django.core.files.base import ContentFile
    from accounts.models import LoanApplication
    if LoanApplication.objects.filter(user=user).exists():
        return
    loan = LoanApplication(user=user, full_name=name, age=30, current_living="Cebu City", hometown="Cebu",
                           guarantor_contact="09180000000", guarantor_current_living="Cebu City",
                           identity_name="UMID (demo)", identity_number="0000-0000000-0")
    loan.id_front.save("demo_id_front.jpg", ContentFile(_demo_image("DEMO ID CARD - FRONT")), save=False)
    loan.id_back.save("demo_id_back.jpg", ContentFile(_demo_image("DEMO ID CARD - BACK")), save=False)
    loan.save()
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
        # Telegram-style group demo: photo, description, an admin, a pinned message, an invite link
        from django.core.files.base import ContentFile
        from chat.models import Conversation, Membership
        club = Conversation.objects.filter(kind="GROUP", title="Cebu Business Club").first()
        if club and not club.photo:
            club.photo.save("cebu_club.jpg", ContentFile(_demo_group_image()), save=False)
            club.description = "Small business owners in Cebu sharing tips. Be kind, no selling. 🙏"
            club.save(update_fields=["photo", "description"])
            Membership.objects.filter(conversation=club, user=j).update(role=Membership.ADMIN)
            tip = club.messages.filter(body__startswith="First tip").first()
            if tip:
                S.pin(club, tip, m)
            if not club.invite_token:
                S.new_invite(club)
        sup = S.support_conversation(m)
        if sup.messages.count() == 1:
            S.post(sup, m, Message.TEXT, "Hi, how long does a withdrawal take?")
            S.post(sup, staff, Message.TEXT, "Hello Maria! Withdrawals usually arrive within 24 hours. "
                                             "We'll message you here if we need anything else.", from_staff=True)
        # verified badge demo: Juan is verified, Ana's scan waits for staff, Maria can try the scan
        for u, n in ((m, "Maria Santos"), (a, "Ana Reyes")):
            _demo_loan(u, n)
        ChatProfile.objects.filter(user=j).update(verify_status=ChatProfile.VERIFIED, verified_at=timezone.now(),
                                                  verified_by=staff)
        if not FaceScan.objects.filter(user=a).exists() and not ChatProfile.objects.get(user=a).is_verified:
            sq = (480, 480)
            FaceScan.objects.create(user=a, front=_demo_image("DEMO SCAN 1 - straight", sq, (40, 60, 90)),
                                    turn=_demo_image("DEMO SCAN 2 - turned", sq, (40, 60, 90)),
                                    smile=_demo_image("DEMO SCAN 3 - smile", sq, (40, 60, 90)))
            ChatProfile.objects.filter(user=a).update(verify_status=ChatProfile.PENDING, verify_updated_at=timezone.now())
        # Support desk demo: the staff account is "Emily" on the desk; Juan waits in the queue for a person
        from chat import support as SUP
        from chat.models import AgentProfile, SupportTicket
        AgentProfile.objects.get_or_create(user=staff, defaults={"name": "Emily", "status": AgentProfile.ONLINE,
                                                                 "last_seen": timezone.now()})
        from django.contrib.auth.models import Permission
        staff.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="chat", codename__in=("use_support_desk", "review_verifications")))
        sj = S.support_conversation(j)
        if not sj.tickets.exists():
            SUP.press(sj, j, "status")
            SUP.press(sj, j, "human")
            SUP.press(sj, j, "t:loan")
            q = S.post(sj, j, Message.TEXT, "Good day, my application says In Review. Is anything missing?")
            SUP.client_text(sj, j, q)
        self.stdout.write(self.style.SUCCESS(
            "Demo ready. Clients (password demo1234): " + ", ".join(p for p, *_ in PEOPLE)
            + " · Staff: 09990000000 / staff1234"))
