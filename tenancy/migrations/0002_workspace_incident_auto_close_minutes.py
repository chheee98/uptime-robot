import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tenancy", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="workspace",
            name="incident_auto_close_minutes",
            field=models.PositiveIntegerField(
                default=1440,
                help_text=(
                    "Automatically close a recovered, unacknowledged incident after "
                    "this many minutes. The default is 1440 minutes (24 hours)."
                ),
                validators=[
                    django.core.validators.MinValueValidator(1),
                    django.core.validators.MaxValueValidator(10080),
                ],
            ),
        ),
    ]

