"""The Support assistant's content: topics (buttons), their answers and the assistant's other messages.

Everything here is edited by the owner on the Support desk (Assistant tab) and stored in FaqTopic / AssistantText.
The defaults below are used to fill an empty table and for "Restore default text".
Answers may use {placeholders}; they are filled from the client's own data (see PLACEHOLDERS). Unknown ones are left as typed.
"""
import re

from django.urls import reverse
from django.utils import timezone

from .models import AssistantText, FaqTopic

# ── {placeholders} ────────────────────────────────────────────────────────────────────────────
PLACEHOLDERS = [
    ("first_name", "Client's first name", "Maria"),
    ("balance", "Wallet balance", "₱20,000"),
    ("min", "Smallest loan", "₱50,000"),
    ("max", "Largest loan", "₱5,000,000"),
    ("terms", "Loan months offered", "6, 12, 24 or 36"),
    ("rate", "Interest % a month (new loans)", "0.3"),
    ("loan_amount", "Their loan amount", "₱150,000"),
    ("loan_months", "Their loan months", "12"),
    ("loan_status", "Their application status", "in review"),
    ("loan_date", "Date they applied", "Nov 28, 2026"),
    ("approved_date", "Date it was approved", "Nov 30, 2026"),
    ("monthly", "Their monthly repayment", "₱12,950"),
    ("my_rate", "Interest % of their own loan", "0.3"),
    ("next_step", "What they still have to do", "finish the loan form"),
    ("last_amount", "Last withdrawal amount", "₱20,000"),
    ("last_date", "Last withdrawal date", "Nov 29"),
    ("last_status", "Last withdrawal status", "Processing"),
    ("position", "Place in the waiting line", "2"),
]
SAMPLE = {k: v for k, _l, v in PLACEHOLDERS}
_PH = re.compile(r"\{(\w+)\}")


def fill(text, ctx):
    return _PH.sub(lambda m: str(ctx[m.group(1)]) if m.group(1) in ctx else m.group(0), text or "")


# ── smart topics: one text per situation ─────────────────────────────────────────────────────
SITUATIONS = {
    "status": [("none", "No application yet"), ("unfinished", "Application not finished"),
               ("review", "Sent and waiting / in review"), ("approved", "Approved"), ("rejected", "Not approved")],
    "withdraw": [("base", "Always shown"), ("processing", "Added when the last request is still being processed"),
                 ("paid", "Added when the last request was paid"), ("problem", "Added when the last request was rejected or failed")],
    "repay": [("approved", "The client has an approved loan"), ("none", "No approved loan yet")],
    "fees": [("base", "Always shown"), ("own", "Added when the client's own loan is approved")],
}
AUTO_LINKS = {"status"}           # buttons chosen by the situation (start / continue / track / schedule)

PAGES = [("quick_loan", "Quick loan (start or track an application)"), ("loan_apply", "Loan form"),
         ("payment_method", "Payment method"), ("wallet", "Wallet"), ("payment_schedule", "Payment schedule"),
         ("change_password", "Change password"), ("profile", "Profile"), ("contract", "Contract")]

FEES_BASE = ("Interest on new loans is {rate}% per month.\n\nNo upfront fees: your loan is released without any deposit or "
             "upfront fee. You only repay the monthly amount in your contract. If anyone ever asks you for a payment, talk "
             "to our team here first.")

DEFAULT_TOPICS = [
    dict(key="status", kind="SMART", label="📄 My loan status", order=10,
         keywords="status, approved, approve, application, pending, review, rejected, decline, result",
         variants={"none": "You haven't applied for a loan yet. You can borrow {min} – {max} for {terms} months.",
                   "unfinished": "Your application ({loan_amount} for {loan_months} months) is not finished yet: please {next_step}.",
                   "review": "Your application for {loan_amount} for {loan_months} months was sent on {loan_date} and is "
                             "{loan_status}. Our team checks every application; you will get a notification when there is news.",
                   "approved": "Good news: your loan of {loan_amount} for {loan_months} months was approved on {approved_date}. "
                               "Your monthly repayment is {monthly}.",
                   "rejected": "Your last application ({loan_amount}, sent {loan_date}) was not approved. "
                               "A person from our team can tell you more about it."}),
    dict(key="apply", kind="CUSTOM", label="📝 Apply for a loan", order=20,
         keywords="apply, borrow, how much, minimum, maximum, loan amount, requirements, utang, loan",
         answer="You can borrow {min} – {max} for {terms} months at {rate}% interest per month.\n"
                "1. Choose the amount and the months\n2. Fill in your details and take photos of your ID\n"
                "3. Add where we should send the money\nOur team reviews it and you get a notification.",
         link1_label="📝 Start now", link1_url="quick_loan"),
    dict(key="withdraw", kind="SMART", label="💸 Withdraw money", order=30,
         keywords="withdraw, withdrawal, cash out, cashout, wallet, balance, payout, gcash, bank, transfer, receive, padala, pera",
         variants={"base": "Your wallet balance is {balance}. To withdraw: open your Wallet, enter the amount and tap Withdraw.",
                   "processing": "Your last request: {last_amount} on {last_date}: {last_status}. It is being processed. "
                                 "If you have a question about it, talk to a person.",
                   "paid": "Your last request: {last_amount} on {last_date}: {last_status}.",
                   "problem": "Your last request: {last_amount} on {last_date}: {last_status}. "
                              "Please talk to a person so our team can check it with you."},
         link1_label="💼 Open my wallet", link1_url="wallet"),
    dict(key="repay", kind="SMART", label="📅 Repayments", order=40,
         keywords="repay, repayment, due, monthly, installment, schedule, pay back, bayad, hulog",
         variants={"approved": "You repay {monthly} a month for {loan_months} months. Every due date is in your payment schedule.",
                   "none": "Repayments start after your loan is approved: each month you repay the amount in your contract. "
                           "Your payment schedule shows every due date."},
         link1_label="📅 Payment schedule", link1_url="payment_schedule"),
    dict(key="fees", kind="SMART", label="💯 Interest & fees", order=50,
         keywords="interest, rate, fee, fees, charge, cost, upfront, deposit, tubo",
         variants={"base": FEES_BASE, "own": "Your own loan keeps the rate in your contract ({my_rate}% a month)."}),
    dict(key="account", kind="CUSTOM", label="🔐 Account & security", order=60,
         keywords="password, login, log in, verify, verified, badge, account, security, hack, otp",
         answer="• Change your password: Profile → Change password.\n• Get the ✓ verified badge in chat: Messages → Get verified.\n"
                "• Your payment method is where we send your money.\nNever share your password or codes with anyone, also not in this chat.",
         link1_label="🔑 Change password", link1_url="change_password", link2_label="🏦 Payment method", link2_url="payment_method"),
    dict(key="human", kind="ACTION", label="🙋 Talk to a person", order=90,
         keywords="agent, human, person, staff, customer service, representative, operator, tao"),
    dict(key="call", kind="ACTION", label="📞 Request a call", order=95, keywords="call me, phone me, tawag, call back, callback"),
]
DEFAULT_TOPIC = {t["key"]: t for t in DEFAULT_TOPICS}

TEXTS = [
    ("welcome", "Welcome (first message)", "Hi {first_name}! 👋 I'm the Loan Portal assistant. I can answer most questions right away.\n"
                                           "Choose a topic below, or type your question. You can talk to a person any time."),
    ("menu_prompt", "Main menu", "What can I help you with?"),
    ("found_prefix", "Before an answer to a typed question", "Here is what I found:"),
    ("not_understood", "Typed question not understood", "Sorry, I'm not sure I understood. Choose a topic below, or talk to a person from our team."),
    ("thanks_reply", "After “That helped”", "Glad I could help! 😊 Anything else?"),
    ("call_hint", "Client typed about a call", "You can ask us to call you: tap Request a call and choose a time that suits you."),
    ("ask_topic", "Talk to a person: ask the topic", "Sure! What is it about?"),
    ("queued_online", "In line, team online", "Thanks! You are number {position} in line. Please type your question in one message "
                                              "so our team can prepare. Someone will join soon."),
    ("queued_offline", "In line, nobody online", "Thanks! Our team is not online right now. Please type your question in one message: "
                                                 "we will reply here as soon as someone is back."),
    ("got_question", "After the client's question (waiting)", "Thanks, our team will see this when they join. You are number {position} in line."),
    ("already_waiting", "Asks again while waiting", "You are already in line: number {position}. Someone will join soon."),
    ("already_chatting", "Asks again while chatting", "You are already talking to our team."),
    ("cancelled", "Client cancelled the request", "Your request was cancelled. Anything else?"),
    ("rate_prompt", "Ask for a rating", "How did we do? Please rate this chat."),
    ("rate_good", "Thanks for 4–5 stars", "Thank you for your feedback! 🙏"),
    ("rate_bad", "Thanks for 1–3 stars", "Thank you for telling us. We will use it to do better."),
    ("btn_thanks", "Button under answers: helped", "👍 That helped"),
    ("btn_menu", "Button under answers: main menu", "↩️ Main menu"),
]
DEFAULT_TEXT = {k: v for k, _l, v in TEXTS}


# ── loading ─────────────────────────────────────────────────────────────────────────────────────
def ensure_defaults():
    """Fill an empty table with the default topics (first use, or after a fresh database)."""
    if not FaqTopic.objects.exists():
        FaqTopic.objects.bulk_create([FaqTopic(**t) for t in DEFAULT_TOPICS])


def topics(active_only=True):
    ensure_defaults()
    qs = FaqTopic.objects.all()
    return list(qs.filter(active=True) if active_only else qs)


def text(key, ctx=None):
    row = AssistantText.objects.filter(key=key).values_list("text", flat=True).first()
    return fill(row if row is not None else DEFAULT_TEXT.get(key, ""), ctx or {})


def link_url(value):
    """A link is a site page name (wallet, quick_loan…), a site path (/…) or an https:// address."""
    value = (value or "").strip()
    if not value:
        return ""
    if value in dict(PAGES):
        try:
            return reverse(value)
        except Exception:
            return ""
    if value.startswith("/") and not value.startswith("//"):
        return value
    if value.startswith("https://"):
        return value
    return ""


def menu():
    return [[t.key, t.label] for t in topics() if t.in_menu]


def after():
    out = [["thanks", text("btn_thanks")]]
    human = next((t for t in topics() if t.key == "human"), None)
    if human:
        out.append(["human", human.label])
    return out + [["menu", text("btn_menu")]]


def labels():
    """Every key a client may press, with the text shown as their message."""
    from .models import SupportTicket
    out = {t.key: t.label for t in topics()}
    out.update({"thanks": text("btn_thanks"), "menu": text("btn_menu"), "cancel": "Cancel my request", "end": "End chat"})
    out.update({f"t:{k}": v for k, v in SupportTicket.TOPICS})
    out.update({f"rate:{n}": "⭐" * n for n in range(1, 6)})
    return out


def match(typed):
    """The topic a typed question is about (keyword hits; a 2-word phrase counts twice), or None."""
    t = " " + " ".join((typed or "").lower().split()) + " "
    best, score = None, 0
    for topic in topics():
        words = [w.strip().lower() for w in topic.keywords.split(",") if w.strip()]
        n = sum(len(w.split()) for w in words if f" {w}" in t or f"{w} " in t)   # longer phrases are more specific
        if n > score:
            best, score = topic.key, n
    return best


# ── answers ─────────────────────────────────────────────────────────────────────────────────────
def _peso(v):
    from .support import peso
    return peso(v)


def context(user):
    """The client's own data for the {placeholders}."""
    from accounts.models import LOAN_TERMS, LoanApplication, WithdrawalRequest, loan_limits, loan_rate, loan_rate_for
    from . import services as S
    lo, hi = loan_limits()
    loan = LoanApplication.objects.filter(user=user).order_by("-id").first()
    w = WithdrawalRequest.objects.filter(user=user).order_by("-created_at").first()
    prof = S.profile_of(user)
    ctx = {"first_name": (prof.display_name.split(" ")[0] if prof else "there"), "balance": _peso(user.balance),
           "min": _peso(lo), "max": _peso(hi), "terms": ", ".join(str(t) for t in LOAN_TERMS[:-1]) + f" or {LOAN_TERMS[-1]}",
           "rate": format((loan_rate() * 100).normalize(), "f"), "_loan": loan, "_w": w}
    if loan:
        ctx.update(loan_amount=_peso(loan.amount) if loan.amount else "your loan", loan_months=loan.term_months or "",
                   loan_status=loan.get_status_display().lower(),
                   loan_date=timezone.localtime(loan.created_at).strftime("%b %d, %Y"),
                   approved_date=timezone.localtime(loan.approved_at).strftime("%b %d, %Y") if loan.approved_at else
                   timezone.localtime(loan.created_at).strftime("%b %d, %Y"),
                   monthly=_peso(loan.monthly_repayment) if loan.monthly_repayment else "",
                   my_rate=format((loan_rate_for(loan) * 100).normalize(), "f"),
                   next_step="add your payment method" if loan.progress_step == "PAYMENT_METHOD" else "finish the loan form")
    if w:
        ctx.update(last_amount=_peso(w.amount), last_date=timezone.localtime(w.created_at).strftime("%b %d"),
                   last_status=w.get_status_display())
    return ctx


def _links(topic):
    out = []
    for label, url in ((topic.link1_label, topic.link1_url), (topic.link2_label, topic.link2_url)):
        u = link_url(url)
        if label and u:
            out.append([u, label])
    return out


def answer(key, user):
    """(text, buttons) for a topic, or None when it does not exist / is switched off."""
    topic = next((t for t in topics() if t.key == key and t.kind != FaqTopic.ACTION), None)
    if topic is None:
        return None
    ctx = context(user)
    v = topic.variants or {}
    loan, w = ctx["_loan"], ctx["_w"]
    links = _links(topic)
    if topic.kind == FaqTopic.CUSTOM:
        body = fill(topic.answer, ctx)
    elif key == "status":
        if loan is None:
            sit, links = "none", [[reverse("quick_loan"), "📝 Start an application"]]
        elif loan.status == "DRAFT" or loan.progress_step != "SUBMITTED":
            nxt = reverse("payment_method") if loan.progress_step == "PAYMENT_METHOD" else reverse("loan_apply")
            sit, links = "unfinished", [[nxt, "➡️ Continue my application"]]
        elif loan.status in ("PENDING", "REVIEW"):
            sit, links = "review", [[reverse("quick_loan"), "🔎 Track my application"]]
        elif loan.status == "APPROVED":
            sit, links = "approved", [[reverse("payment_schedule"), "📅 Payment schedule"], [reverse("wallet"), "💼 My wallet"]]
        else:
            sit, links = "rejected", []
        body = fill(v.get(sit, ""), ctx)
        if sit == "approved" and not ctx.get("monthly"):
            body = body.replace(" Your monthly repayment is .", "")
    elif key == "withdraw":
        body = fill(v.get("base", ""), ctx)
        if w is not None:
            sit = ("processing" if w.status in (w.STATUS_PROCESSING, w.STATUS_WAITING, w.STATUS_REVIEWED)
                   else "problem" if w.status in (w.STATUS_REJECTED, w.STATUS_WITHDRAWAL_FAIL) else "paid")
            extra = fill(v.get(sit, ""), ctx)
            body = body + ("\n\n" + extra if extra else "")
    elif key == "repay":
        has = loan is not None and loan.status == "APPROVED" and loan.monthly_repayment
        body = fill(v.get("approved" if has else "none", ""), ctx)
        if not has:
            links = []
    elif key == "fees":
        body = fill(v.get("base", ""), ctx)
        if loan is not None and loan.status == "APPROVED" and v.get("own"):
            body += "\n\n" + fill(v["own"], ctx)
    else:
        body = fill(topic.answer, ctx)
    after_buttons = after()
    if key == "status" and loan is not None and loan.status == "REJECTED":
        after_buttons = after_buttons[1:]             # "That helped" makes little sense here
    return body.strip(), links + after_buttons
