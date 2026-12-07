"""Google login for Gmail and Calendar.

One-time login (opens your browser):   python -m backend.tools.google_auth

What is stored where:
- secrets/google_client.json   the app's id (downloaded from Google Cloud). Gitignored.
- Windows Credential Manager   the refresh token, under the name "DAS" / "google". It is
                               encrypted with your Windows login. It is a full-access key to your
                               mailbox, so it is never written to a file or a log.
Short-lived access tokens live only in memory.
The Google app is in "Testing" mode (decision D1), so the refresh token ends after 7 days:
run the login again about once a week.

Nothing here ever prints an email address or any mail text.
"""

import json
import threading
from datetime import date

import keyring
import keyring.errors
from google.auth.exceptions import GoogleAuthError, RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from backend import config
from backend.tools.base import ToolError

# D2: read mail and send mail only. No delete, no archive, no drafts. Calendar: events only.
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.events",
]
TOKEN_URI = "https://oauth2.googleapis.com/token"
KEYRING_SERVICE = "DAS"
KEYRING_NAME = "google"
LOGIN_HINT = "run:  python -m backend.tools.google_auth"
LOGIN_HINT_SHORT = "python -m backend.tools.google_auth"

_lock = threading.Lock()
_credentials = None          # cached for this run


class GoogleLoginExpired(ToolError):
    """The Google login is missing, expired, revoked or lacks a permission: only a new login
    helps. (A network problem is a plain ToolError.) The briefing says "please re-login"."""


def _client_info():
    """(client_id, client_secret) from secrets/google_client.json."""
    try:
        data = json.loads(config.GOOGLE_CLIENT_FILE.read_text(encoding="utf-8"))
        info = data.get("installed") or data["web"]
        return info["client_id"], info["client_secret"]
    except (OSError, ValueError, KeyError, TypeError):
        raise ToolError("Google is not set up: secrets/google_client.json is missing or not a "
                        "Desktop app client file.") from None


def _read_stored():
    """The stored login as {"refresh_token":..., "scopes":[...]}, or None."""
    try:
        raw = keyring.get_password(KEYRING_SERVICE, KEYRING_NAME)
        return json.loads(raw) if raw else None
    except (keyring.errors.KeyringError, ValueError):
        return None


def _save_stored(refresh_token, scopes):
    # saved_at: the day of the login, to warn before the 7-day Testing-mode limit (decision D1)
    keyring.set_password(KEYRING_SERVICE, KEYRING_NAME, json.dumps(
        {"refresh_token": refresh_token, "scopes": sorted(scopes), "saved_at": date.today().isoformat()}))


def is_connected():
    """Is a Google login stored on this PC? (Not asked of Google: it may still have ended.)"""
    return bool((_read_stored() or {}).get("refresh_token"))


WARN_FROM_DAY = 6        # Testing mode ends the login after 7 days: warn from day 6


def login_age_days(today=None):
    """Days since the last login, or None if there is no login (or an old one with no date)."""
    stored = _read_stored()
    try:
        saved = date.fromisoformat(stored["saved_at"])
    except (TypeError, KeyError, ValueError):
        return None
    return ((today or date.today()) - saved).days


def login_notice(today=None):
    """A sentence for the console and the UI when the login is close to ending, else None.
    Never raises: a warning must not stop DAS from starting."""
    try:
        age = login_age_days(today)
    except Exception:
        return None
    if age is None or age < WARN_FROM_DAY:
        return None
    if age >= 7:
        return f"Your Google login is {age} days old and has probably ended. Run: {LOGIN_HINT_SHORT}"
    return f"Your Google login ends in about {7 - age} day. Run: {LOGIN_HINT_SHORT}"


def forget_login():
    """Delete the stored login (the one-time login can then be run again)."""
    forget_cache()
    try:
        keyring.delete_password(KEYRING_SERVICE, KEYRING_NAME)
    except keyring.errors.PasswordDeleteError:
        pass


def get_credentials():
    """Valid Google credentials, refreshed if needed. Raises ToolError (a message the model
    can read out) if the login is missing, expired or revoked."""
    global _credentials
    with _lock:
        if _credentials is not None and _credentials.valid:
            return _credentials
        stored = _read_stored()
        if not stored or not stored.get("refresh_token"):
            raise GoogleLoginExpired(f"Gmail and Calendar are not connected yet. The user must {LOGIN_HINT}")
        missing = [s for s in SCOPES if s not in stored.get("scopes", [])]
        if missing:
            raise GoogleLoginExpired(f"The Google login is missing permissions. The user must {LOGIN_HINT}")
        client_id, client_secret = _client_info()
        creds = Credentials(token=None, refresh_token=stored["refresh_token"], token_uri=TOKEN_URI,
                            client_id=client_id, client_secret=client_secret, scopes=SCOPES)
        try:
            creds.refresh(Request())
        except RefreshError:
            # The app is in "Testing" mode (decision D1), so Google ends the login after 7 days.
            raise GoogleLoginExpired("The Google login expired (in Testing mode it lasts 7 days) or was "
                            f"revoked. The user must {LOGIN_HINT}") from None
        except (GoogleAuthError, OSError):
            raise ToolError("Could not reach Google to sign in.") from None
        _credentials = creds
        return creds


def gmail_service():
    # A new service object per call: the Google client is not safe to share between threads.
    return build("gmail", "v1", credentials=get_credentials(), cache_discovery=False)


def calendar_service():
    return build("calendar", "v3", credentials=get_credentials(), cache_discovery=False)


def login():
    """The one-time browser login. Run by hand, never by the voice loop."""
    client_id, client_secret = _client_info()
    flow = InstalledAppFlow.from_client_config(
        {"installed": {"client_id": client_id, "client_secret": client_secret,
                       "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                       "token_uri": TOKEN_URI, "redirect_uris": ["http://localhost"]}},
        scopes=SCOPES)
    # prompt="consent" + offline: make sure Google gives us a refresh token.
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent",
                                  authorization_prompt_message="Opening your browser to sign in to Google...",
                                  success_message="Sahayi is connected. You can close this tab.")
    if not creds.refresh_token:
        raise SystemExit("[DAS] Google did not give a refresh token. Remove DAS at "
                         "myaccount.google.com/permissions and try again.")
    granted = set(creds.granted_scopes or creds.scopes or [])
    missing = [s for s in SCOPES if s not in granted]
    if missing:
        raise SystemExit("[DAS] You did not tick every permission box. Run the login again and "
                         "allow all of them.")
    _save_stored(creds.refresh_token, granted)
    forget_cache()
    print("[DAS] Connected. The login is stored in Windows Credential Manager (name: DAS / google).")


def forget_cache():
    global _credentials
    _credentials = None


if __name__ == "__main__":
    try:
        login()
    except ToolError as e:
        raise SystemExit(f"[DAS] {e}")
