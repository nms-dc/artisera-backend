
from rest_framework.permissions import BasePermission
from accounts.models import RM_ROLE_ID


class IsAdminUser(BasePermission):
    message = "Admin only."

    def has_permission(self, request, view):
        user = request.user

        print(
            "DASHBOARD AUTH CHECK:",
            f"user_id={getattr(user, 'id', None)}",
            f"email={getattr(user, 'email', None)}",
            f"authenticated={getattr(user, 'is_authenticated', None)}",
            f"role_id={getattr(user, 'role_id', None)}",
            f"is_admin={getattr(user, 'is_admin', None)}",
        )

        return (
            user
            and user.is_authenticated
            and user.is_admin
        )


class IsAdminOrRM(BasePermission):
    message = "Admin or RM only."

    def has_permission(self, request, view):
        return (
            request.user
            and request.user.is_authenticated
            and (
                request.user.is_admin
                or request.user.role_id == "RM"
            )
        )
