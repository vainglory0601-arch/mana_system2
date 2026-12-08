"""Client chat: profiles, follows, direct / group / support conversations, messages and
voice calls.

Privacy rules (see CLAUDE.md "Chat"):
- Other clients only ever see a ChatProfile: display name, @handle, bio and the chat photo the
  client chose for chat. Never the phone number, loan data, the profile photo or the ID selfie.
- Only clients who opened the chat and created a profile can be found by search.
- The chat photo is shown only to people who follow each other with its owner (and staff).
- Verified badge: a live face scan that staff compare with the ID from the loan application.
  The scan photos live only in the database (never in public media storage) and are deleted
  as soon as staff decide, or after 7 days.
"""
from django.conf import settings
from django.db import models

from .storage import attachment_storage, image_storage


class ChatProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chat_profile")
    display_name = models.CharField(max_length=40)
    handle = models.CharField(max_length=24, unique=True)          # lowercase a-z 0-9 _ .
    # look-alike key: handle without dots / underscores, so @maria.santos blocks @mariasantos and @maria_santos
    handle_key = models.CharField(max_length=24, unique=True, null=True, editable=False)
    bio = models.CharField(max_length=140, blank=True, default="")
    photo = models.ImageField(upload_to="chat_photos/", blank=True, null=True)
    last_seen = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    delete_warned_at = models.DateTimeField(null=True, blank=True)   # told "your chat account will be deleted" (away too long)
    # company account made by the Boss in /admin → Official accounts: "Official" badge, photo seen by everyone,
    # name and @username changed only in /admin, never deleted for being away, contact link /chat/o/<handle>/
    is_official = models.BooleanField(default=False, db_index=True, editable=False)

    NONE, PENDING, VERIFIED, REJECTED = "NONE", "PENDING", "VERIFIED", "REJECTED"
    VERIFY_CHOICES = [(NONE, "Not verified"), (PENDING, "Under review"), (VERIFIED, "Verified"), (REJECTED, "Not approved")]
    verify_status = models.CharField(max_length=10, choices=VERIFY_CHOICES, default=NONE, db_index=True)
    verify_note = models.CharField(max_length=240, blank=True, default="")      # reason shown to the client
    verify_updated_at = models.DateTimeField(null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")

    @staticmethod
    def key_of(handle):
        return (handle or "").lower().replace(".", "").replace("_", "")

    def save(self, *args, **kwargs):
        self.handle_key = self.key_of(self.handle)
        if kwargs.get("update_fields") is not None and "handle" in kwargs["update_fields"]:
            kwargs["update_fields"] = list(kwargs["update_fields"]) + ["handle_key"]
        super().save(*args, **kwargs)

    @property
    def is_verified(self):
        return self.verify_status == self.VERIFIED

    @property
    def contact_path(self):
        from django.urls import reverse
        return reverse("chat_official_link", args=[self.handle])

    def __str__(self):
        return f"@{self.handle}"


class FaceScan(models.Model):
    """A pending face scan (3 live camera shots). Deleted when staff approve / reject, or after 7 days.
    Stored as bytes in the database on purpose: media storage (Cloudinary) gives public URLs."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="face_scan")
    front = models.BinaryField()
    turn = models.BinaryField()
    smile = models.BinaryField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        permissions = [("review_verifications", "Can review chat verifications (✓ badge)")]


class Follow(models.Model):
    follower = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chat_following")
    following = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chat_followers")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["follower", "following"], name="chat_follow_once")]


class Conversation(models.Model):
    DIRECT, GROUP, SUPPORT = "DIRECT", "GROUP", "SUPPORT"
    KIND_CHOICES = [(DIRECT, "Direct"), (GROUP, "Group"), (SUPPORT, "Support")]

    kind = models.CharField(max_length=10, choices=KIND_CHOICES, db_index=True)
    title = models.CharField(max_length=40, blank=True, default="")          # groups only
    # "12:34" for a direct chat (lower user id first), "s:12" for a client's support chat;
    # keeps one conversation per pair / per client.
    key = models.CharField(max_length=40, unique=True, null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    last_message_at = models.DateTimeField(null=True, blank=True, db_index=True)
    staff_last_read_id = models.BigIntegerField(default=0)                  # support chats: staff side

    # ── group settings (Telegram-style) ──
    photo = models.ImageField(upload_to="chat_group_photos/", blank=True, null=True)
    description = models.CharField(max_length=255, blank=True, default="")
    # what ordinary members may do (owner and admins can always do everything)
    perm_send = models.BooleanField(default=True)      # send messages
    perm_media = models.BooleanField(default=True)     # photos, files, voice, stickers
    perm_add = models.BooleanField(default=True)       # add members
    perm_pin = models.BooleanField(default=False)      # pin messages
    perm_info = models.BooleanField(default=False)     # change name, photo, description
    slow_mode = models.PositiveIntegerField(default=0)  # seconds between messages for members, 0 = off
    invite_token = models.CharField(max_length=32, unique=True, null=True, blank=True)
    invite_approval = models.BooleanField(default=False)  # people joining by link wait for an admin
    # bumped on every change in the chat (message, edit, delete, read, typing, pin, member change): an open chat asks
    # "has the stamp moved?" every second and only loads messages when it has
    stamp = models.BigIntegerField(default=0)
    pinned = models.ForeignKey("Message", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    def __str__(self):
        return f"{self.kind} #{self.pk} {self.title}".strip()


class Membership(models.Model):
    OWNER, ADMIN, MEMBER = "OWNER", "ADMIN", "MEMBER"
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chat_memberships")
    role = models.CharField(max_length=10, default=MEMBER)
    last_read_id = models.BigIntegerField(default=0)
    joined_at = models.DateTimeField(auto_now_add=True)
    muted = models.BooleanField(default=False)          # not counted in the unread badge, no highlight
    typing_at = models.DateTimeField(null=True, blank=True)   # last "typing…" signal (sent with the message poll)
    seen_at = models.DateTimeField(null=True, blank=True)     # this chat is open on screen (its poll, every ~3 s): no phone alert
    # chat list menu (right-click / hold): pin to top, mark as unread, delete chat for me
    pinned_at = models.DateTimeField(null=True, blank=True)
    marked_unread = models.BooleanField(default=False)
    hidden_upto = models.BigIntegerField(default=0)          # "Delete chat": messages up to this id are gone for this member
    restricted = models.BooleanField(default=False)          # group: an admin made this member read-only

    @property
    def is_admin(self):
        return self.role in (self.OWNER, self.ADMIN)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["conversation", "user"], name="chat_member_once")]


class Message(models.Model):
    TEXT, IMAGE, SYSTEM, CALL = "TEXT", "IMAGE", "SYSTEM", "CALL"
    AUDIO, FILE, STICKER, LOCATION = "AUDIO", "FILE", "STICKER", "LOCATION"
    DELETED = "DELETED"     # deleted for everyone: content wiped, the row stays so other open chats learn about it
    KIND_CHOICES = [(TEXT, "Text"), (IMAGE, "Image"), (SYSTEM, "System"), (CALL, "Call"), (AUDIO, "Voice message"),
                    (FILE, "File"), (STICKER, "Sticker"), (LOCATION, "Location"), (DELETED, "Deleted")]

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="messages")
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="+")
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default=TEXT)
    body = models.TextField(blank=True, default="")
    image = models.ImageField(upload_to="chat_images/", storage=image_storage, blank=True, null=True)
    thumb = models.ImageField(upload_to="chat_thumbs/", storage=image_storage, blank=True, null=True)  # small preview for the bubble
    image_size = models.PositiveIntegerField(default=0)        # bytes of image + thumb (storage page)
    media_expired = models.BooleanField(default=False)          # photo / voice / file removed after 6 months (2 years in Support)
    # voice message (MP3, older ones WAV) or document; the stored name is random, the original name is kept for display
    file = models.FileField(upload_to="chat_files/", storage=attachment_storage, blank=True, null=True)
    file_name = models.CharField(max_length=120, blank=True, default="")
    file_size = models.PositiveIntegerField(default=0)
    duration = models.PositiveIntegerField(default=0)          # voice message seconds
    from_staff = models.BooleanField(default=False)     # support reply, shown as "Support Team"
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    reply_to = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    fwd_name = models.CharField(max_length=80, blank=True, default="")   # "Forwarded from <name>"
    edited_at = models.DateTimeField(null=True, blank=True)
    changed_at = models.DateTimeField(null=True, blank=True, db_index=True)  # edited or deleted: open chats re-fetch it
    # Support chat: the automated assistant (button answers) and the staff member's first name ("Emily")
    is_bot = models.BooleanField(default=False)
    buttons = models.JSONField(default=list, blank=True)        # assistant quick replies: [[key, label], ...]
    agent_name = models.CharField(max_length=40, blank=True, default="")
    album = models.CharField(max_length=24, blank=True, default="")    # photos sent together show as one grid

    class Meta:
        indexes = [models.Index(fields=["conversation", "id"])]


class Call(models.Model):
    """One-to-one voice call. Signalling is plain HTTP polling: the caller stores its SDP
    offer (ICE candidates included), the callee answers with its SDP."""
    RINGING, ACTIVE, ENDED, DECLINED, MISSED, CANCELLED = "RINGING", "ACTIVE", "ENDED", "DECLINED", "MISSED", "CANCELLED"
    OPEN = (RINGING, ACTIVE)

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="calls")
    caller = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    # None while a client's call to Support rings in the staff panel; set to the staff member who answers
    callee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+", null=True, blank=True)
    status = models.CharField(max_length=10, default=RINGING, db_index=True)
    offer = models.TextField(blank=True, default="")
    answer = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    caller_seen = models.DateTimeField(null=True, blank=True)    # heartbeats: a side that stops
    callee_seen = models.DateTimeField(null=True, blank=True)    # polling ends the call


class CallbackRequest(models.Model):
    """A client asks Support to call them (clients cannot ring Support directly). Staff take it, call in the app
    or on the phone, then mark it done."""
    OPEN, TAKEN, DONE, CANCELLED = "OPEN", "TAKEN", "DONE", "CANCELLED"
    WHENS = [("ASAP", "As soon as possible"), ("MORNING", "Morning (8 AM – 12 PM)"),
             ("AFTERNOON", "Afternoon (12 – 5 PM)"), ("EVENING", "Evening (5 – 9 PM)")]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chat_callbacks")
    status = models.CharField(max_length=10, default=OPEN, db_index=True)
    topic = models.CharField(max_length=20, blank=True, default="")
    when = models.CharField(max_length=10, choices=WHENS, default="ASAP")
    note = models.CharField(max_length=300, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    taken_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    taken_at = models.DateTimeField(null=True, blank=True)
    done_at = models.DateTimeField(null=True, blank=True)
    done_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    outcome = models.CharField(max_length=20, blank=True, default="")     # APP / PHONE / NO_ANSWER


class AgentProfile(models.Model):
    """A staff member on the Support desk: the first name clients see, and whether they take chats now."""
    ONLINE, BUSY, OFFLINE = "ONLINE", "BUSY", "OFFLINE"
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="agent_profile")
    name = models.CharField(max_length=40)                        # "Emily": shown to clients as "Emily · Support"
    status = models.CharField(max_length=10, default=OFFLINE)
    max_chats = models.PositiveSmallIntegerField(default=4)
    last_seen = models.DateTimeField(null=True, blank=True)


class SupportTicket(models.Model):
    """One "talk to a person" request in a client's Support chat: waits in the queue until a staff member takes it."""
    WAITING, ACTIVE, CLOSED = "WAITING", "ACTIVE", "CLOSED"
    TOPICS = [("loan", "Loan"), ("withdraw", "Withdrawal"), ("repay", "Repayment"), ("account", "Account"), ("other", "Other")]
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="tickets")
    client = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    status = models.CharField(max_length=10, default=WAITING, db_index=True)
    topic = models.CharField(max_length=20, choices=TOPICS, default="other")
    question = models.TextField(blank=True, default="")          # what the client wrote while waiting (for the agent)
    path = models.JSONField(default=list, blank=True)             # assistant buttons the client tapped before asking
    agent = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    taken_at = models.DateTimeField(null=True, blank=True)
    first_reply_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.CharField(max_length=10, blank=True, default="")   # client / staff
    rating = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["status", "created_at"])]
        # the Boss ticks this per staff account in /admin → Staff accounts
        permissions = [("use_support_desk", "Can use the Support desk (customer service)")]


class TicketNote(models.Model):
    """Private staff note on a client's Support chat: never shown to the client."""
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="staff_notes")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)


class SavedReply(models.Model):
    """Ready answers for the Support desk: type /shortcut in the reply box."""
    shortcut = models.SlugField(max_length=30, unique=True)
    title = models.CharField(max_length=80)
    body = models.TextField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)


class JoinRequest(models.Model):
    """Someone opened a group's invite link while "Approve new members" is on."""
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="join_requests")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["conversation", "user"], name="chat_join_request_once")]


class FaqTopic(models.Model):
    """One button / topic of the Support assistant, edited by the owner on the Support desk (Assistant tab).
    CUSTOM: one answer. SMART: one text per situation, picked from the client's own data (loan status, withdrawals…).
    ACTION: "Talk to a person" / "Request a call" (only the label, words and place in the menu change)."""
    CUSTOM, SMART, ACTION = "CUSTOM", "SMART", "ACTION"
    key = models.SlugField(max_length=30, unique=True)
    kind = models.CharField(max_length=10, default=CUSTOM)
    label = models.CharField(max_length=40)                       # the button: "💸 Withdraw money"
    keywords = models.TextField(blank=True, default="")           # typed questions: words separated by commas
    answer = models.TextField(blank=True, default="")             # CUSTOM answer ({placeholders} allowed)
    variants = models.JSONField(default=dict, blank=True)         # SMART: {situation: text}
    link1_label = models.CharField(max_length=40, blank=True, default="")
    link1_url = models.CharField(max_length=200, blank=True, default="")
    link2_label = models.CharField(max_length=40, blank=True, default="")
    link2_url = models.CharField(max_length=200, blank=True, default="")
    order = models.PositiveSmallIntegerField(default=100)
    in_menu = models.BooleanField(default=True)                   # shown as a button in the main menu
    active = models.BooleanField(default=True)                    # off = the assistant never uses it
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["order", "id"]


class AssistantText(models.Model):
    """The assistant's other messages (welcome, "not sure I understood", queue messages, rating…), edited by the owner."""
    key = models.SlugField(max_length=30, unique=True)
    text = models.TextField()
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")


class Housekeeping(models.Model):
    """One row: when the media clean-up last ran, how long chat media is kept (0 = forever, the owner's choice) and the
    storage size at which the Boss wants a warning."""
    KEEP_CHOICES = [(0, "Keep forever"), (1825, "5 years"), (1095, "3 years"), (730, "2 years"), (365, "1 year"),
                    (183, "6 months")]
    client_days = models.PositiveIntegerField(default=0, choices=KEEP_CHOICES)
    support_days = models.PositiveIntegerField(default=0, choices=KEEP_CHOICES)
    # chat accounts of clients away this long are deleted, like Telegram (owner: 3 months; 0 = never)
    INACTIVE_CHOICES = [(90, "3 months"), (180, "6 months"), (365, "1 year"), (0, "Never")]
    inactive_days = models.PositiveIntegerField(default=90, choices=INACTIVE_CHOICES)
    accounts_deleted = models.PositiveIntegerField(default=0)
    last_run = models.DateTimeField(null=True, blank=True)
    expired_total = models.PositiveIntegerField(default=0)
    alert_gb = models.PositiveIntegerField(default=80)
    # the last time a photo / voice message / file could not be saved where it should (shown on the Storage page)
    problem = models.TextField(blank=True, default="")
    problem_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        # the Boss ticks this per staff account in /admin → Staff accounts (the Boss always has it)
        permissions = [("manage_storage", "Can use the Storage page (chat storage settings)")]


class ChatFolder(models.Model):
    """A chat folder, like Telegram (owner, Dec 2026): a tab on the chat list that shows the chats the client put in it and / or
    every chat of some kinds (private chats, groups, Support), optionally without muted or read chats. Each client has their own."""
    MAX_PER_USER = 10
    MAX_CHATS = 100
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chat_folders")
    name = models.CharField(max_length=20)
    icon = models.CharField(max_length=16, blank=True, default="")          # an emoji
    position = models.PositiveIntegerField(default=0)
    with_private = models.BooleanField(default=False)
    with_groups = models.BooleanField(default=False)
    with_support = models.BooleanField(default=False)
    skip_muted = models.BooleanField(default=False)
    skip_read = models.BooleanField(default=False)
    chats = models.ManyToManyField(Conversation, blank=True, related_name="in_folders")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self):
        return f"{self.name} ({self.user_id})"
