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
    price = akatsuki_plus.PREMIUM_MONTHLY_PRICE_CENTS
    total = session["amount_total"]
    is_adjusted = total != session["amount_subtotal"]
    if session["currency"] != "usd" or is_adjusted or total <= 0 or total % price:
        return None
    return total // price


async def report_failure(
    reason: str,
    session: dict[str, Any],
    request_id: str,
) -> Response:
    """Tell the team about a payment that they have to look at themselves."""
    logging.error(
        "Failed to process Stripe payment",
        extra={
            "reason": reason,
            "transaction_id": session["id"],
            "request_id": request_id,
        },
    )
    was_reported = await akatsuki_plus.report_failure(
        fields={
            "Reason": reason,
            "Provider": "Stripe",
            # Discord would show what the buyer typed as links and mentions otherwise.
            "Typed Username": f"`{str(get_typed_username(session)).replace('`', '')!r}`",
            "Amount": f"{session['amount_total'] / 100:.2f} {session['currency']}",
            "Payment": session["payment_intent"],
            "Transaction ID": session["id"],
            "Request ID": request_id,
        },
    )
    # Otherwise Stripe tries again for up to three days, so that the team hears of it.
    return Response(status_code=200 if was_reported else 503)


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

    if not stripe_signature.isascii():
        return Response(status_code=400)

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
    if session["payment_status"] == "unpaid":
        # The other event follows when the money arrives.
        return Response(status_code=200)
    if session["payment_status"] != "paid":
        return await report_failure("not_paid", session, x_request_id)

    months = get_paid_months(session)
    if months is None:
        return await report_failure("unexpected_amount", session, x_request_id)

    typed_username = get_typed_username(session)
    if typed_username is None:
        return await report_failure("no_username", session, x_request_id)

    user = await users.fetch_by_typed_username(typed_username)
    if user is None:
        return await report_failure("user_not_found", session, x_request_id)

    await akatsuki_plus.grant(
        user["id"],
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
