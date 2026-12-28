# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest
from django.conf import settings
from django.test import Client
from django.utils.http import urlsafe_base64_encode


@pytest.mark.contract
@pytest.mark.django_db
class TestInvalidAuthInput:
    """Malformed cookies and reset links are refused, never a server error"""

    @pytest.mark.parametrize("prefix", ["/auth", "/auth/spaces"])
    @pytest.mark.parametrize(
        "uidb64",
        [
            urlsafe_base64_encode(b"not-a-uuid"),
            urlsafe_base64_encode(b"a\x00b"),
            urlsafe_base64_encode(b"\xff\xfe"),
            urlsafe_base64_encode(b"00000000-0000-4000-8000-000000000000"),
            "a",
        ],
    )
    def test_reset_password_with_invalid_id(self, prefix, uidb64):
        client = Client(raise_request_exception=False)
        response = client.post(f"{prefix}/reset-password/{uidb64}/token/", {"password": "x"})
        assert response.status_code == 302
        assert "INVALID_PASSWORD_TOKEN" in response.url

    @pytest.mark.parametrize(
        "key", ['"abcdefgh\\000ijk"', "abcdefgh'ijk", '"\\351\\351\\351\\351\\351\\351\\351\\351\\351"']
    )
    @pytest.mark.parametrize(
        "cookie, path",
        [
            (settings.SESSION_COOKIE_NAME, "/api/users/me/"),
            (settings.ADMIN_SESSION_COOKIE_NAME, "/api/instances/admins/me/"),
        ],
    )
    def test_invalid_session_cookie_is_anonymous(self, cookie, path, key):
        client = Client(raise_request_exception=False)
        # Raw header: octal escapes in a quoted cookie are decoded by the server
        response = client.get(path, HTTP_COOKIE=f"{cookie}={key}")
        assert response.status_code in (401, 403)
