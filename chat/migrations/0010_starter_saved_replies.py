from django.db import migrations

STARTERS = [
    ("hello", "Greeting", "Hi! Thanks for waiting. How can I help you today?"),
    ("withdraw", "Withdrawal is being checked",
     "I'm checking your withdrawal with our team now. I'll update you here as soon as I have news."),
    ("review", "Application in review",
     "Your application is being reviewed by our team. You will get a notification as soon as there is a decision."),
    ("password", "Change password",
     "To change your password, open Profile → Change password. Please never share your password or codes with anyone, "
     "also not with us."),
    ("thanks", "Closing", "Is there anything else I can help you with? If not, I'll close this chat. "
                          "Thank you for contacting Loan Portal Support!"),
]


def add(apps, schema_editor):
    SavedReply = apps.get_model("chat", "SavedReply")
    for shortcut, title, body in STARTERS:
        SavedReply.objects.get_or_create(shortcut=shortcut, defaults={"title": title, "body": body})


class Migration(migrations.Migration):
    dependencies = [("chat", "0009_support_desk")]
    operations = [migrations.RunPython(add, migrations.RunPython.noop)]
