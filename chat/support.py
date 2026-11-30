"""Support desk: the automated assistant (button answers, no AI), the "talk to a person" queue, and call requests.

How a client's Support chat flows (owner's design, like OKX / Binance):
  1. The assistant answers at once with buttons (loan status, withdraw, repayments, fees, account…), using the
     client's own data where it helps. Typed questions are matched to a topic by keywords.
  2. "Talk to a person" → the client picks a topic → a SupportTicket waits in the queue (WAITING).
  3. A staff member (John, Emily, Danny…) picks it from the queue and presses Take (ACTIVE): the client sees
     "Emily joined the chat" and her replies as "Emily · Support". Staff can transfer, put it back or close it.
  4. On close the client rates the chat (1–5).
Clients cannot ring Support: they request a call (topic + time), staff take it and call in the app or on the phone.
The assistant never asks for passwords, codes or payments and never promises approval or timing.
"""
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from . import services as S
from .models import AgentProfile, CallbackRequest, Conversation, Message, SupportTicket

BOT_NAME = "Assistant"
ONLINE_WINDOW = timedelta(minutes=3)        # a staff page polls every 5 s; silent for 3 min = gone
TOPIC_LABELS = dict(SupportTicket.TOPICS)
WHEN_LABELS = dict(CallbackRequest.WHENS)

MENU = [["status", "📄 My loan status"], ["apply", "📝 Apply for a loan"], ["withdraw", "💸 Withdraw money"],
        ["repay", "📅 Repayments"], ["fees", "💯 Interest & fees"], ["account", "🔐 Account & security"],
        ["human", "🙋 Talk to a person"], ["call", "📞 Request a call"]]
AFTER = [["thanks", "👍 That helped"], ["human", "🙋 Talk to a person"], ["menu", "↩️ Main menu"]]
LABELS = dict(MENU + AFTER + [["cancel", "Cancel my request"], ["end", "End chat"]]
              + [[f"t:{k}", v] for k, v in SupportTicket.TOPICS] + [[f"rate:{n}", "⭐" * n] for n in range(1, 6)])

# typed questions → topic (English + common Taglish words clients use)
KEYWORDS = {
    "status": ["status", "approved", "approve", "application", "pending", "review", "rejected", "decline", "result"],
    "withdraw": ["withdraw", "withdrawal", "cash out", "cashout", "wallet", "balance", "payout", "gcash", "bank",
                 "transfer", "receive", "padala", "pera"],
    "repay": ["repay", "repayment", "due", "monthly", "installment", "schedule", "pay back", "bayad", "hulog"],
    "fees": ["interest", "rate", "fee", "fees", "charge", "cost", "upfront", "deposit", "tubo"],
    "apply": ["apply", "borrow", "how much", "minimum", "maximum", "loan amount", "requirements", "utang", "loan"],
    "account": ["password", "login", "log in", "verify", "verified", "badge", "account", "security", "hack", "otp"],
    "human": ["agent", "human", "person", "staff", "customer service", "representative", "operator", "tao"],
    "call": ["call me", "phone me", "tawag", "call back", "callback"],
}


def peso(v):
    try:
        v = Decimal(v)
    except Exception:
        return "₱0"
    return f"₱{v:,.0f}" if v == v.to_integral() else f"₱{v:,.2f}"


# ── who is on the desk ──────────────────────────────────────────────────────────────────────────
def agent_of(user):
    try:
        return user.agent_profile
    except AgentProfile.DoesNotExist:
        return None


def agent_name(user):
    """The first name clients see ("Emily"), or "" when this staff member has not set one."""
    a = agent_of(user)
    return a.name if a and a.name else ""


def joined_text(staff, again=False):
    who = agent_name(staff)
    if not who:
        return "Our Support team joined the chat"
    return f"{who} from our Support team is now helping you" if again else f"{who} from our Support team joined the chat"


def online_agents():
    since = timezone.now() - ONLINE_WINDOW
    return list(AgentProfile.objects.filter(status=AgentProfile.ONLINE, last_seen__gte=since).select_related("user"))


def seen(user):
    """Staff pages call this with their 5-second pulse."""
    AgentProfile.objects.filter(user=user).update(last_seen=timezone.now())


# ── tickets ─────────────────────────────────────────────────────────────────────────────────────
def open_ticket(conv):
    return conv.tickets.filter(status__in=(SupportTicket.WAITING, SupportTicket.ACTIVE)).select_related("agent").first()


def queue_position(ticket):
    return SupportTicket.objects.filter(status=SupportTicket.WAITING, created_at__lt=ticket.created_at).count() + 1


def state_of(conv):
    """What the client's chat shows above the message box."""
    t = open_ticket(conv)
    if t is None:
        return {"state": "BOT"}
    if t.status == SupportTicket.WAITING:
        return {"state": "WAITING", "pos": queue_position(t), "online": bool(online_agents()),
                "topic": TOPIC_LABELS.get(t.topic, "Other")}
    return {"state": "ACTIVE", "agent": (agent_name(t.agent) if t.agent else "") or "our Support team"}


def _bot(conv, text, buttons=None):
    """Post an assistant message. While no ticket is open, staff have nothing to read in this chat."""
    m = S.post(conv, None, Message.TEXT, text, from_staff=True, is_bot=True, buttons=buttons or [])
    if open_ticket(conv) is None:
        Conversation.objects.filter(pk=conv.pk).update(staff_last_read_id=m.pk)
    return m


def welcome(conv, user):
    first = S.name_of(user).split(" ")[0] if S.profile_of(user) else "there"
    return _bot(conv, f"Hi {first}! 👋 I'm the Loan Portal assistant. I can answer most questions right away.\n"
                      "Choose a topic below, or type your question. You can talk to a person any time.", MENU)


# ── the assistant's answers (from the client's own data where it helps) ───────────────────────
def _limits_text():
    from accounts.models import LOAN_TERMS, loan_limits, loan_rate
    lo, hi = loan_limits()
    terms = ", ".join(str(t) for t in LOAN_TERMS[:-1]) + f" or {LOAN_TERMS[-1]}"
    rate = format((loan_rate() * 100).normalize(), "f")
    return lo, hi, terms, rate


def answer(key, user):
    """(text, buttons) for a menu topic."""
    from accounts.models import LoanApplication, WithdrawalRequest, loan_rate_for
    lo, hi, terms, rate = _limits_text()
    loan = LoanApplication.objects.filter(user=user).order_by("-id").first()
    if key == "status":
        if loan is None:
            return (f"You haven't applied for a loan yet. You can borrow {peso(lo)} – {peso(hi)} for {terms} months.",
                    [[reverse("quick_loan"), "📝 Start an application"]] + AFTER)
        when = timezone.localtime(loan.created_at).strftime("%b %d, %Y")
        amount = f"{peso(loan.amount)} for {loan.term_months} months" if loan.amount and loan.term_months else "your loan"
        if loan.status == "DRAFT" or loan.progress_step != "SUBMITTED":
            nxt = reverse("payment_method") if loan.progress_step == "PAYMENT_METHOD" else reverse("loan_apply")
            step = "add your payment method" if loan.progress_step == "PAYMENT_METHOD" else "finish the loan form"
            return (f"Your application ({amount}) is not finished yet: please {step}.",
                    [[nxt, "➡️ Continue my application"]] + AFTER)
        if loan.status in ("PENDING", "REVIEW"):
            return (f"Your application for {amount} was sent on {when} and is {loan.get_status_display().lower()}. "
                    "Our team checks every application; you will get a notification when there is news.",
                    [[reverse("quick_loan"), "🔎 Track my application"]] + AFTER)
        if loan.status == "APPROVED":
            day = timezone.localtime(loan.approved_at).strftime("%b %d, %Y") if loan.approved_at else when
            monthly = f" Your monthly repayment is {peso(loan.monthly_repayment)}." if loan.monthly_repayment else ""
            return (f"Good news: your loan of {amount} was approved on {day}.{monthly}",
                    [[reverse("payment_schedule"), "📅 Payment schedule"], [reverse("wallet"), "💼 My wallet"]] + AFTER)
        return (f"Your last application ({amount}, sent {when}) was not approved. "
                "A person from our team can tell you more about it.", [AFTER[1], AFTER[2]])
    if key == "apply":
        return (f"You can borrow {peso(lo)} – {peso(hi)} for {terms} months at {rate}% interest per month.\n"
                "1. Choose the amount and the months\n2. Fill in your details and take photos of your ID\n"
                "3. Add where we should send the money\nOur team reviews it and you get a notification.",
                [[reverse("quick_loan"), "📝 Start now"]] + AFTER)
    if key == "withdraw":
        text = f"Your wallet balance is {peso(user.balance)}. To withdraw: open your Wallet, enter the amount and tap Withdraw."
        w = WithdrawalRequest.objects.filter(user=user).order_by("-created_at").first()
        if w:
            day = timezone.localtime(w.created_at).strftime("%b %d")
            text += f"\n\nYour last request: {peso(w.amount)} on {day}: {w.get_status_display()}."
            if w.status in (w.STATUS_PROCESSING, w.STATUS_WAITING, w.STATUS_REVIEWED):
                text += " It is being processed. If you have a question about it, talk to a person."
            elif w.status in (w.STATUS_REJECTED, w.STATUS_WITHDRAWAL_FAIL):
                text += " Please talk to a person so our team can check it with you."
        return text, [[reverse("wallet"), "💼 Open my wallet"]] + AFTER
    if key == "repay":
        if loan and loan.status == "APPROVED" and loan.monthly_repayment:
            return (f"You repay {peso(loan.monthly_repayment)} a month for {loan.term_months} months. "
                    "Every due date is in your payment schedule.",
                    [[reverse("payment_schedule"), "📅 Payment schedule"]] + AFTER)
        return ("Repayments start after your loan is approved: each month you repay the amount in your contract. "
                "Your payment schedule shows every due date.", AFTER)
    if key == "fees":
        own = ""
        if loan and loan.status == "APPROVED":
            mine = format((loan_rate_for(loan) * 100).normalize(), "f")
            own = f" Your own loan keeps the rate in your contract ({mine}% a month)."
        return (f"Interest on new loans is {rate}% per month.{own}\n\n"
                "No upfront fees: your loan is released without any deposit or upfront fee. You only repay the monthly "
                "amount in your contract. If anyone ever asks you for a payment, talk to our team here first.", AFTER)
    if key == "account":
        return ("• Change your password: Profile → Change password.\n"
                "• Get the ✓ verified badge in chat: Messages → Get verified.\n"
                "• Your payment method is where we send your money.\n"
                "Never share your password or codes with anyone, also not in this chat.",
                [[reverse("change_password"), "🔑 Change password"], [reverse("payment_method"), "🏦 Payment method"]] + AFTER)
    return None


def match(text):
    t = " " + " ".join((text or "").lower().split()) + " "
    best, score = None, 0
    for key, words in KEYWORDS.items():
        n = sum(1 for w in words if f" {w}" in t or f"{w} " in t)
        if n > score:
            best, score = key, n
    return best


def _path_since_last_ticket(conv, client):
    last = conv.tickets.filter(status=SupportTicket.CLOSED).order_by("-closed_at").values_list("closed_at", flat=True).first()
    qs = conv.messages.filter(sender=client, from_staff=False, kind=Message.TEXT)
    if last:
        qs = qs.filter(created_at__gt=last)
    return [m.body[:140] for m in qs.order_by("-id")[:8]][::-1]


# ── what the client does ─────────────────────────────────────────────────────────────────────
def client_text(conv, user, msg):
    """Called after a client's message in their Support chat: the assistant answers while no person is on it."""
    t = open_ticket(conv)
    if t is not None:
        if t.status == SupportTicket.WAITING and not t.question:
            t.question = (msg.body or "")[:1000] or "(photo or file)"
            t.save(update_fields=["question"])
            _bot(conv, f"Thanks, our team will see this when they join. You are number {queue_position(t)} in line.")
        return
    key = match(msg.body)
    if key == "human":
        return press(conv, user, "human", echo=False)
    if key == "call":
        return _bot(conv, "You can ask us to call you: tap Request a call and choose a time that suits you.", [["call", "📞 Request a call"]] + AFTER[1:])
    if key:
        text, buttons = answer(key, user)
        return _bot(conv, "Here is what I found:\n\n" + text, buttons)
    _bot(conv, "Sorry, I'm not sure I understood. Choose a topic below, or talk to a person from our team.", MENU)


def press(conv, user, key, echo=True):
    """The client tapped an assistant button. `echo`: show what they tapped as their own message."""
    label = LABELS.get(key)
    if label is None:
        return "Unknown option."
    if echo:
        S.post(conv, user, Message.TEXT, label)
    t = open_ticket(conv)
    if key == "menu":
        _bot(conv, "What can I help you with?", MENU)
    elif key == "thanks":
        _bot(conv, "Glad I could help! 😊 Anything else?", MENU)
    elif key in ("status", "apply", "withdraw", "repay", "fees", "account"):
        text, buttons = answer(key, user)
        _bot(conv, text, buttons)
    elif key == "human":
        if t is not None:
            _bot(conv, "You are already talking to our team." if t.status == SupportTicket.ACTIVE
                 else f"You are already in line: number {queue_position(t)}. Someone will join soon.")
        else:
            _bot(conv, "Sure! What is it about?", [[f"t:{k}", v] for k, v in SupportTicket.TOPICS])
    elif key.startswith("t:"):
        if t is None:
            topic = key[2:] if key[2:] in TOPIC_LABELS else "other"
            path = [p for p in _path_since_last_ticket(conv, user) if p not in (label, LABELS["human"])]
            t = SupportTicket.objects.create(conversation=conv, client=user, topic=topic, path=path)
            S.bump(conv.pk)
            if online_agents():
                _bot(conv, f"Thanks! You are number {queue_position(t)} in line. Please type your question in one "
                           "message so our team can prepare. Someone will join soon.")
            else:
                _bot(conv, "Thanks! Our team is not online right now. Please type your question in one message: "
                           "we will reply here as soon as someone is back.")
    elif key == "cancel":
        if t is not None and t.status == SupportTicket.WAITING:
            close(t, by="client")
            _bot(conv, "Your request was cancelled. Anything else?", MENU)
    elif key == "end":
        if t is not None:
            close(t, by="client")
    elif key.startswith("rate:"):
        last = conv.tickets.filter(status=SupportTicket.CLOSED, rating__isnull=True).order_by("-closed_at").first()
        if last:
            last.rating = int(key[5:])
            last.save(update_fields=["rating"])
            _bot(conv, "Thank you for your feedback! 🙏" if last.rating >= 4 else
                 "Thank you for telling us. We will use it to do better.", MENU)
    elif key == "call":
        pass                                   # the page opens the "Request a call" form
    return ""


# ── what staff do ──────────────────────────────────────────────────────────────────────────────
def take(ticket, staff):
    """First one wins: returns "" or why not."""
    with transaction.atomic():
        n = SupportTicket.objects.filter(pk=ticket.pk, status=SupportTicket.WAITING).update(
            status=SupportTicket.ACTIVE, agent=staff, taken_at=timezone.now())
    if not n:
        ticket.refresh_from_db()
        who = (agent_name(ticket.agent) if ticket.agent else "") or "Someone else"
        return f"{who} already took this chat." if ticket.status == SupportTicket.ACTIVE else "This request was closed."
    S.post(ticket.conversation, None, Message.SYSTEM, joined_text(staff))
    return ""


def take_over(ticket, staff):
    old = ticket.agent
    SupportTicket.objects.filter(pk=ticket.pk).update(status=SupportTicket.ACTIVE, agent=staff,
                                                      taken_at=ticket.taken_at or timezone.now())
    S.post(ticket.conversation, None, Message.SYSTEM, joined_text(staff, again=old is not None))


def transfer(ticket, to_user):
    SupportTicket.objects.filter(pk=ticket.pk).update(agent=to_user, status=SupportTicket.ACTIVE)
    S.post(ticket.conversation, None, Message.SYSTEM, joined_text(to_user, again=True))


def release(ticket):
    """Back to the queue (for example the agent is going home)."""
    SupportTicket.objects.filter(pk=ticket.pk).update(status=SupportTicket.WAITING, agent=None)
    S.post(ticket.conversation, None, Message.SYSTEM, "Waiting for the next person from our team")


def close(ticket, by, staff=None):
    SupportTicket.objects.filter(pk=ticket.pk).update(status=SupportTicket.CLOSED, closed_at=timezone.now(), closed_by=by)
    conv = ticket.conversation
    if ticket.status == SupportTicket.ACTIVE or ticket.agent_id:
        who = (agent_name(staff) if staff else "") or "Our team"
        S.post(conv, None, Message.SYSTEM, f"{who} ended the chat" if by == "staff" else "Chat ended")
        _bot(conv, "How did we do? Please rate this chat.", [[f"rate:{n}", "⭐" * n] for n in range(1, 6)])
    else:
        S.bump(conv.pk)


def staff_message(conv, staff, body):
    """A staff reply: takes a waiting chat, opens one if the client was with the assistant, and is signed with the
    agent's first name. Returns (message, error)."""
    t = open_ticket(conv)
    if t is not None and t.status == SupportTicket.ACTIVE and t.agent_id and t.agent_id != staff.pk:
        return None, f"{agent_name(t.agent) or 'Another team member'} is helping this client. Use Take over first."
    if t is None:
        client = conv.memberships.values_list("user", flat=True).first()
        t = SupportTicket.objects.create(conversation=conv, client_id=client, topic="other", status=SupportTicket.ACTIVE,
                                         agent=staff, taken_at=timezone.now())
        S.post(conv, None, Message.SYSTEM, joined_text(staff))
    elif t.status == SupportTicket.WAITING or t.agent_id is None:
        take_over(t, staff)
    m = S.post(conv, staff, Message.TEXT, body, from_staff=True, agent_name=agent_name(staff))
    SupportTicket.objects.filter(pk=t.pk, first_reply_at__isnull=True).update(first_reply_at=m.created_at)
    return m, ""


# ── call requests ────────────────────────────────────────────────────────────────────────────
def request_call(user, topic="other", when="ASAP", note=""):
    """One open request per client. Returns (request, created)."""
    req = CallbackRequest.objects.filter(user=user, status__in=(CallbackRequest.OPEN, CallbackRequest.TAKEN)).first()
    if req:
        return req, False
    when = when if when in WHEN_LABELS else "ASAP"
    topic = topic if topic in TOPIC_LABELS else "other"
    req = CallbackRequest.objects.create(user=user, topic=topic, when=when, note=(note or "").strip()[:300])
    S.post(S.support_conversation(user), None, Message.SYSTEM,
           f"📞 You asked us to call you ({WHEN_LABELS[when].split(' (')[0].lower()}). "
           "We will call you in the app or on your phone number.")
    return req, True


def call_state(user):
    req = (CallbackRequest.objects.filter(user=user, status__in=(CallbackRequest.OPEN, CallbackRequest.TAKEN))
           .select_related("taken_by").first())
    if req is None:
        return None
    out = {"id": req.pk, "when": WHEN_LABELS.get(req.when, ""), "topic": TOPIC_LABELS.get(req.topic, "")}
    if req.status == CallbackRequest.TAKEN and req.taken_by:
        out["by"] = agent_name(req.taken_by) or "Our team"
    return out


def take_call(req, staff):
    n = CallbackRequest.objects.filter(pk=req.pk, status=CallbackRequest.OPEN).update(
        status=CallbackRequest.TAKEN, taken_by=staff, taken_at=timezone.now())
    if not n:
        return "Someone else already took this call."
    S.post(S.support_conversation(req.user), None, Message.SYSTEM, f"📞 {agent_name(staff) or 'Our team'} will call you.")
    return ""


def finish_call(req, staff, outcome):
    if outcome == "NO_ANSWER":
        CallbackRequest.objects.filter(pk=req.pk).update(status=CallbackRequest.OPEN, taken_by=None, taken_at=None,
                                                         outcome="NO_ANSWER")
        S.post(S.support_conversation(req.user), None, Message.SYSTEM,
               "📞 We tried to call you but could not reach you. We will try again.")
        return
    CallbackRequest.objects.filter(pk=req.pk).update(status=CallbackRequest.DONE, done_at=timezone.now(), done_by=staff,
                                                     outcome=outcome if outcome in ("APP", "PHONE") else "")
    S.post(S.support_conversation(req.user), None, Message.SYSTEM, "📞 Call finished. Thank you for talking with us!")


def cancel_call(user):
    n = CallbackRequest.objects.filter(user=user, status__in=(CallbackRequest.OPEN, CallbackRequest.TAKEN)).update(
        status=CallbackRequest.CANCELLED, done_at=timezone.now())
    if n:
        S.post(S.support_conversation(user), None, Message.SYSTEM, "📞 You cancelled your call request.")
    return bool(n)
