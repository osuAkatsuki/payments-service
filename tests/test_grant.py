import asyncio
import contextlib
import time
from unittest.mock import AsyncMock
from unittest.mock import Mock

import pytest

from app import akatsuki_plus
from app import clients
from app.repositories import notifications
from app.repositories import user_badges
from app.repositories import users

AKATSUKI_PLUS = 8388608 | 4
DAY = 24 * 60 * 60


@pytest.mark.parametrize(
    ("privileges", "days_left", "allowed"),
    [
        (3, 0, True),
        (3 | AKATSUKI_PLUS, 10, False),
        # It ran out, but wasn't taken away yet.
        (3 | AKATSUKI_PLUS, -1, True),
    ],
)
def test_custom_badges_are_allowed_when_akatsuki_plus_starts(
    monkeypatch: pytest.MonkeyPatch,
    privileges: int,
    days_left: int,
    allowed: bool,
) -> None:
    now = int(time.time())
    user = {
        "username": "Mika",
        "privileges": privileges,
        "donor_expire": now + days_left * DAY,
    }
    save = AsyncMock()
    database = Mock(transaction=lambda **_: contextlib.nullcontext())
    monkeypatch.setattr(clients, "database", database)
    monkeypatch.setattr(notifications, "insert", AsyncMock(return_value=True))
    monkeypatch.setattr(users, "fetch_and_lock", AsyncMock(return_value=user))
    monkeypatch.setattr(users, "grant_akatsuki_plus", save)
    monkeypatch.setattr(user_badges, "fetch_all", AsyncMock(return_value=[]))
    monkeypatch.setattr(user_badges, "delete_by_user_id", AsyncMock())
    monkeypatch.setattr(user_badges, "insert", AsyncMock())
    monkeypatch.setattr(akatsuki_plus, "schedule_success_webhook", Mock())

    asyncio.run(
        akatsuki_plus.grant(
            1001,
            months=1,
            amount=5,
            currency="usd",
            transaction_id="pi_1",
            notification={},
            request_id="1",
        ),
    )

    saved = save.await_args.kwargs
    assert saved["allow_custom_badge"] == allowed
    expected = now + (max(days_left, 0) + 30) * DAY
    assert abs(saved["donor_expire"] - expected) < 60
