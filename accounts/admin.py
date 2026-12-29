from django.contrib import admin
from django.contrib.auth import get_user_model
from django.db import transaction
from .models import PaymentMethod
from django.utils.html import format_html

from .models import LoanApplication, LoanConfig, WithdrawalRequest, ContactMessage

User = get_user_model()


@admin.register(LoanConfig)
class LoanConfigAdmin(admin.ModelAdmin):
    list_display = ("interest_rate_monthly", "min_amount", "max_amount", "updated_at")

    def has_add_permission(self, request):
        return not LoanConfig.objects.exists()


@admin.register(LoanApplication)
class LoanApplicationAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "user",
        "amount",
        "term_months",
        "monthly_repayment",
        "status",
        "created_at",
        "id_front_preview",
        "id_back_preview",
        "selfie_preview",
        "signature_preview",
    )

    list_filter = ("status", "term_months", "created_at")
    search_fields = ("user__phone", "full_name", "identity_number", "guarantor_contact")

    readonly_fields = (
        "interest_rate_monthly",
        "monthly_repayment",
        "created_at",
        "id_front_preview",
        "id_back_preview",
        "selfie_preview",
        "signature_preview",
    )

    # ---------- PREVIEWS ----------
    def id_front_preview(self, obj):
        if obj.id_front:
            return format_html(
                '<img src="{}" style="height:90px;border-radius:10px;object-fit:cover;" />',
                obj.id_front.url
            )
        return "No ID Front"
    id_front_preview.short_description = "ID Front"

    def id_back_preview(self, obj):
        if obj.id_back:
            return format_html(
                '<img src="{}" style="height:90px;border-radius:10px;object-fit:cover;" />',
                obj.id_back.url
            )
        return "No ID Back"
    id_back_preview.short_description = "ID Back"

    def selfie_preview(self, obj):
        if obj.selfie_with_id:
            return format_html(
                '<img src="{}" style="height:90px;border-radius:10px;object-fit:cover;" />',
                obj.selfie_with_id.url
            )
        return "No Selfie"
    selfie_preview.short_description = "Selfie + ID"

    def signature_preview(self, obj):
        if obj.signature_image:
            return format_html(
                '<img src="{}" style="height:80px;border-radius:8px;object-fit:contain;background:#fff;padding:6px;" />',
                obj.signature_image.url
            )
        return "No signature"
    signature_preview.short_description = "Signature"


from .models import User
from django.utils import timezone

@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    filter_horizontal = ("groups", "user_permissions")

    # ✅ SHOW ON LIST PAGE
    list_display = (
        "phone",
        "register_ip",
        "register_country",
        "register_city",
        "account_status",
        "withdraw_otp",
        "balance",
        "is_active",
        "notification_updated_at",
    )

    list_editable = ("account_status", "withdraw_otp")
    list_filter = ("account_status",)

    # ✅ SEARCH phone + ip + country + city
    search_fields = ("phone", "register_ip", "register_country", "register_city")

    # ✅ SHOW ON DETAIL PAGE
    fields = (
        "phone",

        "register_ip",
        "register_country",
        "register_city",
        "register_user_agent",

        "balance",
        "account_status",
        "withdraw_otp",
        "status_message",

        "notification_message",
        "notification_updated_at",

        "success_message",
        "success_message_updated_at",

        "is_active",
        "is_staff",
        "is_view",
        "is_control",
        "groups",
        "user_permissions",
    )

    # ✅ make them readonly so staff/admin can’t accidentally edit
    readonly_fields = (
        "register_ip",
        "register_country",
        "register_city",
        "register_user_agent",
        "notification_updated_at",
        "success_message_updated_at",
    )

    def save_model(self, request, obj, form, change):
        from django.utils import timezone

        # 🔴 Alert message
        if "notification_message" in form.changed_data:
            obj.notification_updated_at = timezone.now()
            obj.notification_is_read = False

        # 🟢 Success message
        if "success_message" in form.changed_data:
            obj.success_message_updated_at = timezone.now()
            obj.success_is_read = False

        super().save_model(request, obj, form, change)
# ✅ ADD THIS (register WithdrawalRequest in Django admin)
@admin.register(WithdrawalRequest)
class WithdrawalRequestAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "amount", "currency", "status", "otp_required", "staff_otp", "refunded", "created_at", "updated_at")
    list_filter = ("status", "otp_required", "refunded", "currency")
    search_fields = ("user__phone", "id")
    list_editable = ("status", "otp_required", "staff_otp", "refunded")
    # ... (keep your config)

@admin.register(ContactMessage)
class ContactMessageAdmin(admin.ModelAdmin):
    list_display = ("full_name", "email", "phone", "subject", "is_read", "created_at")
    list_filter = ("is_read", "created_at")
    search_fields = ("full_name", "email", "phone", "subject", "message")
    list_editable = ("is_read",)
    readonly_fields = ("user", "full_name", "email", "phone", "subject", "message", "created_at")

    def has_add_permission(self, request):
        return False


@admin.register(PaymentMethod)
class PaymentMethodAdmin(admin.ModelAdmin):
    list_display = ("user", "locked", "wallet_phone", "bank_account", "paypal_email", "updated_at")
    search_fields = ("user__phone", "wallet_phone", "bank_account", "paypal_email")
    list_filter = ("locked",)


from django import forms
from django.db.models import Q
from django.urls import path, reverse
from django.core.exceptions import PermissionDenied
from django.contrib import messages
from django.shortcuts import redirect
from .models import StaffAccount, StaffActivityLog, StaffLoginEvent


@admin.register(StaffLoginEvent)
class StaffLoginEventAdmin(admin.ModelAdmin):
    """Owner-only, read-only log of which device each staff logged in from."""
    list_display = ("created_at", "username", "new_flag", "device_label", "ip")
    list_filter = ("is_new_device", "created_at")
    search_fields = ("username", "ip", "user_agent", "device_label")
    readonly_fields = [f.name for f in StaffLoginEvent._meta.fields]

    @admin.display(description="Device")
    def new_flag(self, obj):
        return "🆕 NEW DEVICE" if obj.is_new_device else "✓ known"

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


class StaffAccountForm(forms.ModelForm):
    """Create/edit a staff login. The password field sets the real login
    password (hashed) and keeps plain_password in sync so the owner can
    read it back."""
    login_password = forms.CharField(
        required=False,
        label="Password",
        help_text="Fill this to set or replace the staff member's login password.",
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )
    # chat pages the Boss allows per staff account (Django permissions, also visible under the user's permissions)
    support_desk = forms.BooleanField(
        required=False, label="Support desk (customer service)",
        help_text="Can answer clients in the Support chat, take waiting clients and call requests.")
    verifications = forms.BooleanField(
        required=False, label="Verifications (✓ badge)",
        help_text="Can review clients' face scans and give or remove the verified badge.")
    storage = forms.BooleanField(
        required=False, label="Storage page",
        help_text="Can see chat storage use and change the keep time, away-account and warning settings.")
    agent_name = forms.CharField(
        required=False, max_length=20, label="Name shown to clients",
        help_text="First name clients see in the Support chat, e.g. “Emily”. Also the name in the owner's Telegram loan-decision alerts (empty = the login phone). Staff with Support desk access can also change it themselves.")

    PERMS = {"support_desk": "use_support_desk", "verifications": "review_verifications", "storage": "manage_storage"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        u = self.instance
        if u and u.pk:
            have = set(u.user_permissions.filter(content_type__app_label="chat").values_list("codename", flat=True))
            for field, code in self.PERMS.items():
                self.fields[field].initial = code in have
            try:
                self.fields["agent_name"].initial = u.agent_profile.name
            except Exception:
                pass

    def apply_chat_access(self, user):
        """Called after the account is saved: grant / remove the chat permissions and set the client-facing name."""
        from django.contrib.auth.models import Permission
        from chat.models import AgentProfile
        for field, code in self.PERMS.items():
            perm = Permission.objects.filter(content_type__app_label="chat", codename=code).first()
            if perm is None:
                continue
            if self.cleaned_data.get(field):
                user.user_permissions.add(perm)
            else:
                user.user_permissions.remove(perm)
        name = " ".join((self.cleaned_data.get("agent_name") or "").split())[:20]
        if name or self.cleaned_data.get("support_desk"):
            prof, _ = AgentProfile.objects.get_or_create(user=user, defaults={"name": name})
            if name and prof.name != name:
                prof.name = name
                prof.save(update_fields=["name"])

    class Meta:
        model = StaffAccount
        fields = ("phone", "is_staff", "is_control", "is_view", "is_active")
        labels = {
            "phone": "Username",
            "is_staff": "Staff portal access",
            "is_control": "Control portal access",
            "is_view": "View portal access",
            "is_active": "Active (can log in)",
        }

    def clean(self):
        data = super().clean()
        if not self.instance.pk and not (data.get("login_password") or "").strip():
            raise forms.ValidationError("Password is required when creating a staff account.")
        return data

    def save(self, commit=True):
        user = super().save(commit=False)
        if not (user.is_staff or user.is_control or user.is_view):
            user.is_staff = True  # sensible default: staff portal
        pw = (self.cleaned_data.get("login_password") or "").strip()
        if pw:
            user.set_password(pw)
            user.plain_password = pw
        if commit:
            user.save()
        return user


@admin.register(StaffAccount)
class StaffAccountAdmin(admin.ModelAdmin):
    """Owner-only staff login management inside the Loan Admin."""
    form = StaffAccountForm
    list_display = ("phone", "plain_password", "roles", "device_status", "is_active", "created_at", "row_actions")
    list_filter = ("is_active",)
    search_fields = ("phone",)
    actions = ["allow_device", "reset_device"]

    # ---- inline per-row buttons: Allow / Delete ----
    def get_urls(self):
        custom = [
            path("<int:pk>/allow-device/", self.admin_site.admin_view(self.allow_one),
                 name="accounts_staffaccount_allow"),
            path("<int:pk>/reject-device/", self.admin_site.admin_view(self.reject_one),
                 name="accounts_staffaccount_reject"),
        ]
        return custom + super().get_urls()

    def _clear_pending(self, u):
        u.pending_device = ""
        u.pending_device_label = ""
        u.pending_device_ip = ""
        u.pending_since = None

    def allow_one(self, request, pk):
        if not request.user.is_superuser:
            raise PermissionDenied
        u = self.get_queryset(request).filter(pk=pk).first()
        if u and u.pending_device:
            u.allowed_device = u.pending_device
            self._clear_pending(u)
            u.save(update_fields=[
                "allowed_device", "pending_device", "pending_device_label",
                "pending_device_ip", "pending_since",
            ])
            self.message_user(request, f"✅ Approved the new device for {u.phone} — they can log in now.")
        else:
            self.message_user(request, "Nothing waiting to approve.", level=messages.WARNING)
        return redirect("admin:accounts_staffaccount_changelist")

    def reject_one(self, request, pk):
        if not request.user.is_superuser:
            raise PermissionDenied
        u = self.get_queryset(request).filter(pk=pk).first()
        if u and u.pending_device:
            self._clear_pending(u)  # keep allowed_device — they stay on their old device
            u.save(update_fields=[
                "pending_device", "pending_device_label", "pending_device_ip", "pending_since",
            ])
            self.message_user(request, f"🚫 Rejected the new-device request for {u.phone}. They stay locked to their original device.")
        else:
            self.message_user(request, "Nothing waiting to reject.", level=messages.WARNING)
        return redirect("admin:accounts_staffaccount_changelist")

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        form.apply_chat_access(obj)

    @admin.display(description="Actions")
    def row_actions(self, obj):
        allow_html = reject_html = ""
        if obj.pending_device:
            allow_html = format_html(
                '<a href="{}" style="background:#16a34a;color:#fff;padding:5px 12px;'
                'border-radius:6px;text-decoration:none;font-weight:700;margin-right:6px;">✅ Allow</a>',
                reverse("admin:accounts_staffaccount_allow", args=[obj.pk]),
            )
            reject_html = format_html(
                '<a href="{}" style="background:#f59e0b;color:#fff;padding:5px 12px;'
                'border-radius:6px;text-decoration:none;font-weight:700;margin-right:6px;">🚫 Reject</a>',
                reverse("admin:accounts_staffaccount_reject", args=[obj.pk]),
            )
        delete_html = format_html(
            '<a href="{}" style="background:#dc2626;color:#fff;padding:5px 12px;'
            'border-radius:6px;text-decoration:none;font-weight:700;">🗑 Delete</a>',
            reverse("admin:accounts_staffaccount_delete", args=[obj.pk]),
        )
        return format_html("{}{}{}", allow_html, reject_html, delete_html)

    def roles(self, obj):
        r = []
        if obj.is_staff:
            r.append("Staff")
        if obj.is_control:
            r.append("Control")
        if obj.is_view:
            r.append("View")
        codes = set(obj.user_permissions.filter(content_type__app_label="chat").values_list("codename", flat=True))
        if "use_support_desk" in codes:
            r.append("Support desk")
        if "review_verifications" in codes:
            r.append("Verifications")
        if "manage_storage" in codes:
            r.append("Storage")
        return ", ".join(r) or "—"

    @admin.display(description="Device")
    def device_status(self, obj):
        if obj.pending_device:
            return f"⏳ WAITING: {obj.pending_device_label or '?'} · {obj.pending_device_ip or '?'}"
        if obj.allowed_device:
            return "🔒 locked to 1 device"
        return "— not locked yet"

    @admin.action(description="✅ Allow the waiting device (approve new login)")
    def allow_device(self, request, queryset):
        n = 0
        for u in queryset:
            if u.pending_device:
                u.allowed_device = u.pending_device
                u.pending_device = ""
                u.pending_device_label = ""
                u.pending_device_ip = ""
                u.pending_since = None
                u.save(update_fields=[
                    "allowed_device", "pending_device", "pending_device_label",
                    "pending_device_ip", "pending_since",
                ])
                n += 1
        self.message_user(request, f"Approved the new device for {n} staff — they can log in now.")

    @admin.action(description="♻️ Reset device lock (let them re-register a device)")
    def reset_device(self, request, queryset):
        queryset.update(
            allowed_device="", pending_device="", pending_device_label="",
            pending_device_ip="", pending_since=None,
        )
        self.message_user(request, "Device lock reset — the next device each staff logs in from becomes their approved one.")

    def get_queryset(self, request):
        # Only manageable staff logins — clients and owner accounts excluded.
        return (
            super().get_queryset(request)
            .filter(Q(is_staff=True) | Q(is_control=True) | Q(is_view=True))
            .filter(is_superuser=False)
        )

    # The whole section exists only for the owner.
    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(StaffActivityLog)
class StaffActivityLogAdmin(admin.ModelAdmin):
    """Read-only audit trail — nobody can edit or fake history, not even admins."""
    list_display = ("created_at", "actor_label", "action", "target_label", "old_value", "new_value")
    list_filter = ("action", "created_at")
    search_fields = ("actor_label", "target_label", "old_value", "new_value")
    readonly_fields = [f.name for f in StaffActivityLog._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


from .models import SystemSetting


@admin.register(SystemSetting)
class SystemSettingAdmin(admin.ModelAdmin):
    """Owner-only. The master switch for staff device lock lives here."""
    list_display = ("reference_number", "device_lock_enabled", "updated_at")
    fields = ("reference_number", "device_lock_enabled")

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return not SystemSetting.objects.exists()

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False


# ── Home page company details (one row; the list opens it straight away) ─────────────────────────────────────────
from .models import CompanyInfo  # noqa: E402


@admin.register(CompanyInfo)
class CompanyInfoAdmin(admin.ModelAdmin):
    fieldsets = (
        ("Home page text", {"fields": ("company_name", "headline", "intro", "about")}),
        ("Company details", {"fields": ("address", "location", "sec_number", "phone", "email", "office_hours")}),
        ("Map and photo", {"fields": ("map_link", "show_map", "office_photo", "photo_preview")}),
    )
    readonly_fields = ("photo_preview",)

    @admin.display(description="Photo now")
    def photo_preview(self, obj):
        if obj and obj.office_photo:
            return format_html('<img src="{}" style="max-width:260px;border-radius:14px">', obj.office_photo.url)
        return "—"

    def has_add_permission(self, request):
        return not CompanyInfo.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        row = CompanyInfo.objects.first() or CompanyInfo.objects.create()
        return redirect("admin:accounts_companyinfo_change", row.pk)


# ── Official chat accounts ────────────────────────────────────────────────────
from .models import OfficialAccount  # noqa: E402


class OfficialAccountForm(forms.ModelForm):
    """A company account that logs in like a client (same login page) and chats with the "Official" badge."""
    login_password = forms.CharField(
        required=False, label="Password", widget=forms.TextInput(attrs={"autocomplete": "off"}),
        help_text="Needed when you create the account. Fill it later only to change the password.")
    display_name = forms.CharField(max_length=40, label="Chat name",
                                   help_text="Shown to clients, e.g. “Loan Portal Support” or “Emily · Loan Officer”.")
    handle = forms.CharField(max_length=24, label="@username",
                             help_text="Letters, numbers, dot or underscore (3–24). It is also in the contact link.")
    bio = forms.CharField(max_length=140, required=False, label="About", widget=forms.Textarea(attrs={"rows": 2}))
    photo = forms.ImageField(required=False, label="Chat photo", help_text="Everyone sees the photo of an official account.")

    class Meta:
        model = OfficialAccount
        fields = ("phone", "is_active")
        labels = {"phone": "Login phone / username", "is_active": "Active (can log in)"}
        help_texts = {"phone": "They log in on the normal client login page with this and the password."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        prof = self._profile()
        if prof:
            self.fields["display_name"].initial = prof.display_name
            self.fields["handle"].initial = prof.handle
            self.fields["bio"].initial = prof.bio

    def _profile(self):
        from chat.models import ChatProfile
        if not self.instance.pk:
            return None
        return ChatProfile.objects.filter(user=self.instance).first()

    def clean_display_name(self):
        name = " ".join((self.cleaned_data.get("display_name") or "").split())
        if len(name) < 2:
            raise forms.ValidationError("Please enter at least 2 characters.")
        return name

    def clean_handle(self):
        from chat import services as S
        handle = S.clean_handle(self.cleaned_data.get("handle"))
        problem = S.handle_problem(handle, self.instance if self.instance.pk else None, official=True)
        if problem:
            raise forms.ValidationError(problem)
        return handle

    def clean(self):
        data = super().clean()
        if not self.instance.pk and not (data.get("login_password") or "").strip():
            raise forms.ValidationError("A password is required when creating an official account.")
        return data

    def save(self, commit=True):
        user = super().save(commit=False)
        user.is_staff = user.is_superuser = False          # a client-type login: the normal login page, the client chat
        user.is_control = user.is_view = False
        pw = (self.cleaned_data.get("login_password") or "").strip()
        if pw:
            user.set_password(pw)
            user.plain_password = pw
        if commit:
            user.save()
            self.save_profile(user)
        return user

    def save_profile(self, user):
        from chat.models import ChatProfile
        from chat.views import _clean_image
        prof = ChatProfile.objects.filter(user=user).first() or ChatProfile(user=user)
        prof.display_name = self.cleaned_data["display_name"]
        prof.handle = self.cleaned_data["handle"]
        prof.bio = " ".join((self.cleaned_data.get("bio") or "").split())[:140]
        prof.is_official = True
        if self.cleaned_data.get("photo"):
            prof.photo = _clean_image(self.cleaned_data["photo"])
        prof.save()


@admin.register(OfficialAccount)
class OfficialAccountAdmin(admin.ModelAdmin):
    """Boss only. Accounts made here chat with the "Official" badge and have a contact link for clients."""
    form = OfficialAccountForm
    list_display = ("chat_name", "username", "phone", "plain_password", "is_active", "contact_link")
    search_fields = ("phone", "chat_profile__display_name", "chat_profile__handle")
    readonly_fields = ("contact_link",)
    fieldsets = (
        ("Login (normal client login page)", {"fields": ("phone", "login_password", "is_active")}),
        ("Chat", {"fields": ("display_name", "handle", "bio", "photo", "contact_link")}),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).filter(chat_profile__is_official=True).select_related("chat_profile")

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        form.save_profile(obj)

    @admin.display(description="Chat name")
    def chat_name(self, obj):
        return obj.chat_profile.display_name

    @admin.display(description="@username")
    def username(self, obj):
        return "@" + obj.chat_profile.handle

    @admin.display(description="Contact link (send it to clients)")
    def contact_link(self, obj):
        from chat.models import ChatProfile
        prof = ChatProfile.objects.filter(user=obj, is_official=True).first() if obj and obj.pk else None
        if not prof:
            return "Shown after you save the account."
        path = prof.contact_path
        return format_html(
            '<span class="oa-link" data-path="{0}" style="font-family:monospace;word-break:break-all">{0}</span> '
            '<button type="button" style="margin-left:6px;padding:4px 10px;border-radius:6px;border:1px solid #0A2470;'
            'background:#0A2470;color:#fff;font-weight:700;cursor:pointer" onclick="var u=location.origin+this.previousElementSibling'
            '.dataset.path;navigator.clipboard&&navigator.clipboard.writeText(u);this.textContent=\'Copied\';">Copy link</button>'
            '<script>document.querySelectorAll(".oa-link").forEach(function(e){{e.textContent=location.origin+e.dataset.path;}});</script>',
            path)

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser
