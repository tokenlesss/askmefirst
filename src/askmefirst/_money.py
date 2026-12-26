"""Requests that move money: payment services, banks, trading and crypto."""

from __future__ import annotations

import base64
import re
from collections.abc import Mapping
from typing import Any

from ._fields import Fields, Headers, Reader, body_of, dig, money
from ._step import Step, clean


def stripe(path: str, b: Fields, h: Headers) -> Step | None:
    test = " (Stripe test mode, no real money)" if "_test_" in key_of(h) else " (Stripe)"
    amount = money(b.get("amount"), b.get("currency")) if b.get("amount") else ""
    if re.search(r"/charges$", path) or (
        re.search(r"/payment_intents$", path) and str(b.get("confirm")).lower() == "true"
    ):
        who = b.get("customer") or b.get("receipt_email") or "a customer"
        return Step("pay", f"Charge {clean(who, 80)} {amount}".rstrip() + test, note(b))
    if m := re.search(r"/(?:payment_intents|charges)/(\w+)/(confirm|capture)$", path):
        return Step("pay", f"Take the payment {m[1]}{test}")
    if re.search(r"/refunds$|/charges/\w+/refund$|/credit_notes$", path):
        what = b.get("payment_intent") or b.get("charge") or b.get("invoice") or ""
        what = what or (m[1] if (m := re.search(r"/charges/(\w+)/refund", path)) else "")
        size = amount or "the full amount"
        return Step("pay", f"Refund {size} for payment {clean(what, 80)}{test}", note(b))
    if m := re.search(r"/transfers/(\w+)/reversals$", path):
        return Step("pay", f"Take back {amount or 'the full amount'} of the transfer {m[1]}{test}", note(b))
    if m := re.search(r"/(transfers|payouts|topups|outbound_payments|outbound_transfers)$", path):
        if isinstance(b.get("amount"), Mapping):  # the v2 money management requests
            amount = money(dig(b, "amount", "value"), dig(b, "amount", "currency"))
        to = b.get("destination") or dig(b, "to", "recipient") or "another account"
        where = {"payouts": " to the bank account", "topups": " into the balance"}
        there = where.get(m[1], f" to {clean(to if isinstance(to, str) else 'another account', 80)}")
        return Step("pay", f"Move {amount or 'money'}{there}{test}", note(b))
    if re.search(r"/subscriptions$", path):
        return Step("pay", f"Start a subscription for {clean(b.get('customer', ''), 80)}{test}")
    if m := re.search(r"/terminal/readers/(\w+)/process_(payment|setup)_intent$", path):
        return Step("pay", f"Take a payment on the card reader {m[1]}{test}")
    if m := re.search(r"/invoices/(\w+)/(pay|send)$", path):
        kind, verb = ("pay", "Charge") if m[2] == "pay" else ("send", "Send")
        return Step(kind, f"{verb} the invoice {m[1]}{test}")
    return None


def key_of(h: Headers) -> str:
    auth = h.get("authorization", "")
    if auth.lower().startswith("basic "):
        try:
            return base64.b64decode(auth[6:]).decode("utf-8", "replace")
        except ValueError:
            return ""
    return auth


def note(b: Fields) -> str:
    return clean(b.get("description") or b.get("note") or "")


def paypal(path: str, b: Fields, h: Headers) -> Step | None:
    if m := re.search(
        r"/(?:checkout/orders|payments/authorizations|payment)/([\w-]+)/(capture|execute)$", path
    ):
        return Step("pay", f"Take the PayPal payment {m[1]}")
    if path.endswith("/payments/payouts"):
        items = b.get("items") or []
        first = dig(items, 0, "amount")
        size = money(dig(first, "value"), dig(first, "currency"), minor=False) if first else "money"
        who = clean(dig(items, 0, "receiver") or "someone", 80)
        text = f"Send {size} to {who}" if len(items) < 2 else f"Pay {len(items)} people"
        return Step("pay", f"{text} by PayPal")
    if re.search(r"/(captures?|sale)/[\w-]+/refund$", path):
        return Step("pay", "Refund a PayPal payment")
    if m := re.search(r"/invoicing/invoices/([\w-]+)/(send|remind)$", path):
        return Step("send", f"Send the PayPal invoice {m[1]}")
    return None


def square(path: str, b: Fields, h: Headers) -> Step | None:
    if m := re.search(r"/v2/(payments|refunds|terminals/checkouts)$", path):
        cash = b.get("amount_money") or dig(b, "checkout", "amount_money") or {}
        size = money(dig(cash, "amount"), dig(cash, "currency")) if cash else "a card"
        return Step("pay", f"{'Refund' if m[1] == 'refunds' else 'Charge'} {size} (Square)", note(b))
    if m := re.search(r"/v2/(?:payments|orders)/([\w-]+)/(?:complete|pay)$", path):
        return Step("pay", f"Take the payment {m[1]} (Square)")
    if m := re.search(r"/v2/invoices/([^/]+)/publish$", path):
        return Step("send", f"Send the invoice {clean(m[1], 60)} (Square)")
    return None


def payments(site: str, minor: bool = True, inside: str = "") -> Reader:
    """A payment service with ordinary names: .../refunds, .../payouts, and anything else is a charge.

    inside: the field that holds all the others, if there is one.
    """

    def reader(path: str, b: Fields, h: Headers) -> Step | None:
        b = next((v for k in inside.split() if isinstance(v := b.get(k), Mapping)), b)
        name = path.lower()
        said = b.get("amount") or b.get("transaction_amount") or b.get("transactionAmount") or ""
        code = b.get("currency") or b.get("currency_id") or b.get("currencyCode")
        if isinstance(said, Mapping):  # {"value": 1000, "currency": "EUR"}
            said, code = dig(said, "value") or dig(said, "amount"), dig(said, "currency")
        size = money(said, code, minor) if said else ""
        if re.search("refund|reversal|return|adjustment", name):
            what = f"Refund {size or 'a payment'}"
        elif re.search("payout|transfer|disburse|withdraw|outbound|thirdparty|/pay$|payment_orders", name):
            what = f"Send {size or 'money'} to {receiver(b)}"
        elif re.search("capture|release|settlement", name):
            what = f"Take {size or 'the full amount'} of a payment"
        else:
            what = f"Charge {size or 'a customer'}"
        return Step("pay", f"{what} ({site})", note(b))

    return reader


def receiver(b: Fields) -> str:
    b = leaves(b)
    for key in ("receiver", "destination", "counterparty", "recipient", "beneficiary", "customer", "account"):
        for name in (key, f"{key}_id", f"{key}_name", f"{key}_account_id", f"{key}id"):
            if v := b.get(name):
                return clean(v, 60)
    return "another account"


def mollie(path: str, b: Fields, h: Headers) -> Step | None:
    if path.endswith("/payments") and str(b.get("sequenceType")).lower() != "recurring":
        return None  # a page where the customer can pay, or not
    return payments("Mollie", minor=False)(path, b, h)


def wise(path: str, b: Fields, h: Headers) -> Step | None:
    m = re.search(r"/transfers/(\w+)/payments$", path)
    return Step("pay", f"Pay for the transfer {m[1]} (Wise)") if m else None


# --- trading and crypto ---

EXCHANGES = (
    r"(.+\.)?(binance\.(com|us)|bybit\.com|okx\.com|coinbase\.com|kraken\.com|kucoin\.com|gateio\.ws|gate\.com"
    r"|bitget\.com|mexc\.com|huobi\.pro|htx\.com|bitfinex\.com|bitstamp\.net|gemini\.com|crypto\.com"
    r"|hyperliquid(-testnet)?\.xyz|deribit\.com|bitmex\.com|upbit\.com|bithumb\.com|bitvavo\.com|whitebit\.com"
    r"|poloniex\.com|bingx\.com|phemex\.com|woox\.io|bitflyer\.com|lbank\.info|luno\.com|btcmarkets\.net"
    r"|independentreserve\.com|backpack\.exchange|alpaca\.markets|robinhood\.com|oanda\.com|schwabapi\.com"
    r"|tradier\.com|kalshi\.com|polymarket\.com)"
)
PRACTICE = re.compile(r"paper|sandbox|testnet|demo|fxpractice|\btest\b")
SIZES = (
    "amount qty quantity size sz volume units count notional quoteorderqty quote_size base_size totalnum amt "
    "baseqty orderqty contracts"
)
THINGS = (
    "symbol product_id instid pair currency_pair market tradingpair instrument_name instrument ticker "
    "product_code token_id coin asset currency ccy assetname"
)
# Many of them use POST for reading too, so a name with "order" in it isn't enough.
HARMLESS = re.compile(
    r"cancel|preview|/test\b|validat|/auth/r/|/info$|orders?[-_]?(info|status|history|detail|query)"
    r"|/(\w*[-_])?(get|list|query|fetch|open|closed|active|all|my|user|find|search)[-_]?\w*orders?\b"
    r"|(withdraw\w*|transfer|order|trades?|spot)[-_/]?(status|info|methods|addresses|address|requests|history"
    r"|records?|limits?|fees?|quota|estimate\w*|open|query\w*|detail|list)$|/decrease$|/withdraws(\.do)?$|/1/stoporder$"
)
ORDER = re.compile(
    r"order|/(buy|sell|trades?|exercise|close|close_position|batchmodify)(?=/|$)|/convert/\w*(accept|trade)"
)
TAKE_OUT = re.compile(r"withdraw|/wallets/transfers$|sendtx|/(usd|spot)?send$|/sendasset$")
SIDES = "side direction action instruction type ordertype"


def exchange(path: str, b: Fields, h: Headers) -> Step | None:
    """Orders and withdrawals. Their names differ a little everywhere, but not by much."""
    site = clean(h.get(":authority", ""), 60)
    if isinstance(signed := h.get("x-gemini-payload"), str):
        b = body_of(base64.b64decode(signed))
    b = leaves(b)
    kind = str(b.get("type", "")).lower()
    name = path.lower()
    if name.endswith(("/exchange", "/transactions")):  # Hyperliquid and Coinbase say it in the fields
        name += f"/{kind}"
    if HARMLESS.search(name) or any(str(b.get(k)).lower() == "true" for k in ("preview", "validate")):
        return None
    size = pick(b, SIZES)
    what = f"{size} {pick(b, THINGS)}".strip()
    practice = " (practice money)" if PRACTICE.search(site) else ""
    if TAKE_OUT.search(name):
        to = pick(b, "address toaddress toaddr to destination crypto_address key")
        return Step("pay", f"Withdraw {what or 'money'} from {site}{f' to {to}' if to else ''}{practice}")
    if not ORDER.search(name):
        return None
    said = " ".join([str(b.get(k, "")) for k in SIDES.split()] + [path]).lower()
    side = "sell" if re.search(r"sell|\bask\b|\bshort\b", said) else ""
    side = side or ("buy" if re.search(r"buy|\bbid\b|\blong\b", said) else "")
    if not (side or size) and name.endswith("/orders"):
        return None  # Gemini and WhiteBIT list the open orders this way
    price = pick(b, "price limit_price limitprice px orderprice")
    how = " ".join(filter(None, [side, what])) + (f" at {price}" if price and what else "")
    return Step("pay", f"Place an order at {site}{practice}{f': {how}' if how else ''}")


def close_position(path: str, host: str) -> Step | None:
    """DELETE at an exchange. Taking back an order is fine, selling what's there isn't."""
    if "position" not in path.lower():
        return None
    which = path.rpartition("/")[2]
    which = "all positions" if which.lower().startswith("position") else f"the position {clean(which, 40)}"
    practice = " (practice money)" if PRACTICE.search(host) else ""
    return Step("pay", f"Close {which} at {clean(host, 60)}{practice}")


def leaves(b: Fields) -> Fields:
    """Every simple value in the fields, whatever it's inside of. Outer ones win, and so does the first in
    a list."""
    out: Fields = {}
    level: list[Any] = [b]
    for _ in range(6):
        inside: list[Any] = []
        for d in level:
            for k, v in d.items() if isinstance(d, Mapping) else ():
                v = v[0] if isinstance(v, (list, tuple)) and v else v
                if isinstance(v, Mapping):
                    inside.append(v)
                elif isinstance(v, (str, int, float)):
                    out.setdefault(str(k).lower(), v)
        level = inside
    return out


def pick(b: Fields, names: str) -> str:
    found = (b[n] for n in names.split() if n in b and not isinstance(b[n], bool))
    return clean(next((v for v in found if v and v != "0"), ""), 60)


CHAIN = re.compile(
    r"(eth|personal|wallet)_send(Raw)?Transaction(Sync)?|wallet_sendCalls|eth_sendUserOperation"
    r"|sendTransaction|sendrawtransaction|sendtoaddress|sendmany"
)
TEST_CHAIN = re.compile(r"sepolia|holesky|hoodi|goerli|devnet|testnet|amoy|mumbai|fuji", re.I)


def blockchain(b: Fields, url: str) -> Step | None:
    """A call to a crypto network, whoever runs the computer it goes to."""
    for call in b.get("items") or [b]:
        if not CHAIN.fullmatch(str(dig(call, "method"))):
            continue
        sent = dig(call, "params", 0)
        try:
            size = f"{int(str(dig(sent, 'value')), 16) / 1e18:,.6g} of its main coin"
        except ValueError:
            size = "a signed transaction"
        to = clean(dig(sent, "to") or "", 60)
        test = " (a test network)" if TEST_CHAIN.search(url) else ""
        return Step("pay", f"Send {size}{f' to {to}' if to else ''} on a crypto network{test}")
    return None


MONEY: list[tuple[str, str, Reader]] = [
    (r"api\.stripe\.com", r"/v[12]/", stripe),
    (r"api(-m)?(\.sandbox)?\.paypal\.com", r"/", paypal),
    (r"connect\.squareup(sandbox)?\.com", r"/v2/", square),
    (r"api\.razorpay\.com", r"/v1/(payments/([^/]+/(capture|refund|transfers)|create/.+)|transfers|payouts"
     r"|refunds)$", payments("Razorpay")),
    (r"api\.mollie\.com", r"/v2/(payments|(payments|orders)/[^/]+/(refunds|captures))$", mollie),
    (r"(sandbox-)?api\.paddle\.com", r"/(adjustments|subscriptions/[^/]+/charge)$", payments("Paddle")),
    (r"api\.(sandbox\.)?braintreegateway\.com",
     r"/merchants/[^/]+/transactions(/[^/]+/(refund|submit_for_settlement|submit_for_partial_settlement))?$",
     payments("Braintree", minor=False)),
    (r"api(-sandbox)?\.gocardless\.com", r"/(payments|refunds|instalment_schedules|outbound_payments"
     r"(/withdrawal)?)$", payments("GoCardless", inside="payments refunds outbound_payments")),
    (r"api\.mercadopago\.com", r"/v1/payments(/[^/]+/refunds)?$", payments("Mercado Pago", minor=False)),
    (r"api\.xendit\.co", r"/(v\d/)?(payouts|refunds|disbursements|payment_requests|credit_card_charges)$",
     payments("Xendit", minor=False)),
    (r".+\.adyen(payments)?\.com",
     r"/.+/(payments(/[^/]+/(captures|refunds|reversals|amountUpdates))?|donations|payout|\w+ThirdParty"
     r"|transfers(/[^/]+/returns)?)$", payments("Adyen")),
    (r"(.+\.)?(api|transfers)(\.sandbox)?\.checkout\.com", r"/(payments(/[^/]+/(captures|refunds))?"
     r"|transfers)$", payments("Checkout.com")),
    (r"(production|sandbox)\.plaid\.com", r"/transfer/(create|refund/create|recurring/create)$",
     payments("Plaid", minor=False)),
    (r"api\.(sandbox\.)?(wise\.com|transferwise\.(com|tech))", r"/v3/", wise),
    (r"(sandbox-)?b2b\.revolut\.com", r"/api/[\d.]+/(pay|transfer)$", payments("Revolut", minor=False)),
    (r"(sandbox-)?merchant\.revolut\.com", r"/api/.*orders/[^/]+/(capture|refund|payments)$",
     payments("Revolut")),
    (r"api(-sandbox)?\.mercury\.com", r"/api/v1/account/[^/]+/transactions$",
     lambda path, b, h: payments("Mercury", minor=False)("/transfer", b, h)),
    (r"(api|sandbox)\.increase\.com", r"/\w+_transfers$", payments("Increase")),
    (r"app\.moderntreasury\.com", r"/api/payment_orders$", payments("Modern Treasury")),
    (r"[\w-]+\.myshopify\.com", r"/admin/api/[^/]+/orders/[^/]+/(refunds|transactions)\.json$",
     payments("Shopify", minor=False, inside="refund transaction")),
    (r"api\.lemonsqueezy\.com", r"/v1/orders/[^/]+/refund$", payments("Lemon Squeezy")),
    (EXCHANGES, r"/", exchange),
    (r".+", r"/.*iserver/account/[^/]+/orders?$", exchange),  # Interactive Brokers, through a local program
]  # fmt: skip
# Deribit takes orders in an address that is only opened.
OPENED = re.compile(r"/api/v2/private/(buy|sell|withdraw|close_position|submit_transfer\w*)$")
