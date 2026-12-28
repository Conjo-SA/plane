# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import os
from unittest.mock import Mock, patch
import pytest
from plane.settings.storage import S3Storage, signing_credentials


@pytest.mark.unit
class TestS3StorageSignedURLExpiration:
    """Test the configurable signed URL expiration in S3Storage"""

    @patch.dict(os.environ, {}, clear=True)
    @patch("plane.settings.storage.boto3")
    def test_default_expiration_without_env_variable(self, mock_boto3):
        """Test that default expiration is 3600 seconds when env variable is not set"""
        # Mock the boto3 client
        mock_boto3.client.return_value = Mock()

        # Create S3Storage instance without SIGNED_URL_EXPIRATION env variable
        storage = S3Storage()

        # Assert default expiration is 3600
        assert storage.signed_url_expiration == 3600

    @patch.dict(os.environ, {"SIGNED_URL_EXPIRATION": "30"}, clear=True)
    @patch("plane.settings.storage.boto3")
    def test_custom_expiration_with_env_variable(self, mock_boto3):
        """Test that expiration is read from SIGNED_URL_EXPIRATION env variable"""
        # Mock the boto3 client
        mock_boto3.client.return_value = Mock()

        # Create S3Storage instance with SIGNED_URL_EXPIRATION=30
        storage = S3Storage()

        # Assert expiration is 30
        assert storage.signed_url_expiration == 30

    @patch.dict(os.environ, {"SIGNED_URL_EXPIRATION": "300"}, clear=True)
    @patch("plane.settings.storage.boto3")
    def test_custom_expiration_multiple_values(self, mock_boto3):
        """Test that expiration works with different custom values"""
        # Mock the boto3 client
        mock_boto3.client.return_value = Mock()

        # Create S3Storage instance with SIGNED_URL_EXPIRATION=300
        storage = S3Storage()

        # Assert expiration is 300
        assert storage.signed_url_expiration == 300

    @patch.dict(
        os.environ,
        {
            "AWS_ACCESS_KEY_ID": "test-key",
            "AWS_SECRET_ACCESS_KEY": "test-secret",
            "AWS_S3_BUCKET_NAME": "test-bucket",
            "AWS_REGION": "us-east-1",
        },
        clear=True,
    )
    @patch("plane.settings.storage.boto3")
    def test_generate_presigned_post_uses_default_expiration(self, mock_boto3):
        """Test that generate_presigned_post uses the configured default expiration"""
        # Mock the boto3 client and its response
        mock_s3_client = Mock()
        mock_s3_client.generate_presigned_post.return_value = {
            "url": "https://test-url.com",
            "fields": {},
        }
        mock_boto3.client.return_value = mock_s3_client

        # Create S3Storage instance
        storage = S3Storage()

        # Call generate_presigned_post without explicit expiration
        storage.generate_presigned_post("test-object", "image/png", 1024)

        # Assert that the boto3 method was called with the default expiration (3600)
        mock_s3_client.generate_presigned_post.assert_called_once()
        call_kwargs = mock_s3_client.generate_presigned_post.call_args[1]
        assert call_kwargs["ExpiresIn"] == 3600

    @patch.dict(
        os.environ,
        {
            "AWS_ACCESS_KEY_ID": "test-key",
            "AWS_SECRET_ACCESS_KEY": "test-secret",
            "AWS_S3_BUCKET_NAME": "test-bucket",
            "AWS_REGION": "us-east-1",
            "SIGNED_URL_EXPIRATION": "60",
        },
        clear=True,
    )
    @patch("plane.settings.storage.boto3")
    def test_generate_presigned_post_uses_custom_expiration(self, mock_boto3):
        """Test that generate_presigned_post uses custom expiration from env variable"""
        # Mock the boto3 client and its response
        mock_s3_client = Mock()
        mock_s3_client.generate_presigned_post.return_value = {
            "url": "https://test-url.com",
            "fields": {},
        }
        mock_boto3.client.return_value = mock_s3_client

        # Create S3Storage instance with SIGNED_URL_EXPIRATION=60
        storage = S3Storage()

        # Call generate_presigned_post without explicit expiration
        storage.generate_presigned_post("test-object", "image/png", 1024)

        # Assert that the boto3 method was called with custom expiration (60)
        mock_s3_client.generate_presigned_post.assert_called_once()
        call_kwargs = mock_s3_client.generate_presigned_post.call_args[1]
        assert call_kwargs["ExpiresIn"] == 60

    @patch.dict(
        os.environ,
        {
            "AWS_ACCESS_KEY_ID": "test-key",
            "AWS_SECRET_ACCESS_KEY": "test-secret",
            "AWS_S3_BUCKET_NAME": "test-bucket",
            "AWS_REGION": "us-east-1",
        },
        clear=True,
    )
    @patch("plane.settings.storage.boto3")
    def test_generate_presigned_url_uses_default_expiration(self, mock_boto3):
        """Test that generate_presigned_url uses the configured default expiration"""
        # Mock the boto3 client and its response
        mock_s3_client = Mock()
        mock_s3_client.generate_presigned_url.return_value = "https://test-url.com"
        mock_boto3.client.return_value = mock_s3_client

        # Create S3Storage instance
        storage = S3Storage()

        # Call generate_presigned_url without explicit expiration
        storage.generate_presigned_url("test-object")

        # Assert that the boto3 method was called with the default expiration (3600)
        mock_s3_client.generate_presigned_url.assert_called_once()
        call_kwargs = mock_s3_client.generate_presigned_url.call_args[1]
        assert call_kwargs["ExpiresIn"] == 3600

    @patch.dict(
        os.environ,
        {
            "AWS_ACCESS_KEY_ID": "test-key",
            "AWS_SECRET_ACCESS_KEY": "test-secret",
            "AWS_S3_BUCKET_NAME": "test-bucket",
            "AWS_REGION": "us-east-1",
            "SIGNED_URL_EXPIRATION": "30",
        },
        clear=True,
    )
    @patch("plane.settings.storage.boto3")
    def test_generate_presigned_url_uses_custom_expiration(self, mock_boto3):
        """Test that generate_presigned_url uses custom expiration from env variable"""
        # Mock the boto3 client and its response
        mock_s3_client = Mock()
        mock_s3_client.generate_presigned_url.return_value = "https://test-url.com"
        mock_boto3.client.return_value = mock_s3_client

        # Create S3Storage instance with SIGNED_URL_EXPIRATION=30
        storage = S3Storage()

        # Call generate_presigned_url without explicit expiration
        storage.generate_presigned_url("test-object")

        # Assert that the boto3 method was called with custom expiration (30)
        mock_s3_client.generate_presigned_url.assert_called_once()
        call_kwargs = mock_s3_client.generate_presigned_url.call_args[1]
        assert call_kwargs["ExpiresIn"] == 30

    @patch.dict(
        os.environ,
        {
            "AWS_ACCESS_KEY_ID": "test-key",
            "AWS_SECRET_ACCESS_KEY": "test-secret",
            "AWS_S3_BUCKET_NAME": "test-bucket",
            "AWS_REGION": "us-east-1",
            "SIGNED_URL_EXPIRATION": "30",
        },
        clear=True,
    )
    @patch("plane.settings.storage.boto3")
    def test_explicit_expiration_overrides_default(self, mock_boto3):
        """Test that explicit expiration parameter overrides the default"""
        # Mock the boto3 client and its response
        mock_s3_client = Mock()
        mock_s3_client.generate_presigned_url.return_value = "https://test-url.com"
        mock_boto3.client.return_value = mock_s3_client

        # Create S3Storage instance with SIGNED_URL_EXPIRATION=30
        storage = S3Storage()

        # Call generate_presigned_url with explicit expiration=120
        storage.generate_presigned_url("test-object", expiration=120)

        # Assert that the boto3 method was called with explicit expiration (120)
        mock_s3_client.generate_presigned_url.assert_called_once()
        call_kwargs = mock_s3_client.generate_presigned_url.call_args[1]
        assert call_kwargs["ExpiresIn"] == 120


MINIO_ENV = {
    "AWS_ACCESS_KEY_ID": "test-key",
    "AWS_SECRET_ACCESS_KEY": "test-secret",
    "AWS_S3_BUCKET_NAME": "uploads",
    "AWS_S3_ENDPOINT_URL": "http://plane-minio:9000",
    "USE_MINIO": "1",
    "MINIO_ENDPOINT_SSL": "1",
}


@pytest.mark.unit
class TestS3StorageMinioEndpoints:
    """With MinIO, only browser URLs are signed for the public host; server calls go straight to MinIO"""

    def _storage(self, mock_boto3):
        clients = {}

        def make_client(*args, **kwargs):
            client = Mock()
            client.generate_presigned_post.return_value = {"url": "u", "fields": {}}
            clients[kwargs["endpoint_url"]] = client
            return client

        mock_boto3.client.side_effect = make_client
        request = Mock()
        request.get_host.return_value = "tasks.example.com"
        return S3Storage(request=request), clients

    @patch.dict(os.environ, MINIO_ENV, clear=True)
    @patch("plane.settings.storage.boto3")
    def test_presigned_urls_use_public_host(self, mock_boto3):
        storage, clients = self._storage(mock_boto3)

        storage.generate_presigned_post("ws/key", "image/png", 1024)
        storage.generate_presigned_url("ws/key")

        public = clients["https://tasks.example.com"]
        public.generate_presigned_post.assert_called_once()
        public.generate_presigned_url.assert_called_once()
        internal = clients["http://plane-minio:9000"]
        internal.generate_presigned_post.assert_not_called()
        internal.generate_presigned_url.assert_not_called()

    @patch.dict(os.environ, MINIO_ENV, clear=True)
    @patch("plane.settings.storage.boto3")
    def test_server_calls_use_internal_endpoint(self, mock_boto3):
        storage, clients = self._storage(mock_boto3)

        storage.copy_object("ws/a", "ws/b")
        storage.upload_file(Mock(), "avatar.png", "image/png")
        storage.get_object_metadata("avatar.png")
        storage.delete_files(["avatar.png"])

        internal = clients["http://plane-minio:9000"]
        internal.copy_object.assert_called_once()
        internal.upload_fileobj.assert_called_once()
        internal.head_object.assert_called_once()
        internal.delete_objects.assert_called_once()
        public = clients["https://tasks.example.com"]
        for method in ("copy_object", "upload_fileobj", "head_object", "delete_objects"):
            getattr(public, method).assert_not_called()

    @patch.dict(
        os.environ,
        {**MINIO_ENV, "AWS_SIGNING_ACCESS_KEY_ID": "signer", "AWS_SIGNING_SECRET_ACCESS_KEY": "signer-secret"},
        clear=True,
    )
    @patch("plane.settings.storage.boto3")
    def test_browser_urls_are_signed_with_the_signing_key(self, mock_boto3):
        self._storage(mock_boto3)

        keys = {
            call.kwargs["endpoint_url"]: (call.kwargs["aws_access_key_id"], call.kwargs["aws_secret_access_key"])
            for call in mock_boto3.client.call_args_list
        }
        assert keys["https://tasks.example.com"] == ("signer", "signer-secret")
        assert keys["http://plane-minio:9000"] == ("test-key", "test-secret")

    @patch.dict(os.environ, {**MINIO_ENV, "AWS_SIGNING_ACCESS_KEY_ID": "signer"}, clear=True)
    @patch("plane.settings.storage.boto3")
    def test_incomplete_signing_key_is_ignored(self, mock_boto3):
        self._storage(mock_boto3)

        keys = {call.kwargs["aws_access_key_id"] for call in mock_boto3.client.call_args_list}
        assert keys == {"test-key"}

    def test_incomplete_signing_key_is_logged(self):
        with (
            patch.dict(os.environ, {"AWS_SIGNING_ACCESS_KEY_ID": "signer"}, clear=True),
            patch("plane.settings.storage.logger") as mock_logger,
        ):
            assert signing_credentials("a", "b") == ("a", "b")
        mock_logger.warning.assert_called_once()

    @patch.dict(
        os.environ,
        {**MINIO_ENV, "AWS_SIGNING_ACCESS_KEY_ID": "signer", "AWS_SIGNING_SECRET_ACCESS_KEY": "signer-secret"},
        clear=True,
    )
    def test_urls_without_request_are_signed_with_the_signing_key(self):
        url = S3Storage().generate_presigned_url("ws/key")
        assert "X-Amz-Credential=signer%2F" in url


@pytest.mark.unit
class TestS3StorageServedContentType:
    """The browser gets a safe type or a generic download"""

    @staticmethod
    def _params(**kwargs):
        with patch.dict(os.environ, MINIO_ENV, clear=True), patch("plane.settings.storage.boto3") as mock_boto3:
            S3Storage().generate_presigned_url("ws/key", filename="arquivo", **kwargs)
            return mock_boto3.client.return_value.generate_presigned_url.call_args[1]["Params"]

    @pytest.mark.parametrize("content_type", ["image/png", "IMAGE/PNG; charset=x", "application/pdf", "video/mp4"])
    def test_safe_type_is_served_inline_with_that_type(self, content_type):
        params = self._params(disposition="inline", content_type=content_type)
        assert params["ResponseContentDisposition"].startswith("inline;")
        assert params["ResponseContentType"] == content_type.split(";")[0].lower()

    @pytest.mark.parametrize(
        "content_type",
        ["text/html", "image/svg+xml", "text/xml", "text/javascript", "application/json", "", None, 1, ["image/png"]],
    )
    def test_other_types_are_downloaded_as_generic_binary(self, content_type):
        params = self._params(disposition="inline", content_type=content_type)
        assert params["ResponseContentDisposition"].startswith("attachment;")
        assert params["ResponseContentType"] == "application/octet-stream"

    def test_download_keeps_a_safe_type(self):
        params = self._params(disposition="attachment", content_type="image/png")
        assert params["ResponseContentDisposition"].startswith("attachment;")
        assert params["ResponseContentType"] == "image/png"

    def test_default_is_a_download(self):
        params = self._params()
        assert params["ResponseContentDisposition"].startswith("attachment;")
        assert params["ResponseContentType"] == "application/octet-stream"
