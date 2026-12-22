import asyncio
import hashlib
import hmac
import json
import time
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import akatsuki_plus
from app import settings
from app.api.webhooks import webhooks_router
from app.repositories import users

app = FastAPI()
app.include_router(webhooks_router)
client = TestClient(app)


class Outcome:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.grant = AsyncMock()
        self.failure = AsyncMock(return_value=True)
        fetch = AsyncMock(
            side_effect=lambda name: {"id": 1001} if name == "Mika" else None,
        )
        monkeypatch.setattr(akatsuki_plus, "grant", self.grant)
        monkeypatch.setattr(akatsuki_plus, "report_failure", self.failure)
        monkeypatch.setattr(users, "fetch_by_typed_username", fetch)

    @property
    def months(self) -> int | None:
        if self.grant.await_args is None:
            return None
        return self.grant.await_args.kwargs["months"]

    @property
    def reason(self) -> str | None:
        if self.failure.await_args is None:
            return None
        return self.failure.await_args.kwargs["fields"]["Reason"]


@pytest.fixture
def outcome(monkeypatch: pytest.MonkeyPatch) -> Outcome:
    return Outcome(monkeypatch)


def checkout(username: str | None = "Mika", **changes: str | int) -> dict[str, Any]:
    amount = changes.get("amount_total", 500)
    fields = [{"key": "username", "type": "text", "text": {"value": username}}]
    return {
        "id": "cs_1",
        "created": 1,
        "payment_intent": "pi_1",
        "payment_status": "paid",
        "currency": "usd",
        "amount_total": amount,
        "amount_subtotal": amount,
        "custom_fields": fields if username is not None else [],
        **changes,
    }


def send(
    session: dict[str, Any],
    event: str = "checkout.session.completed",
    secret: str = "whsec_test",
    sent_at: float | None = None,
) -> int:
    body = json.dumps({"type": event, "data": {"object": session}})
    sent = int(sent_at or time.time())
    digest = hmac.new(secret.encode(), f"{sent}.{body}".encode(), hashlib.sha256)
    signature = f"t={sent},v1={digest.hexdigest()}"
    return client.post(
        "/webhooks/stripe",
        content=body,
        headers={"stripe-signature": signature},
    ).status_code


@pytest.mark.parametrize(("amount", "months"), [(500, 1), (1500, 3), (6000, 12)])
def test_the_amount_decides_the_months(
    outcome: Outcome,
    amount: int,
    months: int,
) -> None:
    assert send(checkout(amount_total=amount)) == 200
    assert outcome.months == months
    assert outcome.reason is None


def test_late_payment_is_granted_once_the_money_arrives(outcome: Outcome) -> None:
    assert send(checkout(payment_status="unpaid")) == 200
    assert outcome.months is None
    assert outcome.reason is None

    assert send(checkout(), event="checkout.session.async_payment_succeeded") == 200
    assert outcome.months == 1


@pytest.mark.parametrize(
    ("session", "reason"),
    [
        (checkout(username="nobody"), "user_not_found"),
        (checkout(username=None), "no_username"),
        (checkout(amount_total=200), "unexpected_amount"),
        (
            checkout(payment_status="no_payment_required"),
            "not_paid",
        ),
        (checkout(amount_subtotal=1000), "unexpected_amount"),
        (checkout(currency="eur"), "unexpected_amount"),
    ],
)
def test_unclear_payment_goes_to_the_team(
    outcome: Outcome,
    session: dict[str, Any],
    reason: str,
) -> None:
    assert send(session) == 200
    assert outcome.months is None
    assert outcome.reason == reason


def test_stripe_tries_again_until_the_team_was_told(outcome: Outcome) -> None:
    outcome.failure.return_value = False
    assert send(checkout(username="nobody")) == 503


def test_other_events_do_nothing(outcome: Outcome) -> None:
    assert send({"id": "pi_1"}, event="payment_intent.succeeded") == 200
    assert outcome.months is None
    assert outcome.reason is None


def test_events_that_stripe_did_not_sign_are_refused(outcome: Outcome) -> None:
    assert send(checkout(), secret="whsec_other") == 400
    assert send(checkout(), sent_at=time.time() - 3600) == 400
    for signature in ("", "t=9999999999,v1=\xe9"):
        response = client.post(
            "/webhooks/stripe",
            content="{}",
            headers={"stripe-signature": signature.encode("latin1")},
        )
        assert response.status_code == 400
    assert outcome.months is None


def test_stripe_tries_again_while_the_secret_is_missing(
    outcome: Outcome,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "STRIPE_WEBHOOK_SECRET", "")
    assert send(checkout()) == 503
    assert outcome.months is None


def test_username_in_another_script_is_nobody() -> None:
    assert asyncio.run(users.fetch_by_typed_username("ミカ")) is None


@pytest.mark.parametrize("status", [204, 500])
def test_discord_failure_is_noticed_without_logging_its_address(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    status: int,
) -> None:
    url = "https://discord.test/api/webhooks/1/secret"
    response = httpx.Response(status, request=httpx.Request("POST", url))
    execute = AsyncMock(return_value=response)
    monkeypatch.setattr(akatsuki_plus.AsyncDiscordWebhook, "execute", execute)

    was_reported = asyncio.run(akatsuki_plus.report_failure({"Reason": "x"}))

    assert was_reported == (status == 204)
    assert "secret" not in caplog.text
