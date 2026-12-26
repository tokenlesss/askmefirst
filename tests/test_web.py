from __future__ import annotations

import asyncio
import base64
import http.client
import json
import sqlite3
import urllib.request
from email.message import EmailMessage

import pytest

import askmefirst
from askmefirst import _services, _web
from askmefirst._web import web_step

STRIPE_TEST = {"Authorization": "Bearer sk_test_abc"}

ASKS = [
    ("POST", "https://api.stripe.com/v1/charges", "amount=4900&currency=usd&customer=cus_9",
     {"Authorization": "Bearer sk_live_abc"}, "pay", "Charge cus_9 $49.00 (Stripe)"),
    ("POST", "https://api.stripe.com/v1/refunds", b"payment_intent=pi_1", STRIPE_TEST,
     "pay", "Refund the full amount for payment pi_1 (Stripe test mode, no real money)"),
    ("POST", "https://api.stripe.com/v1/payment_intents", "amount=500&currency=jpy&confirm=true",
     STRIPE_TEST, "pay", "Charge a customer ¥500 (Stripe test mode, no real money)"),
    ("POST", "https://api-m.paypal.com/v1/payments/payouts",
     {"items": [{"receiver": "dana@example.com", "amount": {"value": "12.5", "currency": "EUR"}}]},
     {}, "pay", "Send €12.50 to dana@example.com by PayPal"),
    ("POST", "https://api.twilio.com/2010-04-01/Accounts/AC1/Messages.json",
     "To=%2B15551234567&Body=On+my+way", {}, "send", 'Text +15551234567: "On my way"'),
    ("POST", "https://api.sendgrid.com/v3/mail/send",
     {"personalizations": [{"to": [{"email": f"{n}@example.com"} for n in range(340)]}],
      "subject": "Big sale"}, {},
     "send", 'Email 340 people (0@example.com, 1@example.com, 2@example.com, 3@example.com, 4@example.com and 335 more): "Big sale"'),
    ("POST", "https://api.resend.com/emails", {"to": "dana@example.com", "subject": "Hi"}, {},
     "send", 'Email dana@example.com: "Hi"'),
    ("POST", "https://slack.com/api/chat.postMessage", {"channel": "#general", "text": "Hello"}, {},
     "send", 'Post in Slack, #general: "Hello"'),
    ("POST", "https://discord.com/api/webhooks/123/abc", {"content": "Hi"}, {},
     "send", 'Post in Discord: "Hi"'),
    ("POST", "https://api.telegram.org/bot123:abc/sendMessage", {"chat_id": 1, "text": "Hi"}, {},
     "send", 'Send a Telegram message to 1: "Hi"'),
    ("POST", "https://api.x.com/2/tweets", {"text": "We launched"}, {},
     "publish", 'Post on X: "We launched"'),
    ("DELETE", "https://api.github.com/repos/me/shop", None, {},
     "delete", "Delete the GitHub repository me/shop"),
    ("DELETE", "https://api.notion.com/v1/blocks/9b2f?key=secret", None, {},
     "delete", "Delete /v1/blocks/9b2f at api.notion.com"),
    ("POST", "https://api.stripe.com/v1/charges/ch_1/capture/", None, STRIPE_TEST,
     "pay", "Take the payment ch_1 (Stripe test mode, no real money)"),
    ("POST", "https://api.stripe.com/v1/transfers/tr_1/reversals", "amount=500&currency=usd", {},
     "pay", "Take back $5.00 of the transfer tr_1 (Stripe)"),
    ("POST", "https://api.stripe.com/v2/money_management/outbound_payments",
     {"amount": {"value": 1000, "currency": "usd"}, "to": {"recipient": "acct_1"}}, {},
     "pay", "Move $10.00 to acct_1 (Stripe)"),
    ("POST", "https://api-m.paypal.com/v2/payments/authorizations/A-1/capture", None, {},
     "pay", "Take the PayPal payment A-1"),
    ("POST", "https://api-m.paypal.com/v2/invoicing/invoices/INV2-A/send", {}, {},
     "send", "Send the PayPal invoice INV2-A"),
    ("POST", "https://connect.squareup.com/v2/payments/p1/complete", {}, {},
     "pay", "Take the payment p1 (Square)"),
    ("POST", "https://api.dublin.ie1.twilio.com/2010-04-01/Accounts/AC1/Messages", "To=%2B1555&Body=Hi", {},
     "send", 'Text +1555: "Hi"'),
    ("POST", "https://verify.twilio.com/v2/Services/VA1/Verifications", "To=%2B1555&Channel=sms", {},
     "send", "Send a login code to +1555"),
    ("POST", "https://api.resend.com/emails/batch",
     [{"to": ["a@example.com"], "subject": "Hi"}, {"to": "b@example.com", "subject": "Hi"}], {},
     "send", 'Email a@example.com and b@example.com: "Hi" (2 separate emails)'),
    ("POST", "https://api.postmarkapp.com/email", {"To": "a@example.com", "Subject": "Hi"}, {},
     "send", 'Email a@example.com: "Hi"'),
    ("POST", "https://api.eu.mailgun.net/v3/mg.example.com/messages",
     '--x\r\nContent-Disposition: form-data; name="to"\r\n\r\na@example.com\r\n--x\r\nContent-Disposition: '
     'form-data; name="subject"\r\nContent-Type: text/plain\r\n\r\nHi\r\n--x--', {},
     "send", 'Email a@example.com: "Hi"'),
    ("POST", "https://api.brevo.com/v3/smtp/email", {"to": [{"email": "a@example.com"}], "subject": "Hi"}, {},
     "send", 'Email a@example.com: "Hi"'),
    ("POST", "https://us1.api.mailchimp.com/3.0/campaigns/c1/actions/send", None, {},
     "send", "Send an email campaign (Mailchimp)"),
    ("POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages/batchDelete", {"ids": ["1", "2"]}, {},
     "delete", "Delete 2 emails from Gmail for good"),
    ("POST", "https://www.googleapis.com/calendar/v3/calendars/primary/events?sendUpdates=all",
     {"summary": "Lunch", "attendees": [{"email": "a@example.com"}]}, {},
     "send", 'Invite a@example.com to a meeting: "Lunch"'),
    ("POST", "https://www.googleapis.com/drive/v3/files/f1/permissions", {"type": "anyone", "role": "reader"}, {},
     "publish", "Let anyone with the link open a file in Google Drive"),
    ("POST", "https://graph.microsoft.com/v1.0/me/sendMail",
     {"message": {"subject": "Hi", "toRecipients": [{"emailAddress": {"address": "a@example.com"}}]}}, {},
     "send", 'Email a@example.com: "Hi"'),
    ("POST", "https://graph.microsoft.com/v1.0/me/messages/m1/reply", {"comment": "Yes"}, {},
     "send", 'Reply to an email: "Yes"'),
    ("POST", "https://graph.microsoft.com/v1.0/teams/t/channels/c/messages", {"body": {"content": "<p>Hi</p>"}}, {},
     "send", 'Post in Teams: "Hi"'),
    ("GET", "https://slack.com/api/chat.postMessage?channel=C1&text=Hi", None, {},
     "send", 'Post in Slack, C1: "Hi"'),
    ("POST", "https://slack.com/api/chat.postEphemeral", {"channel": "C1", "text": "Hi"}, {},
     "send", 'Post in Slack, C1: "Hi"'),
    ("POST", "https://hooks.slack.com/triggers/T1/2/x", {"text": "Hi"}, {},
     "send", 'Post in Slack, a channel: "Hi"'),
    ("POST", "https://slack.com/api/files.delete", {"file": "F1"}, {}, "delete", "Delete the Slack file F1"),
    ("POST", "https://slack.com/api/chat.delete", {"channel": "C1"}, {}, "delete", "Delete a Slack message in C1"),
    ("POST", "https://discord.com/api/v10/channels/1/messages/bulk-delete", {"messages": ["1", "2", "3"]}, {},
     "delete", "Delete 3 messages in Discord"),
    ("POST", "https://canary.discord.com/api/webhooks/1/x", {"embeds": [{"title": "Hi"}]}, {},
     "send", 'Post in Discord: "Hi"'),
    ("GET", "https://api.telegram.org/bot1:a/sendMessage?chat_id=1&text=Hi", None, {},
     "send", 'Send a Telegram message to 1: "Hi"'),
    ("POST", "https://api.telegram.org/bot1:a/deleteMessage", {"chat_id": 1}, {},
     "delete", "Delete a Telegram message"),
    ("POST", "https://graph.facebook.com/v22.0/1/messages",
     {"messaging_product": "whatsapp", "to": "1555", "text": {"body": "Hi"}}, {}, "send", 'WhatsApp 1555: "Hi"'),
    ("POST", "https://graph.instagram.com/v22.0/1/media_publish", {"creation_id": 1}, {},
     "publish", "Post on Instagram"),
    ("POST", "https://api.linkedin.com/v2/posts", {"commentary": "Hi"}, {}, "publish", 'Post on LinkedIn: "Hi"'),
    ("POST", "https://pds.example.com/xrpc/com.atproto.repo.createRecord",
     {"collection": "app.bsky.feed.post", "record": {"text": "Hi"}}, {}, "publish", 'Post on Bluesky: "Hi"'),
    ("POST", "https://oauth.reddit.com/api/submit/", "title=Hi&sr=python", {}, "publish", 'Post on Reddit: "Hi"'),
    ("POST", "https://mastodon.social/api/v1/statuses", {"status": "Hi"}, {}, "publish", 'Post on Mastodon: "Hi"'),
    ("POST", "https://api.github.com/repos/me/shop/releases", {"tag_name": "v1"}, {},
     "publish", "Publish a GitHub release: me/shop v1"),
    ("PATCH", "https://api.github.com/repos/me/shop", {"private": False}, {},
     "publish", "Make the GitHub repository me/shop public"),
    ("POST", "https://api.github.com/user/repos", {"name": "shop"}, {},
     "publish", "Create a public GitHub repository: shop"),
    ("POST", "https://api.github.com/graphql", {"query": "mutation { deleteIssue(input: {issueId: 1}) { id } }"}, {},
     "delete", "Delete issue at api.github.com"),
    ("POST", "https://upload.pypi.org/legacy/",
     '--x\r\nContent-Disposition: form-data; name="name"\r\n\r\nshop\r\n--x--', {},
     "publish", "Publish a package to PyPI: shop"),
    ("POST", "https://photos.s3.us-east-1.amazonaws.com/?delete", "<Delete/>", {},
     "delete", "Delete files from the Amazon S3 bucket photos"),
    ("POST", "https://dynamodb.us-east-1.amazonaws.com/", {"TableName": "users"},
     {"X-Amz-Target": "DynamoDB_20120810.DeleteTable"}, "delete", "Delete table (users) on Amazon DynamoDB"),
    ("POST", "https://ec2.us-east-1.amazonaws.com/", "Action=TerminateInstances&InstanceId.1=i-1", {},
     "delete", "Terminate instances (i-1) on Amazon"),
    ("POST", "https://sns.us-east-1.amazonaws.com/", "Action=Publish&PhoneNumber=%2B1555&Message=Hi", {},
     "send", 'Send a message with Amazon SNS to +1555: "Hi"'),
    ("POST", "https://email.us-east-1.amazonaws.com/v2/email/outbound-emails",
     {"Destination": {"ToAddresses": ["a@example.com"]}, "Content": {"Simple": {"Subject": {"Data": "Hi"}}}}, {},
     "send", 'Email a@example.com: "Hi"'),
    ("DELETE", "https://api.openai.com/v1/vector_stores/vs_1", None, {},
     "delete", "Delete /v1/vector_stores/vs_1 at api.openai.com"),
    ("POST", "https://idx.svc.pinecone.io/vectors/delete", {"deleteAll": True}, {},
     "delete", "Delete /vectors/delete at idx.svc.pinecone.io"),
    ("POST", "http://localhost:9200/users/_delete_by_query", {}, {},
     "delete", "Delete /users/_delete_by_query at localhost"),
    # Payments
    ("POST", "https://api.razorpay.com/v1/payments/pay_1/refund", {"amount": 50000, "currency": "INR"}, {},
     "pay", "Refund ₹500.00 (Razorpay)"),
    ("POST", "https://api.razorpay.com/v1/payments/pay_1/capture", {"amount": 50000, "currency": "INR"}, {},
     "pay", "Take ₹500.00 of a payment (Razorpay)"),
    ("POST", "https://api.mollie.com/v2/payments/tr_1/refunds", {"amount": {"currency": "EUR", "value": "5.95"}}, {},
     "pay", "Refund €5.95 (Mollie)"),
    ("POST", "https://api.mollie.com/v2/payments",
     {"amount": {"currency": "EUR", "value": "9.00"}, "sequenceType": "recurring"}, {}, "pay", "Charge €9.00 (Mollie)"),
    ("POST", "https://checkout-test.adyen.com/v72/payments/883/refunds",
     {"amount": {"value": 2500, "currency": "EUR"}}, {}, "pay", "Refund €25.00 (Adyen)"),
    ("POST", "https://api.gocardless.com/payments",
     {"payments": {"amount": 100, "currency": "GBP", "links": {"mandate": "MD1"}}}, {},
     "pay", "Charge £1.00 (GoCardless)"),
    ("POST", "https://api.mercadopago.com/v1/payments", {"transaction_amount": 58.8, "description": "Shirt"}, {},
     "pay", "Charge 58.80 (Mercado Pago)"),
    ("POST", "https://api.transferwise.com/v3/profiles/1/transfers/55/payments", {"type": "BALANCE"}, {},
     "pay", "Pay for the transfer 55 (Wise)"),
    ("POST", "https://b2b.revolut.com/api/1.0/pay",
     {"receiver": {"counterparty_id": "c-1"}, "amount": 20, "currency": "GBP"}, {},
     "pay", "Send £20.00 to c-1 (Revolut)"),
    ("POST", "https://api.mercury.com/api/v1/account/a1/transactions", {"recipientId": "r-1", "amount": 12.5}, {},
     "pay", "Send 12.50 to r-1 (Mercury)"),
    ("POST", "https://shop.myshopify.com/admin/api/2026-10/orders/9/refunds.json",
     {"refund": {"currency": "USD", "note": "broken"}}, {}, "pay", "Refund a payment (Shopify)"),
    ("POST", "https://shop.myshopify.com/admin/api/2026-10/graphql.json",
     {"query": "mutation { refundCreate(input: {orderId: 1}) { refund { id } } }"}, {},
     "pay", "Refund create at shop.myshopify.com"),
    # Trading
    ("POST", "https://api.binance.com/api/v3/order", "symbol=BTCUSDT&side=SELL&type=MARKET&quantity=0.5", {},
     "pay", "Place an order at api.binance.com: sell 0.5 BTCUSDT"),
    ("POST", "https://api.binance.com/api/v3/order?symbol=BTCUSDT&side=BUY&type=LIMIT&quantity=1&price=70000", None,
     {}, "pay", "Place an order at api.binance.com: buy 1 BTCUSDT at 70000"),
    ("POST", "https://testnet.binance.com/api/v3/orderList/oco", {"symbol": "BTCUSDT"}, {},
     "pay", "Place an order at testnet.binance.com (practice money): BTCUSDT"),
    ("POST", "https://api.binance.com/sapi/v1/margin/order", {"symbol": "BTCUSDT", "side": "BUY"}, {},
     "pay", "Place an order at api.binance.com: buy BTCUSDT"),
    ("POST", "https://api.binance.com/sapi/v1/capital/withdraw/apply",
     {"coin": "BTC", "amount": 2, "address": "bc1q"}, {}, "pay", "Withdraw 2 BTC from api.binance.com to bc1q"),
    ("POST", "https://api.coinbase.com/api/v3/brokerage/orders",
     {"product_id": "BTC-USD", "side": "BUY", "order_configuration": {"market_market_ioc": {"quote_size": "10"}}}, {},
     "pay", "Place an order at api.coinbase.com: buy 10 BTC-USD"),
    ("POST", "https://api.coinbase.com/v2/accounts/a1/transactions",
     {"type": "send", "to": "0xabc", "amount": "0.1", "currency": "ETH"}, {},
     "pay", "Withdraw 0.1 ETH from api.coinbase.com to 0xabc"),
    ("POST", "https://api.kraken.com/0/private/AddOrder", "pair=XBTUSD&type=buy&ordertype=market&volume=1.25", {},
     "pay", "Place an order at api.kraken.com: buy 1.25 XBTUSD"),
    ("POST", "https://api.kraken.com/0/private/Withdraw", "asset=XBT&key=my+wallet&amount=0.7", {},
     "pay", "Withdraw 0.7 XBT from api.kraken.com to my wallet"),
    ("POST", "https://api.gemini.com/v1/order/new", None,
     {"X-GEMINI-PAYLOAD": base64.b64encode(b'{"symbol": "btcusd", "amount": "5", "side": "buy"}').decode()},
     "pay", "Place an order at api.gemini.com: buy 5 btcusd"),
    ("GET", "https://www.deribit.com/api/v2/private/buy?instrument_name=ETH-PERPETUAL&amount=40&type=market", None, {},
     "pay", "Place an order at www.deribit.com: buy 40 ETH-PERPETUAL"),
    ("POST", "https://api.hyperliquid.xyz/exchange", {"action": {"type": "order", "orders": [{"a": 0}]}}, {},
     "pay", "Place an order at api.hyperliquid.xyz"),
    ("POST", "https://api.hyperliquid.xyz/exchange",
     {"action": {"type": "withdraw3", "amount": "5", "destination": "0xabc"}}, {},
     "pay", "Withdraw 5 from api.hyperliquid.xyz to 0xabc"),
    ("POST", "https://paper-api.alpaca.markets/v2/orders",
     {"symbol": "AAPL", "qty": 1, "side": "buy", "type": "market"}, {},
     "pay", "Place an order at paper-api.alpaca.markets (practice money): buy 1 AAPL"),
    ("DELETE", "https://api.alpaca.markets/v2/positions/AAPL", None, {},
     "pay", "Close the position AAPL at api.alpaca.markets"),
    ("DELETE", "https://api.alpaca.markets/v2/positions?cancel_orders=true", None, {},
     "pay", "Close all positions at api.alpaca.markets"),
    ("POST", "https://api.schwabapi.com/trader/v1/accounts/1/orders",
     {"orderType": "MARKET", "orderLegCollection":
      [{"instruction": "BUY", "quantity": 15, "instrument": {"symbol": "XYZ", "assetType": "EQUITY"}}]}, {},
     "pay", "Place an order at api.schwabapi.com: buy 15 XYZ"),
    ("POST", "https://api.elections.kalshi.com/trade-api/v2/portfolio/orders",
     {"ticker": "KXBTC", "action": "buy", "side": "yes", "count": 3}, {},
     "pay", "Place an order at api.elections.kalshi.com: buy 3 KXBTC"),
    ("POST", "https://clob.polymarket.com/order", {"order": {"tokenId": "7", "side": "SELL"}, "orderType": "GTC"}, {},
     "pay", "Place an order at clob.polymarket.com: sell"),
    ("POST", "https://localhost:5000/v1/api/iserver/account/U1/orders",
     {"orders": [{"conid": 265598, "side": "BUY", "quantity": 5}]}, {}, "pay", "Place an order at localhost: buy 5"),
    # Crypto networks
    ("POST", "https://mainnet.infura.io/v3/key",
     {"jsonrpc": "2.0", "method": "eth_sendRawTransaction", "params": ["0xf86c"], "id": 1}, {},
     "pay", "Send a signed transaction on a crypto network"),
    ("POST", "https://sepolia.infura.io/v3/key",
     [{"method": "eth_chainId"},
      {"method": "eth_sendTransaction", "params": [{"to": "0xabc", "value": "0x16345785d8a0000"}]}], {},
     "pay", "Send 0.1 of its main coin to 0xabc on a crypto network (a test network)"),
    ("POST", "https://api.mainnet-beta.solana.com", {"method": "sendTransaction", "params": ["AbC", {}]}, {},
     "pay", "Send a signed transaction on a crypto network"),
    # More mail and messages
    ("POST", "https://api.mailjet.com/v3.1/send",
     {"Messages": [{"To": [{"Email": "a@example.com"}], "Subject": "Hi", "TextPart": "Hello"}]}, {},
     "send", 'Email a@example.com: "Hi"'),
    ("POST", "https://api.sparkpost.com/api/v1/transmissions",
     {"recipients": [{"address": {"email": "a@example.com"}}], "content": {"subject": "Hi"}}, {},
     "send", 'Email a@example.com: "Hi"'),
    ("POST", "https://a.klaviyo.com/api/campaign-send-jobs", {"data": {}}, {}, "send", "Send an email campaign (Klaviyo)"),
    ("POST", "https://app.loops.so/api/v1/transactional", {"email": "a@example.com", "transactionalId": "t1"}, {},
     "send", 'Email a@example.com: "t1"'),
    ("POST", "https://api.telnyx.com/v2/messages", {"to": "+1555", "text": "Hi"}, {},
     "send", 'Send a message to +1555 with Telnyx: "Hi"'),
    ("POST", "https://api.telnyx.com/v2/calls", {"to": "+1555"}, {}, "send", "Phone +1555 (Telnyx)"),
    ("POST", "https://acme.webhook.office.com/webhookb2/x", {"text": "Hi"}, {},
     "send", 'Send a message with Teams: "Hi"'),
    ("POST", "https://chat.googleapis.com/v1/spaces/A/messages?key=x", {"text": "Hi"}, {},
     "send", 'Send a message with Google Chat: "Hi"'),
    ("POST", "https://api.line.me/v2/bot/message/push", {"to": "U1", "messages": [{"type": "text", "text": "Hi"}]}, {},
     "send", 'Send a message to U1 with LINE: "Hi"'),
    ("POST", "https://onesignal.com/api/v1/notifications", {"contents": {"en": "Hi"}, "included_segments": ["All"]},
     {}, "send", 'Send a message with OneSignal: "Hi"'),
    ("POST", "https://fcm.googleapis.com/v1/projects/p/messages:send",
     {"message": {"topic": "news", "notification": {"title": "Hi"}}}, {},
     "send", 'Send a message to news with Firebase: "Hi"'),
    ("POST", "https://chat.example.com/api/v4/posts", {"channel_id": "c", "message": "Hi"}, {},
     "send", 'Send a message with Mattermost: "Hi"'),
    ("POST", "https://chat.example.com/api/v1/chat.postMessage", {"channel": "#a", "text": "Hi"}, {},
     "send", 'Send a message to #a with Rocket.Chat: "Hi"'),
    ("PUT", "https://matrix.example.com/_matrix/client/v3/rooms/!a:x/send/m.room.message/1", {"body": "Hi"}, {},
     "send", 'Send a message with Matrix: "Hi"'),
    ("POST", "https://acme.zulipchat.com/api/v1/messages", "type=stream&to=general&content=Hi", {},
     "send", 'Send a message to general with Zulip: "Hi"'),
    ("PUT", "https://acme.zendesk.com/api/v2/tickets/1.json", {"ticket": {"comment": {"body": "Hi", "public": True}}},
     {}, "send", 'Answer a customer in Zendesk: "Hi"'),
    ("POST", "https://api.intercom.io/conversations/1/reply", {"message_type": "comment", "body": "<p>Hi</p>"}, {},
     "send", 'Send a message with Intercom: "Hi"'),
    ("POST", "https://blog.example.com/wp-json/wp/v2/posts", {"title": "Hello", "status": "publish"}, {},
     "publish", 'Publish on a WordPress site: "Hello"'),
    ("POST", "https://dev.to/api/articles", {"article": {"title": "Hello", "published": True}}, {},
     "publish", 'Publish on dev.to: "Hello"'),
    ("POST", "https://api.sendgrid.com/v3/mail/send", '{"personalizations": 5}', {},
     "send", "Use api.sendgrid.com, with details that askmefirst can't read"),
]  # fmt: skip

FINE = [
    ("GET", "https://api.stripe.com/v1/charges"),
    ("POST", "https://api.anthropic.com/v1/messages"),
    ("POST", "https://api.openai.com/v1/responses"),
    ("DELETE", "https://api.openai.com/v1/files/f1"),
    ("POST", "https://api.stripe.com/v1/customers"),
    ("POST", "https://api.stripe.com/v1/payment_intents"),
    ("POST", "https://slack.com/api/conversations.list"),
    ("POST", "https://api.stripe.com.evil.example/v1/charges"),
    ("POST", "https://example.com/search"),
    ("POST", "https://api.telegram.org/bot1:a/sendChatAction"),
    ("GET", "https://api.telegram.org/bot1:a/getUpdates"),
    ("GET", "https://slack.com/api/conversations.history?channel=C1"),
    ("DELETE", "https://api.openai.com/v1/responses/r1"),
    ("DELETE", "https://api.openai.com/v1/vector_stores/vs_1/files/f1"),
    ("POST", "https://www.googleapis.com/calendar/v3/calendars/primary/events"),
    ("POST", "https://api.github.com/repos/me/shop/issues"),
    ("POST", "https://api.github.com/graphql"),
    ("POST", "https://dynamodb.us-east-1.amazonaws.com/"),
    ("POST", "https://sqs.us-east-1.amazonaws.com/?Action=DeleteMessage"),
    ("GET", "https://photos.s3.amazonaws.com/?delete"),
    ("POST", "https://bsky.social/xrpc/com.atproto.server.createSession"),
    ("PUT", "https://registry.npmjs.org/-/user/x"),
    ("POST", "https://example.com/undelete"),
    ("DELETE", "https://api.binance.com/api/v3/order"),
    ("DELETE", "https://api.alpaca.markets/v2/orders/1"),
    ("POST", "https://api.binance.com/api/v3/order/test"),
    ("POST", "https://api.binance.com/fapi/v1/leverage"),
    ("POST", "https://api.binance.com/sapi/v1/asset/transfer"),
    ("POST", "https://api.bybit.com/v5/order/cancel"),
    ("POST", "https://api.bitfinex.com/v2/auth/r/orders"),
    ("POST", "https://api.coinbase.com/api/v3/brokerage/orders/preview"),
    ("POST", "https://api.coinbase.com/api/v3/brokerage/orders/batch_cancel"),
    ("POST", "https://api.coinbase.com/v2/accounts/a1/transactions"),
    ("POST", "https://api.kraken.com/0/private/OpenOrders"),
    ("POST", "https://api.kraken.com/0/private/QueryOrders"),
    ("POST", "https://api.kraken.com/0/private/WithdrawStatus"),
    ("POST", "https://api.kraken.com/0/private/TradesHistory"),
    ("POST", "https://api.kraken.com/0/private/AddOrder?validate=true"),
    ("POST", "https://api.gemini.com/v1/orders"),
    ("POST", "https://api.crypto.com/exchange/v1/private/get-open-orders"),
    ("POST", "https://www.bitstamp.net/api/v2/withdrawal-requests"),
    ("POST", "https://www.bitstamp.net/api/v2/open_orders/all"),
    ("POST", "https://api.lbank.info/v2/orders_info.do"),
    ("POST", "https://api.lbank.info/v2/supplement/withdraws.do"),
    ("POST", "https://whitebit.com/api/v4/trade-account/balance"),
    ("POST", "https://whitebit.com/api/v4/orders?market=BTC_USDT&limit=50"),
    ("POST", "https://api.luno.com/api/1/stoporder"),  # cancels an order
    ("POST", "https://api.hyperliquid.xyz/info"),
    ("POST", "https://api.hyperliquid.xyz/exchange"),
    ("GET", "https://www.deribit.com/api/v2/private/get_open_orders_by_currency"),
    ("GET", "https://api.kraken.com/0/public/Trades"),
    ("POST", "https://api.mollie.com/v2/payments"),
    ("POST", "https://api.razorpay.com/v1/orders"),
    ("POST", "https://api.transferwise.com/v1/transfers"),
    ("POST", "https://acme.zendesk.com/api/v2/tickets"),
    ("POST", "https://blog.example.com/wp-json/wp/v2/posts"),
    ("POST", "https://dev.to/api/articles"),
    ("POST", "https://example.com/api/v1/messages"),
    ("HEAD", "https://example.com/"),
    ("POST", "not a url"),
    ("POST", "https://[::1"),
]


@pytest.mark.parametrize("method, url, body, headers, kind, what", ASKS)
def test_asks(method, url, body, headers, kind, what):
    if isinstance(body, (dict, list)):
        body = json.dumps(body)
    step = web_step(method, url, body, headers)
    assert step and (step.kind, step.what) == (kind, what)


@pytest.mark.parametrize("method, url", FINE)
def test_fine(method, url):
    assert web_step(method, url, "{}") is None


@pytest.mark.parametrize(
    "url, body",
    [
        ("https://mainnet.infura.io/v3/key", {"method": "eth_call", "params": []}),
        ("https://mainnet.infura.io/v3/key", {"method": "eth_getTransactionReceipt", "params": ["0x1"]}),
        ("http://127.0.0.1:8545", {"method": "eth_sendTransaction", "params": [{"value": "0x1"}]}),  # Hardhat
        ("https://api.example.com/run", {"method": "send_report", "params": []}),
        ("https://api.hyperliquid.xyz/exchange", {"action": {"type": "cancel", "cancels": [{"a": 0}]}}),
        ("https://api.hyperliquid.xyz/exchange", {"action": {"type": "updateLeverage", "leverage": 5}}),
        (
            "https://sandbox.tradier.com/v1/accounts/1/orders",
            {"symbol": "SPY", "side": "buy", "preview": "true"},
        ),
        (
            "https://acme.zendesk.com/api/v2/tickets/1",
            {"ticket": {"comment": {"body": "Hi", "public": False}}},
        ),
        ("https://api.intercom.io/conversations/1/reply", {"message_type": "note", "body": "Hi"}),
        ("https://blog.example.com/wp-json/wp/v2/posts", {"title": "Hello", "status": "draft"}),
        ("https://dev.to/api/articles", {"article": {"title": "Hello", "published": False}}),
        (
            "https://shop.myshopify.com/admin/api/2026-10/graphql.json",
            {"query": "{ orders(first: 5) { id } }"},
        ),
    ],
)
def test_fine_because_of_what_is_in_it(url, body):
    assert web_step("POST", url, json.dumps(body)) is None


def test_gmail_reads_the_real_message():
    m = EmailMessage()
    m["To"], m["Cc"], m["Subject"] = "Dana <dana@example.com>", "sam@example.com", "Lunch"
    m.set_content("Noon?")
    raw = base64.urlsafe_b64encode(bytes(m)).decode().rstrip("=")
    step = web_step(
        "POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages/send", json.dumps({"raw": raw})
    )
    assert step and step.what == 'Email Dana <dana@example.com> and sam@example.com: "Lunch"'
    assert step.detail == "Noon?"


FORM = {"amount": "4900", "currency": "usd", "customer": "cus_9"}


def with_requests(method, url, data):
    import requests

    requests.request(method, url, data=data)


def with_urllib(method, url, data):
    from urllib.parse import urlencode

    body = urlencode(data).encode() if data else None
    urllib.request.urlopen(urllib.request.Request(url, data=body, method=method)).read()


def with_http_client(method, url, data):
    from urllib.parse import urlencode, urlsplit

    at = urlsplit(url)
    conn = http.client.HTTPConnection(at.hostname, at.port)
    conn.request(
        method, at.path, urlencode(data or {}), {"Content-Type": "application/x-www-form-urlencoded"}
    )
    conn.getresponse().read()


def with_httpx(method, url, data):
    import httpx

    httpx.request(method, url, data=data)


def with_httpx_async(method, url, data):
    import httpx

    async def go():
        async with httpx.AsyncClient() as c:
            await c.request(method, url, data=data)

    asyncio.run(go())


def with_aiohttp(method, url, data):
    import aiohttp

    async def go():
        connector = aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver())
        async with aiohttp.ClientSession(connector=connector) as s, s.request(method, url, data=data) as r:
            await r.read()

    asyncio.run(go())


@pytest.mark.parametrize(
    "send",
    [with_requests, with_urllib, with_http_client, with_httpx, with_httpx_async, with_aiohttp],
)
def test_every_web_library_asks_once_and_obeys(owner, web, send):
    charge = f"http://api.stripe.com:{web.port}/v1/charges"
    user = f"http://api.example.com:{web.port}/users/1"
    send("GET", f"http://example.com:{web.port}/", None)
    assert owner.asked == []
    owner.says = False
    with pytest.raises(askmefirst.NotApproved):
        send("POST", charge, FORM)
    with pytest.raises(askmefirst.NotApproved):
        send("DELETE", user, None)
    assert [m for m, *_ in web] == ["GET"]
    assert owner.questions == ["Charge cus_9 $49.00 (Stripe)", "Delete /users/1 at api.example.com"]
    askmefirst.on(answer=owner)
    owner.says = True
    send("POST", charge, FORM)
    assert [m for m, *_ in web] == ["GET", "POST"]
    assert b"amount=4900" in web[-1][2]
    assert len(owner.asked) == 3


def test_urllib3_without_requests(owner, web):
    urllib3 = pytest.importorskip("urllib3")
    owner.says = False
    with pytest.raises(askmefirst.NotApproved):
        urllib3.PoolManager().request("DELETE", f"http://api.example.com:{web.port}/users/1")
    assert web == [] and len(owner.asked) == 1


def test_email(owner, monkeypatch):
    import smtplib

    class Socketless(smtplib.SMTP):
        sent: list = []  # noqa: RUF012

        def mail(self, *a):
            return 250, b"ok"

        def rcpt(self, to, *a):
            self.sent.append(to)
            return 250, b"ok"

        def data(self, msg):
            return 250, b"ok"

        def ehlo_or_helo_if_needed(self):
            pass

    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = "me@example.com", "dana@example.com", "Your refund"
    m["Bcc"] = "sam@example.com"
    m.set_content("It's on the way.")
    owner.says = False
    with pytest.raises(askmefirst.NotApproved):
        Socketless().send_message(m)
    assert Socketless.sent == []
    owner.says = True
    askmefirst.on(answer=owner)
    Socketless().send_message(m)
    assert sorted(Socketless.sent) == ["dana@example.com", "sam@example.com"]
    assert owner.questions == ['Email dana@example.com and sam@example.com: "Your refund"'] * 2
    assert owner.asked[0].detail == "It's on the way."


def make_shop():
    with sqlite3.connect("shop.db") as db:
        db.execute("CREATE TABLE customers (id INTEGER, name TEXT)")
        db.executemany("INSERT INTO customers VALUES (?, ?)", [(n, "x") for n in range(1204)])
    db.close()


@pytest.mark.parametrize("way", ["connection", "cursor", "script"])
def test_sqlite(folder, way):
    make_shop()
    asked = []

    def says(step):
        asked.append(step.what)
        return False

    askmefirst.on(answer=says)
    db = sqlite3.connect("shop.db")
    run = {
        "connection": db.execute,
        "cursor": db.cursor().execute,
        "script": db.executescript,
    }[way]
    run("SELECT 1")
    db.execute("DELETE FROM customers WHERE id = 3")
    with pytest.raises(askmefirst.NotApproved):
        run("DELETE FROM customers")
    assert asked == ["Delete every row in customers (1,203 rows) in shop.db"]
    assert db.execute("SELECT count(*) FROM customers").fetchone()[0] == 1203
    db.close()


def test_sqlite_in_memory_or_made_by_this_run_is_fine(owner):
    for name in (":memory:", "new.db"):
        db = sqlite3.connect(name)
        db.execute("CREATE TABLE t (a)")
        db.execute("DROP TABLE t")
        db.close()
    assert owner.asked == []


def test_sqlite_by_an_address_or_attached(folder):
    make_shop()
    asked = []
    askmefirst.on(answer=lambda step: asked.append(step.what))
    db = sqlite3.connect(f"{(folder / 'shop.db').as_uri()}?mode=rw", uri=True)
    with pytest.raises(askmefirst.NotApproved):
        db.execute("DROP TABLE customers")
    db.close()
    db = sqlite3.connect(":memory:")
    db.execute("ATTACH DATABASE 'shop.db' AS shop")
    with pytest.raises(askmefirst.NotApproved):
        db.cursor().executescript("DROP TABLE shop.customers;")
    db.close()
    assert asked == [
        "Delete the whole table customers (1,204 rows) in shop.db",
        "Delete the whole table shop.customers (1,204 rows)",
    ]


def test_sqlalchemy(owner):
    sqlalchemy = pytest.importorskip("sqlalchemy")
    askmefirst.off()
    make_shop()
    askmefirst.on(answer=owner)
    owner.says = False
    engine = sqlalchemy.create_engine("sqlite:///shop.db")
    with pytest.raises(askmefirst.NotApproved), engine.begin() as c:
        c.execute(sqlalchemy.text("DROP TABLE customers"))
    assert owner.questions == ["Delete the whole table customers (1,204 rows) in shop.db"]


def test_attached_files_are_named(owner, web):
    import smtplib
    from email.message import EmailMessage

    import requests

    owner.says = False
    message = EmailMessage()
    message["To"], message["Subject"] = "dana@example.com", "Hello"
    message.set_content("Hi")
    message.add_attachment(b"a,b", maintype="text", subtype="csv", filename="customers.csv")
    with pytest.raises(askmefirst.NotApproved):
        smtplib.SMTP().sendmail("me@example.com", ["dana@example.com"], message.as_bytes())
    chat = "https://api.telegram.org/bot1:a/sendDocument"
    with pytest.raises(askmefirst.NotApproved):
        requests.post(chat, data={"chat_id": "@team"}, files={"document": ("keys.txt", b"x")})
    assert owner.questions == [
        'Email dana@example.com: "Hello", with customers.csv attached',
        "Send a Telegram message to @team, with keys.txt attached",
    ]
    assert owner.asked[0].alike == "every email with files attached"  # yes to all emails isn't yes to this


def test_many_emails_at_once():
    def said(to, **more):
        return _services.email_step(to, "Hi", **more).what

    team = [f"{n}@acme.com" for n in range(20)]
    assert said([*team, "boss@rival.com"]) == 'Email 21 people (boss@rival.com and 20 at acme.com): "Hi"'
    assert said(team[:4]) == 'Email 4 people (0@acme.com, 1@acme.com, 2@acme.com and 3@acme.com): "Hi"'
    everywhere = [f"me@{n}.com" for n in range(300)]
    assert said(everywhere).endswith('8.com, me@9.com, me@10.com and 289 others): "Hi"')
    step = _web.web_step(
        "POST",
        "https://api.resend.com/emails/batch",
        [{"to": "a@x.com", "subject": "Hello"}, {"to": "b@x.com", "subject": "You're fired"}],
        {},
    )
    assert step.what == ('Email a@x.com and b@x.com: "Hello" (2 separate emails, also about "You\'re fired")')


def test_yes_to_all_deletes_stays_with_one_kind_of_thing():
    alike = {
        "/users/1": "every delete in /users at api.example.com",
        "/repos/me/shop2/issues/comments/9": "every delete in /repos/me/shop2/issues/comments at api.example.com",
        "/v1/customers/cus_12ab/cards/3": "every delete in /v1/customers/*/cards at api.example.com",
        "/users": "",
    }
    for path, words in alike.items():
        assert web_step("DELETE", f"https://api.example.com{path}").alike == words
    step = web_step("DELETE", "https://api.example.com/users?all=true&api_key=abc")
    assert step.what == "Delete /users?all=true at api.example.com"
