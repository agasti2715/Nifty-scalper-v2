# ═══════════════════════════════════════════════════════════════
#  core/auth.py  –  Fyers OAuth2 login
# ═══════════════════════════════════════════════════════════════

import os
import webbrowser
from urllib.parse import urlparse, parse_qs

from fyers_apiv3 import fyersModel
from config.settings import (
    FYERS_APP_ID, FYERS_SECRET_KEY,
    FYERS_REDIRECT_URI, ACCESS_TOKEN_FILE,
)


def _save_token(t):
    os.makedirs(os.path.dirname(ACCESS_TOKEN_FILE), exist_ok=True)
    with open(ACCESS_TOKEN_FILE, "w") as f: f.write(t)

def _load_token():
    if os.path.exists(ACCESS_TOKEN_FILE):
        t = open(ACCESS_TOKEN_FILE).read().strip()
        return t if len(t) > 20 else None
    return None

def generate_access_token() -> str:
    session = fyersModel.SessionModel(
        client_id=FYERS_APP_ID, secret_key=FYERS_SECRET_KEY,
        redirect_uri=FYERS_REDIRECT_URI,
        response_type="code", grant_type="authorization_code",
    )
    url = session.generate_authcode()
    print(f"\nOpen this URL to login:\n  {url}\n")
    webbrowser.open(url, new=1)
    redirect = input("Paste the redirect URL after login:\n> ").strip()
    params   = parse_qs(urlparse(redirect).query)
    code     = params.get("auth_code", [None])[0]
    if not code:
        raise ValueError("No auth_code in URL.")
    session.set_token(code)
    resp  = session.generate_token()
    token = resp.get("access_token")
    if not token:
        raise RuntimeError(f"Token error: {resp}")
    _save_token(token)
    print("✅  Token saved.\n")
    return token

def get_fyers_client(force=False):
    token = None if force else _load_token()
    if not token:
        token = generate_access_token()
    client = fyersModel.FyersModel(
        client_id=FYERS_APP_ID, token=token,
        log_path="logs/fyers.log", is_async=False,
    )
    profile = client.get_profile()
    if profile.get("s") != "ok":
        token  = generate_access_token()
        client = fyersModel.FyersModel(
            client_id=FYERS_APP_ID, token=token,
            log_path="logs/fyers.log", is_async=False,
        )
    print(f"✅  Logged in: {client.get_profile()['data']['name']}")
    return client
