from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    """Application user established before the initial migration graph."""

