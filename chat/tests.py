import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from chat import services as S
from chat.models import Call, ChatProfile, Conversation, Follow, Membership, Message

User = get_user_model()


def desk_staff(user):
    """Staff the Boss allowed on the Support desk and the Verifications page."""
    from django.contrib.auth.models import Permission
    user.user_permissions.add(*Permission.objects.filter(content_type__app_label="chat",
                                                          codename__in=("use_support_desk", "review_verifications")))
    return user


def client_user(phone, name, handle):
    u = User.objects.create_user(phone=phone, password="pw-12345678")
    ChatProfile.objects.create(user=u, display_name=name, handle=handle)
    return u


class ChatTests(TestCase):
    def setUp(self):
        self.a = client_user("09170000001", "Ana Cruz", "ana")
        self.b = client_user("09170000002", "Ben Reyes", "ben")
        self.c = client_user("09170000003", "Cara Lim", "cara")
        self.staff = desk_staff(User.objects.create_user(phone="09990000000", password="pw-12345678", is_staff=True))

    def login(self, u):
        self.client.force_login(u)
        # /staff/* pages read their own session cookie (accounts.middleware.PortalSessionMiddleware)
        self.client.cookies["staff_sessionid"] = self.client.cookies["sessionid"].value

    # ── setup / privacy ──
    def test_new_client_is_sent_to_setup_and_can_create_profile(self):
        u = User.objects.create_user(phone="09171111111", password="x")
        self.login(u)
        r = self.client.get(reverse("chat_inbox"))
        self.assertRedirects(r, reverse("chat_setup") + "?next=/chat/", fetch_redirect_response=False)
        r = self.client.post(reverse("chat_setup"), {"display_name": "Dee", "handle": "@Dee_01", "next": "/chat/"})
        self.assertRedirects(r, "/chat/", fetch_redirect_response=False)
        self.assertEqual(u.chat_profile.handle, "dee_01")

    def test_handle_taken_and_reserved(self):
        u = User.objects.create_user(phone="09171111112", password="x")
        self.login(u)
        r = self.client.post(reverse("chat_setup"), {"display_name": "Dee", "handle": "ana"})
        self.assertContains(r, "taken")
        r = self.client.post(reverse("chat_setup"), {"display_name": "Dee", "handle": "support"})
        self.assertContains(r, "reserved")

    def test_search_never_returns_staff_or_phone(self):
        ChatProfile.objects.create(user=self.staff, display_name="Ana Staff", handle="anastaff")
        self.login(self.b)
        r = self.client.get(reverse("chat_api_people"), {"q": "ana"})
        people = r.json()["people"]
        self.assertEqual([p["handle"] for p in people], ["ana"])
        self.assertNotIn("09170000001", r.content.decode())

    def test_staff_cannot_use_client_chat(self):
        self.login(self.staff)
        self.assertRedirects(self.client.get(reverse("chat_inbox")), reverse("staff_chat"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("chat_api_pulse")).status_code, 403)

    # ── direct messages ──
    def test_direct_message_unread_and_read(self):
        self.login(self.a)
        r = self.client.post(reverse("chat_start_direct", args=["ben"]))
        conv = Conversation.objects.get(kind=Conversation.DIRECT)
        self.assertRedirects(r, reverse("chat_room", args=[conv.pk]), fetch_redirect_response=False)
        # same pair -> same conversation
        self.login(self.b)
        self.client.post(reverse("chat_start_direct", args=["ana"]))
        self.assertEqual(Conversation.objects.filter(kind=Conversation.DIRECT).count(), 1)
        self.login(self.a)
        r = self.client.post(reverse("chat_api_send", args=[conv.pk]), {"body": "Hello Ben"})
        self.assertTrue(r.json()["ok"])
        self.assertEqual(S.unread_total(self.b), 1)
        self.login(self.b)
        r = self.client.get(reverse("chat_api_messages", args=[conv.pk]), {"after": 0})
        self.assertEqual([m["body"] for m in r.json()["messages"]], ["Hello Ben"])
        self.assertEqual(S.unread_total(self.b), 0)

    def test_outsider_cannot_read_or_send(self):
        conv = S.direct_conversation(self.a, self.b)
        self.login(self.c)
        self.assertEqual(self.client.get(reverse("chat_api_messages", args=[conv.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("chat_api_send", args=[conv.pk]), {"body": "x"}).status_code, 404)
        self.assertEqual(self.client.get(reverse("chat_room", args=[conv.pk])).status_code, 404)

    def test_empty_and_too_long_messages_rejected(self):
        conv = S.direct_conversation(self.a, self.b)
        self.login(self.a)
        self.assertEqual(self.client.post(reverse("chat_api_send", args=[conv.pk]), {"body": "  "}).status_code, 400)
        self.assertEqual(self.client.post(reverse("chat_api_send", args=[conv.pk]), {"body": "x" * 2001}).status_code, 400)

    # ── follows ──
    def test_follow_toggle(self):
        self.login(self.a)
        r = self.client.post(reverse("chat_api_follow", args=["ben"]))
        self.assertEqual(r.json(), {"ok": True, "following": True, "followers": 1})
        r = self.client.post(reverse("chat_api_follow", args=["ben"]))
        self.assertFalse(r.json()["following"])
        self.assertEqual(self.client.post(reverse("chat_api_follow", args=["ana"])).status_code, 400)

    # ── groups ──
    def test_group_create_add_remove_leave(self):
        self.login(self.a)
        r = self.client.post(reverse("chat_group_new"), {"title": "Family", "members": ["ben"]})
        conv = Conversation.objects.get(kind=Conversation.GROUP)
        self.assertEqual(conv.memberships.count(), 2)
        self.client.post(reverse("chat_group_action", args=[conv.pk]), {"action": "add", "members": ["cara"]})
        self.assertEqual(conv.memberships.count(), 3)
        # a member cannot remove people
        self.login(self.b)
        r = self.client.post(reverse("chat_group_action", args=[conv.pk]), {"action": "remove", "user": self.c.pk})
        self.assertEqual(r.status_code, 403)
        # owner leaves -> ownership passes on
        self.login(self.a)
        self.client.post(reverse("chat_group_action", args=[conv.pk]), {"action": "leave"})
        self.assertEqual(conv.memberships.get(role=Membership.OWNER).user, self.b)
        self.assertTrue(conv.messages.filter(body__contains="left the group").exists())

    # ── support ──
    def test_support_chat_and_staff_reply(self):
        self.login(self.a)
        self.client.get(reverse("chat_inbox"))
        conv = Conversation.objects.get(kind=Conversation.SUPPORT)
        self.client.post(reverse("chat_api_support"), {"key": "t:loan"})          # asks for a person first
        self.client.post(reverse("chat_api_send", args=[conv.pk]), {"body": "Where is my loan?"})
        from chat.staff_views import unread_support_count
        self.assertEqual(unread_support_count(), 1)
        self.login(self.staff)
        r = self.client.get(reverse("staff_chat"))
        self.assertContains(r, "Ana Cruz")
        r = self.client.post(reverse("staff_chat_api_send", args=[conv.pk]), {"body": "Checking now"})
        self.assertTrue(r.json()["ok"])
        self.assertEqual(unread_support_count(), 0)
        self.login(self.a)
        msgs = self.client.get(reverse("chat_api_messages", args=[conv.pk])).json()["messages"]
        self.assertEqual(msgs[-1]["sender"]["name"], S.SUPPORT_NAME)
        self.assertNotIn("09990000000", json.dumps(msgs))

    def test_client_cannot_post_to_staff_api(self):
        conv = S.support_conversation(self.a)
        self.login(self.a)
        r = self.client.post(reverse("staff_chat_api_send", args=[conv.pk]), {"body": "fake staff"})
        self.assertNotEqual(r.status_code, 200)
        self.assertFalse(Message.objects.filter(from_staff=True, is_bot=False).exists())

    # ── calls ──
    def test_call_flow_answer_and_end(self):
        conv = S.direct_conversation(self.a, self.b)
        self.login(self.a)
        r = self.client.post(reverse("chat_api_call_start", args=[conv.pk]), {"offer": "v=0 offer"})
        cid = r.json()["id"]
        self.login(self.b)
        pulse = self.client.get(reverse("chat_api_pulse")).json()
        self.assertEqual(pulse["call"]["id"], cid)
        st = self.client.get(reverse("chat_api_call", args=[cid])).json()
        self.assertEqual((st["status"], st["offer"]), ("RINGING", "v=0 offer"))
        self.assertTrue(self.client.post(reverse("chat_api_call_answer", args=[cid]), {"answer": "v=0 answer"}).json()["ok"])
        self.login(self.a)
        st = self.client.get(reverse("chat_api_call", args=[cid])).json()
        self.assertEqual((st["status"], st["answer"]), ("ACTIVE", "v=0 answer"))
        self.client.post(reverse("chat_api_call_end", args=[cid]))
        call = Call.objects.get(pk=cid)
        self.assertEqual(call.status, Call.ENDED)
        self.assertEqual(call.offer + call.answer, "")          # SDP not kept
        self.assertTrue(conv.messages.filter(kind=Message.CALL, body__startswith="Voice call").exists())

    def test_call_decline_busy_and_missed(self):
        conv = S.direct_conversation(self.a, self.b)
        self.login(self.a)
        cid = self.client.post(reverse("chat_api_call_start", args=[conv.pk]), {"offer": "o"}).json()["id"]
        # c tries to call b while b is ringing -> busy
        conv2 = S.direct_conversation(self.c, self.b)
        self.login(self.c)
        r = self.client.post(reverse("chat_api_call_start", args=[conv2.pk]), {"offer": "o"})
        self.assertEqual(r.json()["error"], "busy")
        self.login(self.b)
        self.client.post(reverse("chat_api_call_end", args=[cid]))
        self.assertEqual(Call.objects.get(pk=cid).status, Call.DECLINED)
        # ring timeout -> missed
        self.login(self.a)
        cid = self.client.post(reverse("chat_api_call_start", args=[conv.pk]), {"offer": "o"}).json()["id"]
        Call.objects.filter(pk=cid).update(created_at=timezone.now() - timedelta(seconds=60))
        self.assertEqual(self.client.get(reverse("chat_api_call", args=[cid])).json()["status"], "MISSED")

    def test_no_calls_in_groups_or_by_outsiders(self):
        g = S.create_group(self.a, "G", [self.b])
        self.login(self.a)
        self.assertEqual(self.client.post(reverse("chat_api_call_start", args=[g.pk]), {"offer": "o"}).status_code, 400)
        conv = S.direct_conversation(self.a, self.b)
        cid = self.client.post(reverse("chat_api_call_start", args=[conv.pk]), {"offer": "o"}).json()["id"]
        self.login(self.c)
        self.assertEqual(self.client.get(reverse("chat_api_call", args=[cid])).status_code, 404)
        self.assertEqual(self.client.post(reverse("chat_api_call_answer", args=[cid]), {"answer": "a"}).status_code, 404)


class PageSmokeTests(TestCase):
    def setUp(self):
        self.a = client_user("09170000001", "Ana Cruz", "ana")
        self.b = client_user("09170000002", "Ben Reyes", "ben")
        self.staff = desk_staff(User.objects.create_user(phone="09990000000", password="pw-12345678", is_staff=True))

    def test_every_page_renders(self):
        self.client.force_login(self.a)
        d = S.direct_conversation(self.a, self.b)
        S.post(d, self.b, Message.TEXT, "Hi <b>Ana</b>")
        g = S.create_group(self.a, "Family", [self.b])
        sup = S.support_conversation(self.a)
        Follow.objects.create(follower=self.a, following=self.b)
        call = Call.objects.create(conversation=d, caller=self.b, callee=self.a, offer="o")
        urls = [reverse("chat_inbox"), reverse("chat_me"), reverse("chat_people"), reverse("chat_people") + "?q=be",
                reverse("chat_people") + "?tab=following", reverse("chat_people") + "?tab=followers",
                reverse("chat_profile", args=["ben"]), reverse("chat_profile", args=["ana"]), reverse("chat_group_new"),
                reverse("chat_room", args=[d.pk]), reverse("chat_room", args=[g.pk]), reverse("chat_room", args=[sup.pk]),
                reverse("chat_group_info", args=[g.pk]), reverse("chat_call_start", args=[d.pk]),
                reverse("chat_call", args=[call.pk]), reverse("dashboard"), reverse("profile")]
        for u in urls:
            r = self.client.get(u)
            self.assertEqual(r.status_code, 200, u)
            self.assertNotIn("09170000002", r.content.decode(), u)      # another client's phone never shown
        r = self.client.get(reverse("chat_room", args=[d.pk]))
        self.assertNotContains(r, "Hi <b>Ana</b>")                        # escaped in the JSON payload
        self.client.cookies["staff_sessionid"] = self.client.cookies["sessionid"].value
        self.client.force_login(self.staff)
        self.client.cookies["staff_sessionid"] = self.client.cookies["sessionid"].value
        S.post(sup, self.a, Message.TEXT, "help")
        for u in [reverse("staff_chat"), reverse("staff_chat") + "?show=unread", reverse("staff_chat_room", args=[sup.pk]),
                  reverse("staff_dashboard")]:
            self.assertEqual(self.client.get(u).status_code, 200, u)


def _jpeg(color="red", size=(400, 400)):
    from io import BytesIO
    from PIL import Image
    from django.core.files.uploadedfile import SimpleUploadedFile
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return SimpleUploadedFile("x.jpg", buf.getvalue(), content_type="image/jpeg")


class VerifyAndPhotoTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()                     # throttle counters live in the cache
        self.a = client_user("09170000001", "Ana Cruz", "ana")
        self.b = client_user("09170000002", "Ben Reyes", "ben")
        self.staff = desk_staff(User.objects.create_user(phone="09990000000", password="pw", is_staff=True))
        ChatProfile.objects.filter(user=self.a).update(photo="chat_photos/ana.webp")

    def login(self, u):
        self.client.force_login(u)
        self.client.cookies["staff_sessionid"] = self.client.cookies["sessionid"].value

    def give_id(self, u):
        from accounts.models import LoanApplication
        LoanApplication.objects.create(user=u, full_name="Ana Cruz", age=30, current_living="x", hometown="y",
                                       guarantor_contact="1", guarantor_current_living="z", identity_name="UMID",
                                       identity_number="1", id_front=_jpeg("blue"))

    # ── photo only for people who follow each other ──
    def test_photo_hidden_until_follow_each_other(self):
        self.login(self.b)
        self.assertEqual(self.client.get(reverse("chat_api_people"), {"q": "ana"}).json()["people"][0]["photo"], "")
        Follow.objects.create(follower=self.b, following=self.a)                     # one way: still hidden
        r = self.client.get(reverse("chat_profile", args=["ana"]))
        self.assertNotContains(r, "chat_photos/ana")
        self.assertContains(r, "Follow each other")
        Follow.objects.create(follower=self.a, following=self.b)                     # both ways: shown
        self.assertContains(self.client.get(reverse("chat_profile", args=["ana"])), "chat_photos/ana")
        d = S.direct_conversation(self.a, self.b)
        S.post(d, self.a, Message.TEXT, "hi")
        self.assertIn("chat_photos/ana", self.client.get(reverse("chat_api_messages", args=[d.pk])).content.decode())

    def test_owner_and_staff_always_see_photo(self):
        self.login(self.a)
        self.assertContains(self.client.get(reverse("chat_profile", args=["ana"])), "chat_photos/ana")
        self.assertTrue(S.can_see_photo(self.staff, self.a.pk))

    # ── verification ──
    def scan(self):
        return self.client.post(reverse("chat_api_verify"), {"consent": "1", "front": _jpeg(), "turn": _jpeg("green"),
                                                              "smile": _jpeg("yellow")})

    def test_scan_needs_id_and_consent(self):
        self.login(self.a)
        self.assertEqual(self.scan().status_code, 400)                                # no ID on file
        self.give_id(self.a)
        r = self.client.post(reverse("chat_api_verify"), {"front": _jpeg(), "turn": _jpeg(), "smile": _jpeg()})
        self.assertEqual(r.status_code, 400)                                          # no consent
        self.assertEqual(self.scan().json(), {"ok": True})
        self.assertEqual(ChatProfile.objects.get(user=self.a).verify_status, "PENDING")
        self.assertEqual(self.scan().status_code, 409)                                # already sent

    def test_approve_deletes_photos_and_gives_badge(self):
        from chat.models import FaceScan
        self.give_id(self.a)
        self.login(self.a)
        self.scan()
        scan = FaceScan.objects.get(user=self.a)
        self.login(self.staff)
        self.assertEqual(self.client.get(reverse("staff_verify")).status_code, 200)
        self.assertContains(self.client.get(reverse("staff_verify_detail", args=[scan.pk])), "Live face scan")
        img = self.client.get(reverse("staff_verify_image", args=[scan.pk, "front"]))
        self.assertEqual((img.status_code, img["Content-Type"], img["Cache-Control"]), (200, "image/jpeg", "no-store, private"))
        self.client.post(reverse("staff_verify_detail", args=[scan.pk]), {"action": "approve"})
        self.assertFalse(FaceScan.objects.exists())
        p = ChatProfile.objects.get(user=self.a)
        self.assertEqual((p.verify_status, p.verified_by), ("VERIFIED", self.staff))
        self.assertTrue(Message.objects.filter(from_staff=True, body__contains="verified").exists())
        self.assertEqual(self.client.get(reverse("staff_verify_image", args=[scan.pk, "front"])).status_code, 404)
        self.login(self.b)
        self.assertTrue(self.client.get(reverse("chat_api_people"), {"q": "ana"}).json()["people"][0]["verified"])

    def test_reject_with_reason(self):
        from chat.models import FaceScan
        self.give_id(self.a)
        self.login(self.a)
        self.scan()
        scan = FaceScan.objects.get(user=self.a)
        self.login(self.staff)
        self.client.post(reverse("staff_verify_detail", args=[scan.pk]), {"action": "reject", "reason": "other", "other": "Wear no hat"})
        p = ChatProfile.objects.get(user=self.a)
        self.assertEqual((p.verify_status, p.verify_note), ("REJECTED", "Wear no hat"))
        self.assertFalse(FaceScan.objects.exists())
        self.login(self.a)
        self.assertContains(self.client.get(reverse("chat_verify")), "Wear no hat")
        self.assertEqual(self.scan().json(), {"ok": True})                          # can try again

    def test_old_scans_are_deleted_after_7_days(self):
        from chat.models import FaceScan
        self.give_id(self.a)
        self.login(self.a)
        self.scan()
        FaceScan.objects.update(created_at=timezone.now() - timedelta(days=8))
        self.client.get(reverse("chat_verify"))
        self.assertFalse(FaceScan.objects.exists())
        self.assertEqual(ChatProfile.objects.get(user=self.a).verify_status, "REJECTED")

    def test_only_staff_see_scans(self):
        from chat.models import FaceScan
        self.give_id(self.a)
        self.login(self.a)
        self.scan()
        scan = FaceScan.objects.get(user=self.a)
        self.login(self.b)
        r = self.client.get(reverse("staff_verify_image", args=[scan.pk, "front"]))
        self.assertNotEqual(r.status_code, 200)
        self.assertNotEqual(self.client.post(reverse("staff_verify_detail", args=[scan.pk]), {"action": "approve"}).status_code, 200)
        self.assertEqual(ChatProfile.objects.get(user=self.a).verify_status, "PENDING")


def _wav(seconds=2, rate=16000):
    import struct
    from django.core.files.uploadedfile import SimpleUploadedFile
    n = rate * seconds
    head = (b"RIFF" + struct.pack("<I", 36 + n * 2) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
            + b"data" + struct.pack("<I", n * 2))
    return SimpleUploadedFile("voice.wav", head + b"\0\0" * n, content_type="audio/wav")


class RichMessageTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        from chat import storage as ST
        cache.clear()
        ST._down_until = 0.0
        self.a = client_user("09170000001", "Ana Cruz", "ana")
        self.b = client_user("09170000002", "Ben Reyes", "ben")
        self.d = S.direct_conversation(self.a, self.b)
        self.sup = S.support_conversation(self.a)
        self.client.force_login(self.a)

    def send(self, conv, **data):
        return self.client.post(reverse("chat_api_send", args=[conv.pk]), data)

    def test_sticker(self):
        self.assertTrue(self.send(self.d, kind="STICKER", body="salamat").json()["ok"])
        self.assertEqual(self.send(self.d, kind="STICKER", body="<script>").status_code, 400)
        self.assertIn("Sticker", S.inbox(self.b)[0]["preview"])

    def test_location_only_in_support(self):
        self.assertEqual(self.send(self.d, kind="LOCATION", body="14.5995,120.9842,20").status_code, 400)
        r = self.send(self.sup, kind="LOCATION", body="14.5995,120.9842,20")
        self.assertEqual(r.json()["message"]["body"], "14.599500,120.984200,20")
        self.assertEqual(self.send(self.sup, kind="LOCATION", body="999,0,1").status_code, 400)

    def test_files_are_checked(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        ok = SimpleUploadedFile("Payslip May.pdf", b"%PDF-1.4 hello", content_type="application/pdf")
        m = self.send(self.d, kind="FILE", file=ok).json()["message"]
        self.assertEqual((m["kind"], m["file_name"]), ("FILE", "Payslip May.pdf"))
        self.assertTrue(m["file"].endswith(".pdf") and "Payslip" not in m["file"])      # random stored name
        fake = SimpleUploadedFile("virus.pdf", b"MZ\x90\x00 not a pdf", content_type="application/pdf")
        self.assertEqual(self.send(self.d, kind="FILE", file=fake).status_code, 400)
        exe = SimpleUploadedFile("run.exe", b"MZ", content_type="application/octet-stream")
        self.assertEqual(self.send(self.d, kind="FILE", file=exe).status_code, 400)

    def test_voice_message(self):
        m = self.send(self.d, kind="AUDIO", file=_wav(3)).json()["message"]
        self.assertEqual((m["kind"], m["duration"]), ("AUDIO", 3))
        self.assertEqual(self.send(self.d, kind="AUDIO", file=_wav(200)).status_code, 400)     # over 2 minutes
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.assertEqual(self.send(self.d, kind="AUDIO", file=SimpleUploadedFile("v.wav", b"nope" * 20)).status_code, 400)
        self.assertIn("Voice message", S.inbox(self.b)[0]["preview"])


class SupportCallTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.a = client_user("09170000001", "Ana Cruz", "ana")
        self.s1 = desk_staff(User.objects.create_user(phone="09990000001", password="pw", is_staff=True))
        self.s2 = desk_staff(User.objects.create_user(phone="09990000002", password="pw", is_staff=True))
        self.sup = S.support_conversation(self.a)

    def as_(self, u):
        self.client.force_login(u)
        self.client.cookies["staff_sessionid"] = self.client.cookies["sessionid"].value

    def test_clients_request_calls_instead_of_ringing_support(self):
        self.as_(self.a)
        r = self.client.post(reverse("chat_api_call_start", args=[self.sup.pk]), {"offer": "o"})
        self.assertEqual(r.status_code, 400)
        self.assertRedirects(self.client.get(reverse("chat_call_start", args=[self.sup.pk])),
                             reverse("chat_room", args=[self.sup.pk]), fetch_redirect_response=False)
        self.assertFalse(Call.objects.exists())

    def test_staff_calls_client(self):
        self.as_(self.s1)
        r = self.client.get(reverse("staff_chat_call_start", args=[self.sup.pk]))
        self.assertEqual(r.status_code, 200)
        cid = self.client.post(reverse("staff_chat_api_call_start", args=[self.sup.pk]), {"offer": "o"}).json()["id"]
        self.as_(self.a)
        pulse = self.client.get(reverse("chat_api_pulse")).json()
        self.assertEqual((pulse["call"]["id"], pulse["call"]["name"]), (cid, S.SUPPORT_NAME))
        self.assertTrue(self.client.post(reverse("chat_api_call_answer", args=[cid]), {"answer": "a"}).json()["ok"])
        self.client.post(reverse("chat_api_call_end", args=[cid]))
        msg = self.sup.messages.filter(kind=Message.CALL).last()
        self.assertTrue(msg.from_staff)

    def test_call_request_reaches_staff_and_is_done(self):
        from chat.models import CallbackRequest
        self.as_(self.a)
        self.assertTrue(self.client.post(reverse("chat_api_callback")).json()["new"])
        self.assertFalse(self.client.post(reverse("chat_api_callback")).json()["new"])       # only one open
        self.as_(self.s1)
        req = CallbackRequest.objects.get()
        self.client.post(reverse("staff_chat_callback_done", args=[req.pk]))
        self.assertEqual(CallbackRequest.objects.get().status, "DONE")

    def test_clients_cannot_use_staff_call_api(self):
        self.as_(self.s1)
        cid = self.client.post(reverse("staff_chat_api_call_start", args=[self.sup.pk]), {"offer": "o"}).json()["id"]
        b = client_user("09170000002", "Ben", "ben")
        self.as_(b)
        self.assertNotEqual(self.client.get(reverse("staff_chat_api_pulse")).status_code, 200)
        self.assertNotEqual(self.client.post(reverse("staff_chat_api_call_answer", args=[cid]), {"answer": "x"}).status_code, 200)
        self.assertEqual(Call.objects.get(pk=cid).status, Call.RINGING)


class UsernameTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.a = client_user("09170000001", "Maria Santos", "maria.santos")
        self.new = User.objects.create_user(phone="09171111111", password="x")
        self.client.force_login(self.new)

    def check(self, h):
        return self.client.get(reverse("chat_api_handle"), {"h": h}).json()

    def test_lookalikes_are_taken_and_numbers_suggested(self):
        for h in ("maria.santos", "mariasantos", "maria_santos", "Maria.Santos", "m.a.r.i.a.santos"):
            j = self.check(h)
            self.assertFalse(j["free"], h)
            self.assertTrue(j["suggestions"], h)
            for s in j["suggestions"]:
                self.assertIsNone(S.handle_problem(s), s)
                self.assertRegex(s, r"\d$")
        self.assertIn("Too close to @maria.santos", self.check("mariasantos")["problem"])
        self.assertTrue(self.check("maria.cruz")["free"])

    def test_reserved_and_shape(self):
        for h in ("support", "loan.portal", "official_ph", "admin1", "ab", "_maria", "maria."):
            self.assertFalse(self.check(h)["free"], h)

    def test_setup_refuses_lookalike_and_saves_free_name(self):
        r = self.client.post(reverse("chat_setup"), {"display_name": "Maria", "handle": "maria_santos"})
        self.assertContains(r, "Too close to @maria.santos")
        self.assertContains(r, 'data-h="maria_santos1"')            # suggestions keep the style you typed
        self.client.post(reverse("chat_setup"), {"display_name": "Maria", "handle": "maria.santos1"})
        self.assertEqual(ChatProfile.objects.get(user=self.new).handle_key, "mariasantos1")

    def test_own_name_is_fine_when_editing(self):
        self.client.force_login(self.a)
        self.assertTrue(self.check("maria.santos")["free"])
        self.assertTrue(self.check("mariasantos")["free"])         # look-alike of your own name

    def test_database_blocks_lookalike_race(self):
        from django.db import IntegrityError, transaction
        with self.assertRaises(IntegrityError), transaction.atomic():
            ChatProfile.objects.create(user=self.new, display_name="X", handle="maria_santos")


class GroupTests(TestCase):
    """Telegram-style groups: roles, permissions, slow mode, invite link, join requests, pin, mute, delete."""
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.o = client_user("09170000001", "Olive Owner", "olive")
        self.a = client_user("09170000002", "Adam Admin", "adam")
        self.m = client_user("09170000003", "Mia Member", "mia")
        self.x = client_user("09170000004", "Xavi Outsider", "xavi")
        self.g = S.create_group(self.o, "Savings club", [self.a, self.m], "We save together")
        self.go(self.o)
        self.act("promote", user=self.a.pk)

    def go(self, u):
        self.client.force_login(u)

    def act(self, action, **data):
        return self.client.post(reverse("chat_group_action", args=[self.g.pk]), {"action": action, **data})

    def settings(self, action, **data):
        return self.client.post(reverse("chat_group_settings", args=[self.g.pk]), {"action": action, **data})

    def send(self, **data):
        return self.client.post(reverse("chat_api_send", args=[self.g.pk]), data)

    def role(self, u):
        return Membership.objects.get(conversation=self.g, user=u).role

    def test_roles(self):
        self.assertEqual(self.role(self.a), "ADMIN")
        self.go(self.a)                                       # admin cannot make admins
        self.assertEqual(self.act("promote", user=self.m.pk).status_code, 403)
        self.go(self.m)                                       # member cannot remove
        self.assertEqual(self.act("remove", user=self.a.pk).status_code, 403)
        self.go(self.a)                                       # admin cannot remove the owner
        self.assertEqual(self.act("remove", user=self.o.pk).status_code, 403)
        self.act("remove", user=self.m.pk)                    # admin removes a member
        self.assertFalse(Membership.objects.filter(conversation=self.g, user=self.m).exists())

    def test_member_permissions_and_slow_mode(self):
        self.go(self.o)
        self.settings("perms", send="1", add="1", slow_mode="30")        # media off, slow mode 30 s
        self.go(self.m)
        self.assertTrue(self.send(body="hi").json()["ok"])
        r = self.send(body="again")
        self.assertEqual(r.status_code, 429)
        self.assertIn("Slow mode", r.json()["error"])
        self.assertEqual(self.send(kind="STICKER", body="ok").status_code, 403)
        self.go(self.a)                                                   # admins are not limited
        self.assertTrue(self.send(kind="STICKER", body="ok").json()["ok"])
        self.assertTrue(self.send(kind="STICKER", body="ok").json()["ok"])
        self.go(self.o)
        self.settings("perms", slow_mode="0")                             # everything off for members
        self.go(self.m)
        self.assertEqual(self.send(body="x").status_code, 403)
        self.assertContains(self.client.get(reverse("chat_room", args=[self.g.pk])), "Only admins can send messages")

    def test_group_info_edit_rights(self):
        self.go(self.m)
        self.assertRedirects(self.client.get(reverse("chat_group_settings", args=[self.g.pk])),
                             reverse("chat_group_info", args=[self.g.pk]), fetch_redirect_response=False)
        self.go(self.a)
        self.settings("info", title="Savings club PH", description="New")
        self.g.refresh_from_db()
        self.assertEqual((self.g.title, self.g.description), ("Savings club PH", "New"))
        self.go(self.o)
        self.settings("perms", send="1", media="1", info="1")
        self.go(self.m)
        self.assertEqual(self.client.get(reverse("chat_group_settings", args=[self.g.pk])).status_code, 200)
        self.assertEqual(self.settings("perms", send="1").status_code, 403)   # info yes, permissions no

    def test_invite_link_and_approval(self):
        self.go(self.o)
        self.settings("invite_new")
        self.g.refresh_from_db()
        link = reverse("chat_join", args=[self.g.invite_token])
        self.go(self.x)
        self.assertContains(self.client.get(link), "Savings club")
        self.client.post(link)
        self.assertTrue(Membership.objects.filter(conversation=self.g, user=self.x).exists())
        self.go(self.o)
        self.act("remove", user=self.x.pk)
        self.settings("approval", on="1")
        self.go(self.x)
        self.client.post(link)
        self.assertFalse(Membership.objects.filter(conversation=self.g, user=self.x).exists())
        self.assertContains(self.client.get(link), "Request sent")
        self.go(self.o)
        req = self.g.join_requests.get()
        self.settings("approve", req=req.pk)
        self.assertTrue(Membership.objects.filter(conversation=self.g, user=self.x).exists())
        self.settings("invite_new")                                          # old link stops working
        self.go(self.m)
        self.assertEqual(self.client.get(link).status_code, 404)

    def test_pin_mute_leave_delete(self):
        self.go(self.m)
        msg = self.send(body="Meeting Saturday 3pm").json()["message"]
        self.assertEqual(self.client.post(reverse("chat_api_pin", args=[self.g.pk]), {"message": msg["id"]}).status_code, 403)
        self.go(self.a)
        r = self.client.post(reverse("chat_api_pin", args=[self.g.pk]), {"message": msg["id"]}).json()
        self.assertEqual(r["pinned"]["id"], msg["id"])
        self.go(self.m)
        self.assertEqual(self.client.get(reverse("chat_api_messages", args=[self.g.pk])).json()["pinned"]["id"], msg["id"])
        # mute: unread in this group no longer counts
        self.act("mute")
        self.go(self.a)
        self.send(body="hello all")
        self.assertEqual(S.unread_total(self.m), 0)
        self.assertGreater(S.unread_total(self.o), 0)
        # owner leaves -> the admin becomes owner
        self.go(self.o)
        self.act("leave")
        self.assertEqual(self.role(self.a), "OWNER")
        # only the owner deletes the group
        self.go(self.m)
        self.assertEqual(self.client.post(reverse("chat_group_settings", args=[self.g.pk]), {"action": "delete"}).status_code, 302)
        self.assertTrue(Conversation.objects.filter(pk=self.g.pk).exists())
        self.go(self.a)
        self.settings("delete")
        self.assertFalse(Conversation.objects.filter(pk=self.g.pk).exists())

    def test_group_photo(self):
        self.go(self.o)
        self.client.post(reverse("chat_group_settings", args=[self.g.pk]), {"action": "info", "title": "Savings club",
                                                                             "photo": _jpeg("purple")})
        self.g.refresh_from_db()
        self.assertTrue(self.g.photo)
        self.assertIn(self.g.photo.url, S.inbox(self.m)[0]["photo"] if S.inbox(self.m)[0]["kind"] == "GROUP" else
                      [r["photo"] for r in S.inbox(self.m) if r["kind"] == "GROUP"][0])


class TelegramMessageTests(TestCase):
    """Reply, edit, delete for everyone, forward, search, typing, prefetch does not mark read."""
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.o = client_user("09170000001", "Olive Owner", "olive")
        self.a = client_user("09170000002", "Adam Admin", "adam")
        self.m = client_user("09170000003", "Mia Member", "mia")
        self.g = S.create_group(self.o, "Savings club", [self.a, self.m])
        Membership.objects.filter(conversation=self.g, user=self.a).update(role=Membership.ADMIN)
        self.d = S.direct_conversation(self.o, self.m)

    def url(self, name, conv=None):
        return reverse(name, args=[(conv or self.g).pk])

    def say(self, u, body, conv=None, **extra):
        self.client.force_login(u)
        r = self.client.post(self.url("chat_api_send", conv), {"body": body, **extra})
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()["message"]

    def test_reply_shows_quote_and_survives_delete_of_original(self):
        first = self.say(self.m, "Who pays first?")
        reply = self.say(self.o, "Me!", reply_to=first["id"])
        self.assertEqual(reply["reply"], {"id": first["id"], "who": "Mia Member", "text": "Who pays first?"})
        self.client.force_login(self.m)
        self.client.post(self.url("chat_api_delete"), {"message": first["id"]})
        self.client.force_login(self.o)
        msgs = self.client.get(self.url("chat_api_messages")).json()["messages"]
        self.assertEqual([x["body"] for x in msgs if x["kind"] == "TEXT"], ["Me!"])
        self.assertTrue(next(x for x in msgs if x["id"] == reply["id"])["reply"]["gone"])

    def test_edit_rules(self):
        mine = self.say(self.m, "helo")
        r = self.client.post(self.url("chat_api_edit"), {"message": mine["id"], "body": "hello"})
        self.assertTrue(r.json()["message"]["edited"])
        self.assertEqual(Message.objects.get(pk=mine["id"]).body, "hello")
        self.client.force_login(self.o)                     # owner cannot edit someone else's words
        r = self.client.post(self.url("chat_api_edit"), {"message": mine["id"], "body": "hacked"})
        self.assertEqual(r.status_code, 403)
        Message.objects.filter(pk=mine["id"]).update(created_at=timezone.now() - timedelta(hours=49))
        self.client.force_login(self.m)
        self.assertEqual(self.client.post(self.url("chat_api_edit"), {"message": mine["id"], "body": "x"}).status_code, 403)

    def test_delete_rules(self):
        from_member = self.say(self.m, "spam")
        from_owner = self.say(self.o, "rules")
        self.client.force_login(self.a)                     # admin: members yes, owner no
        self.assertEqual(self.client.post(self.url("chat_api_delete"), {"message": from_owner["id"]}).status_code, 403)
        self.assertEqual(self.client.post(self.url("chat_api_delete"), {"message": from_member["id"]}).status_code, 200)
        self.assertEqual(Message.objects.get(pk=from_member["id"]).kind, Message.DELETED)
        self.client.force_login(self.m)                     # member cannot delete others
        self.assertEqual(self.client.post(self.url("chat_api_delete"), {"message": from_owner["id"]}).status_code, 403)
        # support chat keeps its record
        sup = S.support_conversation(self.m)
        mine = self.say(self.m, "about my loan", conv=sup)
        self.assertEqual(self.client.post(self.url("chat_api_delete", sup), {"message": mine["id"]}).status_code, 403)
        self.assertEqual(self.client.post(self.url("chat_api_edit", sup), {"message": mine["id"], "body": "x"}).status_code, 403)

    def test_open_chats_learn_about_edits_and_deletes(self):
        a = self.say(self.m, "one")
        b = self.say(self.m, "two")
        self.client.force_login(self.o)
        j = self.client.get(self.url("chat_api_messages"), {"after": b["id"]}).json()
        since = j["now"]
        self.client.force_login(self.m)
        self.client.post(self.url("chat_api_edit"), {"message": a["id"], "body": "one!"})
        self.client.post(self.url("chat_api_delete"), {"message": b["id"]})
        self.client.force_login(self.o)
        j = self.client.get(self.url("chat_api_messages"), {"after": b["id"], "since": since}).json()
        changed = {x["id"]: x for x in j["changed"]}
        self.assertEqual(changed[a["id"]]["body"], "one!")
        self.assertEqual(changed[b["id"]], {"id": b["id"], "kind": "DELETED"})
        self.assertEqual(S.inbox(self.o)[0]["preview"], "Mia Member: one!")

    def test_forward(self):
        a = self.say(self.m, "Pay day is Friday")
        self.client.force_login(self.o)
        r = self.client.post(self.url("chat_api_forward"), {"message": a["id"], "to": [self.d.pk]})
        self.assertEqual(r.json()["sent"], [self.d.pk])
        f = self.d.messages.last()
        self.assertEqual((f.body, f.fwd_name, f.sender_id), ("Pay day is Friday", "Mia Member", self.o.pk))
        outsider = client_user("09170000009", "Out Sider", "outsider")
        other = S.direct_conversation(outsider, self.m)            # not a member: silently skipped
        r = self.client.post(self.url("chat_api_forward"), {"message": a["id"], "to": [other.pk]})
        self.assertFalse(r.json()["ok"])
        self.assertEqual(other.messages.count(), 0)

    def test_search_and_typing(self):
        self.say(self.m, "The meeting is at noon")
        self.say(self.m, "ok")
        self.client.force_login(self.o)
        res = self.client.get(self.url("chat_api_search"), {"q": "MEETING"}).json()["results"]
        self.assertEqual([x["text"] for x in res], ["The meeting is at noon"])
        self.client.force_login(self.m)
        self.client.get(self.url("chat_api_messages"), {"after": 0, "typing": "1"})
        self.client.force_login(self.o)
        self.assertEqual(self.client.get(self.url("chat_api_messages"), {"after": 0}).json()["typing"], "Mia Member is typing…")
        self.say(self.m, "sent")                                  # sending ends "typing…"
        self.client.force_login(self.o)
        self.assertEqual(self.client.get(self.url("chat_api_messages"), {"after": 0}).json()["typing"], "")

    def test_prefetch_does_not_mark_read(self):
        a = self.say(self.m, "hi", conv=self.d)
        self.client.force_login(self.o)
        self.client.get(self.url("chat_room", self.d), HTTP_SEC_PURPOSE="prefetch")
        self.assertEqual(Membership.objects.get(conversation=self.d, user=self.o).last_read_id, 0)
        self.client.get(self.url("chat_api_messages", self.d), {"after": a["id"], "seen": a["id"]})
        self.assertEqual(Membership.objects.get(conversation=self.d, user=self.o).last_read_id, a["id"])


class ReviewFixTests(TestCase):
    """Fixes from the fresh-eyes review of the Telegram tools."""
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.a = client_user("09170000001", "Ana Cruz", "ana")
        self.b = client_user("09170000002", "Ben Reyes", "ben")
        self.d = S.direct_conversation(self.a, self.b)
        self.sup = S.support_conversation(self.a)
        self.staff = desk_staff(User.objects.create_user(phone="09990000000", password="pw-12345678", is_staff=True))

    def test_forwarded_copy_cannot_be_edited(self):
        staff_msg = S.post(self.sup, self.staff, Message.TEXT, "Your loan is under review.", from_staff=True)
        self.client.force_login(self.a)
        self.client.post(reverse("chat_api_forward", args=[self.sup.pk]), {"message": staff_msg.pk, "to": [self.d.pk]})
        copy = self.d.messages.last()
        self.assertEqual(copy.fwd_name, S.SUPPORT_NAME)
        r = self.client.post(reverse("chat_api_edit", args=[self.d.pk]), {"message": copy.pk, "body": "Send a fee to GCash"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(Message.objects.get(pk=copy.pk).body, "Your loan is under review.")

    def test_forward_counts_every_copy_and_each_chat_once(self):
        m = S.post(self.d, self.a, Message.TEXT, "hi")
        self.client.force_login(self.a)
        r = self.client.post(reverse("chat_api_forward", args=[self.d.pk]), {"message": m.pk, "to": [self.d.pk] * 5})
        self.assertEqual(r.json()["sent"], [self.d.pk])
        from django.core.cache import cache
        self.assertEqual(cache.get(f"chat:send:{self.a.pk}"), 1)

    def test_deleted_sender_does_not_break_search_or_forward(self):
        gone = client_user("09170000009", "Gone User", "gone")
        g = S.create_group(self.a, "Club", [gone])
        m = S.post(g, gone, Message.TEXT, "hello from the past")
        gone.delete()
        self.client.force_login(self.a)
        r = self.client.get(reverse("chat_api_search", args=[g.pk]), {"q": "past"})
        self.assertEqual(r.json()["results"][0]["who"], "Deleted Account")
        r = self.client.post(reverse("chat_api_forward", args=[g.pk]), {"message": m.pk, "to": [self.d.pk]})
        self.assertTrue(r.json()["ok"])

    def test_support_replies_hide_staff_id_and_deleted_cannot_be_pinned(self):
        S.post(self.sup, self.staff, Message.TEXT, "Hello", from_staff=True)
        self.client.force_login(self.a)
        msgs = self.client.get(reverse("chat_api_messages", args=[self.sup.pk])).json()["messages"]
        self.assertTrue(all(x.get("sid") is None for x in msgs if x.get("from_staff")))
        g = S.create_group(self.a, "Club", [self.b])
        m = S.post(g, self.b, Message.TEXT, "x")
        S.delete_message(m)
        r = self.client.post(reverse("chat_api_pin", args=[g.pk]), {"message": m.pk})
        self.assertEqual(r.status_code, 400)
        g.refresh_from_db()
        self.assertIsNone(g.pinned_id)


class PinEverywhereTests(TestCase):
    """Pin a message in private chats and the Support chat too (owner's request, like Telegram)."""
    def setUp(self):
        self.a = client_user("09170000001", "Ana Cruz", "ana")
        self.b = client_user("09170000002", "Ben Reyes", "ben")
        self.d = S.direct_conversation(self.a, self.b)

    def test_both_people_can_pin_and_unpin_in_a_private_chat(self):
        m = S.post(self.d, self.a, Message.TEXT, "Meet at 3 pm")
        self.client.force_login(self.b)
        r = self.client.post(reverse("chat_api_pin", args=[self.d.pk]), {"message": m.pk})
        self.assertEqual(r.json()["pinned"]["text"], "Meet at 3 pm")
        self.client.force_login(self.a)
        page = self.client.get(reverse("chat_room", args=[self.d.pk]))
        self.assertTrue(page.context["data"]["can_pin"])
        self.assertEqual(page.context["data"]["pinned"]["id"], m.pk)
        r = self.client.post(reverse("chat_api_pin", args=[self.d.pk]), {})
        self.assertIsNone(r.json()["pinned"])

    def test_pin_in_support_chat(self):
        sup = S.support_conversation(self.a)
        m = S.post(sup, self.a, Message.TEXT, "My account number")
        self.client.force_login(self.a)
        r = self.client.post(reverse("chat_api_pin", args=[sup.pk]), {"message": m.pk})
        self.assertTrue(r.json()["ok"])


class FormattingTests(TestCase):
    def test_plain_strips_bold_italic_underline_only(self):
        self.assertEqual(S.plain("**Pay** __on time__ ++today++, ask @maria_santos"), "Pay on time today, ask @maria_santos")
        a = client_user("09170000001", "Ana Cruz", "ana")
        b = client_user("09170000002", "Ben Reyes", "ben")
        d = S.direct_conversation(a, b)
        S.post(d, a, Message.TEXT, "**Important:** __read__ ++this++")
        self.assertEqual(S.inbox(b)[0]["preview"], "Important: read this")


class ChatListMenuTests(TestCase):
    """Right-click / hold menus: pin to top, mark unread, mute, delete chat for me, leave; restrict members."""
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.a = client_user("09170000001", "Ana Cruz", "ana")
        self.b = client_user("09170000002", "Ben Reyes", "ben")
        self.c = client_user("09170000003", "Cara Lim", "cara")
        self.ab = S.direct_conversation(self.a, self.b)
        self.ac = S.direct_conversation(self.a, self.c)
        S.post(self.ab, self.b, Message.TEXT, "older")
        S.post(self.ac, self.c, Message.TEXT, "newer")
        self.client.force_login(self.a)

    def act(self, conv, action):
        return self.client.post(reverse("chat_api_list", args=[conv.pk]), {"action": action})

    def test_pin_goes_to_top_and_limit(self):
        self.assertEqual(S.inbox(self.a)[0]["id"], self.ac.pk)
        self.act(self.ab, "pin")
        rows = S.inbox(self.a)
        self.assertEqual((rows[0]["id"], rows[0]["pinned"]), (self.ab.pk, True))
        self.act(self.ab, "unpin")
        self.assertEqual(S.inbox(self.a)[0]["id"], self.ac.pk)
        for i in range(5):
            u = client_user(f"0918000000{i}", f"P{i}", f"p{i}x")
            self.act(S.direct_conversation(self.a, u), "pin")
        self.assertEqual(self.act(self.ab, "pin").status_code, 400)

    def test_mark_unread_then_open_clears_it(self):
        self.act(self.ab, "read")
        self.act(self.ab, "unread")
        row = next(r for r in S.inbox(self.a) if r["id"] == self.ab.pk)
        self.assertTrue(row["marked"])
        self.client.get(reverse("chat_room", args=[self.ab.pk]))
        row = next(r for r in S.inbox(self.a) if r["id"] == self.ab.pk)
        self.assertFalse(row["marked"])

    def test_delete_chat_for_me_only_and_comes_back(self):
        self.act(self.ab, "delete")
        self.assertNotIn(self.ab.pk, [r["id"] for r in S.inbox(self.a)])
        self.assertIn(self.ab.pk, [r["id"] for r in S.inbox(self.b)])           # Ben still has it
        self.assertEqual(self.client.get(reverse("chat_api_messages", args=[self.ab.pk])).json()["messages"], [])
        S.post(self.ab, self.b, Message.TEXT, "hello again")
        self.assertIn(self.ab.pk, [r["id"] for r in S.inbox(self.a)])
        msgs = self.client.get(reverse("chat_api_messages", args=[self.ab.pk])).json()["messages"]
        self.assertEqual([m["body"] for m in msgs], ["hello again"])
        sup = S.support_conversation(self.a)
        self.assertEqual(self.act(sup, "delete").status_code, 400)                # Support keeps its record

    def test_restricted_member_reads_only(self):
        g = S.create_group(self.a, "Club", [self.b])
        r = self.client.post(reverse("chat_group_action", args=[g.pk]), {"action": "restrict", "user": self.b.pk})
        self.assertEqual(r.status_code, 302)
        self.client.force_login(self.b)
        r = self.client.post(reverse("chat_api_send", args=[g.pk]), {"body": "hi"})
        self.assertEqual(r.status_code, 403)
        self.assertContains(self.client.get(reverse("chat_room", args=[g.pk])), "you can read messages only")
        r = self.client.post(reverse("chat_group_action", args=[g.pk]), {"action": "restrict", "user": self.a.pk})
        self.assertEqual(r.status_code, 403)                                        # members cannot restrict
        self.client.force_login(self.a)
        self.client.post(reverse("chat_group_action", args=[g.pk]), {"action": "unrestrict", "user": self.b.pk})
        self.client.force_login(self.b)
        self.assertEqual(self.client.post(reverse("chat_api_send", args=[g.pk]), {"body": "hi"}).status_code, 200)


class MessageMenuMemberActionTests(TestCase):
    def test_member_actions_from_the_chat_answer_json(self):
        o = client_user("09170000001", "Olive Owner", "olive")
        m = client_user("09170000002", "Mia Member", "mia")
        g = S.create_group(o, "Club", [m])
        self.client.force_login(o)
        page = self.client.get(reverse("chat_room", args=[g.pk]))
        self.assertEqual(page.context["data"]["members"][str(m.pk)], ["MEMBER", False])
        url = reverse("chat_group_action", args=[g.pk])
        r = self.client.post(url, {"action": "restrict", "user": m.pk}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(r.json(), {"ok": True})
        self.client.force_login(m)
        r = self.client.post(url, {"action": "remove", "user": o.pk}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(r.status_code, 403)
        self.assertFalse(r.json()["ok"])
        r = self.client.post(reverse("chat_api_send", args=[g.pk]), {"body": "hi"})
        self.assertIn("restricted", r.json()["error"])


class QuickCheckTests(TestCase):
    """Open chats check every second; when nothing changed the answer is tiny and loads no messages."""
    def test_stamp_moves_on_every_change(self):
        a = client_user("09170000001", "Ana Cruz", "ana")
        b = client_user("09170000002", "Ben Reyes", "ben")
        d = S.direct_conversation(a, b)
        self.client.force_login(b)
        url = reverse("chat_api_messages", args=[d.pk])
        st = self.client.get(url, {"after": 0}).json()["st"]
        self.assertEqual(self.client.get(url, {"after": 0, "st": st}).json(), {"ok": True, "same": True})
        m = S.post(d, a, Message.TEXT, "hi")                          # new message
        j = self.client.get(url, {"after": 0, "st": st}).json()
        self.assertEqual([x["body"] for x in j["messages"]], ["hi"])
        st = self.client.get(url, {"after": m.pk, "st": j["st"]}).json().get("st", j["st"])
        for change in (lambda: S.edit_message(m, "hello"), lambda: S.pin(d, m, a), lambda: S.delete_message(m)):
            st = self.client.get(url, {"after": m.pk}).json()["st"]
            change()
            self.assertNotIn("same", self.client.get(url, {"after": m.pk, "st": st}).json())
        st = self.client.get(url, {"after": m.pk}).json()["st"]
        with self.assertNumQueries(4):                                 # session, user, chat profile, chat + membership
            self.assertTrue(self.client.get(url, {"after": m.pk, "st": st}).json()["same"])


class SupportDeskTests(TestCase):
    """Assistant answers with buttons; "talk to a person" queue; staff take / reply as their first name; call requests."""
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        from chat.models import AgentProfile
        self.c = client_user("09170000001", "Maria Santos", "maria")
        self.staff = desk_staff(User.objects.create_user(phone="09990000000", password="pw-12345678", is_staff=True))
        self.staff2 = desk_staff(User.objects.create_user(phone="09990000001", password="pw-12345678", is_staff=True))
        AgentProfile.objects.create(user=self.staff, name="Emily", status="ONLINE", last_seen=timezone.now())
        AgentProfile.objects.create(user=self.staff2, name="Danny", status="ONLINE", last_seen=timezone.now())
        self.client.force_login(self.c)
        self.conv = S.support_conversation(self.c)

    def last(self):
        return self.conv.messages.order_by("-id").first()

    def press(self, key):
        return self.client.post(reverse("chat_api_support"), {"key": key}).json()

    def test_assistant_greets_and_answers_buttons_and_typed_questions(self):
        hi = self.last()
        self.assertTrue(hi.is_bot)
        self.assertIn(["human", "🙋 Talk to a person"], hi.buttons)
        self.press("status")
        self.assertIn("haven't applied", self.last().body)
        self.press("fees")
        self.assertIn("No upfront fees", self.last().body)
        self.client.post(reverse("chat_api_send", args=[self.conv.pk]), {"body": "how can I withdraw my money?"})
        self.assertIn("To withdraw", self.last().body)
        self.client.post(reverse("chat_api_send", args=[self.conv.pk]), {"body": "asdfgh"})
        self.assertIn("not sure", self.last().body)
        # nothing for staff to read while the assistant handles the chat
        from chat import staff_views
        self.assertEqual(staff_views.unread_support_count(), 0)

    def test_queue_take_reply_close_rate(self):
        from chat import support as SUP
        from chat.models import SupportTicket
        self.press("human")
        self.assertEqual(self.press("t:withdraw")["support"]["state"], "WAITING")
        self.client.post(reverse("chat_api_send", args=[self.conv.pk]), {"body": "My withdrawal is pending 3 days"})
        t = SupportTicket.objects.get()
        self.assertEqual((t.topic, t.question), ("withdraw", "My withdrawal is pending 3 days"))
        self.assertIn("number 1 in line", self.last().body)
        self.assertEqual(SUP.take(t, self.staff), "")
        self.assertIn("already took", SUP.take(t, self.staff2))             # first one wins
        m, err = SUP.staff_message(self.conv, self.staff2, "hello")
        self.assertIn("Emily is helping", err)
        m, err = SUP.staff_message(self.conv, self.staff, "Hi Maria, let me check.")
        j = self.client.get(reverse("chat_api_messages", args=[self.conv.pk])).json()
        sent = next(x for x in j["messages"] if x["id"] == m.pk)
        self.assertEqual(sent["sender"]["name"], "Emily · Support")
        self.assertIsNone(sent["sid"])
        self.assertEqual(j["support"], {"state": "ACTIVE", "agent": "Emily"})
        t.refresh_from_db()
        SUP.close(t, by="staff", staff=self.staff)
        self.assertEqual([b[0] for b in self.last().buttons], [f"rate:{n}" for n in range(1, 6)])
        self.press("rate:5")
        t.refresh_from_db()
        self.assertEqual((t.status, t.rating), ("CLOSED", 5))

    def test_calls_are_requested_not_rung(self):
        r = self.client.post(reverse("chat_api_call_start", args=[self.conv.pk]), {"offer": "x"})
        self.assertEqual(r.status_code, 400)
        r = self.client.post(reverse("chat_api_callback"), {"topic": "loan", "when": "AFTERNOON", "note": "after 2pm"}).json()
        self.assertEqual(r["call"]["when"], "Afternoon (12 – 5 PM)")
        self.assertFalse(self.client.post(reverse("chat_api_callback"), {"when": "ASAP"}).json()["new"])   # one at a time
        from chat import support as SUP
        from chat.models import CallbackRequest
        req = CallbackRequest.objects.get()
        self.assertEqual(SUP.take_call(req, self.staff), "")
        self.assertEqual(SUP.call_state(self.c)["by"], "Emily")
        SUP.finish_call(req, self.staff, "PHONE")
        self.assertIsNone(SUP.call_state(self.c))


class SupportDeskStaffTests(TestCase):
    """Staff side: desk page, take from the queue, notes, saved replies, transfer / close, status and call requests."""
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        from chat import support as SUP
        self.SUP = SUP
        self.c = client_user("09170000001", "Maria Santos", "maria")
        self.s1 = desk_staff(User.objects.create_user(phone="09990000001", password="pw", is_staff=True))
        self.s2 = desk_staff(User.objects.create_user(phone="09990000002", password="pw", is_staff=True))
        self.conv = S.support_conversation(self.c)
        SUP.press(self.conv, self.c, "t:withdraw")

    def as_(self, u):
        self.client.force_login(u)
        self.client.cookies["staff_sessionid"] = self.client.cookies["sessionid"].value

    def test_desk_queue_take_notes_replies_close(self):
        from chat.models import AgentProfile, SavedReply, SupportTicket, TicketNote
        self.as_(self.s1)
        self.client.post(reverse("staff_desk_me"), {"name": "Emily", "status": "ONLINE"})
        self.assertEqual(AgentProfile.objects.get(user=self.s1).name, "Emily")
        r = self.client.get(reverse("staff_chat"))
        self.assertContains(r, "Maria Santos")
        self.assertContains(r, "Withdrawal")
        self.client.post(reverse("staff_ticket_action", args=[self.conv.pk]), {"action": "take"})
        t = SupportTicket.objects.get()
        self.assertEqual((t.status, t.agent_id), ("ACTIVE", self.s1.pk))
        r = self.client.get(reverse("staff_chat_room", args=[self.conv.pk]))
        self.assertContains(r, "You are helping this client")
        self.client.post(reverse("staff_note_add", args=[self.conv.pk]), {"body": "Checked with bank"})
        self.assertTrue(TicketNote.objects.filter(body="Checked with bank").exists())
        self.client.post(reverse("staff_reply_save"), {"shortcut": "Bank Delay", "title": "Bank", "body": "Banks can take a day."})
        self.assertTrue(SavedReply.objects.filter(shortcut="bank-delay").exists())
        # another staff member cannot reply over Emily without taking over
        self.as_(self.s2)
        r = self.client.post(reverse("staff_chat_api_send", args=[self.conv.pk]), {"body": "hi"})
        self.assertEqual(r.status_code, 409)
        self.as_(self.s1)
        self.client.post(reverse("staff_ticket_action", args=[self.conv.pk]), {"action": "close"})
        self.assertEqual(SupportTicket.objects.get().status, "CLOSED")
        # notes never reach the client
        self.client.force_login(self.c)
        self.assertNotIn("Checked with bank", self.client.get(reverse("chat_room", args=[self.conv.pk])).content.decode())

    def test_transfer_and_release(self):
        from chat.models import AgentProfile, SupportTicket
        AgentProfile.objects.create(user=self.s2, name="Danny", status="ONLINE", last_seen=timezone.now())
        self.as_(self.s1)
        self.client.post(reverse("staff_ticket_action", args=[self.conv.pk]), {"action": "take"})
        self.client.post(reverse("staff_ticket_action", args=[self.conv.pk]), {"action": "transfer", "to": self.s2.pk})
        self.assertEqual(SupportTicket.objects.get().agent_id, self.s2.pk)
        self.as_(self.s2)
        self.client.post(reverse("staff_ticket_action", args=[self.conv.pk]), {"action": "release"})
        self.assertEqual(SupportTicket.objects.get().status, "WAITING")
        self.assertIn("Danny from our Support team is now helping you", list(self.conv.messages.values_list("body", flat=True)))

    def test_call_requests_desk(self):
        from chat.models import CallbackRequest
        self.SUP.request_call(self.c, "loan", "EVENING", "after work")
        self.as_(self.s1)
        r = self.client.get(reverse("staff_chat") + "?tab=calls")
        self.assertContains(r, "after work")
        req = CallbackRequest.objects.get()
        self.client.post(reverse("staff_chat_callback_take", args=[req.pk]))
        self.client.post(reverse("staff_chat_callback_done", args=[req.pk]), {"outcome": "NO_ANSWER"})
        self.assertEqual(CallbackRequest.objects.get().status, "OPEN")                   # back on the list
        self.client.post(reverse("staff_chat_callback_take", args=[req.pk]))
        self.client.post(reverse("staff_chat_callback_done", args=[req.pk]), {"outcome": "PHONE"})
        self.assertEqual((CallbackRequest.objects.get().status, CallbackRequest.objects.get().outcome), ("DONE", "PHONE"))

    def test_pulse_reports_queue(self):
        self.as_(self.s1)
        j = self.client.get(reverse("staff_chat_api_pulse")).json()
        self.assertEqual((j["queue"], j["newest"]["topic"]), (1, "Withdrawal"))


class EditableAssistantTests(TestCase):
    """The Boss edits the assistant's topics and messages on the Support desk; staff can only read them."""
    def setUp(self):
        self.c = client_user("09170000001", "Maria Santos", "maria")
        self.boss = User.objects.create_user(phone="09990000009", password="pw", is_staff=True, is_superuser=True)
        self.staff = desk_staff(User.objects.create_user(phone="09990000001", password="pw", is_staff=True))
        self.conv = S.support_conversation(self.c)

    def as_(self, u):
        self.client.force_login(u)
        self.client.cookies["staff_sessionid"] = self.client.cookies["sessionid"].value

    def press(self, key):
        from chat import support as SUP
        SUP.press(self.conv, self.c, key)
        return self.conv.messages.order_by("-id").first()

    def test_boss_edits_answers_and_messages(self):
        self.as_(self.boss)
        url = reverse("staff_assistant_topic", args=["fees"])
        self.assertContains(self.client.get(url), "Added when the client")
        self.client.post(url, {"label": "💯 Interest", "keywords": "interest, rate", "order": 50, "in_menu": "on", "active": "on",
                               "v_base": "Interest is {rate}% a month, {first_name}.", "v_own": ""})
        self.assertEqual(self.press("fees").body, "Interest is 0.3% a month, Maria.")
        self.client.post(reverse("staff_assistant_texts"), {"welcome": "Hello {first_name}!", "menu_prompt": ""})
        self.assertEqual(self.press("menu").body, "What can I help you with?")             # empty = default
        from chat import assistant as A
        self.assertEqual(A.text("welcome", {"first_name": "Maria"}), "Hello Maria!")
        self.client.post(url, {"action": "restore"})
        self.assertIn("No upfront fees", self.press("fees").body)

    def test_new_topic_in_menu_and_found_by_words(self):
        self.as_(self.boss)
        r = self.client.post(reverse("staff_assistant_new"), {
            "label": "🏦 Bank details", "keywords": "bank account, account number", "order": 70, "in_menu": "on", "active": "on",
            "answer": "We send money only to the account in your **payment method**.",
            "link1_label": "🏦 Payment method", "link1_page": "payment_method", "link2_label": "Evil", "link2_page": "custom",
            "link2_url": "javascript:alert(1)"})
        self.assertContains(r, "Button 2")                                               # unsafe link refused
        self.client.post(reverse("staff_assistant_new"), {
            "label": "🏦 Bank details", "keywords": "bank account, account number", "order": 70, "in_menu": "on", "active": "on",
            "answer": "We send money only to the account in your **payment method**.",
            "link1_label": "🏦 Payment method", "link1_page": "payment_method"})
        from chat.models import FaqTopic
        t = FaqTopic.objects.get(label="🏦 Bank details")
        self.assertIn([t.key, "🏦 Bank details"], self.press("menu").buttons)
        self.client.force_login(self.c)
        self.client.post(reverse("chat_api_send", args=[self.conv.pk]), {"body": "what is your account number?"})
        m = self.conv.messages.order_by("-id").first()
        self.assertIn("payment method", m.body)
        self.assertIn([reverse("payment_method"), "🏦 Payment method"], m.buttons)

    def test_desk_staff_can_edit_and_their_name_is_kept(self):
        from chat.models import AgentProfile, AssistantText, FaqTopic
        AgentProfile.objects.create(user=self.staff, name="Danny")
        self.as_(self.staff)                                        # has the Support desk permission
        self.client.post(reverse("staff_assistant_topic", args=["apply"]), {
            "label": "📝 Apply now", "answer": "Apply in 3 steps.", "order": 20, "in_menu": "on", "active": "on"})
        t = FaqTopic.objects.get(key="apply")
        self.assertEqual((t.label, t.updated_by_id), ("📝 Apply now", self.staff.pk))
        self.client.post(reverse("staff_assistant_texts"), {"welcome": "Hi {first_name}!"})
        self.assertEqual(AssistantText.objects.get(key="welcome").updated_by_id, self.staff.pk)
        self.assertContains(self.client.get(reverse("staff_chat") + "?tab=assistant"), "edited by")

    def test_staff_without_desk_permission_cannot_change(self):
        plain = User.objects.create_user(phone="09990000007", password="pw", is_staff=True)
        self.as_(plain)
        self.client.post(reverse("staff_assistant_topic", args=["apply"]), {"label": "hacked", "answer": "x"})
        self.client.post(reverse("staff_assistant_texts"), {"welcome": "hacked"})
        from chat.models import AssistantText, FaqTopic
        self.assertNotEqual(FaqTopic.objects.get(key="apply").label, "hacked")
        self.assertFalse(AssistantText.objects.exists())


class StaffPermissionTests(TestCase):
    """Support desk and Verifications only for staff accounts the Boss allowed in /admin → Staff accounts."""
    def setUp(self):
        self.c = client_user("09170000001", "Maria Santos", "maria")
        self.conv = S.support_conversation(self.c)
        self.plain = User.objects.create_user(phone="09990000005", password="pw", is_staff=True)
        self.boss = User.objects.create_user(phone="09990000009", password="pw", is_staff=True, is_superuser=True)

    def as_(self, u):
        self.client.force_login(u)
        self.client.cookies["staff_sessionid"] = self.client.cookies["sessionid"].value

    def test_staff_without_permission_are_told(self):
        self.as_(self.plain)
        for url in (reverse("staff_chat"), reverse("staff_chat_room", args=[self.conv.pk]), reverse("staff_verify")):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 403, url)
            self.assertContains(r, "have permission", status_code=403)
        r = self.client.post(reverse("staff_chat_api_send", args=[self.conv.pk]), {"body": "hi"})
        self.assertEqual(r.status_code, 403)
        self.assertFalse(r.json()["ok"])
        self.assertEqual(self.client.get(reverse("staff_chat_api_pulse")).status_code, 403)
        r = self.client.get(reverse("staff_dashboard"))
        self.assertContains(r, "Support desk 🔒")
        self.assertNotContains(r, "staffCallBanner")

    def test_boss_always_allowed(self):
        self.as_(self.boss)
        self.assertEqual(self.client.get(reverse("staff_chat")).status_code, 200)
        self.assertEqual(self.client.get(reverse("staff_verify")).status_code, 200)

    def test_admin_staff_account_form_grants_pages_and_name(self):
        from accounts.admin import StaffAccountForm
        from accounts.models import StaffAccount
        acct = StaffAccount.objects.get(pk=self.plain.pk)
        form = StaffAccountForm({"phone": acct.phone, "is_staff": "on", "is_active": "on", "support_desk": "on",
                                 "agent_name": "Danny"}, instance=acct)
        self.assertTrue(form.is_valid(), form.errors)
        user = form.save()
        form.apply_chat_access(user)
        user = User.objects.get(pk=user.pk)
        self.assertTrue(user.has_perm("chat.use_support_desk"))
        self.assertFalse(user.has_perm("chat.review_verifications"))
        self.assertEqual(user.agent_profile.name, "Danny")
        self.as_(user)
        self.assertEqual(self.client.get(reverse("staff_chat")).status_code, 200)
        self.assertEqual(self.client.get(reverse("staff_verify")).status_code, 403)
        self.assertEqual(self.client.get(reverse("staff_storage")).status_code, 403)
        form = StaffAccountForm({"phone": acct.phone, "is_staff": "on", "is_active": "on", "storage": "on"}, instance=user)
        self.assertTrue(form.is_valid())
        form.apply_chat_access(form.save())
        user = User.objects.get(pk=user.pk)
        self.assertTrue(user.has_perm("chat.manage_storage"))
        self.as_(user)
        self.assertEqual(self.client.get(reverse("staff_storage")).status_code, 200)
        # the Boss sees it in the staff list and can take it away again
        form = StaffAccountForm({"phone": acct.phone, "is_staff": "on", "is_active": "on"}, instance=user)
        self.assertTrue(form.is_valid())
        form.apply_chat_access(form.save())
        self.assertFalse(User.objects.get(pk=user.pk).has_perm("chat.use_support_desk"))


class StorageAndCleanupTests(TestCase):
    """Dec 2026 cost plan: photo previews, MP3 voice, old media clean-up, daily limits, Boss storage page, S3 switch."""
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.a = client_user("09170000001", "Ana Cruz", "ana")
        self.b = client_user("09170000002", "Ben Reyes", "ben")
        self.d = S.direct_conversation(self.a, self.b)
        self.sup = S.support_conversation(self.a)
        self.client.force_login(self.a)

    def send(self, conv, **data):
        return self.client.post(reverse("chat_api_send", args=[conv.pk]), data)

    def photo(self, conv):
        return self.send(conv, kind="IMAGE", image=_jpeg(size=(2000, 1500)))

    def test_photo_gets_small_preview_and_size(self):
        m = self.photo(self.d).json()["message"]
        row = Message.objects.get(pk=m["id"])
        self.assertTrue(row.thumb and row.image and row.image_size > 0)
        self.assertNotEqual(m["thumb"], m["image"])
        from PIL import Image
        with row.thumb.open() as f:
            self.assertLessEqual(max(Image.open(f).size), 480)
        with row.image.open() as f:
            self.assertLessEqual(max(Image.open(f).size), 1280)

    def test_heic_photo_from_iphone_or_mac_sends(self):
        """Owner (Dec 2026, "Not sent · tap to retry"): Chrome cannot shrink HEIC photos in the page, so the server opens them."""
        import io
        import pillow_heif
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        buf = io.BytesIO()
        pillow_heif.from_pillow(Image.new("RGB", (64, 48), (10, 36, 112))).save(buf, format="HEIF")
        r = self.send(self.d, image=SimpleUploadedFile("IMG_0001.HEIC", buf.getvalue(), content_type="image/heic"))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["message"]["image"])
        # not a picture after all: like Telegram it still arrives, as a file
        r = self.send(self.d, image=SimpleUploadedFile("scan.jpg", b"not a photo", content_type="image/jpeg"))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()["message"]["kind"], r.json()["message"]["file_name"]), ("FILE", "scan.jpg"))

    def test_mp3_voice_is_accepted(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        # MPEG-2 layer III, 32 kbps, 16 kHz frame header; 3 s at 32 kbps = 12,000 bytes
        mp3 = bytes([0xFF, 0xF3, 0x40, 0xC4]) + b"\x00" * 11996
        m = self.send(self.d, kind="AUDIO", file=SimpleUploadedFile("v.mp3", mp3, content_type="audio/mpeg")).json()["message"]
        self.assertEqual((m["kind"], m["duration"]), ("AUDIO", 3))
        self.assertTrue(m["file"].endswith(".mp3"))
        bad = bytes([0xFF, 0xF3, 0xF0, 0xC4]) + b"\x00" * 100        # bitrate index 15 = invalid
        self.assertEqual(self.send(self.d, kind="AUDIO", file=SimpleUploadedFile("v.mp3", bad)).status_code, 400)

    def test_old_media_expires_text_stays(self):
        from chat import housekeeping as H
        self.send(self.d, body="hello")
        p1 = self.photo(self.d).json()["message"]["id"]
        p2 = self.photo(self.sup).json()["message"]["id"]
        name = Message.objects.get(pk=p1).image.name
        old = timezone.now() - timedelta(days=200)
        Message.objects.filter(pk__in=[p1, p2]).update(created_at=old)
        Message.objects.filter(pk=p1).update(body="caption")
        self.assertEqual(H.expire_old_media(), 0)                          # default: keep forever (owner)
        Message.objects.filter(pk__in=[p1, p2]).update(created_at=timezone.now() - timedelta(days=4000))
        self.assertEqual(H.expire_old_media(), 0)
        Message.objects.filter(pk__in=[p1, p2]).update(created_at=old)
        from chat.models import Housekeeping
        Housekeeping.objects.filter(pk=1).update(client_days=183, support_days=730)
        self.assertEqual(H.expire_old_media(), 1)                          # Support photo is kept for 2 years
        m = Message.objects.get(pk=p1)
        self.assertTrue(m.media_expired)
        self.assertFalse(m.image or m.thumb)
        self.assertEqual(m.body, "caption")
        from django.core.files.storage import default_storage
        self.assertFalse(default_storage.exists(name))
        data = S.serialize(m, self.a)
        self.assertTrue(data["expired"])
        Message.objects.filter(pk=p2).update(created_at=timezone.now() - timedelta(days=800))
        self.assertEqual(H.expire_old_media(), 1)
        # forwarding an expired photo is refused
        self.assertEqual(H.expire_old_media(), 0)

    def test_forwarded_copy_keeps_file_when_original_expires(self):
        from chat import housekeeping as H
        from django.core.files.storage import default_storage
        from chat.models import Housekeeping
        H.state()
        Housekeeping.objects.filter(pk=1).update(client_days=183)
        p = self.photo(self.d).json()["message"]["id"]
        S.forward(Message.objects.get(pk=p), self.a, self.sup)
        copy = Message.objects.filter(conversation=self.sup, kind=Message.IMAGE).get()
        Message.objects.filter(pk=p).update(created_at=timezone.now() - timedelta(days=200))
        H.expire_old_media()
        self.assertTrue(default_storage.exists(copy.image.name))
        self.assertTrue(default_storage.exists(copy.thumb.name))

    def test_deleting_messages_for_good_removes_files(self):
        from django.core.files.storage import default_storage
        p = self.photo(self.d).json()["message"]["id"]
        m = Message.objects.get(pk=p)
        names = [m.image.name, m.thumb.name]
        m.delete()
        for n in names:
            self.assertFalse(default_storage.exists(n))

    def test_daily_limits(self):
        from chat import housekeeping as H
        from django.core.files.uploadedfile import SimpleUploadedFile
        Message.objects.bulk_create([Message(conversation=self.d, sender=self.a, kind=Message.FILE, file_name="x.pdf")
                                     for _ in range(H.DAILY_FILES)])
        ok = SimpleUploadedFile("a.pdf", b"%PDF-1.4 hi", content_type="application/pdf")
        r = self.send(self.d, kind="FILE", file=ok)
        self.assertEqual(r.status_code, 429)
        self.assertIn("documents a day", r.json()["error"])
        self.assertTrue(self.send(self.d, body="text is never limited").json()["ok"])
        Message.objects.bulk_create([Message(conversation=self.d, sender=self.a, kind=Message.AUDIO, duration=2)
                                     for _ in range(H.DAILY_MEDIA)])
        self.assertIn("photos and voice", self.photo(self.d).json()["error"])
        # yesterday's uploads do not count
        Message.objects.filter(sender=self.a).update(created_at=timezone.now() - timedelta(days=1, hours=1))
        self.assertTrue(self.photo(self.d).json()["ok"])

    def test_maybe_run_only_every_30_minutes(self):
        from chat import housekeeping as H
        from chat.models import Housekeeping
        H.maybe_run()
        first = Housekeeping.objects.get(pk=1).last_run
        self.assertIsNotNone(first)
        H.maybe_run()
        self.assertEqual(Housekeeping.objects.get(pk=1).last_run, first)
        Housekeeping.objects.filter(pk=1).update(last_run=timezone.now() - timedelta(minutes=31))
        self.client.get(reverse("chat_api_pulse"))
        self.assertGreater(Housekeeping.objects.get(pk=1).last_run, first)

    def test_storage_page_is_boss_only(self):
        staff = desk_staff(User.objects.create_user(phone="09990000001", password="pw", is_staff=True))
        boss = User.objects.create_user(phone="09990000009", password="pw", is_staff=True, is_superuser=True)
        self.photo(self.d)
        for u, code in ((staff, 403), (boss, 200)):
            self.client.force_login(u)
            self.client.cookies["staff_sessionid"] = self.client.cookies["sessionid"].value
            r = self.client.get(reverse("staff_storage"))
            self.assertEqual(r.status_code, code)
        self.assertContains(r, "Photos")
        self.assertContains(r, "keep forever")
        self.assertNotContains(r, "Run clean-up now")
        r = self.client.post(reverse("staff_storage"), {"action": "keep", "client_days": "999", "support_days": "0"}, follow=True)
        self.assertContains(r, "Choose a keep time")
        r = self.client.post(reverse("staff_storage"), {"action": "keep", "client_days": "365", "support_days": "0"}, follow=True)
        from chat.models import Housekeeping
        self.assertEqual((Housekeeping.objects.get(pk=1).client_days, Housekeeping.objects.get(pk=1).support_days), (365, 0))
        self.assertContains(r, "Run clean-up now")
        r = self.client.post(reverse("staff_storage"), {"action": "alert", "alert_gb": "1"})
        from chat.models import Housekeeping
        self.assertEqual(Housekeeping.objects.get(pk=1).alert_gb, 1)
        r = self.client.post(reverse("staff_storage"), {"action": "cleanup"}, follow=True)
        self.assertContains(r, "Clean-up done")
        self.assertNotContains(self.client.get(reverse("staff_chat")), "Storage 🔒")
        self.client.force_login(staff)
        self.client.cookies["staff_sessionid"] = self.client.cookies["sessionid"].value
        self.assertContains(self.client.get(reverse("staff_chat")), "Storage 🔒")
        # the Boss ticks "Storage page" for this staff account → they can open it
        from django.contrib.auth.models import Permission
        staff.user_permissions.add(Permission.objects.get(codename="manage_storage"))
        staff = User.objects.get(pk=staff.pk)
        self.client.force_login(staff)
        self.client.cookies["staff_sessionid"] = self.client.cookies["sessionid"].value
        self.assertEqual(self.client.get(reverse("staff_storage")).status_code, 200)
        self.assertNotContains(self.client.get(reverse("staff_chat")), "Storage 🔒")

    def test_s3_switch_routes_new_files_and_signs_links(self):
        from unittest import mock
        from django.core.files.base import ContentFile
        from chat import storage as ST
        env = {"CHAT_S3_ENDPOINT": "https://sgp1.digitaloceanspaces.com", "CHAT_S3_REGION": "sgp1",
               "CHAT_S3_BUCKET": "loan-chat", "CHAT_S3_KEY": "KEY", "CHAT_S3_SECRET": "SECRET"}
        self.assertFalse(ST.s3_enabled())
        with mock.patch.dict("os.environ", env):
            ST._s3 = None
            self.assertTrue(ST.s3_enabled())
            hs = ST.attachment_storage()
            with mock.patch("storages.backends.s3.S3Storage.save", return_value="chat_files/a.pdf") as save:
                self.assertEqual(hs.save("chat_files/a.pdf", ContentFile(b"x")), "s3/chat_files/a.pdf")
                save.assert_called_once()
            link = hs.url("s3/chat_files/a.pdf")
            self.assertIn("loan-chat.sgp1.digitaloceanspaces.com/chat_files/a.pdf", link)
            self.assertIn("X-Amz-Signature", link)
            self.assertIn("X-Amz-Expires=43200", link)
            self.assertEqual(hs.url("s3/chat_files/a.pdf"), link)          # reused from the cache
            # older files keep opening from where they were saved
            self.assertNotIn("digitaloceanspaces", hs.url("chat_files/old.pdf"))
        ST._s3 = None

    def test_broken_space_falls_back_skips_for_a_while_and_shows_the_reason(self):
        """Owner (Dec 2026, "we can not send image"): a refusing or hanging Space must never stop photos; after one failure
        this process skips the Space for a while, and the Storage page shows the last problem."""
        from unittest import mock
        from django.core.files.base import ContentFile
        from chat import storage as ST
        from chat.models import Housekeeping
        env = {"CHAT_S3_ENDPOINT": "https://sgp1.digitaloceanspaces.com", "CHAT_S3_REGION": "sgp1",
               "CHAT_S3_BUCKET": "loan-chat", "CHAT_S3_KEY": "KEY", "CHAT_S3_SECRET": "SECRET"}
        with mock.patch.dict("os.environ", env):
            ST._s3 = None
            hs = ST.attachment_storage()
            with mock.patch("storages.backends.s3.S3Storage.save", side_effect=OSError("timed out")) as save:
                self.assertFalse(hs.save("chat_files/a.pdf", ContentFile(b"x")).startswith("s3/"))
                self.assertFalse(hs.save("chat_files/b.pdf", ContentFile(b"y")).startswith("s3/"))
                self.assertEqual(save.call_count, 1)                    # the second file did not wait on the Space
            self.assertIn("DigitalOcean Spaces refused", Housekeeping.objects.get().problem)
            ST._down_until = 0.0
        self.assertEqual(ST.signed_url("chat_files/a.pdf"), "")          # settings removed: no crash, no link
        ST._s3 = None


class AwayAccountTests(TestCase):
    """Owner (Dec 2026): like Telegram, a client away for 3 months loses the CHAT account only (warned 7 days before);
    website account, loans and the Support chat stay."""
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.a = client_user("09170000001", "Ana Cruz", "ana")
        self.b = client_user("09170000002", "Ben Reyes", "ben")
        self.c = client_user("09170000003", "Cara Lim", "cara")
        self.d = S.direct_conversation(self.a, self.b)
        S.post(self.d, self.a, Message.TEXT, "hi Ben")
        self.g = S.create_group(self.a, "Friends", [self.b, self.c])
        S.post(self.g, self.a, Message.TEXT, "hello group")
        self.sup = S.support_conversation(self.a)
        S.post(self.sup, self.a, Message.TEXT, "my question")
        Follow.objects.create(follower=self.a, following=self.b)
        Follow.objects.create(follower=self.b, following=self.a)

    def away(self, user, days):
        t = timezone.now() - timedelta(days=days)
        ChatProfile.objects.filter(user=user).update(last_seen=t, created_at=t)
        User.objects.filter(pk=user.pk).update(last_login=t)

    def test_warn_then_delete_chat_account_only(self):
        from chat import housekeeping as H
        from chat.models import Housekeeping
        self.away(self.a, 60)
        self.assertEqual(H.delete_away_accounts(), (0, 0))
        self.away(self.a, 85)                                         # 83+ days: warned, not deleted
        self.assertEqual(H.delete_away_accounts(), (1, 0))
        warn = Message.objects.filter(conversation=self.sup, is_bot=True).order_by("-id").first()
        self.assertIn("will be deleted on", warn.body)
        self.assertIn("NOT affected", warn.body)
        self.assertEqual(H.delete_away_accounts(), (0, 0))            # warned only once
        self.away(self.a, 95)                                          # 3 months, but warned only just now: wait 7 days
        self.assertEqual(H.delete_away_accounts(), (0, 0))
        ChatProfile.objects.filter(user=self.a).update(delete_warned_at=timezone.now() - timedelta(days=8))
        self.assertEqual(H.delete_away_accounts(), (0, 1))
        self.a.refresh_from_db()
        self.assertTrue(self.a.is_active)                              # website account untouched
        self.assertIsNone(S.profile_of(self.a))
        self.assertFalse(ChatProfile.objects.filter(handle="ana").exists())
        self.assertFalse(Follow.objects.filter(follower=self.a).exists() or Follow.objects.filter(following=self.a).exists())
        # left groups and private chats; others keep the messages as "Deleted Account"
        self.assertFalse(Membership.objects.filter(user=self.a).exclude(conversation=self.sup).exists())
        self.assertEqual(Membership.objects.get(conversation=self.g, user=self.b).role, Membership.OWNER)
        hi = Message.objects.get(body="hi Ben")
        self.assertIsNone(hi.sender_id)
        self.assertEqual(S.serialize(hi, self.b)["sender"]["name"], "Deleted Account")
        self.assertEqual(S.header_of(self.d, self.b)["name"], "Deleted Account")
        mem_b = Membership.objects.get(conversation=self.d, user=self.b)
        self.assertFalse(S.can(self.d, mem_b, "send"))
        self.client.force_login(self.b)
        self.assertEqual(self.client.post(reverse("chat_api_send", args=[self.d.pk]), {"body": "hello?"}).status_code, 403)
        # Support chat kept for the company, with a note
        self.assertTrue(Membership.objects.filter(conversation=self.sup, user=self.a).exists())
        self.assertTrue(Message.objects.filter(conversation=self.sup, body="my question", sender=self.a).exists())
        self.assertTrue(Message.objects.filter(conversation=self.sup, kind=Message.SYSTEM, body__contains="Chat account deleted").exists())
        self.assertEqual(Housekeeping.objects.get(pk=1).accounts_deleted, 1)
        # the client comes back: a new chat account, and a fresh private chat with Ben
        ChatProfile.objects.create(user=self.a, display_name="Ana New", handle="ana2")
        new = S.direct_conversation(self.a, self.b)
        self.assertNotEqual(new.pk, self.d.pk)
        self.assertFalse(new.messages.exists())

    def test_coming_back_online_cancels_the_warning(self):
        from chat import housekeeping as H
        self.away(self.a, 85)
        H.delete_away_accounts()
        self.assertIsNotNone(ChatProfile.objects.get(user=self.a).delete_warned_at)
        self.client.force_login(self.a)
        self.client.get(reverse("chat_api_pulse"))                     # any client page's background check
        self.assertIsNone(ChatProfile.objects.get(user=self.a).delete_warned_at)
        # away again much later: a fresh warning first, never a deletion straight away
        self.away(self.a, 200)
        ChatProfile.objects.filter(user=self.a).update(delete_warned_at=timezone.now() - timedelta(days=300))
        self.assertEqual(H.delete_away_accounts(), (1, 0))
        self.assertIsNotNone(S.profile_of(User.objects.get(pk=self.a.pk)))

    def test_recent_login_counts_as_online_and_never_setting(self):
        from chat import housekeeping as H
        from chat.models import Housekeeping
        self.away(self.a, 200)
        User.objects.filter(pk=self.a.pk).update(last_login=timezone.now() - timedelta(days=2))
        self.assertEqual(H.delete_away_accounts(), (0, 0))
        User.objects.filter(pk=self.a.pk).update(last_login=None)
        H.state()
        Housekeeping.objects.filter(pk=1).update(inactive_days=0)
        self.assertEqual(H.delete_away_accounts(), (0, 0))

    def test_storage_page_setting_and_profile_notice(self):
        from chat.models import Housekeeping
        boss = User.objects.create_user(phone="09990000009", password="pw", is_staff=True, is_superuser=True)
        self.client.force_login(boss)
        self.client.cookies["staff_sessionid"] = self.client.cookies["sessionid"].value
        r = self.client.get(reverse("staff_storage"))
        self.assertContains(r, "3 months")
        r = self.client.post(reverse("staff_storage"), {"action": "away", "inactive_days": "180"}, follow=True)
        self.assertEqual(Housekeeping.objects.get(pk=1).inactive_days, 180)
        self.assertContains(r, "6 months")
        self.client.force_login(self.a)
        self.assertContains(self.client.get(reverse("chat_me")), "not online for 6 months")


class PrivateStorageSetupTests(TestCase):
    """DigitalOcean Spaces settings are forgiving, and a broken storage never stops a photo from being sent."""
    ENV = {"CHAT_S3_ENDPOINT": "https://mana-system2.sgp1.digitaloceanspaces.com/", "CHAT_S3_BUCKET": " mana-system2 ",
           "CHAT_S3_KEY": "k", "CHAT_S3_SECRET": "s", "CHAT_S3_REGION": "us-east-1"}

    def setUp(self):
        from django.core.cache import cache
        from chat import storage as ST
        cache.clear()
        ST._s3 = None
        self.addCleanup(setattr, ST, "_s3", None)

    def test_bucket_address_pasted_as_endpoint_is_corrected(self):
        import os
        from unittest import mock
        from chat.storage import clean_endpoint, s3_settings
        self.assertEqual(clean_endpoint("sgp1.digitaloceanspaces.com"), "https://sgp1.digitaloceanspaces.com")
        self.assertEqual(clean_endpoint("https://SGP1.digitaloceanspaces.com/mana-system2"), "https://sgp1.digitaloceanspaces.com")
        with mock.patch.dict(os.environ, self.ENV):
            cfg = s3_settings()
        self.assertEqual((cfg["CHAT_S3_ENDPOINT"], cfg["CHAT_S3_BUCKET"], cfg["CHAT_S3_REGION"]),
                         ("https://sgp1.digitaloceanspaces.com", "mana-system2", "sgp1"))

    def test_photo_still_sends_when_private_storage_fails(self):
        import os
        from unittest import mock
        from chat import storage as ST
        from botocore.exceptions import ClientError
        a, b = client_user("09170000001", "Ana", "ana"), client_user("09170000002", "Ben", "ben")
        conv = S.direct_conversation(a, b)
        broken = mock.Mock()
        broken.save.side_effect = ClientError({"Error": {"Code": "SignatureDoesNotMatch", "Message": "x"}}, "PutObject")
        self.client.force_login(a)
        with mock.patch.dict(os.environ, self.ENV), mock.patch.object(ST, "_s3_storage", return_value=broken):
            r = self.client.post(reverse("chat_api_send", args=[conv.pk]), {"image": _jpeg()})
            self.assertEqual(r.status_code, 200)
            m = Message.objects.get(pk=r.json()["message"]["id"])
            self.assertFalse(m.image.name.startswith("s3/"))
            self.assertTrue(m.image.storage.exists(m.image.name))
            ok, text = ST.check()
        self.assertFalse(ok)
        self.assertIn("CHAT_S3_SECRET", text)

    def test_signed_links_are_the_same_in_every_process_and_match_boto(self):
        import datetime
        import os
        from unittest import mock
        from chat import storage as ST
        env = dict(self.ENV, CHAT_S3_KEY="DO00KEY", CHAT_S3_SECRET="se/cr+et")
        with mock.patch.dict(os.environ, env):
            now = 1764900000
            a = ST.signed_url("chat_images/a b(1).webp", now)
            self.assertEqual(a, ST.signed_url("chat_images/a b(1).webp", now + 600))      # same 4-hour window
            self.assertNotEqual(a, ST.signed_url("chat_images/a b(1).webp", now + ST.LINK_REUSE))
            t = datetime.datetime.fromtimestamp(now - now % ST.LINK_REUSE, datetime.timezone.utc).replace(tzinfo=None)
            with mock.patch("botocore.auth.get_current_datetime", return_value=t):
                self.assertEqual(a, ST._s3_storage().url("chat_images/a b(1).webp"))
            self.assertTrue(a.startswith("https://mana-system2.sgp1.digitaloceanspaces.com/chat_images/a%20b%281%29.webp?"))

    def test_pages_are_sent_compressed(self):
        u = client_user("09170000001", "Ana", "ana")
        self.client.force_login(u)
        r = self.client.get(reverse("chat_inbox"), HTTP_ACCEPT_ENCODING="gzip")
        self.assertEqual(r.get("Content-Encoding"), "gzip")


class OfficialAccountTests(TestCase):
    """Company accounts made in /admin: Official badge, contact link, client-type login."""
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.boss = User.objects.create_superuser(phone="09990000009", password="pw-12345678")
        self.client.force_login(self.boss)
        self.client.cookies["admin_sessionid"] = self.client.cookies["sessionid"].value
        r = self.client.post(reverse("admin:accounts_officialaccount_add"), {
            "phone": "09180000000", "login_password": "office-pass-1", "is_active": "on",
            "display_name": "Loan Portal Support", "handle": "loanportal.support", "bio": "We answer every day"})
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["adminform"].form.errors)
        self.off = User.objects.get(phone="09180000000")
        self.client.logout()
        self.ana = client_user("09170000001", "Ana Cruz", "ana")

    def test_admin_creates_a_client_type_official_account(self):
        p = self.off.chat_profile
        self.assertTrue(p.is_official)
        self.assertEqual((p.handle, p.display_name), ("loanportal.support", "Loan Portal Support"))
        self.assertFalse(self.off.is_staff or self.off.is_superuser)
        self.assertTrue(S.is_client(self.off) and self.off.check_password("office-pass-1"))
        self.assertEqual(p.contact_path, "/chat/o/loanportal.support/")

    def test_contact_link_after_login_opens_the_chat(self):
        link = "/chat/o/loanportal.support/"
        r = self.client.get(link)
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login/", r["Location"])
        self.client.get(r["Location"])                                  # the login page keeps the link
        r = self.client.post("/login/", {"phone": "09170000001", "password": "pw-12345678"})
        self.assertEqual(r["Location"], link)
        r = self.client.get(link)
        conv = Conversation.objects.get(kind=Conversation.DIRECT, memberships__user=self.ana)
        self.assertRedirects(r, reverse("chat_room", args=[conv.pk]), fetch_redirect_response=False)
        self.assertTrue(conv.memberships.filter(user=self.off).exists())
        room = self.client.get(reverse("chat_room", args=[conv.pk]))
        self.assertContains(room, "Official</span>")

    def test_only_official_accounts_have_a_link(self):
        client_user("09170000002", "Ben", "ben")
        self.client.force_login(self.ana)
        self.assertEqual(self.client.get("/chat/o/ben/").status_code, 404)

    def test_badge_and_photo_for_everyone(self):
        from django.core.files.base import ContentFile
        p = self.off.chat_profile
        p.photo.save("x.webp", ContentFile(_jpeg().read()), save=True)
        card = S.person(self.off, self.ana)
        self.assertTrue(card["official"])
        self.assertTrue(card["photo"])                                  # no need to follow each other
        self.assertFalse(card["photo_locked"])

    def test_clients_cannot_look_official(self):
        self.client.force_login(self.ana)
        r = self.client.post(reverse("chat_setup"), {"display_name": "Official Helpdesk", "handle": "ana"})
        self.assertContains(r, "official accounts")
        r = self.client.post(reverse("chat_setup"), {"display_name": "Ana", "handle": "loanportal_help"})
        self.assertContains(r, "reserved")

    def test_official_changes_name_and_photo_but_not_username(self):
        self.client.force_login(self.off)
        self.client.post(reverse("chat_setup"), {"display_name": "Emily · Support", "handle": "someone", "bio": "new bio",
                                                 "photo": _jpeg()})
        p = ChatProfile.objects.get(user=self.off)
        self.assertEqual((p.display_name, p.handle, p.bio), ("Emily · Support", "loanportal.support", "new bio"))
        self.assertTrue(p.photo)
        self.assertTrue(p.is_official)
        page = self.client.get(reverse("chat_profile", args=["loanportal.support"]))
        self.assertContains(page, "Your contact link")
        self.assertContains(page, "/chat/o/loanportal.support/")

    def test_official_accounts_are_never_deleted_for_being_away(self):
        from chat import housekeeping as H
        old = timezone.now() - timedelta(days=400)
        ChatProfile.objects.update(last_seen=old, created_at=old)
        User.objects.update(last_login=old)
        self.assertNotIn(self.off.chat_profile.pk, list(H._away_since(timezone.now()).values_list("pk", flat=True)))


class AllFileTypesTests(TestCase):
    """Owner (Dec 2026): "support all the image and files like Telegram, I don't want to meet this issue again"."""
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.a = client_user("09170000001", "Ana Cruz", "ana")
        self.b = client_user("09170000002", "Ben Reyes", "ben")
        self.d = S.direct_conversation(self.a, self.b)
        self.client.force_login(self.a)

    def send(self, **data):
        from django.core.cache import cache
        cache.clear()                                  # the 30-a-minute send limit is not what these tests are about
        return self.client.post(reverse("chat_api_send", args=[self.d.pk]), data)

    def pic(self, fmt, mode="RGB", size=(40, 30), **save):
        import io
        from PIL import Image
        im = Image.new(mode, size, (10, 36, 112, 128) if mode == "RGBA" else ((10, 36, 112) if mode in ("RGB",) else 7))
        buf = io.BytesIO()
        if fmt == "HEIF":
            import pillow_heif
            pillow_heif.from_pillow(im.convert("RGB")).save(buf, format="HEIF")
        else:
            im.save(buf, format=fmt, **save)
        return buf.getvalue()

    def test_every_photo_type_arrives_as_a_photo(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        cases = [("a.jpg", self.pic("JPEG")), ("a.png", self.pic("PNG", "RGBA")), ("a.webp", self.pic("WEBP")),
                 ("a.gif", self.pic("GIF", "P")), ("a.bmp", self.pic("BMP")), ("a.tiff", self.pic("TIFF", "I;16")),
                 ("a.avif", self.pic("AVIF")), ("a.ico", self.pic("ICO", size=(32, 32))), ("cmyk.jpg", self.pic("JPEG", "CMYK")),
                 ("IMG_1.HEIC", self.pic("HEIF")), ("gray.png", self.pic("PNG", "L")), ("a.jp2", self.pic("JPEG2000")),
                 ("a.tga", self.pic("TGA"))]
        for name, data in cases:
            r = self.send(image=SimpleUploadedFile(name, data, content_type="application/octet-stream"))
            self.assertEqual(r.status_code, 200, (name, r.content))
            self.assertEqual(r.json()["message"]["kind"], "IMAGE", name)

    def test_transparent_png_stays_transparent_and_gif_stays_animated(self):
        import io
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        m = self.send(image=SimpleUploadedFile("logo.png", self.pic("PNG", "RGBA"))).json()["message"]
        with Message.objects.get(pk=m["id"]).image.open() as f:
            self.assertEqual(Image.open(f).mode, "RGBA")
        frames = [Image.new("RGB", (60, 40), c) for c in ((255, 0, 0), (0, 255, 0), (0, 0, 255))]
        buf = io.BytesIO()
        frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=120, loop=0)
        m = self.send(image=SimpleUploadedFile("fun.gif", buf.getvalue())).json()["message"]
        with Message.objects.get(pk=m["id"]).image.open() as f:
            im = Image.open(f)
            self.assertTrue(getattr(im, "is_animated", False))
            self.assertEqual(im.n_frames, 3)

    def test_not_a_picture_is_sent_as_a_file(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10"/></svg>'
        r = self.send(image=SimpleUploadedFile("logo.svg", svg, content_type="image/svg+xml"), body="our logo")
        self.assertEqual(r.json()["message"]["kind"], "FILE")
        self.assertEqual(Message.objects.filter(conversation=self.d).last().body, "our logo")     # caption kept

    def test_any_file_type_but_programs(self):
        import io
        import zipfile
        from django.core.files.uploadedfile import SimpleUploadedFile
        ok = [("Report 2026.pdf", b"%PDF-1.4 x"), ("notes.txt", b"hello"), ("list.csv", b"a,b\n1,2"),
              ("photos.zip", self._zip({"a.txt": "x"})), ("clip.mp4", b"\x00\x00\x00\x18ftypmp42"), ("song.mp3", b"ID3\x03"),
              ("old.doc", b"\xd0\xcf\x11\xe0xxxx"), ("deck.key", b"anything"), ("README", b"no extension"),
              ("contract.docx", self._zip({"word/document.xml": "<w/>"})), ("café menu.odt", b"PK\x03\x04odt")]
        for name, data in ok:
            r = self.send(kind="FILE", file=SimpleUploadedFile(name, data))
            self.assertEqual(r.status_code, 200, (name, r.content))
            self.assertEqual(r.json()["message"]["file_name"], name)
        bad = [("setup.exe", b"MZ\x90\x00"), ("invoice.pdf", b"MZ\x90\x00"), ("page.html", b"<html>"),
               ("app.apk", b"PK\x03\x04"), ("bonus.zip", self._zip({"AndroidManifest.xml": "x", "classes.dex": "x"})),
               ("run.bat", b"echo"), ("empty.pdf", b"")]
        for name, data in bad:
            r = self.send(kind="FILE", file=SimpleUploadedFile(name, data))
            self.assertEqual(r.status_code, 400, name)
        big = SimpleUploadedFile("big.zip", b"0")
        big.size = S.MAX_FILE + 1
        with self.assertRaisesMessage(ValueError, "up to 50 MB"):
            S.check_file(big)

    def _zip(self, files):
        import io
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for n, t in files.items():
                z.writestr(n, t)
        return buf.getvalue()

    def test_private_storage_gets_safe_type_and_real_name(self):
        from unittest import mock
        from chat import storage as ST
        env = {"CHAT_S3_ENDPOINT": "https://sgp1.digitaloceanspaces.com", "CHAT_S3_REGION": "sgp1",
               "CHAT_S3_BUCKET": "loan-chat", "CHAT_S3_KEY": "KEY", "CHAT_S3_SECRET": "SECRET"}
        with mock.patch.dict("os.environ", env):
            ST._s3 = None
            st = ST._s3_storage()

            class F:
                content_type = "text/html"         # what a sender's browser claims
                disposition = S.file_disposition("Résumé.txt", "txt")
            p = st._get_write_parameters("chat_files/abc.txt", F())
            self.assertEqual(p["ContentType"], "text/plain")
            self.assertIn("filename*=UTF-8''R%C3%A9sum%C3%A9.txt", p["ContentDisposition"])
            self.assertNotIn("ContentEncoding", st._get_write_parameters("chat_files/abc.gz", F()))
            self.assertTrue(S.file_disposition("a.zip", "zip").startswith("attachment"))
        ST._s3 = None


class ChatFolderTests(TestCase):
    """Owner (Dec 2026): "I also need to have a folder too, for adding the chat to the folder similar as telegram"."""
    def setUp(self):
        from chat.models import ChatFolder
        self.F = ChatFolder
        self.a = client_user("09170000001", "Ana Cruz", "ana")
        self.b = client_user("09170000002", "Ben Reyes", "ben")
        self.c = client_user("09170000003", "Cara Lim", "cara")
        self.d = S.direct_conversation(self.a, self.b)
        self.g = S.create_group(self.a, "Family", [self.b])
        self.other = S.direct_conversation(self.b, self.c)          # Ana is not in this one
        self.client.force_login(self.a)

    def test_create_folder_page_and_save(self):
        r = self.client.get(reverse("chat_folder_new") + f"?add={self.d.pk}&next=/chat/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, f'value="{self.d.pk}" checked')
        r = self.client.post(reverse("chat_folder_new"), {"name": "  Work   stuff ", "icon": "💼", "chat": [self.d.pk, self.other.pk],
                                                          "skip_muted": "1", "next": "/chat/"})
        self.assertRedirects(r, "/chat/", fetch_redirect_response=False)
        f = self.F.objects.get(user=self.a)
        self.assertEqual((f.name, f.icon, f.skip_muted, f.with_groups), ("Work stuff", "💼", True, False))
        self.assertEqual(list(f.chats.values_list("pk", flat=True)), [self.d.pk])     # someone else's chat is ignored

    def test_form_errors_and_bad_values(self):
        r = self.client.post(reverse("chat_folder_new"), {"name": " ", "chat": [self.d.pk]})
        self.assertContains(r, "Please give the folder a name.")
        r = self.client.post(reverse("chat_folder_new"), {"name": "Empty"})
        self.assertContains(r, "Add at least one chat or one kind of chat.")
        self.assertFalse(self.F.objects.exists())
        r = self.client.post(reverse("chat_folder_new"), {"name": "Groups", "icon": "<b>", "with_groups": "1", "next": "//evil.example/"})
        self.assertRedirects(r, reverse("chat_folders"), fetch_redirect_response=False)
        self.assertEqual(self.F.objects.get().icon, "📁")

    def test_limits(self):
        for i in range(self.F.MAX_PER_USER):
            self.F.objects.create(user=self.a, name=f"F{i}", with_private=True, position=i)
        self.assertRedirects(self.client.get(reverse("chat_folder_new")), reverse("chat_folders"), fetch_redirect_response=False)
        self.client.post(reverse("chat_folders"), {"action": "suggest"})
        self.assertEqual(self.F.objects.filter(user=self.a).count(), self.F.MAX_PER_USER)
        f = self.F.objects.filter(user=self.a).first()
        old = self.F.MAX_CHATS
        try:
            self.F.MAX_CHATS = 1
            self.assertEqual(S.folder_toggle(self.a, f, self.d), (True, None))
            on, err = S.folder_toggle(self.a, f, self.g)
            self.assertFalse(on)
            self.assertIn("up to 1 chats", err)
        finally:
            self.F.MAX_CHATS = old

    def test_api_toggle_delete_and_owner_only(self):
        f = self.F.objects.create(user=self.a, name="Work", with_private=False)
        url = reverse("chat_api_folders")
        j = self.client.post(url, {"action": "toggle", "folder": f.pk, "conv": self.g.pk}).json()
        self.assertTrue(j["ok"] and j["on"])
        self.assertEqual(j["folders"][0]["chats"], [self.g.pk])
        j = self.client.post(url, {"action": "toggle", "folder": f.pk, "conv": self.g.pk}).json()
        self.assertFalse(j["on"])
        r = self.client.post(url, {"action": "toggle", "folder": f.pk, "conv": self.other.pk})
        self.assertEqual(r.status_code, 400)                                  # not a member
        theirs = self.F.objects.create(user=self.b, name="Ben's", with_private=True)
        self.assertEqual(self.client.post(url, {"action": "delete", "folder": theirs.pk}).status_code, 404)
        self.assertEqual(self.client.get(reverse("chat_folder_edit", args=[theirs.pk])).status_code, 404)
        self.assertTrue(self.client.post(url, {"action": "delete", "folder": f.pk}).json()["ok"])
        self.assertTrue(self.F.objects.filter(pk=theirs.pk).exists())
        self.assertFalse(self.F.objects.filter(pk=f.pk).exists())

    def test_list_page_reorder_suggest_and_leaving_a_chat(self):
        self.client.post(reverse("chat_folders"), {"action": "suggest"})
        w = self.F.objects.create(user=self.a, name="Work", position=1)
        w.chats.add(self.g)
        r = self.client.get(reverse("chat_folders"))
        self.assertContains(r, "Personal")
        self.assertContains(r, "1 chat")
        self.assertNotContains(r, "Suggested")
        self.client.post(reverse("chat_folders"), {"action": "up", "folder": w.pk})
        self.assertEqual([f.name for f in self.F.objects.filter(user=self.a)], ["Work", "Personal"])
        Membership.objects.filter(conversation=self.g, user=self.a).delete()      # left the group
        self.assertEqual(S.folders_of(self.a)[0]["chats"], [])

    def test_tabs_on_chat_list(self):
        f = self.F.objects.create(user=self.a, name="Work", icon="💼")
        f.chats.add(self.d)
        r = self.client.get(reverse("chat_inbox"))
        self.assertContains(r, f'data-tab="f{f.pk}"')
        self.assertContains(r, 'id="chFolders"')
        self.client.force_login(self.b)
        self.assertNotContains(self.client.get(reverse("chat_inbox")), f'data-tab="f{f.pk}"')


class PhotoAlbumTests(TestCase):
    """Owner (Dec 2026): "the image also can send many too ... can not paste 2 - 3 image"."""
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.a = client_user("09170000001", "Ana Cruz", "ana")
        self.b = client_user("09170000002", "Ben Reyes", "ben")
        self.d = S.direct_conversation(self.a, self.b)
        self.client.force_login(self.a)

    def send(self, conv=None, **data):
        from django.core.files.uploadedfile import SimpleUploadedFile
        data.setdefault("image", _jpeg())
        return self.client.post(reverse("chat_api_send", args=[(conv or self.d).pk]), data)

    def test_album_photos_are_linked_and_caption_on_first(self):
        r = [self.send(album="abc123XYZ", body="Our trip" if i == 0 else "").json() for i in range(3)]
        self.assertTrue(all(x["ok"] for x in r))
        self.assertEqual([x["message"]["album"] for x in r], ["abc123XYZ"] * 3)
        self.assertEqual(Message.objects.filter(album="abc123XYZ").count(), 3)
        self.assertEqual(r[0]["message"]["body"], "Our trip")

    def test_bad_album_key_and_limit(self):
        self.assertEqual(self.send(album="<script>").json()["message"]["album"], "")
        for _ in range(S.ALBUM_MAX):
            self.send(album="tenphotos")
        self.assertEqual(self.send(album="tenphotos").json()["message"]["album"], "")     # an 11th goes on its own
        self.assertEqual(Message.objects.filter(album="tenphotos").count(), S.ALBUM_MAX)
        r = self.client.post(reverse("chat_api_send", args=[self.d.pk]), {"body": "hi", "album": "textonly1"}).json()
        self.assertEqual(r["message"]["album"], "")                                       # text never joins an album

    def test_slow_mode_lets_the_whole_album_through(self):
        g = S.create_group(self.b, "Club", [self.a])
        g.slow_mode = 60
        g.save(update_fields=["slow_mode"])
        self.assertTrue(self.send(g, album="slowalbum").json()["ok"])
        self.assertTrue(self.send(g, album="slowalbum").json()["ok"])
        self.assertEqual(self.send(g, album="another1").status_code, 429)                 # a new send still waits

    def test_one_phone_alert_per_album(self):
        from unittest import mock
        from push import notify
        with mock.patch.object(notify, "later", lambda fn, *a: None):
            ids = [self.send(album="alertalb").json()["message"]["id"] for _ in range(3)]
        with mock.patch.object(notify, "deliver") as dl:
            for i in ids:
                notify.message_alert(i)
        self.assertEqual(dl.call_count, 1)
        self.assertIn("Photos", dl.call_args[0][1]["b"])

    def test_chat_list_says_how_many_photos(self):
        for i in range(3):
            self.send(album="listalbum", body="Trip" if i == 0 else "")
        row = [r for r in S.inbox(self.a) if r["id"] == self.d.pk][0]
        self.assertEqual(row["preview"], "You: 📷 3 photos · Trip")


class BigUploadTests(TestCase):
    """Owner (Dec 2026): "Now the video can not send". Big files go straight from the phone to the private Space."""
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.a = client_user("09170000001", "Ana Cruz", "ana")
        self.b = client_user("09170000002", "Ben Reyes", "ben")
        self.d = S.direct_conversation(self.a, self.b)
        self.client.force_login(self.a)
        self.url = reverse("chat_api_upload", args=[self.d.pk])

    def s3(self, **extra):
        from unittest import mock
        from chat import storage as ST
        p = [mock.patch.object(ST, "s3_ready", return_value=True),
             mock.patch.object(ST, "ensure_cors", return_value=True),
             mock.patch.object(ST, "upload_link", return_value=("https://space.example/put", {"Content-Type": "video/mp4"}))]
        p += [mock.patch.object(ST, k, **v) for k, v in extra.items()]
        for x in p:
            x.start()
            self.addCleanup(x.stop)

    def start(self, name="trip.mp4", size=300 * 1024 * 1024):
        return self.client.post(self.url, {"name": name, "size": size})

    def finish(self, token):
        return self.client.post(reverse("chat_api_send", args=[self.d.pk]), {"kind": "FILE", "upload": token})

    def test_without_a_space_the_phone_sends_through_the_server(self):
        r = self.start().json()
        self.assertTrue(r["ok"])
        self.assertFalse(r["direct"])
        self.assertEqual(r["max"], S.MAX_FILE)

    def test_check_name(self):
        self.assertEqual(S.check_name("../x/My video.MP4", 10), ("My video.MP4", "mp4"))
        for bad, size in (("app.apk", 10), ("a.mp4", 0), ("a.mp4", S.MAX_BIG + 1)):
            with self.assertRaises(ValueError):
                S.check_name(bad, size, S.MAX_BIG)
        with self.assertRaisesRegex(ValueError, "50 MB"):
            S.check_name("a.mp4", S.MAX_FILE + 1)

    def test_start_refuses_programs_and_too_big(self):
        self.s3()
        self.assertEqual(self.start("setup.exe").status_code, 400)
        r = self.start(size=S.MAX_BIG + 1)
        self.assertEqual(r.status_code, 400)
        self.assertIn("1 GB", r.json()["error"])

    def test_start_gives_a_link_and_a_token(self):
        self.s3()
        r = self.start().json()
        self.assertTrue(r["direct"])
        self.assertEqual(r["url"], "https://space.example/put")
        self.assertTrue(r["token"])

    def test_cors_problem_falls_back(self):
        self.s3(ensure_cors={"return_value": False})
        self.assertFalse(self.start().json()["direct"])

    def test_finished_upload_becomes_a_video_message_once(self):
        size = 300 * 1024 * 1024
        self.s3(object_size={"return_value": size}, read_bytes={"return_value": b"\x00\x00\x00\x18ftyp"})
        token = self.start(size=size).json()["token"]
        r = self.finish(token).json()
        self.assertTrue(r["ok"], r)
        m = Message.objects.get(pk=r["message"]["id"])
        self.assertEqual(m.kind, Message.FILE)
        self.assertTrue(m.file.name.startswith("s3/chat_files/") and m.file.name.endswith(".mp4"))
        self.assertEqual((m.file_name, m.file_size), ("trip.mp4", size))
        self.assertEqual(self.finish(token).json()["message"]["id"], m.pk)          # a retry: still one message
        self.assertEqual(Message.objects.filter(kind=Message.FILE).count(), 1)

    def test_incomplete_or_app_upload_is_deleted(self):
        from unittest import mock
        from chat import storage as ST
        self.s3(object_size={"return_value": 5}, read_bytes={"return_value": b"\x00\x00\x00\x18ftyp"})
        token = self.start(size=10).json()["token"]
        with mock.patch.object(ST, "delete_key") as dk:
            self.assertEqual(self.finish(token).status_code, 400)
            dk.assert_called_once()
        with mock.patch.object(ST, "object_size", return_value=10), \
                mock.patch.object(ST, "read_bytes", side_effect=[b"PK\x03\x04xxxx", b"..AndroidManifest.xml..classes.dex.."]), \
                mock.patch.object(ST, "delete_key") as dk:
            token = self.start("photos.zip", 10).json()["token"]
            self.assertEqual(self.finish(token).status_code, 400)
            dk.assert_called_once()
        self.assertFalse(Message.objects.filter(kind=Message.FILE).exists())

    def test_token_is_only_for_its_owner_and_chat(self):
        self.s3(object_size={"return_value": 10}, read_bytes={"return_value": b"%PDF-1.4"})
        token = self.start("a.pdf", 10).json()["token"]
        other = S.direct_conversation(self.a, client_user("09170000003", "Cy Lim", "cy"))
        r = self.client.post(reverse("chat_api_send", args=[other.pk]), {"kind": "FILE", "upload": token})
        self.assertEqual(r.status_code, 400)
        self.client.force_login(self.b)
        self.assertEqual(self.finish(token).status_code, 400)
        self.assertEqual(self.finish("junk").status_code, 400)
