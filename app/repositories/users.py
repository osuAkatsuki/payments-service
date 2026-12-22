from typing import cast
from typing import TypedDict

from app import clients


class User(TypedDict):
    id: int
    username: str
    username_safe: str
    password_md5: str
    email: str
    register_datetime: int
    latest_activity: int
    silence_end: int
    silence_reason: str
    privileges: int
    donor_expire: int
    frozen: int
    flags: int
    notes: str
    aqn: int
    ban_datetime: int
    switch_notifs: int
    previous_overwrite: int
    whitelist: int
    clan_id: int
    userpage_allowed: int
    akatsuki_plus_months: int


async def fetch_by_user_id(user_id: int) -> User | None:
    user = await clients.database.fetch_one(
        query=f"""\
            SELECT *
            FROM users
            WHERE id = :user_id
        """,
        values={"user_id": user_id},
    )
    return cast(User, dict(user._mapping)) if user is not None else None


async def fetch_by_username(username: str) -> User | None:
    user = await clients.database.fetch_one(
        query=f"""\
            SELECT *
            FROM users
            WHERE username = :username
        """,
        values={"username": username},
    )
    return cast(User, dict(user._mapping)) if user is not None else None


async def fetch_and_lock(user_id: int) -> User:
    """Nobody else can change the user until the current transaction ends."""
    user = await clients.database.fetch_one(
        query="SELECT * FROM users WHERE id = :user_id FOR UPDATE",
        values={"user_id": user_id},
    )
    if user is None:
        raise LookupError(f"user {user_id} doesn't exist")
    return cast(User, dict(user._mapping))


async def fetch_by_typed_username(username: str) -> User | None:
    """Ignores capitals, spaces around it, and whether spaces are underscores."""
    if not username.isascii():
        # No username has these, and MySQL fails to compare those outside latin1.
        return None
    user = await clients.database.fetch_one(
        query="""\
            SELECT *
            FROM users
            WHERE username_safe = :username_safe
        """,
        values={"username_safe": username.strip().lower().replace(" ", "_")},
    )
    return cast(User, dict(user._mapping)) if user is not None else None


async def grant_akatsuki_plus(
    user_id: int,
    *,
    months: int,
    donor_expire: int,
    privileges: int,
    allow_custom_badge: bool,
) -> None:
    """Give a user the months that were bought, and add them to all that were ever bought for them."""
    await clients.database.execute(
        query=f"""\
            UPDATE users
            SET donor_expire = :donor_expire,
                privileges = :privileges,
                can_custom_badge = can_custom_badge OR :allow_custom_badge,
                akatsuki_plus_months = akatsuki_plus_months + :months
            WHERE id = :user_id
        """,
        values={
            "user_id": user_id,
            "months": months,
            "donor_expire": donor_expire,
            "privileges": privileges,
            "allow_custom_badge": allow_custom_badge,
        },
    )
    return None
