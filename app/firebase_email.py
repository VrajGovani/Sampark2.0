import os

import httpx


class FirebaseEmailError(Exception):
    pass


def firebase_auth_request(action: str, **payload) -> dict:
    api_key = os.getenv("FIREBASE_API_KEY", "").strip()
    if not api_key:
        raise FirebaseEmailError("NOT_CONFIGURED")
    try:
        response = httpx.post(
            f"https://identitytoolkit.googleapis.com/v1/accounts:{action}",
            params={"key": api_key},
            json=payload,
            timeout=10,
        )
        data = response.json()
    except (httpx.HTTPError, ValueError):
        raise FirebaseEmailError("UNAVAILABLE") from None
    if not response.is_success:
        message = data.get("error", {}).get("message", "UNAVAILABLE")
        raise FirebaseEmailError(message.split(" : ", 1)[0])
    return data


def start_email_verification(email: str, password: str) -> str:
    credentials = {"email": email, "password": password, "returnSecureToken": True}
    try:
        auth = firebase_auth_request("signUp", **credentials)
    except FirebaseEmailError as error:
        if str(error) != "EMAIL_EXISTS":
            raise
        auth = firebase_auth_request("signInWithPassword", **credentials)
    token = auth.get("idToken")
    if not isinstance(token, str) or not token:
        raise FirebaseEmailError("UNAVAILABLE")
    if not is_email_verified(token, email):
        send_verification_link(token)
    return token


def send_verification_link(token: str):
    firebase_auth_request("sendOobCode", requestType="VERIFY_EMAIL", idToken=token)


def apply_email_verification(code: str) -> None:
    firebase_auth_request("update", oobCode=code)


def is_email_verified(token: str, email: str) -> bool:
    accounts = firebase_auth_request("lookup", idToken=token).get("users", [])
    return any(
        account.get("email", "").lower() == email and account.get("emailVerified") is True
        for account in accounts
    )
