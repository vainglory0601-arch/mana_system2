from django.urls import path

from . import views

urlpatterns = [
    path("sw.js", views.service_worker, name="push_sw"),
    path("manifest.webmanifest", views.manifest, name="push_manifest"),
    path("push/api/key/", views.api_key, name="push_api_key"),
    path("push/api/subscribe/", views.api_subscribe, name="push_api_subscribe"),
    path("push/api/unsubscribe/", views.api_unsubscribe, name="push_api_unsubscribe"),
    path("push/api/test/", views.api_test, name="push_api_test"),
]
