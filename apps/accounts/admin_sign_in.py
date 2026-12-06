"""Email-link sign-in for the Django admin. There are no passwords.

``/admin/login/`` replaces the stock username/password form. It asks for an
email address and, for an active staff account, emails a one-time link to
``/admin/sign-in``. The answer is the same whether or not the address is a
staff account, so the form cannot be used to discover administrators.

``/admin/sign-in?code=...`` does not consume the link on GET. Mail scanners
and link previewers fetch URLs on their own, and they would spend a
single-use token before the person clicked it. The page instead shows a
Continue button that POSTs the code (with CSRF), and only that POST opens the
session.

When mail is down, ``manage.py sign_in_link EMAIL`` prints the same link to
the terminal instead (break-glass; needs shell access to a pod).

The links are the same LOGIN invitations the SPA uses. A link proves control
of the mailbox, whichever page it was requested from. The admin page only
adds the requirement that the account is staff.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.contrib import admin
from django.contrib.auth import REDIRECT_FIELD_NAME, get_user_model, login
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from apps.core.enums import InvitationType
from apps.invites.acceptance import accept_login_link
from apps.invites.models import Invitation
from apps.invites.services import create_login_link, send_invitation

from .throttles import SignInLinkIPThrottle, SignInLinkThrottle, throttled

__all__ = ["admin_login", "admin_sign_in"]

logger = logging.getLogger(__name__)

SENT_MESSAGE = (
    "If this address belongs to an administrator, a sign-in link is on its way. "
    "It is valid for 10 minutes and works once."
)
INVALID_LINK = "This sign-in link is invalid, expired or already used. Request a new one."


def _context(request, **extra):
    return {**admin.site.each_context(request), "title": "Sign in", **extra}


def _staff_user(email: str):
    user = (
        get_user_model()
        .all_objects.filter(email__iexact=email, is_active=True, is_staff=True, deleted_at=None)
        .first()
    )
    return user


def _safe_next(request, value: str) -> str:
    if value and url_has_allowed_host_and_scheme(
        value, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return value
    return reverse("admin:index")


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
def admin_login(request):
    """``/admin/login/``: ask for an email address and send a staff sign-in link."""
    next_url = request.POST.get(REDIRECT_FIELD_NAME) or request.GET.get(REDIRECT_FIELD_NAME, "")
    if request.user.is_active and request.user.is_staff:
        return redirect(_safe_next(request, next_url))

    context = _context(
        request, next=next_url, email="", sent=False, error="", sent_message=SENT_MESSAGE
    )
    if request.method == "GET":
        return render(request, "accounts/admin_login.html", context)

    email = (request.POST.get("email") or "").strip().lower()
    context["email"] = email
    if not email:
        context["error"] = "Enter your email address."
        return render(request, "accounts/admin_login.html", context, status=400)

    wait = throttled(request, SignInLinkThrottle, SignInLinkIPThrottle)
    if wait is not None:
        context["error"] = f"Too many sign-in requests. Try again in {wait // 60 + 1} minutes."
        return render(request, "accounts/admin_login.html", context, status=429)

    user = _staff_user(email)
    if user is not None:
        login_link = create_login_link(
            email=user.email, redirect_uri=f"{settings.SITE_URL}{reverse('admin_sign_in')}"
        )
        invitation = Invitation.find_by_token(
            login_link.token, invitation_type=InvitationType.LOGIN
        )
        if not send_invitation(
            invitation,
            subject="Your AGARI admin sign-in link",
            template="magic_link",
            link=login_link.link,
        ):
            logger.error("admin.sign_in.mail_failed user=%s", user.pk)
    else:
        logger.info("admin.sign_in.not_staff")

    context["sent"] = True
    return render(request, "accounts/admin_login.html", context)


@never_cache
@csrf_protect
@sensitive_post_parameters("code")
@require_http_methods(["GET", "POST"])
def admin_sign_in(request):
    """``/admin/sign-in``: GET shows a Continue button; POST spends the link."""
    code = (request.POST.get("code") or request.GET.get("code") or "").strip()
    if request.method == "GET":
        return render(
            request, "accounts/admin_sign_in.html", _context(request, code=code, error="")
        )

    error = ""
    invitation = (
        Invitation.find_by_token(code, invitation_type=InvitationType.LOGIN) if code else None
    )
    owner = getattr(invitation, "user", None)
    if owner is None or not owner.is_staff:
        # Leave a non-staff person's link unspent: it still works in the SPA.
        error = INVALID_LINK
    else:
        user, failure = accept_login_link(code)
        if failure is not None:
            error = INVALID_LINK
        else:
            login(request, user, backend="apps.accounts.backends.EmailBackend")
            logger.info("admin.sign_in.ok user=%s", user.pk)
            return redirect(reverse("admin:index"))

    return render(
        request,
        "accounts/admin_sign_in.html",
        _context(request, code="", error=error),
        status=400,
    )
