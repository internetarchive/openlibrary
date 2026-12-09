from unittest.mock import Mock, patch

import pytest
import requests

from openlibrary.core import oauth2_client


def _mock_response(status_code=200, json_body=None, text=""):
    resp = Mock()
    resp.status_code = status_code
    resp.json.return_value = json_body if json_body is not None else {}
    resp.text = text
    return resp


@pytest.fixture(autouse=True)
def _configure(monkeypatch):
    monkeypatch.setattr(oauth2_client, "config_oauth2_token_url", "https://archive.org/services/oauth2/access_token.php")
    monkeypatch.setattr(oauth2_client, "config_oauth2_custodian_s3", {"s3_key": "CUSTODIAN_ACCESS", "s3_secret": "CUSTODIAN_SECRET"})
    monkeypatch.setattr(oauth2_client, "config_http_request_timeout", 10)


def _ok_token_body(**overrides):
    body = {
        "access_token": "atk-123",
        "token_type": "Bearer",
        "expires_in": 3600,
        "refresh_token": "rtk-456",
    }
    body.update(overrides)
    return body


class TestPasswordGrant:
    def test_posts_form_encoded_with_grant_type_and_scope(self):
        with patch("openlibrary.core.oauth2_client.requests.post") as post:
            post.return_value = _mock_response(json_body=_ok_token_body())
            oauth2_client.request_token_password("patron@example.com", "s3cret")

        kwargs = post.call_args.kwargs
        # Body is form-encoded (data=), NOT json=.
        assert "json" not in kwargs or kwargs["json"] is None
        data = kwargs["data"]
        assert data["grant_type"] == "password"
        assert data["username"] == "patron@example.com"
        assert data["password"] == "s3cret"
        assert data["scope"] == "openlibrary"
        assert post.call_args[0][0] == "https://archive.org/services/oauth2/access_token.php"

    def test_returns_parsed_token_response(self):
        with patch("openlibrary.core.oauth2_client.requests.post") as post:
            post.return_value = _mock_response(json_body=_ok_token_body())
            token = oauth2_client.request_token_password("patron@example.com", "s3cret")

        assert token.access_token == "atk-123"
        assert token.token_type == "Bearer"
        assert token.expires_in == 3600
        assert token.refresh_token == "rtk-456"

    def test_custodial_keys_sent_as_low_auth_header(self):
        with patch("openlibrary.core.oauth2_client.requests.post") as post:
            post.return_value = _mock_response(json_body=_ok_token_body())
            oauth2_client.request_token_password("patron@example.com", "s3cret")

        headers = post.call_args.kwargs["headers"]
        assert headers["authorization"] == "LOW CUSTODIAN_ACCESS:CUSTODIAN_SECRET"


class TestRefreshGrant:
    def test_posts_only_refresh_token(self):
        with patch("openlibrary.core.oauth2_client.requests.post") as post:
            post.return_value = _mock_response(json_body=_ok_token_body(refresh_token=None))
            oauth2_client.refresh_access_token("rtk-456")

        data = post.call_args.kwargs["data"]
        # The refresh grant sends only grant_type + refresh_token; scope and
        # subject are carried in the signed token itself.
        assert data == {"grant_type": "refresh_token", "refresh_token": "rtk-456"}

    def test_refresh_sends_no_custodial_header(self):
        with patch("openlibrary.core.oauth2_client.requests.post") as post:
            post.return_value = _mock_response(json_body=_ok_token_body(refresh_token=None))
            oauth2_client.refresh_access_token("rtk-456")

        assert post.call_args.kwargs["headers"] == {}

    def test_refresh_returns_access_token_without_refresh(self):
        with patch("openlibrary.core.oauth2_client.requests.post") as post:
            post.return_value = _mock_response(json_body=_ok_token_body(refresh_token=None))
            token = oauth2_client.refresh_access_token("rtk-456")

        assert token.access_token == "atk-123"
        assert token.refresh_token is None


class TestErrorHandling:
    @pytest.mark.parametrize("error_code", ["invalid_grant", "unsupported_grant_type", "invalid_request"])
    def test_400_raises_typed_error(self, error_code):
        body = {"error": error_code, "error_description": "nope"}
        with patch("openlibrary.core.oauth2_client.requests.post") as post:
            post.return_value = _mock_response(status_code=400, json_body=body)
            with pytest.raises(oauth2_client.OAuth2TokenError) as exc:
                oauth2_client.request_token_password("patron@example.com", "wrong")

        assert exc.value.error == error_code
        assert exc.value.error_description == "nope"

    def test_400_without_json_body_still_raises(self):
        resp = _mock_response(status_code=400, text="gateway error")
        resp.json.side_effect = ValueError("no json")
        with patch("openlibrary.core.oauth2_client.requests.post") as post:
            post.return_value = resp
            with pytest.raises(oauth2_client.OAuth2TokenError):
                oauth2_client.request_token_password("patron@example.com", "wrong")


class TestTokenResponse:
    def test_is_expired_false_when_fresh(self):
        token = oauth2_client.TokenResponse(access_token="a", token_type="Bearer", expires_in=3600, refresh_token="r", obtained_at=1000.0)
        assert token.is_expired(now=1000.0 + 100) is False

    def test_is_expired_true_past_lifetime(self):
        token = oauth2_client.TokenResponse(access_token="a", token_type="Bearer", expires_in=3600, refresh_token="r", obtained_at=1000.0)
        assert token.is_expired(now=1000.0 + 3600 + 1) is True

    def test_is_expired_applies_safety_margin(self):
        # A token within the safety margin of expiry is treated as expired so a
        # loan never fires with a token about to die mid-request.
        token = oauth2_client.TokenResponse(access_token="a", token_type="Bearer", expires_in=3600, refresh_token="r", obtained_at=1000.0)
        assert token.is_expired(now=1000.0 + 3600 - 5) is True


class TestAccessTokenFromRefresh:
    def test_returns_access_token_on_success(self):
        with patch("openlibrary.core.oauth2_client.requests.post") as post:
            post.return_value = _mock_response(json_body=_ok_token_body(refresh_token=None))
            assert oauth2_client.access_token_from_refresh("rtk-456") == "atk-123"

    def test_returns_none_on_token_error_so_caller_falls_back(self):
        body = {"error": "invalid_grant", "error_description": "expired"}
        with patch("openlibrary.core.oauth2_client.requests.post") as post:
            post.return_value = _mock_response(status_code=400, json_body=body)
            # A dead/expired refresh token must not raise into the loan flow; it
            # returns None so the caller falls back to the S3-key path.
            assert oauth2_client.access_token_from_refresh("rtk-456") is None

    def test_returns_none_on_network_timeout(self):
        with patch("openlibrary.core.oauth2_client.requests.post", side_effect=requests.Timeout("slow")):
            assert oauth2_client.access_token_from_refresh("rtk-456") is None

    def test_returns_none_on_5xx(self):
        resp = _mock_response(status_code=502)
        resp.raise_for_status.side_effect = requests.HTTPError("502")
        with patch("openlibrary.core.oauth2_client.requests.post", return_value=resp):
            assert oauth2_client.access_token_from_refresh("rtk-456") is None

    def test_returns_none_on_non_json_200(self):
        resp = _mock_response(status_code=200, text="<html>not json</html>")
        resp.json.side_effect = ValueError("no json")
        with patch("openlibrary.core.oauth2_client.requests.post", return_value=resp):
            assert oauth2_client.access_token_from_refresh("rtk-456") is None

    def test_returns_none_on_200_missing_access_token(self):
        with patch("openlibrary.core.oauth2_client.requests.post") as post:
            post.return_value = _mock_response(status_code=200, json_body={"token_type": "bearer"})
            assert oauth2_client.access_token_from_refresh("rtk-456") is None

    @pytest.mark.parametrize("body", [[], "ok", {"access_token": "a", "expires_in": []}])
    def test_returns_none_on_valid_json_wrong_shape(self, body):
        with patch("openlibrary.core.oauth2_client.requests.post") as post:
            post.return_value = _mock_response(status_code=200, json_body=body)
            assert oauth2_client.access_token_from_refresh("rtk-456") is None

    @pytest.mark.asyncio
    async def test_async_wrapper_returns_access_token(self):
        with patch("openlibrary.core.oauth2_client.requests.post") as post:
            post.return_value = _mock_response(json_body=_ok_token_body(refresh_token=None))
            assert await oauth2_client.access_token_from_refresh_async("rtk-456") == "atk-123"


class TestTimeoutFloor:
    def test_defaults_timeout_when_unconfigured(self, monkeypatch):
        monkeypatch.setattr(oauth2_client, "config_http_request_timeout", None)
        with patch("openlibrary.core.oauth2_client.requests.post") as post:
            post.return_value = _mock_response(json_body=_ok_token_body())
            oauth2_client.request_token_password("patron@example.com", "pw")
        assert post.call_args.kwargs["timeout"] == oauth2_client.DEFAULT_TIMEOUT_SECONDS


class TestOtpRedeemMocked:
    def test_otp_redeem_passes_scope(self):
        # otp_redeem is a mocked/TODO path until jnelson adds backend support;
        # it must still carry scope=openlibrary so the contract is right when it lands.
        with patch("openlibrary.core.oauth2_client.requests.post") as post:
            post.return_value = _mock_response(json_body=_ok_token_body())
            oauth2_client.request_token_otp_redeem(email="patron@example.com", otp_token="otp-xyz")

        data = post.call_args.kwargs["data"]
        assert data["grant_type"] == "otp_redeem"
        assert data["scope"] == "openlibrary"
