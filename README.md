# payments-service

Handling all payment related processing for Akatsuki

## Payments

| Provider | Endpoint | How it knows the player | How it knows the months |
| --- | --- | --- | --- |
| PayPal | `/webhooks/paypal_ipn` | the user ID that the website sends along | the option that was chosen |
| Stripe | `/webhooks/stripe` | the username that the buyer types on the payment page | the amount, at $5 per month |

A payment that can't be matched to a player or a number of months grants nothing. It's posted to
Discord for the team to look at. For Stripe, that has the typed username, the amount and the payment.

### Setting up Stripe

Everything that the Stripe account sells through payment links has to be Akatsuki+.

1. The payment link needs a required text field with the key `username`, a price of $5 USD, and a quantity
   that buyers can change.
2. In Stripe, add a webhook endpoint for `/webhooks/stripe` with the events `checkout.session.completed` and
   `checkout.session.async_payment_succeeded`.
3. Set `STRIPE_WEBHOOK_SECRET` to the signing secret of that endpoint. It starts with `whsec_`.

## Tests

```sh
pip install -r requirements.txt -r requirements-dev.txt
pytest
```
