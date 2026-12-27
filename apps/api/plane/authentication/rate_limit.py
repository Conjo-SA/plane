# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Python imports
import ipaddress
import os

# Third party imports
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle
from rest_framework import status
from rest_framework.response import Response

# Module imports
from plane.authentication.adapter.error import (
    AuthenticationException,
    AUTHENTICATION_ERROR_CODES,
)


class AuthenticationThrottle(AnonRateThrottle):
    # Rate is configurable per-deployment via the AUTHENTICATION_RATE_LIMIT
    # env var (DRF format: "<num>/<period>" where period is second/minute/hour/day).
    rate = os.environ.get("AUTHENTICATION_RATE_LIMIT", "10/minute")
    scope = "authentication"

    def get_ident(self, request):
        """
        Identify the client by the X-Real-IP header, which the edge proxy
        overwrites with the peer address.

        DRF's default uses the whole X-Forwarded-For, and the edge only appends
        to it: a client that sends a different X-Forwarded-For on each request
        would get a fresh budget every time. Without a valid X-Real-IP (no edge
        in front), fall back to the DRF default.
        """
        try:
            address = ipaddress.ip_address(request.META.get("HTTP_X_REAL_IP", "").strip())
        except ValueError:
            return super().get_ident(request)
        # ::ffff:a.b.c.d is an IPv4 client seen by a dual-stack listener
        address = getattr(address, "ipv4_mapped", None) or address
        if address.version == 6:
            # A single IPv6 client usually owns a whole /64
            return str(ipaddress.ip_network((address, 64), strict=False).network_address)
        return str(address)

    def throttle_failure_view(self, request, *args, **kwargs):
        try:
            raise AuthenticationException(
                error_code=AUTHENTICATION_ERROR_CODES["RATE_LIMIT_EXCEEDED"],
                error_message="RATE_LIMIT_EXCEEDED",
            )
        except AuthenticationException as e:
            return Response(e.get_error_dict(), status=status.HTTP_429_TOO_MANY_REQUESTS)


class SignInThrottle(AuthenticationThrottle):
    """
    Per-IP budget of the sign-in form posts (password and magic code).

    AnonRateThrottle only counts anonymous requests; sign-in counts every
    request. The scope is separate so email-check and timezone calls do not
    spend this budget.
    """

    scope = "authentication_sign_in"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


def authentication_throttle_allows(request):
    """
    Apply SignInThrottle to a plain django.views.View request.

    DRF's throttle_classes only run inside APIView.initial(); the password
    sign-in and the magic sign-in / sign-up endpoints extend
    django.views.View to return HttpResponseRedirect from a form POST flow,
    so they need a manual throttle check. Returns True if the request is allowed through,
    False if it should be rejected with a RATE_LIMIT_EXCEEDED error.
    """
    throttle = SignInThrottle()
    # SimpleRateThrottle.allow_request only reads request.META and
    # request.user, both available on a plain Django HttpRequest.
    return throttle.allow_request(request, None)


class EmailVerificationThrottle(UserRateThrottle):
    """
    Throttle for email verification code generation.
    Limits to 3 requests per hour per user to prevent abuse.
    """

    rate = "3/hour"
    scope = "email_verification"

    def throttle_failure_view(self, request, *args, **kwargs):
        try:
            raise AuthenticationException(
                error_code=AUTHENTICATION_ERROR_CODES["RATE_LIMIT_EXCEEDED"],
                error_message="RATE_LIMIT_EXCEEDED",
            )
        except AuthenticationException as e:
            return Response(e.get_error_dict(), status=status.HTTP_429_TOO_MANY_REQUESTS)
