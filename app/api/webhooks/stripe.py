import json
import logging
import uuid
from typing import Any

import stripe
from fastapi import APIRouter
from fastapi import Header
from fastapi import Request
from fastapi import Response

from app import akatsuki_plus
from app import settings
from app.repositories import users

router = APIRouter()

# The second one is for payment methods that take a while, such as bank transfers.
PAID_EVENTS = {
    "checkout.session.completed",
    "checkout.session.async_payment_succeeded",
}


def get_typed_username(session: dict[str, Any]) -> str | None:
    """The username that the buyer entered on the payment page."""
    for field in session.get("custom_fields") or []:
        if field["key"] == "username" and field.get("text"):
            return field["text"]["value"]
    return None


def get_paid_months(session: dict[str, Any]) -> int | None:
    """The months that the amount pays for, or none if it isn't their exact price."""
    price = int(akatsuki_plus.PREMIUM_MONTHLY_PRICE * 100)
    total = session["amount_total"]
    is_discounted = total != session["amount_subtotal"]
    if session["currency"] != "usd" or is_discounted or total <= 0 or total % price:
        return None
    return total // price


def report_failure(reason: str, session: dict[str, Any], request_id: str) -> None:
    """Tell the team about a payment that they have to look at themselves."""
    logging.error(
        "Failed to process Stripe payment",
        extra={
            "reason": reason,
            "transaction_id": session["id"],
            "request_id": request_id,
        },
    )
    akatsuki_plus.schedule_failure_webhook(
        fields={
            "Reason": reason,
            "Provider": "Stripe",
            "Typed Username": get_typed_username(session),
            "Amount": f"{session['amount_total'] / 100:.2f} {session['currency']}",
            "Payment": session["payment_intent"],
            "Transaction ID": session["id"],
            "Request ID": request_id,
        },
    )


@router.post("/webhooks/stripe")
async def process_event(
    request: Request,
    stripe_signature: str = Header(default=""),
    x_request_id: str = Header(default_factory=lambda: str(uuid.uuid4())),
):
    if not settings.STRIPE_WEBHOOK_SECRET:
        logging.error(
            "Can't process Stripe events without STRIPE_WEBHOOK_SECRET",
            extra={"request_id": x_request_id},
        )
        # Stripe tries again for up to three days.
        return Response(status_code=503)

    payload = (await request.body()).decode(errors="replace")
    try:
        stripe.WebhookSignature.verify_header(
            payload,
            stripe_signature,
            settings.STRIPE_WEBHOOK_SECRET,
            tolerance=stripe.Webhook.DEFAULT_TOLERANCE,
        )
    except stripe.SignatureVerificationError:
        logging.warning(
            "Stripe event has a wrong signature",
            extra={"request_id": x_request_id},
        )
        return Response(status_code=400)

    event = json.loads(payload)
    if event["type"] not in PAID_EVENTS:
        return Response(status_code=200)

    session = event["data"]["object"]
    if session["payment_status"] != "paid":
        # The other event follows when the money arrives.
        return Response(status_code=200)

    months = get_paid_months(session)
    if months is None:
        report_failure("unexpected_amount", session, x_request_id)
        return Response(status_code=200)

    typed_username = get_typed_username(session)
    if typed_username is None:
        report_failure("no_username", session, x_request_id)
        return Response(status_code=200)

    user = await users.fetch_by_typed_username(typed_username)
    if user is None:
        report_failure("user_not_found", session, x_request_id)
        return Response(status_code=200)

    await akatsuki_plus.grant(
        user,
        months=months,
        amount=session["amount_total"] / 100,
        currency=session["currency"],
        transaction_id=session["id"],
        notification={
            "provider": "stripe",
            "payment_intent": session["payment_intent"],
            "created": session["created"],
            "user_id": user["id"],
            "typed_username": typed_username,
            "months": months,
            "amount_total": session["amount_total"],
            "currency": session["currency"],
        },
        request_id=x_request_id,
    )
    return Response(status_code=200)
