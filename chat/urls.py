from django.urls import path

from . import staff_views, views

urlpatterns = [
    path("chat/", views.inbox, name="chat_inbox"),
    path("chat/setup/", views.setup, name="chat_setup"),
    path("chat/me/", views.setup, name="chat_me"),
    path("chat/support/", views.support, name="chat_support"),
    path("chat/people/", views.people, name="chat_people"),
    path("chat/u/<str:handle>/", views.profile, name="chat_profile"),
    path("chat/u/<str:handle>/message/", views.start_direct, name="chat_start_direct"),
    path("chat/groups/new/", views.group_new, name="chat_group_new"),
    path("chat/c/<int:conv_id>/", views.room, name="chat_room"),
    path("chat/c/<int:conv_id>/info/", views.group_info, name="chat_group_info"),
    path("chat/c/<int:conv_id>/manage/", views.group_action, name="chat_group_action"),
    path("chat/c/<int:conv_id>/call/", views.call_start_page, name="chat_call_start"),
    path("chat/call/<int:call_id>/", views.call_page, name="chat_call"),
    path("chat/verify/", views.verify, name="chat_verify"),
    path("chat/api/verify/", views.api_verify, name="chat_api_verify"),

    path("chat/api/pulse/", views.api_pulse, name="chat_api_pulse"),
    path("chat/api/inbox/", views.api_inbox, name="chat_api_inbox"),
    path("chat/api/people/", views.api_people, name="chat_api_people"),
    path("chat/api/follow/<str:handle>/", views.api_follow, name="chat_api_follow"),
    path("chat/api/c/<int:conv_id>/messages/", views.api_messages, name="chat_api_messages"),
    path("chat/api/c/<int:conv_id>/send/", views.api_send, name="chat_api_send"),
    path("chat/api/c/<int:conv_id>/call/", views.api_call_start, name="chat_api_call_start"),
    path("chat/api/call/<int:call_id>/", views.api_call_state, name="chat_api_call"),
    path("chat/api/call/<int:call_id>/answer/", views.api_call_answer, name="chat_api_call_answer"),
    path("chat/api/call/<int:call_id>/end/", views.api_call_end, name="chat_api_call_end"),

    # staff side (under /staff so the staff session cookie is used)
    path("staff/chat/", staff_views.inbox, name="staff_chat"),
    path("staff/chat/<int:conv_id>/", staff_views.room, name="staff_chat_room"),
    path("staff/chat/verify/", staff_views.verify_list, name="staff_verify"),
    path("staff/chat/verify/<int:scan_id>/", staff_views.verify_detail, name="staff_verify_detail"),
    path("staff/chat/verify/<int:scan_id>/<str:shot>.jpg", staff_views.verify_image, name="staff_verify_image"),
    path("staff/chat/verify/user/<int:user_id>/remove/", staff_views.verify_remove, name="staff_verify_remove"),
    path("staff/chat/api/<int:conv_id>/messages/", staff_views.api_messages, name="staff_chat_api_messages"),
    path("staff/chat/api/<int:conv_id>/send/", staff_views.api_send, name="staff_chat_api_send"),
]
