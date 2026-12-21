import os

os.environ.update(
    APP_ENV="test",
    APP_HOST="127.0.0.1",
    APP_PORT="9999",
    CODE_HOTRELOAD="false",
    DB_DIALECT="mysql",
    DB_USER="root",
    DB_HOST="127.0.0.1",
    DB_PORT="3306",
    DB_NAME="akatsuki",
    DB_DRIVER="aiomysql",
    DB_PASS="",
    DISCORD_WEBHOOK_URL="",
    PAYPAL_BUSINESS_EMAIL="",
    SHOULD_ENFORCE_UNIQUE_PAYMENTS="true",
    SHOULD_WRITE_TO_USERS_DB="true",
    SHOULD_REQUIRE_IPN_VERIFICATION="true",
    STRIPE_WEBHOOK_SECRET="whsec_test",
)
