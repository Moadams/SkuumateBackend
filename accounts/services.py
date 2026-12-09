
import uuid
from dataclasses import dataclass

from django.conf import settings
from django.db.utils import IntegrityError
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from .models import User


class AccountService:
    def create_account(self, user_data, school):
        if user_data.get("email") is None and user_data.get("phone") is None:
            raise ValueError("Provide either email or phone.")

        try:
            user = User.objects.create_user(
                email=user_data.get("email", self.generate_email(user_data.get("first_name"), user_data.get("last_name"))),
                phone=user_data.get("phone") or "",
                first_name=user_data.get("first_name"),
                last_name=user_data.get("last_name"),
                role=user_data.get("role", User.Role.STAFF),
                must_change_password=user_data.get("must_change_password", True),
                school=school,
            )
            return user
        except IntegrityError as e:
            message = "A user with this email already exists." if "email" in str(e).lower() else f"Failed to create user: {str(e)}"
            raise ValueError(message)

            return user
        except Exception as e:
            raise ValueError(f"Failed to create user: {str(e)}")

    def generate_email(self, first_name, last_name):
        generated_email = f"{first_name.lower()[0]}.{last_name.lower()}@skuumate.com"
        return generated_email


@dataclass(frozen=True)
class ImpersonationSession:
    target: User
    access: AccessToken
    refresh: RefreshToken
    session_id: uuid.UUID


class ImpersonationService:
    """Platform superadmin impersonation of a school account.

    Tokens carry ``impersonated_by`` (the superadmin's id) and
    ``impersonation_session`` (a correlation id) so the session can be ended
    and audited without changing the target account. The target's
    ``last_login`` is deliberately not touched: nothing about the account's
    own state should reveal that someone else used it.
    """

    @classmethod
    def start(cls, *, actor, user_id) -> ImpersonationSession:
        target = (
            User.objects.select_related("school")
            .filter(
                pk=user_id,
                school__isnull=False,
                is_active=True,
                deleted_at__isnull=True,
            )
            .first()
        )
        if target is None:
            raise User.DoesNotExist
        if target.is_superuser or target.role == User.Role.SUPERADMIN:
            raise ValueError("Platform accounts cannot be impersonated.")

        session_id = uuid.uuid4()
        refresh = RefreshToken.for_user(target)
        refresh["impersonated_by"] = str(actor.pk)
        refresh["impersonation_session"] = str(session_id)
        # These tokens are a support tool, not a second login: cap them well
        # below the regular 7-day refresh / 8-hour access lifetimes.
        refresh.set_exp(lifetime=settings.IMPERSONATION_REFRESH_TOKEN_LIFETIME)
        access = refresh.access_token
        access.set_exp(lifetime=settings.IMPERSONATION_ACCESS_TOKEN_LIFETIME)

        return ImpersonationSession(
            target=target,
            access=access,
            refresh=refresh,
            session_id=session_id,
        )

    @classmethod
    def end(cls, *, refresh_token, caller, claimed_actor_id=None):
        """Blacklist an impersonation refresh token.

        Raises ``TokenError`` when the token is invalid/expired/already
        blacklisted and ``ValueError`` when it is not a session the caller may
        end. Returns ``(token, actor, target)``.
        """
        from core.permissions import is_platform_superadmin

        token = RefreshToken(refresh_token)
        if token.get("token_type") != "refresh":
            raise ValueError("This token does not belong to an impersonation session.")
        actor_id = token.get("impersonated_by")
        if not actor_id:
            raise ValueError("This token does not belong to an impersonation session.")

        target = User.objects.select_related("school").filter(
            pk=token.get("user_id")
        ).first()
        if target is None:
            raise ValueError("The impersonated account no longer exists.")

        is_actor = str(caller.pk) == str(actor_id)
        is_target = str(caller.pk) == str(target.pk)

        if claimed_actor_id is not None:
            # Caller is still using the impersonated access token.
            if str(claimed_actor_id) != str(actor_id):
                raise ValueError(
                    "You cannot end another administrator's impersonation session."
                )
            if not (is_target or is_actor):
                raise ValueError("You cannot end this impersonation session.")
        else:
            # Caller has already restored the superadmin session.
            if not (is_actor and is_platform_superadmin(caller)):
                raise ValueError("You cannot end this impersonation session.")

        actor = User.objects.filter(pk=actor_id).first()
        token.blacklist()
        return token, actor, target
