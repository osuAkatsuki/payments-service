import asyncio
import logging
import time
from datetime import datetime
from typing import Any

import httpx
from discord_webhook import AsyncDiscordWebhook
from discord_webhook.webhook import DiscordEmbed
from tenacity import retry
from tenacity import stop_after_attempt
from tenacity import wait_exponential_jitter

from app import clients
from app import settings
from app.reliability import retry_if_exception_network_related
from app.repositories import notifications
from app.repositories import user_badges
from app.repositories import users

BADGE_LIMIT = 6
SUPPORTER_BADGE_ID = 36
PREMIUM_BADGE_ID = 59

I32_MAX = (1 << 31) - 1


class Privileges:
    SUPPORTER = 4  # Deprecated legacy role
    PREMIUM = 8388608


PREMIUM_MONTHLY_PRICE_CENTS = 500


def months_to_seconds(months: int) -> int:
    return months * (60 * 60 * 24 * 30)


def calculate_premium_price(months: int) -> float:
    return months * PREMIUM_MONTHLY_PRICE_CENTS / 100


@retry(
    stop=stop_after_attempt(7),
    wait=wait_exponential_jitter(initial=1, max=60, exp_base=2, jitter=1),
    retry=retry_if_exception_network_related(),
)
async def send_discord_webhook(webhook: AsyncDiscordWebhook) -> None:
    await webhook.execute()


def make_failure_webhook(fields: dict[str, Any]) -> AsyncDiscordWebhook:
    return AsyncDiscordWebhook(
        url=settings.DISCORD_WEBHOOK_URL,
        timeout=5,
        embeds=[
            DiscordEmbed(
                title="Failed to grant donation perks to user",
                fields=[{"name": k, "value": str(v)} for k, v in fields.items()],
                color=0xFF0000,
            ),
        ],
    )


def schedule_failure_webhook(fields: dict[str, Any]) -> None:
    asyncio.create_task(send_discord_webhook(make_failure_webhook(fields)))


async def report_failure(fields: dict[str, Any]) -> bool:
    """Returns whether the message reached Discord."""
    try:
        response = await make_failure_webhook(fields).execute()
        response.raise_for_status()
    except httpx.HTTPError as error:
        # The error's text has the webhook's address, which lets anyone post there.
        logging.error(
            "Failed to tell Discord about a payment",
            extra={
                "error_type": type(error).__name__,
                "status_code": (
                    error.response.status_code
                    if isinstance(error, httpx.HTTPStatusError)
                    else None
                ),
            },
        )
        return False
    return True


def schedule_success_webhook(fields: dict[str, Any]) -> None:
    webhook = AsyncDiscordWebhook(
        url=settings.DISCORD_WEBHOOK_URL,
        embeds=[
            DiscordEmbed(
                title="Successfully granted donation perks to user",
                fields=[{"name": k, "value": str(v)} for k, v in fields.items()],
                color=0x00FF00,
            ),
        ],
    )
    asyncio.create_task(send_discord_webhook(webhook))


async def grant(
    user_id: int,
    *,
    months: int,
    amount: float,
    currency: str,
    transaction_id: str,
    notification: dict[str, Any],
    request_id: str,
) -> None:
    """Give a user the months that were paid for, once per transaction, and tell the team."""
    async with clients.database.transaction(
        force_rollback=not settings.SHOULD_WRITE_TO_USERS_DB,
    ):
        # The same payment can be reported twice at once. The second one waits here
        # until the first is saved, and must not grant anything.
        is_new = await notifications.insert(
            transaction_id=transaction_id,
            notification=notification,
        )
        if not is_new:
            logging.warning(
                "Payment was processed already",
                extra={
                    "reason": "transaction_already_processed",
                    "transaction_id": transaction_id,
                    "request_id": request_id,
                },
            )
            return

        # Another payment for the same user waits here, so that it adds to this one.
        user = await users.fetch_and_lock(user_id)

        now = int(time.time())
        subscription_bits = Privileges.PREMIUM | Privileges.SUPPORTER
        has_akatsuki_plus = (
            user["privileges"] & subscription_bits == subscription_bits
            and user["donor_expire"] > now
        )
        start = user["donor_expire"] if has_akatsuki_plus else now
        donor_expire = min(start + months_to_seconds(months), I32_MAX)
        privileges = user["privileges"] | subscription_bits

        user_badge_ids = [
            b["badge"]
            for b in await user_badges.fetch_all(user_id)
            if b["badge"] != SUPPORTER_BADGE_ID
        ]
        if PREMIUM_BADGE_ID not in user_badge_ids:
            user_badge_ids.append(PREMIUM_BADGE_ID)
        user_badge_ids = user_badge_ids[:BADGE_LIMIT]

        await users.grant_akatsuki_plus(
            user_id,
            months=months,
            donor_expire=donor_expire,
            privileges=privileges,
            # Staff can take it away, and buying more months doesn't undo that.
            allow_custom_badge=not has_akatsuki_plus,
        )
        await user_badges.delete_by_user_id(user_id)
        for badge_id in user_badge_ids:
            await user_badges.insert(user_id, badge_id)

    logging.info(
        "Granted donation perks to user",
        extra={
            "user_id": user_id,
            "username": user["username"],
            "donation_months": months,
            "donation_amount": amount,
            "donation_currency": currency,
            "new_privileges": privileges,
            "new_donor_expire": donor_expire,
            "new_user_badges": user_badge_ids,
            "transaction_id": transaction_id,
            "request_id": request_id,
        },
    )
    schedule_success_webhook(
        fields={
            "User ID": user_id,
            "Username": user["username"],
            "Donation Months": months,
            "Donation Amount": round(amount, 2),
            "Donation Currency": currency,
            "New Privileges": privileges,
            "New Donor Expire": datetime.fromtimestamp(donor_expire),
            "New User Badges": user_badge_ids,
            "Transaction ID": transaction_id,
            "Request ID": request_id,
        },
    )
