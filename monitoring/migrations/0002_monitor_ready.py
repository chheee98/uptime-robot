from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="monitor",
            name="ready",
            field=models.BooleanField(
                default=True,
                help_text="Include this URL in workspace monitoring actions.",
            ),
        ),
    ]
