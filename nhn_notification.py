"""NHN Cloud Notification Hub AlimTalk integration.

All credentials must be supplied by the server runtime (Streamlit Secrets or
environment variables). This module never stores credentials or access tokens.
"""
from __future__ import annotations

import re
from typing import Any

import requests


NHN_OAUTH_URL = "https://oauth.api.nhncloudservice.com/oauth2/token/create"
NHN_NOTIFICATION_HUB_URL = "https://notification-hub.api.nhncloudservice.com"


class NHNNotificationError(RuntimeError):
    """A request was rejected or could not be completed safely."""


class NHNNotificationUncertain(NHNNotificationError):
    """The send request may have reached NHN but its response was not received."""


def issue_access_token(user_access_key_id: str, secret_access_key: str) -> str:
    """Issue a short-lived NHN Cloud User Access Key bearer token."""
    if not user_access_key_id or not secret_access_key:
        raise NHNNotificationError("NHN Cloud User Access Key settings are missing.")

    try:
        response = requests.post(
            NHN_OAUTH_URL,
            auth=(user_access_key_id, secret_access_key),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={"grant_type": "client_credentials"},
            timeout=(5, 20),
        )
    except requests.RequestException as exc:
        raise NHNNotificationError(
            f"NHN Cloud access-token request failed: {type(exc).__name__}"
        ) from exc

    try:
        payload = response.json()
    except ValueError as exc:
        raise NHNNotificationError(
            f"NHN Cloud access-token response was not JSON (HTTP {response.status_code})."
        ) from exc
    if not isinstance(payload, dict):
        raise NHNNotificationError("NHN Cloud access-token response had an unexpected format.")

    if response.status_code >= 400:
        message = str(payload.get("error_description") or payload.get("message") or "Token request rejected")
        raise NHNNotificationError(f"NHN Cloud access-token request rejected: {message[:240]}")

    token = str(payload.get("access_token") or "").strip()
    if not token:
        raise NHNNotificationError("NHN Cloud did not return an access token.")
    return token


def _phone_digits(value: str) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if not re.fullmatch(r"01[016789]\d{7,8}", digits):
        raise NHNNotificationError("The customer mobile number is not a valid Korean mobile number.")
    return digits


def send_quote_alimtalk(
    *,
    app_key: str,
    access_token: str,
    sender_key: str,
    template_id: str,
    phone: str,
    quote_code: str,
    template_parameters: dict[str, Any],
) -> dict[str, Any]:
    """Send one approved NORMAL AlimTalk quote-reply template."""
    missing = [
        label for label, value in (
            ("Notification Hub AppKey", app_key),
            ("AlimTalk sender key", sender_key),
            ("approved AlimTalk template ID", template_id),
            ("access token", access_token),
        ) if not str(value or "").strip()
    ]
    if missing:
        raise NHNNotificationError("Missing NHN settings: " + ", ".join(missing))

    recipient = _phone_digits(phone)
    parameters = {
        str(key): str(value if value is not None else "")
        for key, value in (template_parameters or {}).items()
    }

    payload = {
        "sender": {
            "senderKey": sender_key,
            "senderProfileType": "NORMAL",
        },
        "recipients": [{
            "contacts": [{
                "contactType": "PHONE_NUMBER",
                "contact": recipient,
                "clientReference": str(quote_code)[:100],
            }]
        }],
        "templateId": template_id,
        "templateParameters": parameters,
    }
    headers = {
        "X-NC-APP-KEY": app_key,
        "X-NHN-Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }

    try:
        response = requests.post(
            f"{NHN_NOTIFICATION_HUB_URL}/message/v1.0/ALIMTALK/template-messages/NORMAL",
            headers=headers,
            json=payload,
            timeout=(5, 25),
        )
    except requests.Timeout as exc:
        raise NHNNotificationUncertain(
            "NHN Cloud did not return a response before timeout. Check the NHN send history before retrying."
        ) from exc
    except requests.ConnectionError as exc:
        raise NHNNotificationUncertain(
            "The connection ended during the send request. Check the NHN send history before retrying."
        ) from exc
    except requests.RequestException as exc:
        raise NHNNotificationUncertain(
            f"NHN Cloud send response is uncertain ({type(exc).__name__}). Check send history before retrying."
        ) from exc

    try:
        result = response.json()
    except ValueError as exc:
        if response.status_code >= 400:
            raise NHNNotificationError(
                f"NHN Cloud rejected the send request (HTTP {response.status_code})."
            ) from exc
        raise NHNNotificationUncertain(
            "NHN Cloud returned an unreadable response. Check send history before retrying."
        ) from exc

    if response.status_code >= 400:
        header = result.get("header") if isinstance(result, dict) else {}
        provider_message = result.get("message") if isinstance(result, dict) else ""
        message = str((header or {}).get("resultMessage") or provider_message or "Request rejected")
        raise NHNNotificationError(
            f"NHN Cloud rejected the send request (HTTP {response.status_code}): {message[:240]}"
        )

    header = result.get("header") if isinstance(result, dict) else {}
    if isinstance(header, dict) and header.get("isSuccessful") is False:
        raise NHNNotificationError(
            f"NHN Cloud rejected the send request: {str(header.get('resultMessage') or 'Unknown error')[:240]}"
        )

    message_id = str(result.get("messageId") or "").strip() if isinstance(result, dict) else ""
    if not message_id:
        raise NHNNotificationUncertain(
            "NHN Cloud returned no message ID. Check send history before retrying."
        )

    return {
        "message_id": message_id,
        "result_code": (header or {}).get("resultCode") if isinstance(header, dict) else None,
        "result_message": str((header or {}).get("resultMessage") or "SUCCESS") if isinstance(header, dict) else "SUCCESS",
    }
