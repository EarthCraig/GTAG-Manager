"""OAuth installed-app flow and token cache for the GTM API.

Loads client credentials from a `client_secrets.json` or environment variables
populated by `.env`, runs the loopback OAuth flow, and persists user tokens
in an OS-appropriate user-private location. Caches the user's email and
granted scopes alongside so `whoami` doesn't burn a quota token.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import dotenv
from google.auth.transport.requests import Request
from google.oauth2 import id_token as google_id_token
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from gtm_agent.logging import get_logger

dotenv.load_dotenv()

log = get_logger(__name__)

# `openid` + `userinfo.email` let `whoami` decode the user's email from the
# ID token locally without a userinfo API call (saves a quota token per run).
SCOPES = [
    "https://www.googleapis.com/auth/tagmanager.readonly",
    "https://www.googleapis.com/auth/tagmanager.edit.containers",
    "https://www.googleapis.com/auth/tagmanager.publish",
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
]

_REVOKE_URL = "https://oauth2.googleapis.com/revoke"


class AuthConfigError(Exception):
    """Raised when OAuth client config cannot be loaded from any source."""


class TokenNotFoundError(Exception):
    """Raised when an operation requires a cached token but none exists."""


def token_path() -> Path:
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home()
        return root / "gtm-agent" / "token.json"
    return Path.home() / ".gtm-agent" / "token.json"


def _claims_path() -> Path:
    return token_path().parent / "claims.json"


class GoogleAuth:
    def __init__(self, client_secrets_path: Path | None = None) -> None:
        self._client_id, self._client_secret = self._load_client_config(client_secrets_path)

    @staticmethod
    def _load_client_config(
        client_secrets_path: Path | None,
    ) -> tuple[str, str]:
        if client_secrets_path is not None:
            try:
                data = json.loads(Path(client_secrets_path).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise AuthConfigError(
                    f"Could not read client secrets from {client_secrets_path}: {exc}. "
                    "See .env.example and step 4 of the README."
                ) from exc
            installed = data.get("installed") or data.get("web") or {}
            cid = installed.get("client_id")
            csec = installed.get("client_secret")
            if not cid or not csec:
                raise AuthConfigError(
                    f"client_secrets file at {client_secrets_path} is missing "
                    "client_id/client_secret. See .env.example and step 4 of the README."
                )
            return cid, csec

        cid = os.environ.get("GOOGLE_OAUTH_CLIENT_ID")
        csec = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET")
        if not cid or not csec:
            raise AuthConfigError(
                "OAuth client config not found. Set GOOGLE_OAUTH_CLIENT_ID and "
                "GOOGLE_OAUTH_CLIENT_SECRET in your environment or pass "
                "--client-secrets PATH. See .env.example and step 4 of the README."
            )
        return cid, csec

    def _client_config_dict(self) -> dict[str, Any]:
        return {
            "installed": {
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": ["http://localhost"],
            }
        }

    def login(self, *, force: bool = False, no_browser: bool = False) -> Credentials:
        if not force:
            existing = self.load_credentials()
            if existing is not None and existing.valid:
                log.debug("login_skipped_existing_creds_valid")
                return existing

        flow = InstalledAppFlow.from_client_config(self._client_config_dict(), SCOPES)

        if no_browser:
            run_console = getattr(flow, "run_console", None)
            if callable(run_console):
                creds = run_console()
            else:
                # run_console was removed in newer google-auth-oauthlib. The
                # local server still works in WSL when the user has a
                # browser-on-host that can hit localhost via WSL's portproxy;
                # the URL is printed to stderr for manual paste if needed.
                log.info(
                    "run_console_unavailable_using_local_server",
                    extra={"open_browser": False},
                )
                creds = flow.run_local_server(open_browser=False, port=0)
        else:
            creds = flow.run_local_server(port=0, open_browser=True)

        self._save_token(creds)
        return creds

    def _save_token(self, creds: Credentials) -> None:
        path = token_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(creds.to_json(), encoding="utf-8")

        if sys.platform.startswith("win"):
            log.info(
                "token_saved_windows",
                extra={
                    "path": str(path),
                    "note": (
                        "Token stored under %LOCALAPPDATA%\\gtm-agent\\; protected "
                        "by the user-profile NTFS ACL (same exposure as SSH keys "
                        "in your profile)."
                    ),
                },
            )
        else:
            os.chmod(path, 0o600)

        self._cache_claims(creds)

    def _cache_claims(self, creds: Credentials) -> None:
        email: str | None = None
        raw_id_token = getattr(creds, "id_token", None)
        if raw_id_token:
            try:
                claims = google_id_token.verify_oauth2_token(
                    raw_id_token, Request(), self._client_id
                )
                email = claims.get("email")
            except Exception as exc:
                log.warning("id_token_verify_failed", extra={"error": str(exc)})

        if email is None:
            return

        scopes = list(getattr(creds, "scopes", None) or SCOPES)
        claims_path = _claims_path()
        claims_path.parent.mkdir(parents=True, exist_ok=True)
        claims_path.write_text(
            json.dumps({"email": email, "scopes": scopes}),
            encoding="utf-8",
        )
        if not sys.platform.startswith("win"):
            os.chmod(claims_path, 0o600)

    def load_credentials(self) -> Credentials | None:
        path = token_path()
        if not path.exists():
            return None
        try:
            creds = Credentials.from_authorized_user_file(str(path), SCOPES)
        except (OSError, ValueError) as exc:
            log.warning("token_load_failed", extra={"error": str(exc)})
            return None

        if creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception as exc:
                log.warning("token_refresh_failed", extra={"error": str(exc)})
                return None
            try:
                self._save_token(creds)
            except OSError as exc:
                log.warning("token_resave_failed", extra={"error": str(exc)})

        return creds

    def revoke(self) -> None:
        path = token_path()
        if path.exists():
            try:
                creds = Credentials.from_authorized_user_file(str(path), SCOPES)
            except (OSError, ValueError) as exc:
                log.warning("revoke_token_load_failed", extra={"error": str(exc)})
                creds = None

            if creds is not None and creds.token:
                try:
                    import urllib.parse
                    import urllib.request

                    body = urllib.parse.urlencode({"token": creds.token}).encode("ascii")
                    req = urllib.request.Request(
                        _REVOKE_URL,
                        data=body,
                        headers={"Content-Type": "application/x-www-form-urlencoded"},
                    )
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        resp.read()
                except Exception as exc:
                    log.warning("revoke_endpoint_call_failed", extra={"error": str(exc)})

            try:
                path.unlink()
            except OSError as exc:
                log.warning("revoke_token_unlink_failed", extra={"error": str(exc)})

        claims_path = _claims_path()
        if claims_path.exists():
            try:
                claims_path.unlink()
            except OSError as exc:
                log.warning("revoke_claims_unlink_failed", extra={"error": str(exc)})

    def get_cached_claims(self) -> dict | None:
        path = _claims_path()
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log.warning("claims_load_failed", extra={"error": str(exc)})
            return None
