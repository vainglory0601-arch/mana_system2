from django.contrib import admin

from .models import Call, ChatProfile, Conversation, Follow, Message


@admin.register(ChatProfile)
class ChatProfileAdmin(admin.ModelAdmin):
    list_display = ("handle", "display_name", "user", "is_official", "last_seen", "created_at")
    list_filter = ("is_official",)
    search_fields = ("handle", "display_name", "user__phone")
    readonly_fields = ("is_official",)        # official accounts are made in Accounts → Official chat accounts


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    list_display = ("id", "kind", "title", "last_message_at", "created_at")
    list_filter = ("kind",)


@admin.register(Message)
class MessageAdmin(admin.ModelAdmin):
    list_display = ("id", "conversation", "sender", "kind", "from_staff", "created_at")
    list_filter = ("kind", "from_staff")
    search_fields = ("body",)


admin.site.register(Follow)
admin.site.register(Call)
