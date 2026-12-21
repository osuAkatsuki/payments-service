import logging
import urllib.parse
import uuid

import httpx
from fastapi import APIRouter
from fastapi import Header
from fastapi import Request
from fastapi import Response

from app import akatsuki_plus
from app import clients
from app import settings
from app.repositories import notifications
from app.repositories import users

router = APIRouter()

PAYPAL_VERIFY_URL_PROD = "https://ipnpb.paypal.com/cgi-bin/webscr"
PAYPAL_VERIFY_URL_TEST = "https://ipnpb.sandbox.paypal.com/cgi-bin/webscr"

PAYPAL_VERIFY_URL = (
    PAYPAL_VERIFY_URL_PROD
    if settings.APP_ENV == "production"
    else PAYPAL_VERIFY_URL_TEST
)

ACCEPTED_CURRENCIES = {"USD"}


@router.post("/webhooks/paypal_ipn")
async def process_notification(
    request: Request,
    x_request_id: str = Header(default_factory=lambda: str(uuid.uuid4())),
):
    request_data = await request.body()
    verification_required = settings.SHOULD_REQUIRE_IPN_VERIFICATION
    try:
        response = await clients.http.post(
            url=PAYPAL_VERIFY_URL,
            headers={"content-type": "application/x-www-form-urlencoded"},
            content=b"cmd=_notify-validate&" + request_data,
        )
        response.raise_for_status()
    except httpx.HTTPError as error:
        provider_status = (
            error.response.status_code
            if isinstance(error, httpx.HTTPStatusError)
            else None
        )
        logging.warning(
            "PayPal IPN verification request failed",
            extra={
                "request_id": x_request_id,
                "verification_required": verification_required,
                "error_type": type(error).__name__,
                "paypal_status_code": provider_status,
                "will_continue": False,
            },
        )
        return Response(status_code=503)

    verdict = response.text.strip()
    verified = verdict == "VERIFIED"
    will_continue = verified or not verification_required
    logging.log(
        logging.INFO if verified else logging.WARNING,
        "PayPal IPN verification completed",
        extra={
            "request_id": x_request_id,
            "verification_result": (
                verdict.lower() if verdict in ("VERIFIED", "INVALID") else "unexpected"
            ),
            "verification_required": verification_required,
            "will_continue": will_continue,
        },
    )
    if not will_continue:
        return Response(status_code=200 if verdict == "INVALID" else 503)

    notification = dict(urllib.parse.parse_qsl(request_data.decode()))
    transaction_id = notification["txn_id"]

    if notification["payment_status"] != "Completed":
        logging.warning(
            "Failed to process IPN notification",
            extra={
                "reason": "incomplete_payment",
                "payment_status": notification["payment_status"],
                "transaction_id": transaction_id,
                "request_id": x_request_id,
            },
        )
        akatsuki_plus.schedule_failure_webhook(
            fields={
                "Reason": "incomplete_payment",
                "Payment Status": notification["payment_status"],
                "Transaction ID": transaction_id,
                "Request ID": x_request_id,
            },
        )
        return Response(status_code=200)

    if (
        settings.SHOULD_ENFORCE_UNIQUE_PAYMENTS
        and await notifications.already_processed(transaction_id)
    ):
        logging.warning(
            "Failed to process IPN notification",
            extra={
                "reason": "transaction_already_processed",
                "transaction_id": transaction_id,
                "request_id": x_request_id,
            },
        )
        akatsuki_plus.schedule_failure_webhook(
            fields={
                "Reason": "transaction_already_processed",
                "Transaction ID": transaction_id,
                "Request ID": x_request_id,
            },
        )
        return Response(status_code=200)

    if notification["business"] != settings.PAYPAL_BUSINESS_EMAIL:
        logging.warning(
            "Failed to process IPN notification",
            extra={
                "reason": "wrong_paypal_business_email",
                "business": notification["business"],
                "expected_business": settings.PAYPAL_BUSINESS_EMAIL,
                "request_id": x_request_id,
            },
        )
        akatsuki_plus.schedule_failure_webhook(
            fields={
                "Reason": "wrong_paypal_business_email",
                "Business": notification["business"],
                "Expected Business": settings.PAYPAL_BUSINESS_EMAIL,
                "Request ID": x_request_id,
            },
        )
        return Response(status_code=200)

    donation_currency = notification["mc_currency"]
    if donation_currency not in ACCEPTED_CURRENCIES:
        logging.warning(
            "Failed to process IPN notification",
            extra={
                "reason": "non_accpeted_currency",
                "currency": donation_currency,
                "accepted_currencies": ACCEPTED_CURRENCIES,
                "request_id": x_request_id,
            },
        )
        akatsuki_plus.schedule_failure_webhook(
            fields={
                "Reason": "non_accpeted_currency",
                "Currency": donation_currency,
                "Accepted Currencies": ACCEPTED_CURRENCIES,
                "Request ID": x_request_id,
            },
        )
        return Response(status_code=200)

    custom_fields = dict(urllib.parse.parse_qsl(notification["custom"]))

    if "userid" in custom_fields:
        user = await users.fetch_by_user_id(int(custom_fields["userid"]))
    elif "username" in custom_fields:
        user = await users.fetch_by_username(custom_fields["username"])
    else:
        logging.error(
            "Failed to process IPN notification",
            extra={
                "reason": "no_user_identification",
                "request_id": x_request_id,
            },
        )
        akatsuki_plus.schedule_failure_webhook(
            fields={
                "Reason": "no_user_identification",
                "Request ID": x_request_id,
            },
        )
        return Response(status_code=200)

    if user is None:
        logging.error(
            "Failed to process IPN notification",
            extra={
                "reason": "user_not_found",
                "custom_fields": custom_fields,
                "request_id": x_request_id,
            },
        )
        akatsuki_plus.schedule_failure_webhook(
            fields={
                "Reason": "user_not_found",
                "Custom Fields": custom_fields,
                "Request ID": x_request_id,
            },
        )
        return Response(status_code=200)

    user_id = user["id"]
    username = user["username"]

    # TODO: potentially clean this up
    donation_tier = (
        notification["option_name2"]
        .removeprefix(
            "Akatsuki user to give ",
        )
        .removesuffix(":")
    )
    donation_months = int(
        notification["option_selection1"].removesuffix("s").removesuffix(" month"),
    )

    if donation_tier == "premium":
        calculated_price = akatsuki_plus.calculate_premium_price(donation_months)
    elif donation_tier == "supporter":
        logging.warning(
            "A user attempted to purchase supporter after it's been deprecated",
            extra={
                "request_id": x_request_id,
                "user_id": user_id,
                "username": username,
            },
        )
        akatsuki_plus.schedule_failure_webhook(
            fields={
                "Reason": "supporter_deprecated",
                "User ID": user_id,
                "Username": username,
                "Request ID": x_request_id,
            },
        )
        return Response(status_code=200)
    else:
        logging.error(
            "Failed to process IPN notification",
            extra={
                "reason": "invalid_donation_tier",
                "donation_tier": donation_tier,
                "request_id": x_request_id,
            },
        )
        akatsuki_plus.schedule_failure_webhook(
            fields={
                "Reason": "invalid_donation_tier",
                "Donation Tier": donation_tier,
                "Request ID": x_request_id,
            },
        )
        return Response(status_code=200)

    donation_amount = float(notification["mc_gross"])
    if donation_amount != calculated_price:
        logging.error(
            "Failed to process IPN notification",
            extra={
                "reason": "invalid_donation_amount",
                "donation_amount": donation_amount,
                "calculated_price": calculated_price,
                "request_id": x_request_id,
            },
        )
        akatsuki_plus.schedule_failure_webhook(
            fields={
                "Reason": "invalid_donation_amount",
                "Donation Amount": donation_amount,
                "Calculated Price": calculated_price,
                "Request ID": x_request_id,
            },
        )
        return Response(status_code=200)

    await akatsuki_plus.grant(
        user_id,
        months=donation_months,
        amount=donation_amount,
        currency=donation_currency,
        transaction_id=transaction_id,
        notification=notification,
        request_id=x_request_id,
    )

    return Response(status_code=200)
