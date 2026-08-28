from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tenancy", "0002_workspace_incident_auto_close_minutes"),
    ]

    operations = [
        migrations.AlterField(
            model_name="workspace",
            name="slug",
            field=models.SlugField(
                blank=True,
                help_text=(
                    "Optional when creating a workspace. If blank, a unique value is "
                    "generated from the name. The slug cannot be changed later."
                ),
                max_length=80,
                unique=True,
            ),
        ),
    ]

