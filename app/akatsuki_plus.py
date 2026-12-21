import asyncio
import logging
import time
from datetime import datetime
from typing import Any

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


PREMIUM_MONTHLY_PRICE = 5.0


def months_to_seconds(months: int) -> int:
    return months * (60 * 60 * 24 * 30)


def calculate_premium_price(months: int) -> float:
    return round(months * PREMIUM_MONTHLY_PRICE, 2)


@retry(
    stop=stop_after_attempt(7),
    wait=wait_exponential_jitter(initial=1, max=60, exp_base=2, jitter=1),
    retry=retry_if_exception_network_related(),
)
async def send_discord_webhook(webhook: AsyncDiscordWebhook) -> None:
    await webhook.execute()


def schedule_failure_webhook(fields: dict[str, Any]) -> None:
    webhook = AsyncDiscordWebhook(
        url=settings.DISCORD_WEBHOOK_URL,
        embeds=[
            DiscordEmbed(
                title="Failed to grant donation perks to user",
                fields=[{"name": k, "value": str(v)} for k, v in fields.items()],
                color=0xFF0000,
            ),
        ],
    )
    asyncio.create_task(send_discord_webhook(webhook))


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
    user: users.User,
    *,
    months: int,
    amount: float,
    currency: str,
    transaction_id: str,
    notification: dict[str, Any],
    request_id: str,
) -> None:
    """Give a user the months that were paid for, once per transaction, and tell the team."""
    now = int(time.time())
    subscription_bits = Privileges.PREMIUM | Privileges.SUPPORTER
    donor_expire = now
    if user["privileges"] & subscription_bits == subscription_bits:
        donor_expire = max(user["donor_expire"], now)
    donor_expire = min(donor_expire + months_to_seconds(months), I32_MAX)
    privileges = user["privileges"] | subscription_bits

    user_badge_ids = [
        b["badge"]
        for b in await user_badges.fetch_all(user["id"])
        if b["badge"] != SUPPORTER_BADGE_ID
    ]
    if PREMIUM_BADGE_ID not in user_badge_ids:
        user_badge_ids.append(PREMIUM_BADGE_ID)
    user_badge_ids = user_badge_ids[:BADGE_LIMIT]

    if settings.SHOULD_WRITE_TO_USERS_DB:
        async with clients.database.transaction():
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

            await users.grant_akatsuki_plus(
                user["id"],
                months=months,
                donor_expire=donor_expire,
                privileges=privileges,
            )

            await user_badges.delete_by_user_id(user["id"])
            for badge_id in user_badge_ids:
                await user_badges.insert(user["id"], badge_id)

    logging.info(
        "Granted donation perks to user",
        extra={
            "user_id": user["id"],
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
            "User ID": user["id"],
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
