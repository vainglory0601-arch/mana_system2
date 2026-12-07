import json
import os
import struct
from datetime import timedelta
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from chat import services as S
from chat.models import Call, ChatProfile, Membership, Message
from push import webpush
from push.models import PushSubscription

User = get_user_model()


def browser_keys():
    """A pretend browser: its key pair and auth secret, as a real subscription has them."""
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth = os.urandom(16)
    return priv, webpush.b64u(pub), webpush.b64u(auth), auth


def decrypt(body, priv, auth):
    """What the browser does with the request body (RFC 8291): proves the phone can read our notifications."""
    salt, rs, idlen = body[:16], struct.unpack("!I", body[16:20])[0], body[20]
    as_pub = body[21:21 + idlen]
    ua_pub = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = priv.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
    ikm = webpush._hkdf(auth, shared, b"WebPush: info\x00" + ua_pub + as_pub, 32)
    cek = webpush._hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = webpush._hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    plain = AESGCM(cek).decrypt(nonce, body[21 + idlen:], None)
    assert rs == 4096 and plain.endswith(b"\x02")
    return json.loads(plain[:-1])


def client_user(phone, name, handle):
    u = User.objects.create_user(phone=phone, password="pw-12345678")
    ChatProfile.objects.create(user=u, display_name=name, handle=handle)
    return u


class FakeResponse:
    def __init__(self, code):
        self.status_code = code


@override_settings(PUSH_INLINE=True)
class PushTests(TestCase):
    def setUp(self):
        webpush._keys = None                       # each test has a fresh database (and so a fresh key row)
        webpush._jwt_cache.clear()
        self.a = client_user("09170000001", "Ana Cruz", "ana")
        self.b = client_user("09170000002", "Ben Reyes", "ben")
        self.bkey, p256dh, auth64, self.bauth = browser_keys()
        self.sub = PushSubscription.objects.create(user=self.b, endpoint="https://fcm.googleapis.com/fcm/send/ben1",
                                                   p256dh=p256dh, auth=auth64, host="example.com")
        self.sent = []
        patcher = mock.patch("push.webpush.requests.post", side_effect=self._post)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.code = 201

    def _post(self, url, data=None, headers=None, timeout=None):
        self.sent.append({"url": url, "headers": headers, "payload": decrypt(data, self.bkey, self.bauth)})
        return FakeResponse(self.code)

    def post_msg(self, conv, sender, kind=Message.TEXT, body="Hello Ben", **kw):
        with self.captureOnCommitCallbacks(execute=True):
            return S.post(conv, sender, kind, body, **kw)

    # ── chat ──
    def test_message_reaches_the_other_member_encrypted(self):
        conv = S.direct_conversation(self.a, self.b)
        self.post_msg(conv, self.a, body="Hello **Ben**, are you there?")
        self.assertEqual(len(self.sent), 1)
        s = self.sent[0]
        self.assertEqual(s["url"], self.sub.endpoint)
        self.assertEqual(s["payload"]["t"], "Ana Cruz")
        self.assertEqual(s["payload"]["b"], "Hello Ben, are you there?")
        self.assertEqual(s["payload"]["u"], reverse("chat_room", args=[conv.pk]))
        self.assertEqual(s["payload"]["g"], f"chat-{conv.pk}")
        self.assertEqual(s["headers"]["Content-Encoding"], "aes128gcm")
        self.assertTrue(s["headers"]["Authorization"].startswith("vapid t="))
        self.assertIn(f"k={webpush.public_key()}", s["headers"]["Authorization"])

    def test_no_alert_to_sender_muted_or_reader(self):
        conv = S.direct_conversation(self.a, self.b)
        PushSubscription.objects.create(user=self.a, endpoint="https://fcm.googleapis.com/fcm/send/ana",
                                        p256dh=self.sub.p256dh, auth=self.sub.auth)
        self.post_msg(conv, self.b, body="from Ben")              # Ben's own message: only Ana's phone
        self.assertEqual([s["url"] for s in self.sent], ["https://fcm.googleapis.com/fcm/send/ana"])
        self.sent.clear()
        Membership.objects.filter(conversation=conv, user=self.b).update(seen_at=timezone.now())
        self.post_msg(conv, self.a)                                # Ben has the chat open
        self.assertEqual(self.sent, [])
        Membership.objects.filter(conversation=conv, user=self.b).update(seen_at=timezone.now() - timedelta(seconds=30), muted=True)
        self.post_msg(conv, self.a)                                # Ben muted the chat
        self.assertEqual(self.sent, [])

    def test_group_title_and_system_lines(self):
        g = S.create_group(self.a, "Family", [self.b])
        self.sent.clear()
        self.post_msg(g, self.a, body="Dinner at 7")
        self.assertEqual(self.sent[0]["payload"]["t"], "Family")
        self.assertEqual(self.sent[0]["payload"]["b"], "Ana Cruz: Dinner at 7")
        self.sent.clear()
        self.post_msg(g, None, kind=Message.SYSTEM, body="Ana renamed the group")
        self.assertEqual(self.sent, [])

    def test_support_reply_is_signed_with_agent_name_and_bot_is_quiet(self):
        conv = S.support_conversation(self.b)
        self.sent.clear()
        staff = User.objects.create_user(phone="09990000000", password="pw-12345678", is_staff=True)
        self.post_msg(conv, staff, body="Hi Ben, how can I help?", from_staff=True, agent_name="Emily")
        self.assertEqual(self.sent[0]["payload"]["t"], "Emily · Support")
        self.sent.clear()
        self.post_msg(conv, None, body="Assistant answer", from_staff=True, is_bot=True)
        self.assertEqual(self.sent, [])

    def test_room_poll_marks_the_chat_as_open(self):
        conv = S.direct_conversation(self.a, self.b)
        self.client.force_login(self.b)
        r = self.client.get(reverse("chat_api_messages", args=[conv.pk]) + "?after=0")
        self.assertEqual(r.status_code, 200)
        self.assertIsNotNone(Membership.objects.get(conversation=conv, user=self.b).seen_at)

    def test_incoming_and_missed_call(self):
        conv = S.direct_conversation(self.a, self.b)
        call = Call.objects.create(conversation=conv, caller=self.a, callee=self.b, offer="o")
        from push import notify
        notify.call_alert(call.pk)
        p = self.sent[0]["payload"]
        self.assertEqual((p["t"], p["c"], p["g"]), ("Ana Cruz", 1, f"call-{conv.pk}"))
        self.assertEqual(self.sent[0]["headers"]["TTL"], "40")
        self.sent.clear()
        with self.captureOnCommitCallbacks(execute=True):
            S.finish_call(call, Call.MISSED)
        p = self.sent[0]["payload"]
        self.assertEqual((p["t"], p["g"]), ("Missed voice call", f"call-{conv.pk}"))
        self.assertNotIn("c", p)
        self.sent.clear()
        call2 = Call.objects.create(conversation=conv, caller=self.a, callee=self.b, offer="o")
        with self.captureOnCommitCallbacks(execute=True):
            S.finish_call(call2, Call.DECLINED)                    # Ben declined it himself: nothing to tell him
        self.assertEqual(self.sent, [])

    # ── loan, withdrawals, notices ──
    def test_loan_status_change(self):
        from accounts.models import LoanApplication
        with self.captureOnCommitCallbacks(execute=True):
            loan = LoanApplication.objects.create(user=self.b, full_name="Ben Reyes", age=30, current_living="Manila", hometown="Cebu",
                                                  guarantor_contact="0917", guarantor_current_living="Manila",
                                                  identity_name="Passport", identity_number="123", status="PENDING")
        self.assertEqual(self.sent, [])
        with self.captureOnCommitCallbacks(execute=True):
            loan.status = "APPROVED"
            loan.save()
        self.assertEqual(self.sent[0]["payload"]["t"], "Loan approved 🎉")
        self.assertEqual(self.sent[0]["payload"]["u"], reverse("dashboard"))
        self.sent.clear()
        with self.captureOnCommitCallbacks(execute=True):
            loan.save()                                            # saved again, same status
        self.assertEqual(self.sent, [])

    def test_withdrawal_and_notice(self):
        from accounts.models import WithdrawalRequest
        with self.captureOnCommitCallbacks(execute=True):
            wd = WithdrawalRequest.objects.create(user=self.b, amount=1000)
            wd.status = "paid"
            wd.save()
        self.assertEqual(self.sent[0]["payload"]["t"], "Withdrawal sent")
        self.assertNotIn("1000", json.dumps(self.sent[0]["payload"]))   # no amounts on the lock screen
        self.sent.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.b.notification_message = "Please update your ID"
            self.b.notification_is_read = False
            self.b.save()
        self.assertEqual(self.sent[0]["payload"]["t"], "New notice")
        self.assertNotIn("update your ID", json.dumps(self.sent[0]["payload"]))
        self.sent.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.b.notification_is_read = True
            self.b.save(update_fields=["notification_is_read"])   # the client read it: no alert
        self.assertEqual(self.sent, [])

    # ── subscriptions ──
    def test_gone_phone_is_removed(self):
        self.code = 410
        conv = S.direct_conversation(self.a, self.b)
        self.post_msg(conv, self.a)
        self.assertFalse(PushSubscription.objects.filter(pk=self.sub.pk).exists())

    def test_failing_phone_is_removed_after_five_tries(self):
        self.code = 500
        from push import notify
        for _ in range(notify.MAX_FAILS):
            notify.deliver([self.b.pk], {"t": "x", "b": "y"})
        self.assertFalse(PushSubscription.objects.filter(pk=self.sub.pk).exists())

    def test_subscribe_api(self):
        self.client.force_login(self.a)
        _, p256dh, auth, _ = browser_keys()
        url = reverse("push_api_subscribe")
        ok = {"endpoint": "https://web.push.apple.com/QGuQ", "keys": {"p256dh": p256dh, "auth": auth}}
        r = self.client.post(url, json.dumps(ok), content_type="application/json")
        self.assertEqual(r.status_code, 200)
        sub = PushSubscription.objects.get(endpoint=ok["endpoint"])
        self.assertEqual(sub.user, self.a)
        self.assertEqual(self.client.session["push_ep"], sub.pk)
        bad = dict(ok, endpoint="https://evil.example.com/push")    # never post to an address a page made up
        self.assertEqual(self.client.post(url, json.dumps(bad), content_type="application/json").status_code, 400)
        bad = dict(ok, keys={"p256dh": "abc", "auth": auth})
        self.assertEqual(self.client.post(url, json.dumps(bad), content_type="application/json").status_code, 400)
        # the same phone, now used by another client: the subscription moves to them
        self.client.force_login(self.b)
        self.client.post(url, json.dumps(ok), content_type="application/json")
        self.assertEqual(PushSubscription.objects.get(endpoint=ok["endpoint"]).user, self.b)
        # log out: this phone stops getting Ben's alerts
        self.client.get(reverse("logout"))
        self.assertFalse(PushSubscription.objects.filter(endpoint=ok["endpoint"]).exists())

    def test_staff_cannot_subscribe(self):
        staff = User.objects.create_user(phone="09990000000", password="pw-12345678", is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(reverse("push_api_key")).status_code, 403)

    def test_test_button(self):
        self.client.force_login(self.b)
        r = self.client.post(reverse("push_api_test"), json.dumps({"endpoint": self.sub.endpoint}), content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.sent[0]["payload"]["t"], "Notifications are on ✅")
        r = self.client.post(reverse("push_api_test"), json.dumps({"endpoint": self.sub.endpoint}), content_type="application/json")
        self.assertEqual(r.status_code, 429)

    def test_service_worker_and_manifest(self):
        r = self.client.get("/sw.js")
        self.assertEqual(r["Service-Worker-Allowed"], "/")
        self.assertIn("javascript", r["Content-Type"])
        self.assertContains(r, "showNotification")
        m = json.loads(self.client.get("/manifest.webmanifest").content)
        self.assertEqual(m["display"], "standalone")
        self.assertEqual({i["sizes"] for i in m["icons"]}, {"192x192", "512x512"})

    def test_keys_are_made_once(self):
        k1 = webpush.public_key()
        webpush._keys = None
        self.assertEqual(webpush.public_key(), k1)
        self.assertEqual(len(webpush.unb64u(k1)), 65)
