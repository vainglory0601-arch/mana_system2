"""Look-alike key for chat usernames: @maria.santos, @mariasantos and @maria_santos are the same name.

Existing profiles get their key; if two existing usernames already clash, the newer one gets a
number added (chat is not live yet, so this only affects test data)."""
from django.db import migrations, models


def fill(apps, schema_editor):
    ChatProfile = apps.get_model("chat", "ChatProfile")
    taken = set()
    for p in ChatProfile.objects.order_by("id"):
        key = p.handle.lower().replace(".", "").replace("_", "")
        if key in taken:
            p.handle = f"{p.handle[:24 - len(str(p.id))]}{p.id}"
            key = p.handle.lower().replace(".", "").replace("_", "")
        taken.add(key)
        p.handle_key = key
        p.save(update_fields=["handle", "handle_key"])


class Migration(migrations.Migration):

    dependencies = [
        ("chat", "0003_rich_messages_support_calls"),
    ]

    operations = [
        migrations.AddField(
            model_name="chatprofile",
            name="handle_key",
            field=models.CharField(editable=False, max_length=24, null=True),
        ),
        migrations.RunPython(fill, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="chatprofile",
            name="handle_key",
            field=models.CharField(editable=False, max_length=24, null=True, unique=True),
        ),
    ]
