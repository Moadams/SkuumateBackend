import datetime
import logging

from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import generics
from rest_framework.exceptions import ValidationError
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.utils.password_reset import generate_password_setup_link
from core.email import send_forgot_password_mail
from core.mixins import ExportMixin
from core.models import AuditLog
from core.permissions import (
    IsAdmin,
    IsAdminOrSuperAdmin,
    IsSuperAdmin,
    is_platform_superadmin,
)
from core.responses import ApiResponse
from core.utils import log_action
from subscriptions.permissions import HasExportAccess

from .models import User
from .serializers import (
    CreateUserSerializer,
    EndImpersonationSerializer,
    ImpersonationRequestSerializer,
    LoginSerializer,
    ResetPasswordConfirmSerializer,
    ResetUserPasswordSerializer,
    SchoolUserUpdateSerializer,
    UserLoginSerializer,
    UserSerializer,
    UserUpdateSerializer,
)
from .services import ImpersonationService
from .throttles import LoginRateThrottle

logger = logging.getLogger(__name__)

class LoginView(APIView):
    permission_classes = (AllowAny,)
    throttle_classes = (LoginRateThrottle,)

    def post(self, request):
        serializer = LoginSerializer(data=request.data, context={"request": request})

        try:
            serializer.is_valid(raise_exception=True)
        except ValidationError as exc:
            self._log_failed_login(request, exc)
            raise

        user = serializer.validated_data["user"]
        refresh = RefreshToken.for_user(user)

        log_action(
            action=AuditLog.Action.LOGIN,
            resource="User",
            resource_id=str(user.pk),
            description=f"{user.full_name} ({user.email}) logged in",
            actor=user,
            school=user.school,
            metadata={"email": user.email, "role": user.role},
            request=request,
        )

        return ApiResponse.success(
            data={
                "access": str(refresh.access_token),
                "refresh": str(refresh),
                "user": UserLoginSerializer(user).data,
            },
            message="Login successful",
        )

    @staticmethod
    def _log_failed_login(request, exc):
        """Record failed attempts without ever storing the submitted password."""
        raw_email = request.data.get("email") if hasattr(request.data, "get") else ""
        email = str(raw_email or "").strip()
        target = (
            User.objects.filter(email__iexact=email).first() if email else None
        )

        log_action(
            action=AuditLog.Action.LOGIN_FAILED,
            resource="User",
            resource_id=str(target.pk) if target else "",
            description=f"Failed login attempt for {email or 'unknown email'}",
            actor=None,
            school=target.school if target else None,
            metadata={
                "email": email,
                "user_exists": target is not None,
                "reason": getattr(exc, "detail", None),
            },
            request=request,
        )


class LogoutView(APIView):
    permission_classes = (IsAuthenticated,)

    def post(self, request):
        refresh_token = request.data.get("refresh")
        if not refresh_token:
            return ApiResponse.error(message="Refresh token is required.")
        try:
            token = RefreshToken(refresh_token)
            token.blacklist()
        except TokenError:
            # Already expired or invalid — still return success
            pass

        log_action(
            action=AuditLog.Action.LOGOUT,
            resource="User",
            resource_id=str(request.user.id),
            description=f"{request.user.full_name} logged out",
            request=request,
        )

        return ApiResponse.success(message="Logged out successfully.")


def _token_expiry_iso(token):
    return datetime.datetime.fromtimestamp(
        token["exp"], tz=datetime.timezone.utc
    ).isoformat()


class ImpersonateUserView(APIView):
    """Platform superadmin only — issue tokens for a school user's account.

    The superadmin's own tokens stay valid: the client stores them, swaps in
    the returned tokens, and restores its own session when impersonation ends.
    Every start/end is recorded as a platform-level audit log entry (the
    target's school cannot see it).
    """

    permission_classes = (IsSuperAdmin,)
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "impersonation"

    def post(self, request):
        serializer = ImpersonationRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            session = ImpersonationService.start(
                actor=request.user,
                user_id=serializer.validated_data["user_id"],
            )
        except User.DoesNotExist:
            return ApiResponse.error(message="User not found.", status_code=404)
        except ValueError as exc:
            return ApiResponse.error(message=str(exc), status_code=400)

        target = session.target
        log_action(
            action=AuditLog.Action.IMPERSONATE,
            resource="User",
            resource_id=str(target.pk),
            description=(
                f"{request.user.full_name} ({request.user.email}) impersonated "
                f"{target.full_name} ({target.email})"
            ),
            actor=request.user,
            school=None,
            inherit_school=False,
            metadata={
                "phase": "start",
                "session_id": str(session.session_id),
                "target_email": target.email,
                "target_role": target.role,
                "school_id": str(target.school_id),
                "school_name": target.school.name,
                "user_agent": request.META.get("HTTP_USER_AGENT", "")[:512],
            },
            request=request,
        )

        return ApiResponse.success(
            data={
                "access": str(session.access),
                "refresh": str(session.refresh),
                "user": UserLoginSerializer(target).data,
                "impersonation": {
                    "session_id": str(session.session_id),
                    "actor": {
                        "id": str(request.user.pk),
                        "email": request.user.email,
                        "full_name": request.user.full_name,
                    },
                    "access_expires_at": _token_expiry_iso(session.access),
                    "refresh_expires_at": _token_expiry_iso(session.refresh),
                },
            },
            message=f"You are now impersonating {target.full_name}.",
        )


class EndImpersonationView(APIView):
    """Blacklist an impersonation refresh token and record the end.

    Callable either while still using the impersonated access token or after
    restoring the superadmin session (with the impersonated refresh token in
    the body). Idempotent: an already ended/expired session still succeeds.
    """

    permission_classes = (IsAuthenticated,)

    def post(self, request):
        serializer = EndImpersonationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        auth = getattr(request, "auth", None)
        claimed_actor_id = auth.get("impersonated_by") if auth is not None else None

        try:
            token, actor, target = ImpersonationService.end(
                refresh_token=serializer.validated_data["refresh"],
                caller=request.user,
                claimed_actor_id=claimed_actor_id,
            )
        except TokenError:
            return ApiResponse.success(message="Impersonation session already ended.")
        except ValueError as exc:
            return ApiResponse.error(message=str(exc), status_code=400)

        log_action(
            action=AuditLog.Action.IMPERSONATE,
            resource="User",
            resource_id=str(target.pk),
            description=(
                f"Impersonation of {target.full_name} ({target.email}) ended"
            ),
            actor=actor,
            school=None,
            inherit_school=False,
            metadata={
                "phase": "end",
                "session_id": token.get("impersonation_session"),
                "target_email": target.email,
                "target_role": target.role,
                "school_id": str(target.school_id),
                "school_name": target.school.name if target.school else None,
            },
            request=request,
        )
        return ApiResponse.success(
            data={"user": UserLoginSerializer(target).data},
            message="Impersonation ended.",
        )


class MeView(APIView):
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        serializer = UserSerializer(request.user)
        return ApiResponse.success(data=serializer.data)

    def patch(self, request):
        serializer = UserUpdateSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return ApiResponse.success(
            data=serializer.data,
            message="User profile updated successfully.",
        )

class UserExportView(ExportMixin, generics.ListAPIView):
    permission_classes = (IsAdminOrSuperAdmin, HasExportAccess)
    serializer_class = UserSerializer
    filter_backends = (DjangoFilterBackend, SearchFilter, OrderingFilter,)
    filterset_fields = ("role", "is_active",)
    search_fields = ("email", "first_name", "last_name",)
    ordering_fields = ("created_at", "first_name", "last_name", "email",)
    ordering = ("-created_at",)

    def get_queryset(self):
        return User.objects.filter(school=self.request.user.school)

    def get(self, request, *args, **kwargs):
        return self.export(request, *args, **kwargs)

class UserListView(generics.ListAPIView):
    """Admin only — list all users in their school / create a new user."""
    permission_classes = (IsAdminOrSuperAdmin,)
    serializer_class = UserSerializer
    filter_backends = (DjangoFilterBackend, SearchFilter, OrderingFilter,)
    filterset_fields = ("role", "is_active", "school",)
    search_fields = ("email", "first_name", "last_name")
    ordering_fields = ("created_at", "email", "first_name", "last_name")
    ordering = ("-created_at")

    def get_queryset(self):
        if is_platform_superadmin(self.request.user):
            return User.objects.all().exclude(deleted_at__isnull=False)
        return User.objects.filter(school=self.request.user.school).exclude(deleted_at__isnull=False)


class UserDetailView(generics.RetrieveUpdateDestroyAPIView):
    """School admins and super admins — retrieve, update or deactivate a user.

    School admins only reach users registered to their own school; super
    admins reach every user.
    """
    permission_classes = (IsAdminOrSuperAdmin,)
    serializer_class = UserSerializer

    def get_queryset(self):
        if is_platform_superadmin(self.request.user):
            return User.objects.all().exclude(deleted_at__isnull=False)
        return User.objects.filter(
            school=self.request.user.school,
            is_superuser=False,
        ).exclude(role=User.Role.SUPERADMIN).exclude(deleted_at__isnull=False)

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        return ApiResponse.success(data=UserSerializer(instance).data)

    def update(self, request, *args, **kwargs):
        kwargs["partial"] = True
        instance = self.get_object()
        serializer = SchoolUserUpdateSerializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return ApiResponse.success(
            data=serializer.data,
            message="User updated successfully.",
        )

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        instance.is_active = False
        instance.deleted_at = timezone.now()
        instance.deleted_by = request.user
        instance.save()
        return ApiResponse.success(message="User deleted successfully.")

class ForgotPasswordView(APIView):
    permission_classes = (AllowAny,)
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "password_reset"

    def post(self, request):
        email = request.data.get("email")
        if not email:
            return ApiResponse.error(message="Email is required.")

        try:
            user = User.objects.get(email=email, deleted_at__isnull=True)

            reset_link = generate_password_setup_link(user)
            send_forgot_password_mail(
                name=user.full_name,
                email=email,
                reset_link=reset_link
            )

        except User.DoesNotExist as e:
            logger.error(f"Forgot password request for {email}: {e}")
            user = None

        # Log both outcomes: a school admin should see reset attempts for their
        # users, and the platform should see attempts against unknown emails.
        log_action(
            action=AuditLog.Action.PASSWORD_RESET,
            resource="User",
            resource_id=str(user.pk) if user else "",
            description=f"Password reset requested for {email}",
            actor=None,
            school=user.school if user else None,
            metadata={
                "phase": "request",
                "email": email,
                "user_exists": user is not None,
            },
            request=request,
        )

        return ApiResponse.success(message="If an account with that email exists, a password reset link has been sent.")

class ResetPasswordConfirmView(APIView):
    permission_classes = (AllowAny,)
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "password_reset_confirm"

    def post(self, request):
        serializer = ResetPasswordConfirmSerializer(data=request.data)
        try:
            serializer.is_valid(raise_exception=True)
        except ValidationError:
            log_action(
                action=AuditLog.Action.PASSWORD_RESET,
                resource="User",
                description="Password reset rejected (invalid or expired link)",
                metadata={"phase": "confirm", "outcome": "failed"},
                request=request,
            )
            raise

        user = serializer.save()
        log_action(
            action=AuditLog.Action.PASSWORD_RESET,
            resource="User",
            resource_id=str(user.pk),
            description=f"Password reset completed for {user.email}",
            actor=user,
            school=user.school,
            metadata={"phase": "confirm", "outcome": "success"},
            request=request,
        )
        return ApiResponse.success(message="Password reset successful.")


class ResetUserPassword(APIView):
    permission_classes = (IsAdminOrSuperAdmin,)
    def put(self, request, user_id):
        school = request.user.school
        try:
            if is_platform_superadmin(request.user):
                user = User.objects.get(id=user_id)
            else:
                user = User.objects.filter(is_superuser=False).exclude(role="superadmin", deleted_at__isnull=True).get(school=school, id=user_id)
            data = request.data.copy()
            data['user_id'] = user.id
        except User.DoesNotExist:
            return ApiResponse.error(
                message="User not found", status_code=404
            )

        serializer = ResetUserPasswordSerializer(data=data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        log_action(
            action=AuditLog.Action.UPDATE,
            resource="User",
            resource_id=str(user.pk),
            description=f"User {user.full_name} password updated",
            request=self.request,
        )
        return ApiResponse.success(message="User's password reset successfully.")


class ChangePasswordView(APIView):
    permission_classes = (IsAuthenticated,)

    def put(self, request):
        user = request.user
        data = request.data.copy()
        data['user_id'] = user.id
        serializer = ResetUserPasswordSerializer(data=data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        log_action(
            action=AuditLog.Action.UPDATE,
            resource="User",
            resource_id=str(user.pk),
            description=f"User {user.full_name} changed their password",
            request=self.request,
        )
        return ApiResponse.success(message="Password changed successfully.")


class ChangeUserPasswordView(APIView):
    permission_classes = (IsAdmin,)

    def put(self, request):

        serializer = ResetUserPasswordSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        log_action(
            action=AuditLog.Action.UPDATE,
            resource="User",
            resource_id=str(request.data['user_id']),
            description=f"User {request.user.full_name} changed the password of user {request.data['user_id']}",
            request=self.request,
        )
        return ApiResponse.success(message="Password changed successfully.")
