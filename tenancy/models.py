from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.text import slugify


MAX_INCIDENT_AUTO_CLOSE_MINUTES = 10080


def validate_timezone(value: str) -> None:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValidationError("Enter a valid IANA timezone name.") from exc


def validate_cron_expression(value: str) -> None:
    if len(value.split()) != 5 or not croniter.is_valid(value):
        raise ValidationError("Enter a valid five-field cron expression.")


def generate_unique_workspace_slug(name: str) -> str:
    base = slugify(name)[:80] or "workspace"
    candidate = base
    sequence = 2
    while Workspace.objects.filter(slug=candidate).exists():
        suffix = f"-{sequence}"
        candidate = f"{base[: 80 - len(suffix)]}{suffix}"
        sequence += 1
    return candidate


class Workspace(models.Model):
    name = models.CharField(max_length=120)
    slug = models.SlugField(
        max_length=80,
        unique=True,
        blank=True,
        help_text=(
            "Optional when creating a workspace. If blank, a unique value is "
            "generated from the name. The slug cannot be changed later."
        ),
    )
    timezone = models.CharField(
        max_length=64,
        default="UTC",
        validators=[validate_timezone],
    )
    default_cron_expression = models.CharField(
        max_length=100,
        default="*/5 * * * *",
        validators=[validate_cron_expression],
        help_text="Default five-field cron expression for new monitors.",
    )
    default_request_timeout_seconds = models.PositiveSmallIntegerField(
        default=10,
        validators=[MinValueValidator(1), MaxValueValidator(60)],
    )
    default_failure_threshold = models.PositiveSmallIntegerField(
        default=3,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
    )
    incident_auto_close_minutes = models.PositiveIntegerField(
        default=1440,
        validators=[
            MinValueValidator(1),
            MaxValueValidator(MAX_INCIDENT_AUTO_CLOSE_MINUTES),
        ],
        help_text=(
            "Automatically close a recovered, unacknowledged incident after this "
            "many minutes. The default is 1440 minutes (24 hours)."
        ),
    )
    users = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        through="WorkspaceMembership",
        related_name="workspaces",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name", "id")

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs) -> None:
        if self.pk:
            original_slug = type(self).objects.only("slug").get(pk=self.pk).slug
            if self.slug != original_slug:
                raise ValidationError(
                    {"slug": "The workspace slug cannot be changed after creation."}
                )
        elif not self.slug:
            self.slug = generate_unique_workspace_slug(self.name)
        super().save(*args, **kwargs)


class WorkspaceMembership(models.Model):
    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        MEMBER = "member", "Member"
        VIEWER = "viewer", "Viewer"

    workspace = models.ForeignKey(
        Workspace,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="workspace_memberships",
    )
    role = models.CharField(max_length=10, choices=Role, default=Role.VIEWER)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("workspace_id", "user_id")
        constraints = [
            models.UniqueConstraint(
                fields=("workspace", "user"),
                name="tenancy_unique_workspace_member",
            )
        ]
        indexes = [
            models.Index(
                fields=("user", "workspace"),
                name="tenancy_member_user_ws_idx",
            )
        ]

    def __str__(self) -> str:
        return f"{self.user} in {self.workspace} ({self.get_role_display()})"


class EmailNotificationChannel(models.Model):
    workspace = models.ForeignKey(
        Workspace,
        on_delete=models.CASCADE,
        related_name="email_channels",
    )
    name = models.CharField(max_length=120)
    recipient = models.EmailField()
    enabled = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("workspace", "recipient"),
                name="tenancy_unique_workspace_recipient",
            )
        ]

    def __str__(self) -> str:
        return f"{self.name} <{self.recipient}>"
