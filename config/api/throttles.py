from django.conf import settings
from rest_framework.permissions import SAFE_METHODS
from rest_framework.throttling import UserRateThrottle


class MutationUserRateThrottle(UserRateThrottle):
    """Apply an authenticated-user rate limit only to state-changing requests."""

    scope = "mutation"

    def get_rate(self):
        return settings.API_MUTATION_RATE

    def allow_request(self, request, view):
        if request.method in SAFE_METHODS:
            return True
        return super().allow_request(request, view)
