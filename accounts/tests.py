from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import CompanyInfo, company_info

User = get_user_model()


class HomePageTests(TestCase):
    """Home page (owner, Dec 2026): pictures, short text, company details edited in /admin → Company details."""

    def test_create_account_and_sign_in_links_still_work(self):
        r = self.client.get(reverse("choose"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, f'href="{reverse("register")}" data-splash')
        self.assertContains(r, f'href="{reverse("login")}" data-splash')
        self.assertContains(r, "Create account")
        self.assertEqual(self.client.get(reverse("register")).status_code, 200)
        self.assertEqual(self.client.get("/").status_code, 302)          # "/" → home for visitors

    def test_loan_facts_come_from_the_one_source(self):
        r = self.client.get(reverse("choose"))
        self.assertContains(r, "₱50K – ₱5M")
        self.assertContains(r, "0.3% a month")
        self.assertContains(r, "Pay over 6, 12, 24 or 36 months")

    def test_company_section_hidden_until_filled_then_shows_details(self):
        r = self.client.get(reverse("choose"))
        self.assertNotContains(r, 'id="company"')
        self.assertContains(r, "Loan Portal")
        CompanyInfo.objects.create(company_name="Acme Lending", address="1 Main St, Makati City", sec_number="",
                                   phone="+63 2 1234 5678", headline="Borrow with ease")
        r = self.client.get(reverse("choose"))
        self.assertContains(r, 'id="company"')
        self.assertContains(r, "Acme Lending")
        self.assertContains(r, "Borrow with ease")
        self.assertContains(r, "1 Main St, Makati City")
        self.assertContains(r, 'href="tel:+63212345678"')
        self.assertNotContains(r, "SEC registration no.")                  # empty fields are not shown
        self.assertContains(r, "https://www.google.com/maps?q=1%20Main%20St%2C%20Makati%20City&amp;output=embed")
        row = company_info()
        row.show_map = False
        row.sec_number = "A123"
        row.save()
        r = self.client.get(reverse("choose"))
        self.assertNotContains(r, "output=embed")
        self.assertContains(r, "SEC registration no.")

    def test_map_link_must_be_https(self):
        row = CompanyInfo(map_link="http://maps.example.com/x")
        with self.assertRaises(ValidationError):
            row.full_clean()

    def test_admin_opens_the_single_row(self):
        boss = User.objects.create_superuser(phone="09990000009", password="pw-12345678")
        self.client.force_login(boss)
        self.client.cookies["admin_sessionid"] = self.client.cookies["sessionid"].value
        r = self.client.get("/admin/accounts/companyinfo/")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(CompanyInfo.objects.count(), 1)
        r = self.client.get(r["Location"])
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "SEC registration no.")
        self.assertContains(r, "Office photo")
        self.client.get("/admin/accounts/companyinfo/")
        self.assertEqual(CompanyInfo.objects.count(), 1)                    # never a second row


class LoanDecisionAlertTests(TestCase):
    """Owner (Dec 2026): when a staff account approves or declines a loan, the bot sends the owner
    "Staff : Linda / CS : <phone> / <name> / Approved" lines for that staff member's day."""
    def setUp(self):
        from unittest import mock
        from accounts import telegram_alert
        User = get_user_model()
        self.staff = User.objects.create_user(phone="09990000001", password="x", is_staff=True)
        from chat.models import AgentProfile
        AgentProfile.objects.create(user=self.staff, name="Linda")
        self.sent = []
        p = mock.patch.object(telegram_alert, "send_owner_dm", lambda text, reply_markup=None: self.sent.append(text))
        p.start()
        self.addCleanup(p.stop)

    def loan(self, phone, name):
        from accounts.models import LoanApplication
        u = get_user_model().objects.create_user(phone=phone, password="x")
        return LoanApplication.objects.create(user=u, full_name=name, age=30, current_living="Manila", hometown="Cebu",
                                              guarantor_contact="0917", guarantor_current_living="Manila",
                                              identity_name="Passport", identity_number="1", status="PENDING", amount=50000)

    def decide(self, loan, status, actor=None):
        from accounts.current_actor import _current_actor
        token = _current_actor.set(actor or self.staff)
        try:
            with self.captureOnCommitCallbacks(execute=True):
                loan.status = status
                loan.save()
        finally:
            _current_actor.reset(token)

    def test_staff_day_list_is_sent_to_the_owner(self):
        a, b = self.loan("09525422451", "John Mery"), self.loan("095245645", "Madam Da")
        self.decide(a, "APPROVED")
        self.decide(b, "REJECTED")
        self.assertEqual(len(self.sent), 2)
        msg = self.sent[-1]
        self.assertIn("Staff : Linda", msg)
        self.assertIn("CS : 09525422451 / John Mery / <b>Approved</b>", msg)
        self.assertIn("CS : 095245645 / Madam Da / <b>Declined</b>", msg)
        self.assertLess(msg.index("John Mery"), msg.index("Madam Da"))
        self.assertIn("1 approved", msg)
        self.assertIn("1 declined", msg)

    def test_changed_decision_shows_once_and_other_staff_separate(self):
        a = self.loan("0911", "Ana")
        self.decide(a, "REJECTED")
        self.decide(a, "APPROVED")
        self.assertEqual(self.sent[-1].count("CS : 0911"), 1)
        self.assertIn("Ana / <b>Approved</b>", self.sent[-1])
        other = get_user_model().objects.create_user(phone="09990000002", password="x", is_staff=True)
        self.decide(self.loan("0922", "Ben"), "APPROVED", other)
        self.assertIn("Staff : 09990000002", self.sent[-1])          # no name set: the login phone
        self.assertNotIn("Ana", self.sent[-1])

    def test_no_alert_for_clients_review_or_system(self):
        a = self.loan("0933", "Cy")
        self.decide(a, "REVIEW")
        self.decide(a, "APPROVED", a.user)                            # not a staff account
        from accounts.current_actor import _current_actor
        with self.captureOnCommitCallbacks(execute=True):             # shell / no web login
            a.status = "REJECTED"
            a.save()
        self.assertEqual(self.sent, [])


class LoanCheckBotTests(LoanDecisionAlertTests):
    """/loancheck in the owner's bot: every staff member's decisions of the day, one message each."""
    def post(self, **data):
        from django.test import override_settings
        with override_settings(DEVICE_ACTION_SECRET="s3cret"):
            return self.client.post(reverse("bot_loan_check"), data)

    def test_secret_is_required(self):
        self.assertEqual(self.post().status_code, 403)
        self.assertEqual(self.post(secret="wrong").status_code, 403)

    def test_one_message_per_staff(self):
        sima = get_user_model().objects.create_user(phone="09990000003", password="x", is_staff=True)
        from chat.models import AgentProfile
        AgentProfile.objects.create(user=sima, name="Sima")
        self.decide(self.loan("09525422451", "John Mery"), "APPROVED")
        self.decide(self.loan("095245645", "Madam Da"), "REJECTED", sima)
        self.decide(self.loan("0944", "Dee"), "APPROVED", sima)
        msgs = self.post(secret="s3cret").json()["messages"]
        self.assertEqual(len(msgs), 2)
        self.assertIn("Staff : Linda", msgs[0])
        self.assertIn("John Mery / <b>Approved</b>", msgs[0])
        self.assertIn("Staff : Sima", msgs[1])
        self.assertIn("Madam Da / <b>Declined</b>", msgs[1])
        self.assertIn("Today: ✅ 1 approved · ❌ 1 declined", msgs[1])

    def test_nothing_today_and_other_days(self):
        r = self.post(secret="s3cret").json()
        self.assertIn("No loans were approved or declined", r["messages"][0])
        self.decide(self.loan("0955", "Eve"), "APPROVED")
        self.assertIn("No loans", self.post(secret="s3cret", date="yesterday").json()["messages"][0])
        self.assertEqual(self.post(secret="s3cret", date="29-12").status_code, 400)
