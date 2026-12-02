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
