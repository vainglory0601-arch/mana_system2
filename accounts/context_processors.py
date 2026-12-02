from django.utils.functional import SimpleLazyObject

from .models import loan_limits, loan_rate


def _rate_pct():
    return format((loan_rate() * 100).normalize(), "f")


def rate_ctx(rate):
    """Template vars for a page priced at `rate` (overrides loan_rates for one loan's page)."""
    return {"loan_rate": format(rate.normalize(), "f"),
            "loan_rate_pct": format((rate * 100).normalize(), "f")}


def loan_rates(request):
    """The monthly interest rate for client pages: `loan_rate` (e.g. 0.003) for calculations and
    `loan_rate_pct` (e.g. "0.3") for text. Lazy, so pages that don't show it run no query."""
    return {
        "loan_rate": SimpleLazyObject(lambda: format(loan_rate().normalize(), "f")),
        "loan_rate_pct": SimpleLazyObject(_rate_pct),
    }


def _peso_short(n):
    """50000 -> "50K", 5000000 -> "5M", 1500000 -> "1.5M"."""
    for size, unit in ((1000000, "M"), (1000, "K")):
        if n >= size:
            return format((n / size).normalize(), "f") + unit
    return format(n.normalize(), "f")


def _limits():
    lo, hi = loan_limits()
    return {
        "min": format(lo.normalize(), "f"), "max": format(hi.normalize(), "f"),   # for JS / attributes
        "min_txt": f"{lo:,.0f}", "max_txt": f"{hi:,.0f}",                         # "50,000"
        "min_short": _peso_short(lo), "max_short": _peso_short(hi),               # "50K"
    }


def loan_amounts(request):
    """Loan amount limits for client pages as `loan_limits.min` / `.max` (numbers),
    `.min_txt` / `.max_txt` ("50,000") and `.min_short` / `.max_short` ("50K"). Lazy, one query."""
    return {"loan_limits": SimpleLazyObject(_limits)}


def _support_unread():
    """Support desk badge: clients waiting for a person (the assistant handles the rest)."""
    from chat.models import SupportTicket
    return SupportTicket.objects.filter(status=SupportTicket.WAITING).count()


def _storage_alert():
    from chat.staff_views import storage_alert
    return storage_alert()


def _pending_scans():
    from chat.staff_views import pending_scan_count
    return pending_scan_count()


def staff_counts(request):
    """Pending counts for the staff side menu badges. Lazy: only staff pages that show them query."""
    if not request.path.startswith("/staff/"):
        return {}
    from .models import LoanApplication, WithdrawalRequest
    return {
        "nav_pending_loans": SimpleLazyObject(
            lambda: LoanApplication.objects.filter(status__in=["PENDING", "REVIEW"]).count()),
        "nav_pending_withdrawals": SimpleLazyObject(
            lambda: WithdrawalRequest.objects.filter(status="processing").count()),
        # counts only for staff the Boss allowed on those pages (/admin → Staff accounts)
        "nav_support_chats": SimpleLazyObject(lambda: _support_unread() if request.user.has_perm("chat.use_support_desk") else 0),
        "nav_pending_scans": SimpleLazyObject(lambda: _pending_scans() if request.user.has_perm("chat.review_verifications") else 0),
        "nav_storage_alert": SimpleLazyObject(lambda: _storage_alert() if request.user.has_perm("chat.manage_storage") else False),
    }
