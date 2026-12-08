"""
Views for accounts app - Optimized version
"""

# ======================
# IMPORTS (រៀបចំឡើងវិញឲ្យត្រឹមត្រូវ)
# ======================
from decimal import Decimal, InvalidOperation
from io import BytesIO
from datetime import datetime, time, timedelta
import base64
import os
import json
import urllib.request

from PIL import Image, ImageOps

try:    # iPhone / Mac / Samsung photos in HEIC / HEIF: Chrome cannot shrink them in the page, so the server opens them
    from pillow_heif import register_heif_opener
    register_heif_opener()
except Exception:    # the package is missing: such photos are refused with a clear message instead
    pass
import requests

from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth import authenticate, login, logout, get_user_model
from django.contrib import messages
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q, OuterRef, Subquery, Value, CharField
from django.db.models.functions import Coalesce
from django.http import JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST, require_GET

from dateutil.relativedelta import relativedelta

from .models import SystemSetting, User, LoanApplication, PaymentMethod, WithdrawalRequest, loan_rate, loan_rate_for, loan_limits, LOAN_TERMS
from .context_processors import rate_ctx
from .forms import PaymentMethodForm, StaffUserForm, StaffPaymentMethodForm
from .device_lock import check_device, set_device_cookie

# Constants

# ======================
# HELPER FUNCTIONS
# ======================
def get_client_ip(request):
    """Get real client IP from Railway/Proxy"""
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip()
    xrip = request.META.get("HTTP_X_REAL_IP")
    if xrip:
        return xrip.strip()
    return (request.META.get("REMOTE_ADDR") or "").strip()


def normalize_status(s: str) -> str:
    """Normalize status string"""
    s = (s or "").strip().upper()
    s = s.replace("-", " ").replace("/", " ")
    s = "_".join(s.split())
    while "__" in s:
        s = s.replace("__", "_")
    return s


def normalize_upload_image(uploaded_file, *, max_side=600, quality=65, out_format="WEBP"):
    """
    Optimize image - REDUCED even more for Railway
    Default: max_side=600 (was 800), quality=65 (was 70)
    """
    if not uploaded_file:
        return None

    # Size guard (2.5MB max)
    if getattr(uploaded_file, "size", 0) > 2.5 * 1024 * 1024:
        raise ValueError("Image too large (max 2.5MB). Please upload a smaller photo.")

    # Open and fix orientation
    img = Image.open(uploaded_file)
    img = ImageOps.exif_transpose(img)

    # Convert to RGB
    if img.mode in ("RGBA", "P"):
        img = img.convert("RGB")
    elif img.mode != "RGB":
        img = img.convert("RGB")

    # Resize - use BILINEAR for speed
    w, h = img.size
    m = max(w, h)
    if m > max_side:
        scale = max_side / float(m)
        new_w = max(1, int(w * scale))
        new_h = max(1, int(h * scale))
        img = img.resize((new_w, new_h), Image.Resampling.BILINEAR)

    # Save to memory with optimization
    buf = BytesIO()
    fmt = out_format.upper()

    if fmt == "WEBP":
        img.save(buf, format="WEBP", quality=quality, method=3)  # method 3 = faster
        ext = "webp"
    else:
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        ext = "jpg"

    buf.seek(0)
    base = os.path.splitext(getattr(uploaded_file, "name", "upload"))[0]
    filename = f"{base}.{ext}"

    return ContentFile(buf.read(), name=filename)


def has_text(x):
    """Check if text has content"""
    return bool((x or "").strip())


# ======================
# USER TYPE CHECKERS (តែមួយដងតែប៉ុណ្ណោះ)
# ======================
def staff_required(u):
    return u.is_authenticated and u.is_staff

def control_required(u):
    return u.is_authenticated and getattr(u, "is_control", False)

def view_required(u):
    return u.is_authenticated and getattr(u, "is_view", False)


# ======================
# PUBLIC VIEWS
# ======================
def choose_view(request):
    """Home page (owner, Dec 2026): pictures, short text and the company details the Boss edits in /admin → Company details."""
    from .models import LOAN_TERMS, company_info
    return render(request, "choose.html", {
        "is_auth": request.user.is_authenticated,
        "co": company_info(),
        "terms_txt": f"{min(LOAN_TERMS)}–{max(LOAN_TERMS)} months",
        "terms_list": ", ".join(str(t) for t in LOAN_TERMS[:-1]) + f" or {LOAN_TERMS[-1]}",
    })


def _remember_chat_link(request):
    """A chat link opened while signed out (e.g. an official account's contact link /chat/o/<username>/) is opened
    again right after logging in or creating an account. Only paths inside the chat are kept."""
    nxt = request.GET.get("next") or ""
    if nxt.startswith("/chat/") and "//" not in nxt and "\\" not in nxt:
        request.session["after_login"] = nxt


def _after_login(request, default):
    nxt = request.session.pop("after_login", "") or ""
    return redirect(nxt) if nxt.startswith("/chat/") and "//" not in nxt else default


def login_view(request):
    suspended = request.GET.get('suspended') == '1'
    _remember_chat_link(request)

    if request.method == "POST":
        phone = (request.POST.get("phone") or "").strip()
        password = request.POST.get("password") or ""
        user = authenticate(request, username=phone, password=password)

        if user:
            if user.is_staff or getattr(user, "is_control", False) or getattr(user, "is_view", False) or user.is_superuser:
                messages.error(request, "Use the correct portal login.")
                return render(request, "login.html", {"suspended": suspended})

            if not user.is_active:
                logout(request)
                return redirect('/login/?suspended=1')

            login(request, user)
            return _after_login(request, redirect("dashboard"))

        messages.error(request, "Wrong phone or password.")

    return render(request, "login.html", {"suspended": suspended})



def staff_login_view(request):
    """Staff login"""
    if request.method == "POST":
        phone = (request.POST.get("phone") or request.POST.get("username") or "").strip()
        password = request.POST.get("password") or ""

        user = authenticate(request, username=phone, password=password)

        if user and user.is_staff:
            allowed, token = check_device(request, user)
            if allowed:
                login(request, user)
                resp = redirect("/staff/")
            else:
                messages.error(request, "This device isn't approved yet. Please wait for the Boss to allow it.")
                resp = render(request, "admin/login.html")
            return set_device_cookie(resp, token)

        messages.error(request, "Phone/Username or password incorrect, or not staff.")
        return render(request, "admin/login.html")

    return render(request, "admin/login.html")


def control_login_view(request):
    """Control login"""
    if request.method == "POST":
        phone = (request.POST.get("phone") or "").strip()
        password = request.POST.get("password") or ""
        user = authenticate(request, username=phone, password=password)

        if user and getattr(user, "is_control", False):
            allowed, token = check_device(request, user)
            if allowed:
                login(request, user)
                resp = redirect("/control/")
            else:
                messages.error(request, "This device isn't approved yet. Please wait for the Boss to allow it.")
                resp = render(request, "control_login.html")
            return set_device_cookie(resp, token)

        messages.error(request, "Invalid control account.")
    return render(request, "control_login.html")


def view_login_view(request):
    """View login"""
    if request.method == "POST":
        phone = (request.POST.get("phone") or request.POST.get("username") or "").strip()
        password = request.POST.get("password") or ""
        user = authenticate(request, username=phone, password=password)

        if user and getattr(user, "is_view", False):
            allowed, token = check_device(request, user)
            if allowed:
                login(request, user)
                resp = redirect("/view/")
            else:
                messages.error(request, "This device isn't approved yet. Please wait for the Boss to allow it.")
                resp = render(request, "admin/login.html")
            return set_device_cookie(resp, token)

        messages.error(request, "Invalid view account.")
    return render(request, "admin/login.html")


def register_view(request):
    """User registration with optimized IP lookup"""
    if request.user.is_authenticated:
        phone = getattr(request.user, 'phone', '') or ''
        if len(phone) > 6:
            masked_phone = phone[:6] + '*' * (len(phone) - 6)
        elif phone:
            masked_phone = phone[:3] + '***'
        else:
            masked_phone = '***'
        return render(request, 'register.html', {'already_registered': True, 'masked_phone': masked_phone})

    if request.method == "POST":
        phone = (request.POST.get("phone") or "").strip()
        password = request.POST.get("password") or ""
        confirm_password = request.POST.get("confirm_password") or ""
        agree_accepted = (request.POST.get("agree_accepted") or "0").strip()
        if not phone or not password or not confirm_password:
            messages.error(request, "Phone, password and confirm password are required.")
            return render(request, "register.html")
        
        if password != confirm_password:
            messages.error(request, "Passwords do not match.")
            return render(request, "register.html")
        
        # Check if user already exists
        User = get_user_model()
        if User.objects.filter(phone=phone).exists():
            return render(request, "register.html", {"phone_taken": True, "submitted_phone": phone})

        # Create user
        try:
            user = User.objects.create_user(phone=phone, password=password)
        except Exception:
            return render(request, "register.html", {"phone_taken": True, "submitted_phone": phone})
        
        # Save register info
        ip = get_client_ip(request)
        ua = (request.META.get("HTTP_USER_AGENT") or "")[:255]
        country = ""
        city = ""
        
        try:
            if ip and ip not in ("127.0.0.1", "::1"):
                r = requests.get(
                    f"http://ip-api.com/json/{ip}?fields=status,country,city", 
                    timeout=2
                )
                data = r.json()
                if data.get("status") == "success":
                    country = data.get("country", "")
                    city = data.get("city", "")
        except Exception:
            pass  # Never break registration
            
        user.register_ip = ip
        user.register_country = country
        user.register_city = city
        user.register_user_agent = ua
        user.save(update_fields=[
            "register_ip", "register_country", "register_city", "register_user_agent"
        ])            
        
        login(request, user)
        return _after_login(request, redirect(reverse("dashboard") + "?ofl=1"))

    return render(request, "register.html")


def logout_view(request):
    """Logout with message clearing"""
    storage = messages.get_messages(request)
    list(storage)
    logout(request)
    storage = messages.get_messages(request)
    list(storage)
    return redirect("login")


# ======================
# CLIENT DASHBOARD VIEWS
# ======================
# Dashboard badge colour per account status (everything not listed is red)
_STATUS_ACTIVE = {"ACTIVE", "ACCOUNT_UPDATED", "APPROVED", "LOAN_PAID", "WITHDRAWAL_SUCCESSFUL"}
_STATUS_WARN = {
    "PENDING", "APP_MAINTENANCE", "INVALID_DETAIL", "RENEW_DOCUMENT_REQUIRED", "RENEW_OTP_CODE",
    "RENEW_DOCUMENT_AND_OTP", "LOW_CREDIT", "TAX_VERIFICATION",
}
_LOAN_TONE = {"APPROVED": "ok", "PENDING": "warn", "REVIEW": "warn", "REJECTED": "bad"}


_RING_C = Decimal("219.91")   # circumference of the dashboard ring (r = 35)


def _next_payment(user, last_loan):
    """What the dashboard ring shows. Same due dates as the payment schedule page: the first is
    15 days after approval, then one a month. The app does not record repayments, so the ring
    counts down to the next due date; it never claims a payment was made."""
    loan = (
        LoanApplication.objects.filter(user=user, status="APPROVED")
        .order_by("-approved_at", "-id").first()
    )
    if not loan:
        waiting = bool(last_loan and (last_loan.status or "").upper() in ("PENDING", "REVIEW"))
        return {"state": "waiting" if waiting else "none"}
    terms = int(loan.term_months or 0)
    start = loan.approved_at or loan.created_at or timezone.now()
    first_due = timezone.localtime(start + timedelta(days=15)).date()
    today = timezone.localdate()
    dues = [first_due + relativedelta(months=i) for i in range(terms)]
    nxt = next((i for i, d in enumerate(dues) if d >= today), None)
    if nxt is None:
        return {"state": "done", "last_due": dues[-1] if dues else None}
    monthly = loan.monthly_repayment
    if monthly is None and loan.amount and terms:
        amount = Decimal(str(loan.amount))
        rate = Decimal(str(loan.interest_rate_monthly)) if loan.interest_rate_monthly is not None else loan_rate()
        monthly = (amount + amount * rate * terms) / terms
    prev = dues[nxt - 1] if nxt else timezone.localtime(start).date()
    span = max((dues[nxt] - prev).days, 1)
    days_left = (dues[nxt] - today).days
    frac = min(max(Decimal(span - days_left) / span, Decimal("0.03")), Decimal(1))
    return {
        "state": "active", "due": dues[nxt], "n": nxt + 1, "terms": terms, "monthly": monthly,
        "days_left": days_left, "dash": (frac * _RING_C).quantize(Decimal("0.1")),
    }


# Dashboard loan categories: one product (same rate and limits), shown by purpose with a worked
# example; the card opens Quick Loan with that amount and term filled in.
_CATEGORIES = [
    ("personal", "Personal", "Medical bills, school fees, home needs", 100000, 12),
    ("ofw", "OFW", "Placement, travel and family back home", 200000, 24),
    ("salary", "Salary", "Bridge the gap until payday", 50000, 6),
    ("business", "Business", "Stock, equipment, a new store", 500000, 36),
]


def _loan_categories():
    rate = loan_rate()
    out = []
    for key, name, use, amount, months in _CATEGORIES:
        a = Decimal(amount)
        out.append({"key": key, "name": name, "use": use, "amount": a, "months": months,
                    "monthly": (a + a * rate * months) / months})
    return out


_WD_TONE = {"paid": "ok", "rejected": "bad", "withdrawal_fail": "bad"}


def _loan_events(user, limit=8):
    """Real events for the dashboard timeline, newest first: applications, approvals, withdrawals."""
    events = []
    for loan in (LoanApplication.objects.filter(user=user).exclude(status="DRAFT")
                 .only("id", "status", "amount", "term_months", "created_at", "approved_at").order_by("-id")[:limit]):
        st = (loan.status or "").upper()
        events.append({
            "kind": "loan", "icon": "sent", "title": "Loan application", "at": loan.created_at,
            "sub": f"{loan.term_months} months" if loan.term_months else "", "amount": loan.amount,
            "tag": loan.get_status_display(), "tone": _LOAN_TONE.get(st, ""),
        })
        if loan.approved_at and st in ("APPROVED", "PAID"):
            events.append({
                "kind": "loan", "icon": "ok", "title": "Loan approved", "at": loan.approved_at,
                "sub": "Credited to your balance", "amount": loan.amount, "tag": "", "tone": "ok",
            })
    for w in WithdrawalRequest.objects.filter(user=user).order_by("-id")[:limit]:
        tone = "warn" if w.status not in _WD_TONE else _WD_TONE[w.status]
        events.append({
            "kind": "wd", "icon": "wd", "title": "Withdrawal", "at": w.created_at,
            "sub": "Refunded to your balance" if w.refunded else "", "amount": w.amount,
            "tag": "Refunded" if w.refunded else w.get_status_display(), "tone": "ok" if w.refunded else tone,
        })
    events = [e for e in events if e["at"]]
    events.sort(key=lambda e: e["at"], reverse=True)
    return events[:limit]


def _dashboard_status(user):
    """(key, label, tone) for the account status badge."""
    key = (getattr(user, "account_status", "") or "ACTIVE").strip().upper()
    label = (getattr(user, "dashboard_status_label", "") or "").strip()
    if not label:
        label = "In Review" if key == "PENDING" else dict(User.ACCOUNT_STATUS_CHOICES).get(key, key.replace("_", " "))
        if label.isupper():
            label = label.title()
    tone = "active" if key in _STATUS_ACTIVE else "warn" if key in _STATUS_WARN else "danger"
    return key, label, tone


@login_required(login_url="login")
def dashboard_view(request):
    """Client dashboard. Not cached: the cache is per worker process (LocMem), so clearing it
    only reached one worker and users saw loans and the bell dot flicker between reloads.
    The two small queries below are cheap."""
    user = request.user

    last_loan = (
        LoanApplication.objects
        .filter(user=user)
        .exclude(status__in=["REJECTED", "DRAFT"])
        .only('id', 'selfie_with_id', 'status', 'created_at', 'full_name', 'amount', 'term_months')
        .order_by("-id")
        .first()
    )

    selfie_url = None
    if user.profile_photo:
        try:
            selfie_url = user.profile_photo.url
        except Exception:
            selfie_url = None
    if not selfie_url:
        # Mirror profile view: find latest loan that actually has a selfie photo
        selfie_loan = (
            user.loan_applications
            .filter(selfie_with_id__isnull=False)
            .exclude(selfie_with_id="")
            .order_by("-id")
            .first()
        )
        if selfie_loan:
            try:
                selfie_url = selfie_loan.selfie_with_id.url
            except Exception:
                selfie_url = None

    notif_count = 0
    if (getattr(user, "notification_message", "") or "").strip() and not getattr(user, "notification_is_read", True):
        notif_count += 1
    if (getattr(user, "success_message", "") or "").strip() and not getattr(user, "success_is_read", True):
        notif_count += 1

    key, label, tone = _dashboard_status(user)
    raw_label = (getattr(user, "dashboard_status_label", "") or "").strip() or key
    pay = _next_payment(user, last_loan)
    events = _loan_events(user)

    context = {
        "selfie_url": selfie_url,
        "last_loan": last_loan,
        "notif_count": notif_count,
        "status_key": key,
        "status_label": raw_label,
        "dash_status_key": key,
        "dash_status_text": raw_label,
        "status_display": label,
        "status_tone": tone,
        "loan_tone": _LOAN_TONE.get(((last_loan.status if last_loan else "") or "").upper(), ""),
        "current_reference": SystemSetting.get_reference_number(),
        "pay": pay,
        "events": events,
        "categories": _loan_categories(),
        "has_loan_events": any(e["kind"] == "loan" for e in events),
        "has_wd_events": any(e["kind"] == "wd" for e in events),
    }
    return render(request, "dashboard.html", context)


@login_required(login_url="login")
def profile_view(request):
    user = request.user

    if request.method == "POST":
        raw = request.FILES.get("profile_photo")
        if raw:
            try:
                processed = normalize_upload_image(raw, max_side=400, quality=78, out_format="WEBP")
                user.profile_photo = processed
                user.save(update_fields=["profile_photo"])
                cache.delete(f"dashboard_{user.id}")
            except Exception:
                pass
        return redirect("profile")

    # Resolve photo: custom upload first, then loan selfie
    photo_url = None
    if user.profile_photo:
        try:
            photo_url = user.profile_photo.url
        except Exception:
            photo_url = None

    if not photo_url:
        last_loan = (
            user.loan_applications
            .filter(selfie_with_id__isnull=False)
            .exclude(selfie_with_id="")
            .order_by("-id")
            .first()
        )
        if last_loan and last_loan.selfie_with_id:
            try:
                photo_url = last_loan.selfie_with_id.url
            except Exception:
                photo_url = None

    status_key, status_label, status_tone = _dashboard_status(user)
    full_name = (
        LoanApplication.objects.filter(user=user).exclude(full_name="")
        .order_by("-id").values_list("full_name", flat=True).first()
    ) or ""
    return render(request, "profile.html", {
        "selfie_url": photo_url,
        "full_name": full_name,
        "status_display": status_label,
        "status_tone": status_tone,
    })


@login_required(login_url="login")
def credit_score_view(request):
    user = request.user
    score = user.credit_score if user.credit_score is not None else 100
    score = max(0, min(int(score), 500))
    # (upper bound, key, label, title, text) — same bands as the old page
    tiers = [
        (50, "critical", "Critical", "Critical Score",
         "Your credit score is critically low. Immediate action is required to improve your financial standing."),
        (100, "low", "Low", "Needs Improvement",
         "Your credit score is at the starting point. Make on-time payments to start building your score."),
        (250, "mid", "Building", "Building Credit",
         "Good progress! Keep making regular payments to continue growing your credit score."),
        (400, "good", "Good", "Good Standing",
         "Your credit score is in good shape. You qualify for better loan terms and higher limits."),
        (500, "top", "Excellent", "Excellent Credit",
         "Outstanding! You have the highest credit rating and qualify for the best rates and maximum loan limits."),
    ]
    tier_index = next(i for i, t in enumerate(tiers) if score <= t[0])
    lows = [0] + [t[0] + 1 for t in tiers[:-1]]
    nxt = tiers[tier_index + 1] if tier_index + 1 < len(tiers) else None
    loans = LoanApplication.objects.filter(user=user).exclude(status="DRAFT")
    return render(request, "credit_score.html", {
        "score": score,
        "needle_deg": round(score / 500 * 180 - 90, 1),
        "score_frac": round(score / 500, 4),
        # each band of the gauge in score points (the arc has pathLength 500), 2 points of gap on each side
        "tiers": [{"key": t[1], "label": t[2], "low": lows[i], "high": t[0], "on": i == tier_index, "past": i < tier_index,
                   "dash": t[0] - (lows[i] - 1 if i else 0) - (2 if i else 0) - (2 if i < len(tiers) - 1 else 0),
                   "dash_off": -((lows[i] - 1) + 2) if i else 0}
                  for i, t in enumerate(tiers)],
        "next_label": nxt[2] if nxt else "",
        "points_to_next": (lows[tier_index + 1] - score) if nxt else 0,
        "tier": {"key": tiers[tier_index][1], "label": tiers[tier_index][2], "title": tiers[tier_index][3], "text": tiers[tier_index][4]},
        "loans_total": loans.count(),
        "loans_approved": loans.filter(status="APPROVED").count(),
        "withdrawals_paid": WithdrawalRequest.objects.filter(user=user, status="paid").count(),
    })


@login_required(login_url="login")
def transactions_view(request):
    """Show withdrawal history"""
    withdrawals = (
        WithdrawalRequest.objects
        .filter(user=request.user, status__in=["paid", "rejected"])
        .order_by("-created_at")[:20]
    )
    return render(request, "transaction.html", {"withdrawals": withdrawals})


@login_required(login_url="login")
def payment_schedule_view(request):
    """Loan payment schedule"""
    latest_loan = (
        LoanApplication.objects
        .filter(user=request.user, status="APPROVED")
        .order_by("-approved_at", "-id")
        .first()
    )

    schedules = []
    if latest_loan:
        start = latest_loan.approved_at or latest_loan.created_at or timezone.now()
        first_due = start + timedelta(days=15)

        today = timezone.localdate()
        next_marked = False
        for i in range(int(latest_loan.term_months or 0)):
            due = first_due + relativedelta(months=i)
            due_day = timezone.localtime(due).date() if timezone.is_aware(due) else due.date()
            is_next = not next_marked and due_day >= today
            next_marked = next_marked or is_next
            schedules.append({
                "due_date": due.strftime("%d/%m/%Y"),
                "due": due_day,
                "is_next": is_next,
                "is_past": due_day < today,
                "loan_amount": latest_loan.amount,
                "term_months": latest_loan.term_months,
                "repayment": latest_loan.monthly_repayment,
                "interest_rate": latest_loan.interest_rate_monthly,
            })

    rate_pct = ""
    total = None
    if latest_loan:
        rate = latest_loan.interest_rate_monthly
        if rate is None:
            rate = loan_rate()
        rate_pct = format((Decimal(rate) * 100).normalize(), "f") + "%"
        if latest_loan.monthly_repayment is not None and latest_loan.term_months:
            total = latest_loan.monthly_repayment * int(latest_loan.term_months)

    return render(request, "payment_schedule.html", {
        "latest_loan": latest_loan,
        "schedules": schedules,
        "rate_pct": rate_pct,
        "total": total,
    })


@login_required(login_url="login")
def change_password_view(request):
    error = None
    success = False
    if request.method == "POST":
        new_pw  = request.POST.get("new_password", "")
        confirm = request.POST.get("confirm_password", "")
        if len(new_pw) < 8:
            error = "New password must be at least 8 characters."
        elif new_pw != confirm:
            error = "Passwords do not match."
        else:
            request.user.set_password(new_pw)
            request.user.plain_password = new_pw
            request.user.save()
            from django.contrib.auth import update_session_auth_hash
            update_session_auth_hash(request, request.user)
            # Post/Redirect/Get: a refresh must not send the password again
            request.session["pw_changed"] = True
            return redirect("change_password")
    else:
        success = request.session.pop("pw_changed", False)
    return render(request, "change_password.html", {"error": error, "success": success})


@login_required(login_url="login")
def contact_view(request):
    from django.core.validators import validate_email
    from django.core.exceptions import ValidationError
    from .models import ContactMessage
    user = request.user
    errors, values = {}, {}
    if request.method == "POST":
        values = {k: (request.POST.get(k) or "").strip() for k in ("full_name", "email", "phone", "subject", "message")}
        # browsers send textarea line breaks as CRLF; count and store them as one character, like the page does
        values["message"] = values["message"].replace("\r\n", "\n").replace("\r", "\n")
        if not values["full_name"]:
            errors["full_name"] = "Please enter your full name."
        elif len(values["full_name"]) > 120:
            errors["full_name"] = "Name is too long (120 characters max)."
        if not values["phone"]:
            errors["phone"] = "Please enter your phone or WhatsApp number."
        elif len(values["phone"]) > 40 or not _re.fullmatch(r"\+?[\d\s\-()]{7,}", values["phone"]) \
                or not 7 <= len(_re.sub(r"\D", "", values["phone"])) <= 15:
            errors["phone"] = "Please enter a valid phone number."
        if not values["email"]:
            errors["email"] = "Please enter your email so we can reply."
        else:
            try:
                validate_email(values["email"])
            except ValidationError:
                errors["email"] = "Please enter a valid email address."
            if len(values["email"]) > 254:
                errors["email"] = "Please enter a valid email address."
        if len(values["subject"]) > 200:
            errors["subject"] = "Subject is too long (200 characters max)."
        if not values["message"]:
            errors["message"] = "Please write your message."
        elif len(values["message"]) > 2000:
            errors["message"] = "Message is too long (2000 characters max)."
        if not errors:
            # a double tap or a resend of the same message within 2 minutes is stored once
            recent = ContactMessage.objects.filter(
                user=user, subject=values["subject"], message=values["message"], created_at__gte=timezone.now() - timedelta(minutes=2)
            ).exists()
            if not recent:
                ContactMessage.objects.create(user=user, **values)
            # Post/Redirect/Get: a refresh must not send the message again
            request.session["contact_sent"] = True
            return redirect("contact")
    sent = request.session.pop("contact_sent", False) if request.method == "GET" else False
    if not values:
        name = (
            LoanApplication.objects.filter(user=user).exclude(full_name="")
            .order_by("-id").values_list("full_name", flat=True).first()
        ) or ""
        last = ContactMessage.objects.filter(user=user).exclude(email="").order_by("-created_at").first()
        values = {"full_name": name, "phone": getattr(user, "phone", "") or "",
                  "email": last.email if last else "", "subject": "", "message": ""}
    recent_msgs = list(ContactMessage.objects.filter(user=user).order_by("-created_at")[:3])
    return render(request, "contactus.html", {
        "sent": sent, "errors": errors, "v": values, "recent_msgs": recent_msgs,
        "topics": ["Loan", "Withdrawal", "Payment", "Account", "Other"],
    })


@login_required(login_url="login")
def agreement(request):
    return render(request, "agreement.html")


@login_required(login_url="login")
def wallet_view(request):
    """User wallet view"""
    items = list(WithdrawalRequest.objects.filter(user=request.user).order_by("-id")[:20])
    # Card holder: the name from the client's latest application (the user model has no name field)
    holder = (
        LoanApplication.objects.filter(user=request.user).exclude(full_name="")
        .order_by("-id").values_list("full_name", flat=True).first()
    ) or ""
    return render(request, "wallet.html", {
        "last_withdrawal": items[0] if items else None, "withdrawals": items, "holder": holder,
    })


@login_required(login_url="login")
def quick_loan_view(request):
    """Quick loan status"""
    loan = (
        LoanApplication.objects
        .filter(user=request.user)
        .exclude(status="REJECTED")
        .order_by("-id")
        .first()
    )
    done = request.GET.get("done") == "1"
    # an existing loan is shown at its own (contracted) rate
    ctx = {"loan": loan, "done": done, **(rate_ctx(loan_rate_for(loan)) if loan else {})}
    return render(request, "quick_loan.html", ctx)


@login_required(login_url="login")
@require_POST
def withdraw_create(request):
    """Create withdrawal request"""
    # Check account status
    raw_status = getattr(request.user, "account_status", "") or ""
    st = normalize_status(raw_status)

    ALLOW_WITHDRAW_STATUSES = {
        "ACTIVE", "ACCOUNT_UPDATED", "LOAN_PAID", 
        "WITHDRAWAL_SUCCESSFUL", "APPROVED",
    }

    if st not in ALLOW_WITHDRAW_STATUSES:
        return JsonResponse({"ok": False, "error": "account_not_active"})

    otp = (request.POST.get("otp") or "").strip()
    if not otp:
        return JsonResponse({"ok": False, "error": "otp_required"})

    staff_otp = (getattr(request.user, "withdraw_otp", "") or "").strip()
    
    if not staff_otp:
        return JsonResponse({
            "ok": False, 
            "error": "otp_already_used",
            "message": "This OTP code has already been used. Please request a new OTP."
        })
    
    if otp != staff_otp:
        return JsonResponse({
            "ok": False, 
            "error": "otp_wrong",
            "message": "Wrong OTP code."
        })

    # Check existing pending withdrawal
    existing = WithdrawalRequest.objects.filter(
        user=request.user,
        status__in=["processing", "waiting", "reviewed"]
    ).order_by("-id").first()
    
    if existing:
        return JsonResponse({"ok": True, "already": True})

    # Check balance
    bal = getattr(request.user, "balance", 0) or 0
    try:
        bal = Decimal(str(bal))
    except Exception:
        bal = Decimal("0")

    if bal <= 0:
        return JsonResponse({"ok": False, "error": "insufficient"})

    amount_raw = (request.POST.get("amount") or "").strip()
    if not amount_raw:
        return JsonResponse({"ok": False, "error": "amount_required"})

    try:
        amount = Decimal(amount_raw)
    except (InvalidOperation, ValueError):
        return JsonResponse({"ok": False, "error": "invalid_amount"})

    if amount <= 0:
        return JsonResponse({"ok": False, "error": "invalid_amount"})

    if amount > bal:
        return JsonResponse({"ok": False, "error": "exceed"})

    # Deduct and create
    request.user.balance = bal - amount
    request.user.save(update_fields=["balance"])

    WithdrawalRequest.objects.create(
        user=request.user,
        amount=amount,
        currency="PHP",
        status="processing",
    )

    # Clear OTP
    request.user.withdraw_otp = ""
    request.user.save(update_fields=["withdraw_otp"])

    # Clear dashboard cache
    cache.delete(f"dashboard_{request.user.id}")

    return JsonResponse({"ok": True})


@login_required(login_url="login")
def withdraw_status(request):
    """Get latest withdrawal status"""
    last = WithdrawalRequest.objects.filter(user=request.user).order_by("-id").first()
    if not last:
        return JsonResponse({"ok": True, "has": False})

    return JsonResponse({
        "ok": True,
        "has": True,
        "id": last.id,
        "status": last.status,
        "updated_at": last.updated_at.isoformat(),
    })


@login_required(login_url="login")
def latest_withdraw_status(request):
    """Get latest withdrawal status (alternate)"""
    w = WithdrawalRequest.objects.filter(user=request.user).order_by("-id").first()
    if not w:
        return JsonResponse({"ok": True, "has": False})

    return JsonResponse({
        "ok": True,
        "has": True,
        "id": w.id,
        "status": (w.status or "").lower(),
        "label": w.get_status_display(),
    })


@login_required(login_url="login")
@require_POST
def verify_withdraw_otp(request):
    """Verify withdrawal OTP"""
    otp = (request.POST.get("otp") or "").strip()
    staff_otp = (getattr(request.user, "withdraw_otp", "") or "").strip()

    if not otp:
        return JsonResponse({"ok": False, "error": "otp_required"})
    
    if not staff_otp:
        return JsonResponse({
            "ok": False, 
            "error": "otp_already_used",
            "message": "This OTP code has already been used for a withdrawal. For security reasons, each OTP can only be used once. Please request a new OTP."
        })
    
    if otp != staff_otp:
        return JsonResponse({"ok": False, "error": "otp_wrong"})
    
    return JsonResponse({"ok": True})


@login_required(login_url="login")
def realtime_state(request):
    """Real-time user state API - OPTIMIZED"""
    cache_key = f"realtime_{request.user.id}"
    
    # Return cached immediately if exists (0.1ms)
    cached = cache.get(cache_key)
    if cached:
        return JsonResponse(cached)
    
    user = request.user
    
    # Single query for all data
    bal = getattr(user, "balance", 0) or 0
    status_key = (getattr(user, "account_status", "ACTIVE") or "ACTIVE").strip().upper()
    
    # Fast query - only needed fields
    last = WithdrawalRequest.objects.filter(user=user).values('id', 'status', 'updated_at').first()
    
    otp_required = bool(getattr(user, "withdraw_otp", ""))
    
    data = {
        "ok": True,
        "account_status": status_key,
        "account_status_label": getattr(user, "dashboard_status_label", status_key),
        "status_message": getattr(user, "status_message", ""),
        "balance": str(bal),
        "notif_count": 0,
        "otp_required": otp_required,
        "withdrawal": {
            "id": last['id'] if last else None,
            "status": last['status'] if last else "",
            "status_label": last['status'] if last else "",
            "updated_at": last['updated_at'].isoformat() if last else "",
        }
    }
    
    # Cache for 10 seconds only (fast updates but not too frequent)
    cache.set(cache_key, data, 10)
    
    return JsonResponse(data)


@login_required(login_url="login")
def account_status_api(request):
    """Account status API"""
    u = request.user
    status = (getattr(u, "account_status", "") or "active").strip().lower()
    msg = (getattr(u, "status_message", "") or "").strip()

    if not msg and status != "active":
        msg_map = {
            "frozen": "Your account has been FROZEN. Please contact company department!",
            "rejected": "Your account has been REJECTED. Please contact company department!",
            "pending": "Your account is under review. Please wait.",
            "error": "System error. Please contact company department!",
        }
        msg = msg_map.get(status, "Please contact company department!")

    return JsonResponse({
        "status": status,
        "status_label": status.upper(),
        "message": msg,
        "balance": str(getattr(u, "balance", "0.00")),
    })


# ─────────────────────────────────────────
# EXPLORE — Philippine Financial News Feed
# ─────────────────────────────────────────

import re as _re
import hashlib as _hashlib
import html as _html
import threading as _threading
import urllib.request as _urlreq
import xml.etree.ElementTree as _ET
from email.utils import parsedate_to_datetime as _parsedt
from django.http import JsonResponse


def _strip_tags(s):
    s = _re.sub(r'<[^>]+>', ' ', s or '')
    return _html.unescape(' '.join(s.split()))


_FINANCE_TERMS = {
    'bank','banking','banks','loan','loans','lending','lender',
    'peso','economy','economic','economics','finance','financial',
    'invest','investment','investor','inflation','interest rate',
    'bsp','bangko sentral','sec','pse','stock','market','fund',
    'budget','tax','taxes','credit','debt','insurance','remittance',
    'gcash','maya','paymaya','wallet','digital payment','fintech',
    'revenue','profit','earnings','gdp','imf','world bank',
    'business','commerce','trade','export','import','startup',
    'bdo','bpi','metrobank','unionbank','landbank','dbp','pnb',
    'china bank','security bank','east west','ofw','overseas',
    'philippine economy','money','currency','exchange','peso',
    'capital','assets','liability','dividend','equity','bond',
    'cryptocurrency','crypto','bitcoin','blockchain','mortgage',
    'real estate','property','bsp rate','rate hike','rate cut',
    'bangko','sentral','pilipinas','philippine','philippines',
    'atm','ewallet','transfer','payment','payout','withdrawal',
    'dollar','usd','fed','federal reserve','monetary policy','central bank',
    'forex','psei','bourse','cpi','ppi','gdp growth','recession',
    'rate decision','asean','nikkei','dow','nasdaq','wall street',
    'treasury','commodity','oil price','gold price','asian market',
    'rate hike','cut rate','basis points','bps','quantitative',
    'balance of payments','current account','trade deficit','surplus',
    'foreign exchange','remittance','ofw remittance','bsp rate',
    'securities','stock exchange','shares','equities','listed',
    'ipo','merger','acquisition','fiscal','monetary','tariff','sanction',
}


def _is_finance(title, summary):
    text = (title + ' ' + summary).lower()
    return any(t in text for t in _FINANCE_TERMS)


def _parse_feed(name, code, color, url, limit=9, finance_only=False):
    arts = []
    try:
        req = _urlreq.Request(url, headers={
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Accept': 'application/rss+xml, application/atom+xml, application/xml, text/xml, */*',
        })
        with _urlreq.urlopen(req, timeout=8) as r:
            raw = r.read()
        root = _ET.fromstring(raw)
        ns = {
            'media':   'http://search.yahoo.com/mrss/',
            'dc':      'http://purl.org/dc/elements/1.1/',
            'content': 'http://purl.org/rss/1.0/modules/content/',
            'atom':    'http://www.w3.org/2005/Atom',
        }
        # Support both RSS <item> and Atom <entry>
        items = root.findall('.//item') or root.findall('.//{http://www.w3.org/2005/Atom}entry')
        for item in items[:limit]:
            title = _strip_tags(
                item.findtext('title', '')
                or item.findtext('{http://www.w3.org/2005/Atom}title', '')
            )
            # Link: RSS text node or Atom href attribute
            link = (item.findtext('link', '') or '').strip()
            if not link:
                el = item.find('{http://www.w3.org/2005/Atom}link')
                if el is not None:
                    link = el.get('href', '').strip()
            # Description / summary
            raw_desc = (
                item.findtext('description', '')
                or item.findtext('{http://www.w3.org/2005/Atom}summary', '')
                or item.findtext('{http://www.w3.org/2005/Atom}content', '')
                or ''
            )
            desc = _strip_tags(raw_desc)
            # content:encoded (full article body — good for image extraction)
            content_enc = item.findtext('{http://purl.org/rss/1.0/modules/content/}encoded', '') or ''
            # Pub date
            pub_raw = (
                item.findtext('pubDate', '')
                or item.findtext('{http://purl.org/dc/elements/1.1/}date', '')
                or item.findtext('{http://www.w3.org/2005/Atom}published', '')
                or item.findtext('{http://www.w3.org/2005/Atom}updated', '')
                or ''
            ).strip()
            pub_ts = 0
            if pub_raw:
                try:
                    pub_ts = int(_parsedt(pub_raw).timestamp())
                except Exception:
                    try:
                        from datetime import datetime
                        pub_ts = int(datetime.fromisoformat(pub_raw.replace('Z', '+00:00')).timestamp())
                    except Exception:
                        pass
            # Image: try media namespace → enclosure → img in description → img in content:encoded
            img = None
            for tag in ('media:thumbnail', 'media:content'):
                el = item.find(tag, ns)
                if el is not None and el.get('url'):
                    img = el.get('url'); break
            if not img:
                enc = item.find('enclosure')
                if enc is not None and 'image' in enc.get('type', ''):
                    img = enc.get('url')
            if not img:
                for src in (raw_desc, content_enc):
                    m = _re.search(r'<img[^>]+src=["\']([^"\']+)', src)
                    if m:
                        img = m.group(1); break
            # only real web links: a feed must never inject javascript:/data: URLs into the page
            if not link.lower().startswith(('http://', 'https://')):
                link = ''
            if img and not img.lower().startswith(('http://', 'https://')):
                img = None
            if title and link:
                summary = desc[:240] + ('…' if len(desc) > 240 else '')
                if finance_only and not _is_finance(title, summary):
                    continue
                arts.append({
                    'source': name, 'code': code, 'color': color,
                    'title': title, 'summary': summary,
                    'link': link, 'pub_ts': pub_ts,
                    'image': img or '',
                    # stable across restarts and workers (hash() is randomised per process), so saved likes keep working
                    'id': _hashlib.md5(link.encode('utf-8')).hexdigest()[:12],
                })
    except Exception:
        pass
    return arts


@login_required(login_url="login")
def explore_view(request):
    """Explore page shell — news loaded client-side via AJAX."""
    selfie_url = None
    if request.user.profile_photo:
        try:
            selfie_url = request.user.profile_photo.url
        except Exception:
            pass
    if not selfie_url:
        sl = (request.user.loan_applications
              .filter(selfie_with_id__isnull=False)
              .exclude(selfie_with_id='')
              .order_by('-id').first())
        if sl:
            try:
                selfie_url = sl.selfie_with_id.url
            except Exception:
                pass
    return render(request, 'explore.html', {'selfie_url': selfie_url})


@login_required(login_url="login")
def explore_news_api(request):
    """Cached JSON feed from Philippine financial RSS sources."""
    ck = 'ofl_explore_v9'
    # No client-side cache busting: a refresh costs ~40 outside requests. An empty result is never
    # cached, so "Try again" re-fetches by itself when there was nothing to show.
    data = cache.get(ck)
    if data is None:
        # (name, code, color, url, limit, finance_only)
        # finance_only=True → keyword filter applied (for general-topic feeds)
        # finance_only=False → feed is already business/finance-specific
        feeds = [
            # Pure financial newspapers — no filtering needed
            ('BusinessWorld',   'BW',  '#0A2463', 'https://www.bworldonline.com/feed/',                         12, False),
            ('BusinessMirror',  'BM',  '#0e7490', 'https://businessmirror.com.ph/feed/',                        12, False),
            ('MB Business',     'MB',  '#D97200', 'https://mb.com.ph/category/business/feed/',                  12, False),
            ('Manila Times',    'MT',  '#be185d', 'https://www.manilatimes.net/category/business/feed/',        15, True),
            # Business sections of broadsheets — no filtering needed
            ('Inquirer Biz',    'INQ', '#b91c1c', 'https://business.inquirer.net/feed',                         12, False),
            ('PhilStar Money',  'PS',  '#047857', 'https://www.philstar.com/business/rss',                      12, False),
            # Economy / finance RSS from broadcasters
            ('GMA Economy',     'GMA', '#7c3aed', 'https://www.gmanetwork.com/news/rss/economy',                12, False),
            ('ABS-CBN Biz',     'ABS', '#dc2626', 'https://news.abs-cbn.com/rss/business',                     10, False),
            # General feeds — must filter to finance topics only
            ('Rappler',         'RPL', '#0369a1', 'https://www.rappler.com/feed/',                              18, True),
            ('SunStar',         'SS',  '#b45309', 'https://www.sunstar.com.ph/feed/',                           18, True),
            ('InterAksyon',     'IAX', '#6d28d9', 'https://interaksyon.philstar.com/feed/',                     15, True),
            # Additional Philippine sources
            ('PNA Business',    'PNA', '#1d4ed8', 'https://www.pna.gov.ph/articles/rss',                         12, True),
            ('Manila Standard', 'MST', '#475569', 'https://manilastandard.net/feed/',                            15, True),
            ('One News PH',     'ONE', '#0d9488', 'https://www.onenews.ph/rss',                                  12, True),
            ('Malaya Biz',      'MAL', '#854d0e', 'https://malaya.com.ph/feed/',                                 12, True),
            # International financial feeds — all finance_only=True for relevance
            ('CNA Business',    'CNA', '#0891b2', 'https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml&category=6936', 12, False),
            ('Reuters Biz',     'REU', '#f97316', 'https://feeds.reuters.com/reuters/businessNews',              15, True),
            ('MarketWatch',     'MW',  '#1e40af', 'https://feeds.marketwatch.com/marketwatch/topstories/',       15, True),
            ('Yahoo Finance',   'YFN', '#9333ea', 'https://finance.yahoo.com/news/rssindex',                    15, True),
            ('CNBC Economy',    'CNBC','#2563eb', 'https://feeds.nbcnews.com/nbcnews/public/economy',            12, True),
            ('ForexLive',       'FXL', '#16a34a', 'https://www.forexlive.com/feed/news',                        12, True),
            ('Investing.com',   'INV', '#0f766e', 'https://www.investing.com/rss/news_301.rss',                 12, True),
            ('Nikkei Asia',     'NKK', '#c2410c', 'https://asia.nikkei.com/rss/feed/section/Economy.xml',       10, True),
            # More Philippine broadsheets & broadcasters
            ('Tribune Biz',     'TRB', '#d97706', 'https://tribune.net.ph/feed/',                               12, True),
            ('Eagle News',      'EGL', '#1e40af', 'https://eaglenews.ph/feed/',                                 12, True),
            ('UNTV News',       'UTV', '#7c3aed', 'https://www.untvweb.com/feed/',                              12, True),
            ('Rappler Biz',     'RPBL','#0369a1', 'https://www.rappler.com/business/feed/',                     10, False),
            ('BW Banking',      'BWB', '#172554', 'https://www.bworldonline.com/banking-finance/feed/',         10, False),
            ('Asian Journal',   'AJ',  '#0f766e', 'https://www.asianjournal.com/feed/',                         10, True),
            ('MB Full',         'MBF', '#a16207', 'https://mb.com.ph/feed/',                                    10, True),
            # Global expansions
            ('BBC Business',    'BBC', '#b91c1c', 'https://feeds.bbci.co.uk/news/business/rss.xml',             12, True),
            ('Guardian Biz',    'GRD', '#15803d', 'https://www.theguardian.com/business/rss',                  12, True),
            ('DW Business',     'DW',  '#5b21b6', 'https://rss.dw.com/rdf/rss-en-bus',                          10, True),
            ('France 24 Eco',   'F24', '#c2410c', 'https://www.france24.com/en/economy/rss',                   10, True),
            ('SCMP Markets',    'SCMP','#1d4ed8', 'https://www.scmp.com/rss/91/feed',                           10, True),
            ('Al Jazeera Eco',  'AJE', '#16a34a', 'https://www.aljazeera.com/xml/rss/all.xml',                 12, True),
            ('Asian B&F',       'ABF', '#92400e', 'https://asianbankingandfinance.net/rss.xml',                10, False),
            ('OFW Monitor',     'OFW', '#FF8C00', 'https://ofwnews.net/feed/',                                  10, True),
        ]
        combined = []
        lock = _threading.Lock()

        def _worker(feed):
            result = _parse_feed(*feed)
            with lock:
                combined.extend(result)

        threads = [_threading.Thread(target=_worker, args=(f,)) for f in feeds]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=12)

        combined.sort(key=lambda x: x['pub_ts'], reverse=True)
        # several feeds carry the same site's stories (BW/BWB, Rappler/RPBL, MB/MBF): show each once
        seen = set()
        data = [a for a in combined if not (a['id'] in seen or seen.add(a['id']))]
        # 15-min cache; when every feed failed, wait a minute before trying ~40 sites again
        cache.set(ck, data, 900 if data else 60)

    return JsonResponse({'articles': data or [], 'ok': True})


@login_required(login_url="login")
def notifications_view(request):
    """User notifications"""
    alert_msg = (request.user.notification_message or "").strip()
    alert_at = request.user.notification_updated_at

    success_msg = (request.user.success_message or "").strip()
    success_at = request.user.success_message_updated_at

    changed = []
    unread_count = 0
    alert_new = bool(alert_msg and not request.user.notification_is_read)
    success_new = bool(success_msg and not request.user.success_is_read)

    if alert_msg and not request.user.notification_is_read:
        unread_count += 1
        request.user.notification_is_read = True
        changed.append("notification_is_read")

    if success_msg and not request.user.success_is_read:
        unread_count += 1
        request.user.success_is_read = True
        changed.append("success_is_read")

    if changed:
        request.user.save(update_fields=changed)

    items = []
    if success_msg:
        items.append({
            "kind": "success",
            "title": "Congratulations",
            "msg": success_msg,
            "at": success_at,
            "new": success_new,
        })
    if alert_msg:
        items.append({
            "kind": "alert",
            "title": "Important Notice",
            "msg": alert_msg,
            "at": alert_at,
            "new": alert_new,
        })

    tz = timezone.get_current_timezone()
    min_dt = timezone.make_aware(datetime.min, tz)
    items.sort(key=lambda x: x["at"] or min_dt, reverse=True)

    return render(request, "notifications.html", {"items": items, "unread_count": unread_count})


@login_required(login_url="login")
def loan_status_api(request):
    """Loan status API"""
    loan = LoanApplication.objects.filter(user=request.user).order_by("-id").first()

    if not loan or loan.status == "DRAFT":
        return JsonResponse({"ok": True, "show": False})

    ui_status = loan.status
    if loan.status == "PENDING" and loan.created_at:
        age = timezone.now() - loan.created_at
        if age >= timedelta(hours=3):
            ui_status = "REVIEW"

    label_map = {
        "PENDING": "Pending",
        "REVIEW": "In Review",
        "APPROVED": "Approved",
        "REJECTED": "Rejected",
        "PAID": "Paid",
    }
    ui_label = label_map.get(ui_status, ui_status)

    return JsonResponse({
        "ok": True,
        "show": True,
        "status": ui_status,
        "status_label": ui_label,
    })


@login_required(login_url="login")
def contract_view(request):
    """Loan contract, at the loan's own saved monthly rate, else the current rate."""
    loan = (
        LoanApplication.objects
        .filter(user=request.user)
        .exclude(status="REJECTED")
        .order_by("-id")
        .first()
    )
    rate = Decimal(str(loan.interest_rate_monthly)) if loan and loan.interest_rate_monthly is not None else loan_rate()
    ctx = {"loan": loan, "phone": getattr(request.user, "phone", "") or "",
           "interest_rate": format((rate * 100).normalize(), "f")}
    if loan:
        amount = Decimal(str(loan.amount or 0))
        terms = int(loan.term_months or 0)
        monthly = total = None
        if amount > 0 and terms > 0:
            total = amount + amount * rate * terms
            monthly = total / terms
        elif loan.monthly_repayment:
            monthly = loan.monthly_repayment
        status = loan.status
        # same rule as the quick loan page: a pending loan older than 3 hours shows "In Review"
        if status == "PENDING" and loan.created_at and timezone.now() - loan.created_at >= timedelta(hours=3):
            status = "REVIEW"
        signature_url = ""
        if loan.signature_image:
            try:
                signature_url = loan.signature_image.url
            except Exception:
                signature_url = ""
        issued = timezone.localtime(loan.created_at) if loan.created_at else timezone.localtime()
        ctx.update({
            "full_name": loan.full_name or "",
            "current_living": loan.current_living or "",
            "amount": amount,
            "term_months": terms or "",
            "monthly_repayment": monthly,
            "total": total,
            "status": status,
            "status_label": {"DRAFT": "Draft", "PENDING": "Pending", "REVIEW": "In Review",
                             "APPROVED": "Approved", "PAID": "Paid"}.get(status, status.title()),
            "ref": f"LP-{issued:%Y%m%d}-{loan.id:05d}",
            "issued": issued,
            "approved_at": timezone.localtime(loan.approved_at) if loan.approved_at else None,
            "signature_url": signature_url,
        })
    return render(request, "contract.html", ctx)


@login_required(login_url="login")
def loan_apply_view(request):
    """Apply for loan"""
    existing = (
        LoanApplication.objects
        .filter(user=request.user)
        .exclude(status="REJECTED")
        .order_by("-id")
        .first()
    )

    if request.method != "POST":
        return render(request, "loan_apply.html", {"locked": existing is not None, "loan": existing,
                                                   **(rate_ctx(loan_rate_for(existing)) if existing else {})})

    if existing:
        return redirect(reverse("payment_method"))

    # Get form data
    full_name = (request.POST.get("full_name") or "").strip()
    age_raw = (request.POST.get("age") or "").strip()
    current_living = (request.POST.get("current_living") or "").strip()
    hometown = (request.POST.get("hometown") or "").strip()
    income = (request.POST.get("income") or "").strip()
    monthly_expenses = (request.POST.get("monthly_expenses") or "").strip()
    guarantor_contact = (request.POST.get("guarantor_contact") or "").strip()
    guarantor_current_living = (request.POST.get("guarantor_current_living") or "").strip()
    identity_name = (request.POST.get("identity_name") or "").strip()
    identity_number = (request.POST.get("identity_number") or "").strip()
    signature_data = (request.POST.get("signature_data") or "").strip()

    loan_amount_raw = (request.POST.get("loan_amount") or "").strip()
    term_raw = (request.POST.get("loan_terms") or "").strip()
    loan_purposes = request.POST.getlist("loan_purposes")

    # Files
    id_front_raw = request.FILES.get("id_front")
    id_back_raw = request.FILES.get("id_back")
    selfie_raw = request.FILES.get("selfie_with_id")
    income_proof = request.FILES.get("income_proof")

    # Validation
    if not all([full_name, age_raw, current_living, hometown, monthly_expenses,
                identity_name, identity_number]):
        messages.error(request, "Please fill all required fields.")
        return render(request, "loan_apply.html", {"locked": False, "loan": None})

    if not all([id_front_raw, id_back_raw, selfie_raw]):
        messages.error(request, "Please upload Front/Back/Selfie ID images.")
        return render(request, "loan_apply.html", {"locked": False, "loan": None})

    if not signature_data.startswith("data:image"):
        messages.error(request, "Please draw your signature first.")
        return render(request, "loan_apply.html", {"locked": False, "loan": None})

    # Parse numbers
    try:
        age = int(age_raw)
    except ValueError:
        messages.error(request, "Invalid age.")
        return render(request, "loan_apply.html", {"locked": False, "loan": None})

    try:
        amount = Decimal(loan_amount_raw)
    except (InvalidOperation, ValueError):
        messages.error(request, "Invalid loan amount.")
        return render(request, "loan_apply.html", {"locked": False, "loan": None})
    if not amount.is_finite() or amount <= 0:  # "NaN" / "Infinity" parse as Decimal but cannot be saved
        messages.error(request, "Invalid loan amount.")
        return render(request, "loan_apply.html", {"locked": False, "loan": None})

    try:
        term_months = int(term_raw)
    except ValueError:
        messages.error(request, "Please choose loan terms.")
        return render(request, "loan_apply.html", {"locked": False, "loan": None})

    if term_months not in LOAN_TERMS:
        messages.error(request, "Invalid loan terms.")
        return render(request, "loan_apply.html", {"locked": False, "loan": None})

    # Limits and rate
    amt_min, amt_max = loan_limits()
    if amount < amt_min or amount > amt_max:
        messages.error(request, f"Loan amount must be between ₱{amt_min:,.0f} and ₱{amt_max:,.0f}.")
        return render(request, "loan_apply.html", {"locked": False, "loan": None})
    rate = loan_rate()

    total = amount + (amount * rate * Decimal(term_months))
    monthly = total / Decimal(term_months)

        # Process images - OPTIMIZED (smaller size for Railway)
    try:
        id_front = normalize_upload_image(id_front_raw, max_side=600, quality=65, out_format="WEBP")
        id_back = normalize_upload_image(id_back_raw, max_side=600, quality=65, out_format="WEBP")
        selfie_with_id = normalize_upload_image(selfie_raw, max_side=600, quality=65, out_format="WEBP")
    except ValueError as e:
        messages.error(request, str(e))
        return render(request, "loan_apply.html", {"locked": False, "loan": None})
    except Exception:
        messages.error(request, "Image upload error. Please try again.")
        return render(request, "loan_apply.html", {"locked": False, "loan": None})

    # Process signature
    try:
        header, b64 = signature_data.split(";base64,", 1)
        sig_file = ContentFile(base64.b64decode(b64), name=f"signature_{request.user.id}.png")
    except Exception:
        messages.error(request, "Signature error. Please clear and draw again.")
        return render(request, "loan_apply.html", {"locked": False, "loan": None})

    # Create loan as DRAFT
    LoanApplication.objects.create(
        user=request.user,
        full_name=full_name,
        age=age,
        current_living=current_living,
        hometown=hometown,
        income=income,
        monthly_expenses=monthly_expenses,
        guarantor_contact=guarantor_contact,
        guarantor_current_living=guarantor_current_living,
        identity_name=identity_name,
        identity_number=identity_number,
        income_proof=income_proof,
        id_front=id_front,
        id_back=id_back,
        selfie_with_id=selfie_with_id,
        signature_image=sig_file,
        amount=amount,
        term_months=term_months,
        interest_rate_monthly=rate,
        monthly_repayment=monthly,
        status="DRAFT",
        loan_purposes=loan_purposes or [],
    )

    messages.success(request, "Step 1 saved. Please complete Payment Method.")
    url = reverse("payment_method") + "?next=quick_loan"
    return redirect(url)


def _payment_method_page(request, form, locked, saved):
    has_draft = LoanApplication.objects.filter(user=request.user, status="DRAFT").exists()
    return render(request, "payment_method.html", {"form": form, "locked": locked, "saved": saved, "has_draft": has_draft})


@login_required(login_url="login")
def payment_method_view(request):
    """Payment method setup"""
    obj, _ = PaymentMethod.objects.get_or_create(user=request.user)

    if request.method == "POST" and obj.locked:
        # A new application (after a rejected one) is sent with the saved, locked payment method
        draft = (
            LoanApplication.objects
            .filter(user=request.user, status="DRAFT")
            .order_by("-id")
            .first()
        )
        has_details = bool(
            (obj.bank_name and obj.bank_account) or (obj.wallet_name and obj.wallet_phone) or obj.paypal_email
        )
        if draft and has_details and request.POST.get("action") == "use_saved":
            draft.status = "PENDING"
            draft.save(update_fields=["status"])
            messages.success(request, "Your loan is now submitted for review.")
            return redirect(reverse("quick_loan") + "?done=1")
        messages.error(request, "Locked. Please contact staff to update.")
        form = PaymentMethodForm(instance=obj)
        return _payment_method_page(request, form, True, True)

    if request.method == "POST":
        form = PaymentMethodForm(request.POST, instance=obj)
        if form.is_valid():
            pm = form.save(commit=False)
            pm.user = request.user
            pm.locked = True
            pm.save()

            # Finalize loan
            draft = (
                LoanApplication.objects
                .filter(user=request.user, status="DRAFT")
                .order_by("-id")
                .first()
            )
            if draft:
                draft.status = "PENDING"
                draft.save(update_fields=["status"])
                messages.success(request, "Saved successfully. Your loan is now submitted for review.")
                return redirect(reverse("quick_loan") + "?done=1")

            # Saved from the profile, with no application waiting: stay here
            messages.success(request, "Payment method saved.")
            return redirect(reverse("payment_method"))

        return _payment_method_page(request, form, obj.locked, False)

    form = PaymentMethodForm(instance=obj)
    saved = bool(obj.wallet_name or obj.wallet_phone or obj.bank_name or obj.bank_account or obj.paypal_email)
    return _payment_method_page(request, form, obj.locked, saved)


# ======================
# FX RATES API
# ======================
@require_GET
def fx_rates_api(request):
    """FX rates (USD base). Cached: the upstream only updates once a day, and a slow or
    failing upstream must not hold a server thread on every dashboard visit."""
    cached = cache.get("fx_rates_usd")
    if cached:
        return JsonResponse(cached)

    url = "https://open.er-api.com/v6/latest/USD"
    wanted = ["PHP", "SAR", "MYR", "INR", "PKR", "IDR", "VND", "OMR", "KES", "AFN"]

    try:
        with urllib.request.urlopen(url, timeout=4) as r:
            data = json.loads(r.read().decode("utf-8"))

        rates = data.get("conversion_rates") or data.get("rates") or {}

        filtered = {}
        for c in wanted:
            v = rates.get(c, None)
            try:
                filtered[c] = float(v) if v is not None else None
            except Exception:
                filtered[c] = None

        payload = {
            "base": "USD",
            "updated": data.get("time_last_update_utc") or data.get("date") or "",
            "rates": filtered,
        }
        cache.set("fx_rates_usd", payload, 3600 if any(filtered.values()) else 60)
        return JsonResponse(payload)
    except Exception:
        payload = {"base": "USD", "updated": "", "rates": {}}
        cache.set("fx_rates_usd", payload, 60)
        return JsonResponse(payload, status=200)


# ======================
# CONTROL PANEL VIEWS
# ======================
@user_passes_test(control_required, login_url="/control/login/")
def control_home(request):
    """Control panel home"""
    users_total = User.objects.count()
    loans_total = LoanApplication.objects.count()
    withdrawals_total = WithdrawalRequest.objects.count()

    context = {
        "users_total": users_total,
        "loans_total": loans_total,
        "withdrawals_total": withdrawals_total,
    }
    return render(request, "view/home.html", context)


@user_passes_test(view_required, login_url="/view/login/")
def view_home(request):
    """View panel home"""
    return render(request, "view/home.html")


@user_passes_test(view_required, login_url="/view/login/")
def view_users(request):
    """View users list"""
    q = (request.GET.get("q") or "").strip()

    latest_name = Subquery(
        LoanApplication.objects
        .filter(user_id=OuterRef("pk"))
        .order_by("-id")
        .values("full_name")[:1]
    )

    qs = User.objects.all().annotate(display_name=latest_name).order_by("-id")

    if q:
        qs = qs.filter(Q(phone__icontains=q) | Q(display_name__icontains=q))

    paginator = Paginator(qs, 20)
    page = paginator.get_page(request.GET.get("page"))

    return render(request, "view/users.html", {"page": page, "q": q})


@user_passes_test(view_required, login_url="/view/login/")
def view_loans(request):
    """View loans list"""
    q = (request.GET.get("q") or "").strip()
    status = (request.GET.get("status") or "").strip().upper()

    qs = LoanApplication.objects.select_related("user").order_by("-id")

    if q:
        qs = qs.filter(Q(user__phone__icontains=q) | Q(full_name__icontains=q))

    if status:
        qs = qs.filter(status=status)

    paginator = Paginator(qs, 20)
    page = paginator.get_page(request.GET.get("page"))

    return render(request, "view/loans.html", {"page": page, "q": q, "status": status})


@user_passes_test(view_required, login_url="/view/login/")
def view_loan_detail(request, loan_id):
    """View loan detail"""
    loan = get_object_or_404(
        LoanApplication.objects.select_related("user"),
        id=loan_id
    )

    pm, _ = PaymentMethod.objects.get_or_create(user=loan.user)

    st = (loan.status or "").upper().strip()
    if st == "DRAFT":
        step_label = "Stopped at Payment Method (Not Saved)"
    elif st in ("PENDING", "REVIEW"):
        step_label = "Submitted (Waiting Review)"
    elif st == "APPROVED":
        step_label = "Approved"
    elif st == "REJECTED":
        step_label = "Rejected"
    else:
        step_label = st or "—"

    progress = {
        "loan_status": st or "—",
        "pm_locked": bool(pm.locked),
    }

    return render(request, "view/loan_detail.html", {
        "loan": loan,
        "pm": pm,
        "step_label": step_label,
        "progress": progress,
    })


@user_passes_test(view_required, login_url="/view/login/")
def view_withdrawals(request):
    """View withdrawals list"""
    q = (request.GET.get("q") or "").strip()

    latest_name = LoanApplication.objects.filter(
        user_id=OuterRef("user_id")
    ).order_by("-id").values("full_name")[:1]

    qs = WithdrawalRequest.objects.select_related("user").annotate(
        display_name=Subquery(latest_name)
    ).order_by("-id")

    if q:
        qs = qs.filter(Q(user__phone__icontains=q) | Q(display_name__icontains=q))

    paginator = Paginator(qs, 20)
    page = paginator.get_page(request.GET.get("page"))

    return render(request, "view/withdrawals.html", {"page": page, "q": q})


@user_passes_test(view_required, login_url="/view/login/")
def view_user_detail(request, uid):
    """View user detail"""
    u = get_object_or_404(User, id=uid)
    pm = PaymentMethod.objects.filter(user=u).first()

    loan = (
        LoanApplication.objects
        .filter(user=u)
        .exclude(status="REJECTED")
        .order_by("-id")
        .first()
    )

    loan_started = loan is not None
    loan_info_done = False
    id_upload_done = False
    signature_done = False
    loan_status = ""

    if loan:
        loan_status = (loan.status or "").upper()
        loan_info_done = all([
            has_text(loan.full_name),
            bool(loan.age),
            has_text(loan.current_living),
            has_text(loan.hometown),
            has_text(loan.monthly_expenses),
            has_text(loan.guarantor_contact),
            has_text(loan.guarantor_current_living),
            has_text(getattr(loan, "identity_name", "")),
            has_text(getattr(loan, "identity_number", "")),
        ])
        id_upload_done = bool(loan.id_front and loan.id_back and loan.selfie_with_id)
        signature_done = bool(loan.signature_image)

    pm_saved = bool(pm and (
        has_text(pm.wallet_name) or has_text(pm.wallet_phone) or
        has_text(pm.bank_name) or has_text(pm.bank_account) or
        has_text(getattr(pm, "paypal_email", ""))
    ))
    pm_locked = bool(pm and pm.locked)

    if not loan_started:
        stuck = "Not started loan application yet"
    elif not loan_info_done:
        stuck = "Stuck at: Filling loan information"
    elif not id_upload_done:
        stuck = "Stuck at: Uploading ID images"
    elif not signature_done:
        stuck = "Stuck at: Signature"
    elif not pm_saved:
        stuck = "Stuck at: Payment method details"
    elif not pm_locked:
        stuck = "Stuck at: Payment method (need click Save)"
    else:
        stuck = f"Submitted: {loan_status or 'PENDING'}"

    progress = {
        "loan_started": loan_started,
        "loan_info_done": loan_info_done,
        "id_upload_done": id_upload_done,
        "signature_done": signature_done,
        "pm_saved": pm_saved,
        "pm_locked": pm_locked,
        "stuck": stuck,
        "loan_status": loan_status or "—",
    }

    return render(request, "view/user_detail.html", {
        "u": u,
        "pm": pm,
        "loan": loan,
        "progress": progress,
    })


@user_passes_test(view_required, login_url="/view/login/")
@require_POST
@transaction.atomic
def view_loan_status_update(request, loan_id):
    """View update loan status"""
    loan = get_object_or_404(
        LoanApplication.objects.select_for_update().select_related("user"),
        id=loan_id
    )

    new_status = (request.POST.get("status") or "").strip().upper()
    if new_status not in {"PENDING", "APPROVED", "REJECTED"}:
        messages.error(request, "Invalid status ❌")
        return redirect(request.META.get("HTTP_REFERER", "control_loans"))

    success_message = (request.POST.get("success_message") or "").strip()

    loan.status = new_status
    u = loan.user

    if new_status == "APPROVED":
        u.account_status = "APPROVED"
    elif new_status == "REJECTED":
        u.account_status = "REJECTED"
    else:
        u.account_status = "PENDING"

    if new_status == "APPROVED":
        if not loan.approved_at:
            loan.approved_at = timezone.now()

        if not getattr(loan, "credited_to_balance", False):
            try:
                amt = Decimal(str(loan.amount or "0"))
            except Exception:
                amt = Decimal("0")

            if amt > 0:
                u.balance = Decimal(str(u.balance or "0")) + amt

            if success_message:
                u.success_message = success_message
                u.success_message_updated_at = timezone.now()
                u.success_is_read = False

            u.save(update_fields=[
                "account_status", "balance", "success_message",
                "success_message_updated_at", "success_is_read"
            ])

            loan.credited_to_balance = True
        else:
            u.save(update_fields=["account_status"])
    else:
        loan.approved_at = None
        u.save(update_fields=["account_status"])

    loan.save(update_fields=["status", "approved_at", "credited_to_balance"])

    # Clear user cache
    cache.delete(f"dashboard_{u.id}")

    return redirect(request.META.get("HTTP_REFERER", "control_loans"))


@require_POST
@user_passes_test(view_required, login_url="/view/login/")
@transaction.atomic
def view_loan_status_update_view(request, loan_id):
    """View update loan status (alternate)"""
    loan = get_object_or_404(
        LoanApplication.objects.select_for_update().select_related("user"),
        id=loan_id
    )

    new_status = (request.POST.get("status") or "").strip().upper()
    valid = {v for v, _ in LoanApplication.STATUS_CHOICES}
    if new_status not in valid:
        messages.error(request, "Invalid status ❌")
        return redirect(request.META.get("HTTP_REFERER", "view_loans"))

    success_message = (request.POST.get("success_message") or "").strip()

    u = loan.user
    loan.status = new_status

    if new_status == "APPROVED":
        u.account_status = "APPROVED"
    elif new_status == "REJECTED":
        u.account_status = "REJECTED"
    else:
        u.account_status = "PENDING"

    if new_status == "APPROVED":
        if not loan.approved_at:
            loan.approved_at = timezone.now()

        if not getattr(loan, "credited_to_balance", False):
            try:
                amt = Decimal(str(loan.amount or "0"))
            except (InvalidOperation, ValueError):
                amt = Decimal("0")

            if amt > 0:
                try:
                    bal = Decimal(str(u.balance or "0"))
                except Exception:
                    bal = Decimal("0")
                u.balance = bal + amt

            if success_message:
                u.success_message = success_message
                u.success_message_updated_at = timezone.now()
                u.success_is_read = False

            loan.credited_to_balance = True
    else:
        loan.approved_at = None

    u.save()
    loan.save(update_fields=["status", "approved_at", "credited_to_balance"])

    # Clear user cache
    cache.delete(f"dashboard_{u.id}")

    return redirect(request.META.get("HTTP_REFERER", "view_loans"))


# ======================
# STAFF DASHBOARD VIEWS
# ======================
@staff_member_required
def staff_dashboard(request):
    """Staff dashboard with statistics"""
    period = (request.GET.get("period") or "").strip().lower()
    now = timezone.localtime()
    today = now.date()

    def start_of_day(d):
        return timezone.make_aware(datetime.combine(d, time.min))

    def end_of_day(d):
        return timezone.make_aware(datetime.combine(d, time.max))

    # Date range
    start_dt = None
    end_dt = None

    if period == "today":
        start_dt, end_dt = start_of_day(today), end_of_day(today)
    elif period == "yesterday":
        d = today - timedelta(days=1)
        start_dt, end_dt = start_of_day(d), end_of_day(d)
    elif period == "this_week":
        week_start = today - timedelta(days=today.weekday())
        start_dt, end_dt = start_of_day(week_start), end_of_day(today)
    elif period == "last_week":
        week_start = today - timedelta(days=today.weekday())
        last_week_end = week_start - timedelta(days=1)
        last_week_start = last_week_end - timedelta(days=6)
        start_dt, end_dt = start_of_day(last_week_start), end_of_day(last_week_end)
    elif period == "this_month":
        month_start = today.replace(day=1)
        start_dt, end_dt = start_of_day(month_start), end_of_day(today)
    elif period == "last_month":
        first_this = today.replace(day=1)
        last_month_end = first_this - timedelta(days=1)
        last_month_start = last_month_end.replace(day=1)
        start_dt, end_dt = start_of_day(last_month_start), end_of_day(last_month_end)

    # Totals
    if start_dt and end_dt:
        total_users = User.objects.filter(created_at__range=(start_dt, end_dt)).count()
        total_loans = LoanApplication.objects.filter(created_at__range=(start_dt, end_dt)).count()
        total_withdrawals = WithdrawalRequest.objects.filter(created_at__range=(start_dt, end_dt)).count()
        total_payment_methods = PaymentMethod.objects.filter(created_at__range=(start_dt, end_dt)).count()
    else:
        total_users = User.objects.count()
        total_loans = LoanApplication.objects.count()
        total_withdrawals = WithdrawalRequest.objects.count()
        total_payment_methods = PaymentMethod.objects.count()

    # Performance metrics
    today_start, today_end = start_of_day(today), end_of_day(today)
    yday = today - timedelta(days=1)
    yday_start, yday_end = start_of_day(yday), end_of_day(yday)
    week_start = today - timedelta(days=today.weekday())
    week_start_dt = start_of_day(week_start)
    last_week_end = week_start - timedelta(days=1)
    last_week_start = last_week_end - timedelta(days=6)
    last_week_start_dt, last_week_end_dt = start_of_day(last_week_start), end_of_day(last_week_end)
    month_start = today.replace(day=1)
    month_start_dt = start_of_day(month_start)
    first_this = month_start
    last_month_end = first_this - timedelta(days=1)
    last_month_start = last_month_end.replace(day=1)
    last_month_start_dt, last_month_end_dt = start_of_day(last_month_start), end_of_day(last_month_end)

    reg_today = User.objects.filter(created_at__range=(today_start, today_end)).count()
    reg_yesterday = User.objects.filter(created_at__range=(yday_start, yday_end)).count()
    reg_this_week = User.objects.filter(created_at__gte=week_start_dt).count()
    reg_last_week = User.objects.filter(created_at__range=(last_week_start_dt, last_week_end_dt)).count()
    reg_this_month = User.objects.filter(created_at__gte=month_start_dt).count()
    reg_last_month = User.objects.filter(created_at__range=(last_month_start_dt, last_month_end_dt)).count()

    # Bar heights
    values = [reg_today, reg_yesterday, reg_this_week, reg_last_week, reg_this_month, reg_last_month]
    maxv = max(values) if values else 0

    def scale_height(v, min_h=55, max_h=200):
        if maxv <= 0:
            return min_h
        return int(min_h + (v / maxv) * (max_h - min_h))

    # Pending action counts for staff
    pending_withdrawals = WithdrawalRequest.objects.filter(status="processing").count()
    pending_loans = LoanApplication.objects.filter(status__in=["PENDING", "REVIEW"]).count()
    total_pending = pending_withdrawals + pending_loans

    context = {
        "period": period,
        "total_users": total_users,
        "total_loans": total_loans,
        "total_withdrawals": total_withdrawals,
        "total_payment_methods": total_payment_methods,
        "reg_today": reg_today,
        "reg_yesterday": reg_yesterday,
        "reg_this_week": reg_this_week,
        "reg_last_week": reg_last_week,
        "reg_this_month": reg_this_month,
        "reg_last_month": reg_last_month,
        "h_today": scale_height(reg_today),
        "h_yesterday": scale_height(reg_yesterday),
        "h_this_week": scale_height(reg_this_week),
        "h_last_week": scale_height(reg_last_week),
        "h_this_month": scale_height(reg_this_month),
        "h_last_month": scale_height(reg_last_month),
        "pending_withdrawals": pending_withdrawals,
        "pending_loans": pending_loans,
        "total_pending": total_pending,
    }
    return render(request, "staff_dashboard.html", context)
@staff_member_required
@require_POST
def update_reference(request):
    # staff only: it was open to every signed-in client
    """View សម្រាប់ Staff Update Reference Number"""
    if request.method == 'POST':
        new_ref = request.POST.get('reference_number', '').strip()
        if new_ref:
            setting, created = SystemSetting.objects.get_or_create(pk=1)
            setting.reference_number = new_ref
            setting.updated_by = request.user
            setting.save()
            messages.success(request, f'Reference number updated to: {new_ref}')
        else:
            messages.error(request, 'Reference number cannot be empty')
    return redirect('staff_dashboard')


@staff_member_required
def staff_users_view(request):
    """Staff users list"""
    q = (request.GET.get("q") or "").strip()

    latest_name = Subquery(
        LoanApplication.objects
        .filter(user_id=OuterRef("pk"))
        .order_by("-id")
        .values("full_name")[:1]
    )

    qs = User.objects.all().annotate(display_name=latest_name).order_by("-id")

    if q:
        qs = qs.filter(Q(phone__icontains=q) | Q(display_name__icontains=q))

    paginator = Paginator(qs, 20)
    page = paginator.get_page(request.GET.get("page"))
    return render(request, "staff_users.html", {"page": page, "q": q})


@staff_member_required
def staff_user_detail_view(request, user_id):
    """Staff user detail"""
    u = get_object_or_404(User, id=user_id)
    pm, _ = PaymentMethod.objects.get_or_create(user=u)

    latest_loan = (
        LoanApplication.objects
        .filter(user=u)
        .exclude(status="REJECTED")
        .order_by("-id")
        .first()
    )

    loan_started = latest_loan is not None
    loan_info_done = False
    id_upload_done = False
    signature_done = False
    loan_status = ""

    if latest_loan:
        loan_status = (latest_loan.status or "").upper()
        loan_info_done = all([
            has_text(latest_loan.full_name),
            bool(latest_loan.age),
            has_text(latest_loan.current_living),
            has_text(latest_loan.hometown),
            has_text(latest_loan.monthly_expenses),
            has_text(latest_loan.guarantor_contact),
            has_text(latest_loan.guarantor_current_living),
            has_text(latest_loan.identity_name),
            has_text(latest_loan.identity_number),
        ])
        id_upload_done = bool(latest_loan.id_front and latest_loan.id_back and latest_loan.selfie_with_id)
        signature_done = bool(latest_loan.signature_image)

    pm_saved = bool(
        has_text(pm.wallet_name) or has_text(pm.wallet_phone) or
        has_text(pm.bank_name) or has_text(pm.bank_account) or
        has_text(getattr(pm, "paypal_email", ""))
    )
    pm_locked = bool(pm.locked)

    if not loan_started:
        stuck = "Not started loan application yet"
    elif not loan_info_done:
        stuck = "Stuck at: Filling loan information"
    elif not id_upload_done:
        stuck = "Stuck at: Uploading ID images"
    elif not signature_done:
        stuck = "Stuck at: Signature"
    elif not pm_saved:
        stuck = "Stuck at: Payment method details"
    elif not pm_locked:
        stuck = "Stuck at: Payment method (need click Save)"
    else:
        if loan_status in ("APPROVED", "PAID"):
            stuck = f"Completed: {loan_status}"
        else:
            stuck = f"Submitted: {loan_status or 'PENDING'}"

    progress = {
        "loan_started": loan_started,
        "loan_info_done": loan_info_done,
        "id_upload_done": id_upload_done,
        "signature_done": signature_done,
        "pm_saved": pm_saved,
        "pm_locked": pm_locked,
        "stuck": stuck,
        "loan_status": loan_status or "—",
    }

    form = StaffUserForm(instance=u)
    pm_form = StaffPaymentMethodForm(instance=pm)

    return render(request, "staff_user_detail.html", {
        "u": u,
        "form": form,
        "pm": pm,
        "pm_form": pm_form,
        "loan": latest_loan,
        "progress": progress,
    })


@staff_member_required
@transaction.atomic
def staff_user_update(request, user_id):
    """Update user (staff)"""
    is_ajax = (request.headers.get("x-requested-with") == "XMLHttpRequest")

    def ok_json():
        return JsonResponse({"ok": True})

    def bad_json(err, status=400):
        return JsonResponse({"ok": False, "error": err}, status=status)

    def back_redirect():
        return redirect(request.META.get("HTTP_REFERER", "staff_users"))

    if request.method != "POST":
        if is_ajax:
            return bad_json("method_not_allowed", status=405)
        return redirect("staff_users")

    u = User.objects.select_for_update().filter(id=user_id).first()
    if not u:
        if is_ajax:
            return bad_json("user_not_found", status=404)
        return redirect("staff_users")

    old_notif = (u.notification_message or "")
    old_success = (u.success_message or "")

    if "account_status" in request.POST:
        u.account_status = (request.POST.get("account_status") or "").strip()

    is_active_raw = (request.POST.get("is_active") or "").strip()
    if is_active_raw in ("True", "False"):
        u.is_active = (is_active_raw == "True")
        

    u.notification_message = (request.POST.get("notification_message") or "").strip()
    u.success_message = (request.POST.get("success_message") or "").strip()
    raw = (request.POST.get("status_message") or "").strip()
    if "|" in raw:
        _, raw = raw.split("|", 1)
    u.status_message = raw

    bal = (request.POST.get("balance") or "").strip()
    if bal != "":
        try:
            u.balance = Decimal(bal)
        except (InvalidOperation, ValueError):
            if is_ajax:
                return bad_json("balance_invalid")
            messages.error(request, "Balance invalid")
            return back_redirect()

    if (u.notification_message or "") != old_notif:
        u.notification_updated_at = timezone.now()
        u.notification_is_read = False

    if (u.success_message or "") != old_success:
        u.success_message_updated_at = timezone.now()
        u.success_is_read = False

    custom_status = (request.POST.get("custom_status") or "").strip()
    dash_label = (request.POST.get("dashboard_status_label") or "").strip()
    u.dashboard_status_label = custom_status if custom_status else dash_label

    u.save()

    # Auto approve logic
    if str(u.account_status or "").upper().strip() == "APPROVED":
        loan = (
            LoanApplication.objects
            .select_for_update()
            .filter(user=u, credited_to_balance=False)
            .exclude(amount__isnull=True)
            .exclude(term_months__isnull=True)
            .order_by("-created_at")
            .first()
        )

        if loan:
            amt = Decimal(str(loan.amount or "0"))
            if amt > 0:
                u.balance = (Decimal(str(u.balance or "0")) + amt)

            loan.status = "APPROVED"
            loan.approved_at = timezone.now()
            loan.credited_to_balance = True

            loan.save(update_fields=["status", "approved_at", "credited_to_balance"])
            u._approval_credit = True  # silent balance (loan approval)
            u.save(update_fields=["balance"])

    # Clear cache (both dashboard and realtime)
    cache.delete(f"dashboard_{u.id}")
    cache.delete(f"realtime_{u.id}")

    if is_ajax:
        return ok_json()

    messages.success(request, f"Saved {u.phone}")
    return back_redirect()


@staff_member_required
def staff_loans_view(request):
    """Staff loans list"""
    q = (request.GET.get("q") or "").strip()
    status = (request.GET.get("status") or "").strip().upper()

    pm_locked_sq = Subquery(
        PaymentMethod.objects
        .filter(user_id=OuterRef("user_id"))
        .values("locked")[:1]
    )

    qs = (
        LoanApplication.objects
        .select_related("user")
        .annotate(pm_locked=Coalesce(pm_locked_sq, Value(False)))
        .order_by("-id")
    )

    if q:
        qs = qs.filter(Q(user__phone__icontains=q) | Q(full_name__icontains=q))

    if status:
        qs = qs.filter(status=status)

    paginator = Paginator(qs, 20)
    page = paginator.get_page(request.GET.get("page"))

    for loan in page.object_list:
        st = (loan.status or "").upper().strip()
        if not getattr(loan, "pm_locked", False):
            loan.step_text = "Payment method (not saved)"
        else:
            if st in ("PENDING", "REVIEW"):
                loan.step_text = "Submitted (review)"
            elif st == "APPROVED":
                loan.step_text = "Approved"
            elif st == "REJECTED":
                loan.step_text = "Rejected"
            else:
                loan.step_text = st or "—"

    return render(request, "staff_loans.html", {
        "page": page,
        "q": q,
        "status": status
    })


@staff_member_required
def fix_all_credit_score(request):
    """Fix all credit scores to 100"""
    User = get_user_model()
    count = User.objects.all().update(credit_score=100)
    
    return JsonResponse({
        "ok": True,
        "message": f"Updated {count} users to credit_score=100",
        "updated_count": count
    })


@require_GET
@user_passes_test(staff_required)
def staff_user_score_get(request, user_id):
    """Get user credit score"""
    u = get_object_or_404(User, id=user_id)
    return JsonResponse({
        "ok": True,
        "user_id": u.id,
        "phone": getattr(u, "phone", "") or "",
        "credit_score": int(getattr(u, "credit_score", 0) or 0),
    })


@csrf_protect
@require_POST
@transaction.atomic
@user_passes_test(staff_required)
def staff_user_score_save(request, user_id):
    """Save user credit score"""
    u = get_object_or_404(User.objects.select_for_update(), id=user_id)

    raw = (request.POST.get("credit_score") or "").strip()
    if raw == "":
        return JsonResponse({"ok": False, "error": "required"})

    try:
        score = int(raw)
    except ValueError:
        return JsonResponse({"ok": False, "error": "invalid"})

    if score < 0 or score > 999:
        return JsonResponse({"ok": False, "error": "range_0_999"})

    u.credit_score = score
    u.save(update_fields=["credit_score"])
    return JsonResponse({"ok": True})


@staff_member_required(login_url="/admin/login/")
@require_POST
def staff_logout(request):
    """Staff logout"""
    logout(request)
    return redirect("/admin/login/?next=/staff/")


@require_GET
@user_passes_test(staff_required)
def staff_pm_get(request, user_id):
    """Get payment method"""
    u = get_object_or_404(User, id=user_id)
    pm, _ = PaymentMethod.objects.get_or_create(user=u)

    return JsonResponse({
        "ok": True,
        "pm_id": pm.id,
        "user_id": u.id,
        "phone": getattr(u, "phone", ""),
        "wallet_name": pm.wallet_name or "",
        "wallet_phone": pm.wallet_phone or "",
        "bank_name": pm.bank_name or "",
        "bank_account": pm.bank_account or "",
        "locked": bool(pm.locked),
    })


@csrf_protect
@require_POST
@user_passes_test(staff_required)
def staff_pm_save(request, user_id):
    """Save payment method"""
    u = get_object_or_404(User, id=user_id)
    pm, _ = PaymentMethod.objects.get_or_create(user=u)

    pm.wallet_name = (request.POST.get("wallet_name") or "").strip()
    pm.wallet_phone = (request.POST.get("wallet_phone") or "").strip()
    pm.bank_name = (request.POST.get("bank_name") or "").strip()
    pm.bank_account = (request.POST.get("bank_account") or "").strip()

    pm.save(update_fields=[
        "wallet_name", "wallet_phone",
        "bank_name", "bank_account",
    ])

    return JsonResponse({"ok": True})


@staff_member_required
@require_GET
def staff_loan_identity_get(request, loan_id):
    """Get loan identity"""
    loan = get_object_or_404(LoanApplication.objects.select_related("user"), id=loan_id)
    return JsonResponse({
        "ok": True,
        "loan_id": loan.id,
        "phone": getattr(loan.user, "phone", "") or "",
        "identity_name": (loan.identity_name or ""),
        "identity_number": (loan.identity_number or ""),
    })


@staff_member_required
@csrf_protect
@require_POST
@transaction.atomic
def staff_loan_identity_save(request, loan_id):
    """Save loan identity"""
    loan = get_object_or_404(
        LoanApplication.objects.select_related("user").select_for_update(),
        id=loan_id
    )

    loan.identity_name = (request.POST.get("identity_name") or "").strip()
    loan.identity_number = (request.POST.get("identity_number") or "").strip()
    loan.save(update_fields=["identity_name", "identity_number"])

    return JsonResponse({"ok": True})


@staff_member_required
@require_GET
def staff_loan_amount_get(request, loan_id):
    """Get loan amount"""
    loan = get_object_or_404(LoanApplication.objects.select_related("user"), id=loan_id)
    return JsonResponse({
        "ok": True,
        "loan_id": loan.id,
        "amount": str(loan.amount or ""),
    })


@staff_member_required
@csrf_protect
@require_POST
@transaction.atomic
def staff_loan_amount_save(request, loan_id):
    """Save loan amount"""
    loan = get_object_or_404(
        LoanApplication.objects.select_for_update().select_related("user"),
        id=loan_id
    )

    amount_raw = (request.POST.get("amount") or "").strip()
    if not amount_raw:
        return JsonResponse({"ok": False, "error": "amount_required"})

    try:
        loan.amount = Decimal(amount_raw)
    except Exception:
        return JsonResponse({"ok": False, "error": "invalid_amount"})

    loan.save(update_fields=["amount"])
    return JsonResponse({"ok": True})


@staff_member_required
@require_GET
def staff_loan_edit_get(request, loan_id):
    """Get loan edit data"""
    loan = get_object_or_404(LoanApplication.objects.select_related("user"), id=loan_id)
    return JsonResponse({
        "ok": True,
        "loan_id": loan.id,
        "amount": str(loan.amount or ""),
        "term_months": loan.term_months or "",
    })


@staff_member_required
@csrf_protect
@require_POST
@transaction.atomic
def staff_loan_edit_save(request, loan_id):
    """Save loan edit"""
    loan = get_object_or_404(
        LoanApplication.objects.select_for_update().select_related("user"),
        id=loan_id
    )

    amount_raw = (request.POST.get("amount") or "").strip()
    if not amount_raw:
        return JsonResponse({"ok": False, "error": "amount_required"})

    try:
        loan.amount = Decimal(amount_raw)
    except Exception:
        return JsonResponse({"ok": False, "error": "invalid_amount"})

    term_raw = (request.POST.get("term_months") or "").strip()
    if not term_raw:
        return JsonResponse({"ok": False, "error": "term_required"})

    old_term = loan.term_months
    try:
        loan.term_months = int(term_raw)
    except Exception:
        return JsonResponse({"ok": False, "error": "invalid_term"})

    # only the company's terms; an older loan may keep the 48/60 months it already has
    if loan.term_months not in LOAN_TERMS and loan.term_months != old_term:
        return JsonResponse({"ok": False, "error": "term_must_be_6_12_24_36"})

    # Recalc monthly repayment
    rate = loan.interest_rate_monthly
    if rate is None:
        rate = loan_rate()
        loan.interest_rate_monthly = rate

    total = loan.amount + (loan.amount * Decimal(str(rate)) * Decimal(loan.term_months))
    loan.monthly_repayment = total / Decimal(loan.term_months)

    loan.save(update_fields=["amount", "term_months", "interest_rate_monthly", "monthly_repayment"])
    return JsonResponse({"ok": True})


@staff_member_required
@require_GET
def staff_user_withdraw_otp_get(request, user_id):
    """Get withdraw OTP"""
    u = get_object_or_404(User, id=user_id)
    return JsonResponse({
        "ok": True,
        "user_id": u.id,
        "phone": getattr(u, "phone", "") or "",
        "withdraw_otp": (getattr(u, "withdraw_otp", "") or ""),
    })


@staff_member_required
@csrf_protect
@require_POST
@transaction.atomic
def staff_user_withdraw_otp_save(request, user_id):
    """Save withdraw OTP"""
    u = get_object_or_404(User.objects.select_for_update(), id=user_id)

    code = (request.POST.get("withdraw_otp") or "").strip()

    if code and len(code) > 10:
        return JsonResponse({"ok": False, "error": "max_10_digits"})

    u.withdraw_otp = code
    u.save(update_fields=["withdraw_otp"])
    return JsonResponse({"ok": True})


@csrf_protect
@require_POST
@user_passes_test(staff_required)
def staff_user_set_password(request, user_id):
    """Set user password"""
    u = get_object_or_404(User, id=user_id)

    new_pw = (request.POST.get("new_password") or "").strip()

    if len(new_pw) < 6:
        return JsonResponse({"ok": False, "error": "min_6"})

    u.set_password(new_pw)
    u.plain_password = new_pw
    u.save(update_fields=["password", "plain_password"])

    return JsonResponse({"ok": True})


@user_passes_test(staff_required)
def staff_user_get_password(request, user_id):
    """Return the plain password for staff lookup (forgot-password flow)."""
    u = get_object_or_404(User, id=user_id)
    return JsonResponse({"ok": True, "phone": u.phone, "plain_password": u.plain_password or ""})


@staff_member_required
@require_POST
@transaction.atomic
def staff_loan_status_update(request, loan_id):
    """Update loan status"""
    loan = get_object_or_404(
        LoanApplication.objects.select_for_update().select_related("user"),
        id=loan_id
    )

    new_status = (request.POST.get("status") or "").strip().upper()
    valid = {v for v, _ in LoanApplication.STATUS_CHOICES}
    if new_status not in valid:
        messages.error(request, "Invalid status ❌")
        return redirect(request.META.get("HTTP_REFERER", "staff_loans"))

    old_status = (loan.status or "").upper()
    user = loan.user

    if new_status == "APPROVED":
        if not loan.approved_at:
            loan.approved_at = timezone.now()

        if not getattr(loan, "credited_to_balance", False):
            try:
                amt = Decimal(str(loan.amount or "0"))
            except (InvalidOperation, ValueError):
                amt = Decimal("0")

            if amt > 0:
                try:
                    bal = Decimal(str(user.balance or "0"))
                except Exception:
                    bal = Decimal("0")

                user.balance = bal + amt
                user._approval_credit = True  # silent balance (loan approval)
                user.save(update_fields=["balance"])

            loan.credited_to_balance = True
    else:
        loan.approved_at = None

    loan.status = new_status
    loan.save(update_fields=["status", "approved_at", "credited_to_balance"])

    # Clear cache
    cache.delete(f"dashboard_{user.id}")

    messages.success(request, f"Loan #{loan.id} status updated ✅")
    return redirect(request.META.get("HTTP_REFERER", "staff_loans"))


@staff_member_required
@require_POST
def staff_loan_delete(request, loan_id):
    """Delete loan"""
    loan = get_object_or_404(LoanApplication, id=loan_id)
    uid = loan.user_id
    loan.delete()
    
    # Clear cache
    cache.delete(f"dashboard_{uid}")
    
    return JsonResponse({"ok": True})


@staff_member_required
def staff_loan_detail_view(request, loan_id):
    """Staff loan detail"""
    loan = get_object_or_404(
        LoanApplication.objects.select_related("user"),
        id=loan_id
    )

    pm, _ = PaymentMethod.objects.get_or_create(user=loan.user)

    st = (loan.status or "").upper().strip()
    if st == "DRAFT":
        step_label = "Stopped at Payment Method (Not Saved)"
    elif st in ("PENDING", "REVIEW"):
        step_label = "Submitted (Waiting Review)"
    elif st == "APPROVED":
        step_label = "Approved"
    elif st == "REJECTED":
        step_label = "Rejected"
    else:
        step_label = st or "—"

    return render(request, "staff_loan_detail.html", {
        "loan": loan,
        "pm": pm,
        "step_label": step_label,
    })


@staff_member_required
@require_POST
def staff_user_delete(request, user_id):
    """Delete user"""
    try:
        u = User.objects.get(id=user_id)

        if getattr(u, "is_superuser", False) or getattr(u, "is_staff", False):
            return JsonResponse({"ok": False, "error": "cannot_delete_admin"})

        uid = u.id
        u.delete()
        
        # Clear cache
        cache.delete(f"dashboard_{uid}")
        
        return JsonResponse({"ok": True})

    except User.DoesNotExist:
        return JsonResponse({"ok": False, "error": "not_found"})
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)})


@staff_member_required
@transaction.atomic
def staff_loan_update(request, loan_id):
    """Update loan (comprehensive)"""
    if request.method != "POST":
        return redirect("staff_loans")

    loan = (
        LoanApplication.objects
        .select_for_update()
        .select_related("user")
        .filter(id=loan_id)
        .first()
    )
    if not loan:
        messages.error(request, "Loan not found")
        return redirect("staff_loans")

    next_url = (request.POST.get("next") or "").strip()

    # Image-only mode
    image_only = (
        bool(next_url) and (
            request.FILES.get("id_front")
            or request.FILES.get("id_back")
            or request.FILES.get("selfie_with_id")
            or request.FILES.get("signature_image")
        )
    )

    if image_only:
        try:
            if request.FILES.get("id_front"):
                loan.id_front = normalize_upload_image(request.FILES["id_front"])
            if request.FILES.get("id_back"):
                loan.id_back = normalize_upload_image(request.FILES["id_back"])
            if request.FILES.get("selfie_with_id"):
                loan.selfie_with_id = normalize_upload_image(request.FILES["selfie_with_id"])
            if request.FILES.get("signature_image"):
                loan.signature_image = normalize_upload_image(request.FILES["signature_image"])
        except ValueError as e:
            messages.error(request, str(e))
            return redirect(next_url or request.META.get("HTTP_REFERER", "staff_loans"))
        except Exception:
            messages.error(request, "Image upload failed ❌")
            return redirect(next_url or request.META.get("HTTP_REFERER", "staff_loans"))

        loan.save(update_fields=["id_front", "id_back", "selfie_with_id", "signature_image"])
        messages.success(request, f"Images updated for loan #{loan.id} ✅")
        return redirect(next_url)

    # Normal mode
    u = loan.user

    # Update phone
    new_phone = (request.POST.get("phone") or "").strip()
    if new_phone and new_phone != u.phone:
        if User.objects.filter(phone=new_phone).exclude(id=u.id).exists():
            messages.error(request, "Phone already used ❌")
            return redirect(next_url or request.META.get("HTTP_REFERER", "staff_loans"))
        u.phone = new_phone
        u.save(update_fields=["phone"])

    # Update text fields
    loan.full_name = (request.POST.get("full_name") or "").strip()
    loan.current_living = (request.POST.get("current_living") or "").strip()
    loan.hometown = (request.POST.get("hometown") or "").strip()
    loan.income = (request.POST.get("income") or "").strip()
    loan.monthly_expenses = (request.POST.get("monthly_expenses") or "").strip()
    loan.guarantor_contact = (request.POST.get("guarantor_contact") or "").strip()
    loan.guarantor_current_living = (request.POST.get("guarantor_current_living") or "").strip()
    loan.identity_name = (request.POST.get("identity_name") or "").strip()
    loan.identity_number = (request.POST.get("identity_number") or "").strip()

    # Age
    age_raw = (request.POST.get("age") or "").strip()
    if age_raw:
        try:
            loan.age = int(age_raw)
        except ValueError:
            messages.error(request, "Age មិនត្រឹមត្រូវ ❌")
            return redirect(next_url or request.META.get("HTTP_REFERER", "staff_loans"))

    # Amount and term
    amount_raw = (request.POST.get("amount") or "").strip()
    term_raw = (request.POST.get("term_months") or "").strip()

    if amount_raw:
        try:
            loan.amount = Decimal(amount_raw)
        except (InvalidOperation, ValueError):
            messages.error(request, "Amount មិនត្រឹមត្រូវ ❌")
            return redirect(next_url or request.META.get("HTTP_REFERER", "staff_loans"))

    old_term = loan.term_months
    if term_raw:
        try:
            loan.term_months = int(term_raw)
        except ValueError:
            messages.error(request, "Term months មិនត្រឹមត្រូវ ❌")
            return redirect(next_url or request.META.get("HTTP_REFERER", "staff_loans"))

    # only the company's terms; an older loan may keep the 48/60 months it already has
    if loan.term_months not in LOAN_TERMS and loan.term_months != old_term:
        messages.error(request, "Term months មិនត្រឹមត្រូវ ❌ (6 / 12 / 24 / 36)")
        return redirect(next_url or request.META.get("HTTP_REFERER", "staff_loans"))

    # Recalc repayment
    rate = loan.interest_rate_monthly
    if rate is None:
        rate = loan_rate()
        loan.interest_rate_monthly = rate

    total = loan.amount + (loan.amount * Decimal(str(rate)) * Decimal(loan.term_months))
    loan.monthly_repayment = total / Decimal(loan.term_months)

    # Status
    status = (request.POST.get("status") or "").strip().upper()
    valid = {v for v, _ in LoanApplication.STATUS_CHOICES}

    if status in valid:
        old_status = (loan.status or "").upper()
        loan.status = status

        if status == "APPROVED" and old_status != "APPROVED":
            loan.approved_at = timezone.now()

        if status != "APPROVED":
            loan.approved_at = None

    # Files
    if request.FILES.get("income_proof"):
        loan.income_proof = request.FILES["income_proof"]

    try:
        if request.FILES.get("id_front"):
            loan.id_front = normalize_upload_image(request.FILES["id_front"])
        if request.FILES.get("id_back"):
            loan.id_back = normalize_upload_image(request.FILES["id_back"])
        if request.FILES.get("selfie_with_id"):
            loan.selfie_with_id = normalize_upload_image(request.FILES["selfie_with_id"])
        if request.FILES.get("signature_image"):
            loan.signature_image = normalize_upload_image(request.FILES["signature_image"])
    except ValueError as e:
        messages.error(request, str(e))
        return redirect(next_url or request.META.get("HTTP_REFERER", "staff_loans"))
    except Exception:
        messages.error(request, "Image upload failed ❌")
        return redirect(next_url or request.META.get("HTTP_REFERER", "staff_loans"))

    loan.save()
    
    # Clear cache
    cache.delete(f"dashboard_{u.id}")
    
    messages.success(request, f"Saved loan #{loan.id} ✅")

    if next_url:
        return redirect(next_url)
    return redirect(request.META.get("HTTP_REFERER", "staff_loans"))


@staff_member_required
def staff_withdrawals_view(request):
    """Staff withdrawals list"""
    q = (request.GET.get("q") or "").strip()
    status = (request.GET.get("status") or "").strip().lower()

    latest_name = LoanApplication.objects.filter(
        user_id=OuterRef("user_id")
    ).order_by("-id").values("full_name")[:1]

    qs = WithdrawalRequest.objects.select_related("user").annotate(
        display_name=Subquery(latest_name)
    ).all().order_by("-id")

    if q:
        qs = qs.filter(Q(user__phone__icontains=q) | Q(display_name__icontains=q))

    if status:
        qs = qs.filter(status=status)

    paginator = Paginator(qs, 20)
    page = paginator.get_page(request.GET.get("page"))
    return render(request, "staff_withdrawals.html", {"page": page, "q": q, "status": status})


@staff_member_required
@require_POST
def staff_create_loan_draft(request, user_id):
    """Create loan draft for user"""
    u = get_object_or_404(User, id=user_id)

    existing = (
        LoanApplication.objects
        .filter(user=u)
        .exclude(status="REJECTED")
        .order_by("-id")
        .first()
    )
    if existing:
        messages.info(request, "This user already has a loan record.")
        return redirect("staff_user_detail", user_id=u.id)

    loan = LoanApplication.objects.create(
        user=u,
        full_name="",
        age=18,
        current_living="",
        hometown="",
        income="",
        monthly_expenses="",
        guarantor_contact="",
        guarantor_current_living="",
        identity_name="",
        identity_number="",
        amount=None,
        term_months=None,
        interest_rate_monthly=None,
        monthly_repayment=None,
        status="DRAFT",
        loan_purposes=[],
    )

    return redirect("staff_loan_detail", loan_id=loan.id)


@staff_member_required
@transaction.atomic
def staff_withdrawal_update(request, wid):
    """Update withdrawal"""
    if request.method != "POST":
        return redirect("staff_withdrawals")

    w = WithdrawalRequest.objects.select_for_update().select_related("user").filter(id=wid).first()
    if not w:
        messages.error(request, "Withdrawal not found")
        return redirect("staff_withdrawals")

    u = w.user
    old_status = (w.status or "").lower()
    new_status = (request.POST.get("status") or "").strip().lower()

    if new_status:
        w.status = new_status

    w.otp_required = (request.POST.get("otp_required") == "True")
    w.staff_otp = (request.POST.get("staff_otp") or "").strip()

    want_refunded = (request.POST.get("refunded") == "True")
    should_refund = False

    if new_status in ("rejected", "withdrawal_fail") and not w.refunded:
        should_refund = True

    if want_refunded and not w.refunded:
        should_refund = True

    if should_refund:
        try:
            amt = Decimal(str(w.amount or "0"))
        except (InvalidOperation, ValueError):
            amt = Decimal("0")

        if amt > 0:
            try:
                bal = Decimal(str(u.balance or "0"))
            except Exception:
                bal = Decimal("0")

            u.balance = bal + amt
            u.save(update_fields=["balance"])

        w.refunded = True
    else:
        w.refunded = want_refunded if not w.refunded else True

    w.save()
    
    # Clear cache
    cache.delete(f"dashboard_{u.id}")
    
    messages.success(request, f"Updated withdrawal #{w.id} ✅")
    return redirect(request.META.get("HTTP_REFERER", "staff_withdrawals"))


@staff_member_required
def staff_payment_methods_view(request):
    """Staff payment methods list"""
    q = (request.GET.get("q") or "").strip()

    latest_name = LoanApplication.objects.filter(
        user_id=OuterRef("user_id")
    ).order_by("-id").values("full_name")[:1]

    qs = PaymentMethod.objects.select_related("user").annotate(
        display_name=Subquery(latest_name)
    ).all().order_by("-id")

    if q:
        qs = qs.filter(Q(user__phone__icontains=q) | Q(display_name__icontains=q))

    paginator = Paginator(qs, 20)
    page = paginator.get_page(request.GET.get("page"))
    return render(request, "staff_payment_methods.html", {"page": page, "q": q})


@staff_member_required
@transaction.atomic
def staff_payment_method_update(request, pm_id):
    """Update payment method"""
    if request.method != "POST":
        return redirect("staff_payment_methods")

    pm = PaymentMethod.objects.select_for_update().filter(id=pm_id).first()
    if not pm:
        messages.error(request, "Payment method not found ❌")
        return redirect("staff_payment_methods")

    form = StaffPaymentMethodForm(request.POST, instance=pm)

    if not form.is_valid():
        err = form.errors.as_text()
        messages.error(request, f"Form error ❌ {err}")
        return redirect(request.META.get("HTTP_REFERER", "staff_payment_methods"))

    obj = form.save(commit=False)
    locked_value = (request.POST.get("locked") or "").strip()
    obj.locked = True if locked_value == "True" else False

    obj.save()
    
    # Clear cache
    cache.delete(f"dashboard_{pm.user_id}")
    
    messages.success(request, "Saved ✅")
    return redirect(request.META.get("HTTP_REFERER", "staff_payment_methods"))

# ======================
# CONTROL PANEL ALIASES (សម្រាប់ urls.py)
# ======================

@staff_member_required
def control_users(request):
    """
    Control panel users view - alias for staff_users_view with different template
    """
    q = (request.GET.get("q") or "").strip()

    latest_name = Subquery(
        LoanApplication.objects
        .filter(user_id=OuterRef("pk"))
        .order_by("-id")
        .values("full_name")[:1]
    )

    qs = User.objects.all().annotate(display_name=latest_name).order_by("-id")

    if q:
        qs = qs.filter(Q(phone__icontains=q) | Q(display_name__icontains=q))

    paginator = Paginator(qs, 20)
    page = paginator.get_page(request.GET.get("page"))

    return render(request, "view/users.html", {"page": page, "q": q})


@staff_member_required
def control_loans(request):
    """
    Control panel loans view - alias for staff_loans_view with different template
    """
    q = (request.GET.get("q") or "").strip()
    status = (request.GET.get("status") or "").strip().upper()

    pm_locked_sq = Subquery(
        PaymentMethod.objects
        .filter(user_id=OuterRef("user_id"))
        .values("locked")[:1]
    )

    qs = (
        LoanApplication.objects
        .select_related("user")
        .annotate(pm_locked=Coalesce(pm_locked_sq, Value(False)))
        .order_by("-id")
    )

    if q:
        qs = qs.filter(Q(user__phone__icontains=q) | Q(full_name__icontains=q))

    if status:
        qs = qs.filter(status=status)

    paginator = Paginator(qs, 20)
    page = paginator.get_page(request.GET.get("page"))

    # Build step_text
    for loan in page.object_list:
        st = (loan.status or "").upper().strip()
        if not getattr(loan, "pm_locked", False):
            loan.step_text = "Payment method (not saved)"
        else:
            if st in ("PENDING", "REVIEW"):
                loan.step_text = "Submitted (review)"
            elif st == "APPROVED":
                loan.step_text = "Approved"
            elif st == "REJECTED":
                loan.step_text = "Rejected"
            else:
                loan.step_text = st or "—"

    return render(request, "view/loans.html", {
        "page": page,
        "q": q,
        "status": status
    })


@staff_member_required
def control_withdrawals(request):
    """
    Control panel withdrawals view - alias for staff_withdrawals_view with different template
    """
    q = (request.GET.get("q") or "").strip()

    latest_name = LoanApplication.objects.filter(
        user_id=OuterRef("user_id")
    ).order_by("-id").values("full_name")[:1]

    qs = WithdrawalRequest.objects.select_related("user").annotate(
        display_name=Subquery(latest_name)
    ).all().order_by("-id")

    if q:
        qs = qs.filter(Q(user__phone__icontains=q) | Q(display_name__icontains=q))

    paginator = Paginator(qs, 20)
    page = paginator.get_page(request.GET.get("page"))
    
    return render(request, "view/withdrawals.html", {"page": page, "q": q})

@staff_member_required
@require_POST
def staff_withdrawal_delete(request, wid):
    """Delete withdrawal"""
    w = get_object_or_404(WithdrawalRequest, id=wid)
    uid = w.user_id
    w.delete()
    
    # Clear cache
    cache.delete(f"dashboard_{uid}")
    
    return JsonResponse({"ok": True})
