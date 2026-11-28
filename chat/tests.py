import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from chat import services as S
from chat.models import Call, ChatProfile, Conversation, Follow, Membership, Message

User = get_user_model()


def client_user(phone, name, handle):
    u = User.objects.create_user(phone=phone, password="pw-12345678")
    ChatProfile.objects.create(user=u, display_name=name, handle=handle)
    return u


class ChatTests(TestCase):
    def setUp(self):
        self.a = client_user("09170000001", "Ana Cruz", "ana")
        self.b = client_user("09170000002", "Ben Reyes", "ben")
        self.c = client_user("09170000003", "Cara Lim", "cara")
        self.staff = User.objects.create_user(phone="09990000000", password="pw-12345678", is_staff=True)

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
        self.assertFalse(Message.objects.filter(from_staff=True).exists())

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
        self.staff = User.objects.create_user(phone="09990000000", password="pw-12345678", is_staff=True)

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
