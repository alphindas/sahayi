"""Store (or remove) the GitHub token:  python -m backend.briefing.github_login [--forget]

Asks for the token without showing it, checks it once, and accepts it only if it is a classic
token with exactly the "notifications" scope. It goes into Windows Credential Manager.
"""

import argparse
import getpass

from backend.briefing import github

SCOPE = "notifications"


def scopes_of(response):
    return {part.strip() for part in response.headers.get("x-oauth-scopes", "").split(",") if part.strip()}


def store(token):
    """Returns the sentence to print. Raises GitHubError; nothing is stored then."""
    response = github.request(token)
    scopes = scopes_of(response)
    if scopes != {SCOPE}:
        has = ", ".join(sorted(scopes)) or "no classic scopes (is it a fine-grained token?)"
        raise github.GitHubError(f"This token has: {has}. Sahayi only accepts a classic token with just "
                                 f"'{SCOPE}'. Make a new one and delete this one on GitHub.")
    github.save_token(token)
    ends = github.expiry_date(response)
    return ("Stored in Windows Credential Manager (DAS / github_token)."
            + (f" The token ends on {ends:%d %B %Y}." if ends else " The token has no end date."))


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--forget", action="store_true", help="remove the stored token")
    if parser.parse_args(argv).forget:
        github.forget_token()
        print("[DAS] The GitHub token was removed from this PC. Also delete it on github.com.")
        return
    token = getpass.getpass("Paste the GitHub token (it is not shown), then Enter: ").strip()
    if not token:
        raise SystemExit("[DAS] Nothing was entered.")
    try:
        print("[DAS] " + store(token))
    except github.GitHubError as e:
        raise SystemExit(f"[DAS] Not stored. {e}")


if __name__ == "__main__":
    main()
