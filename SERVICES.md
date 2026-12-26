# What askmefirst knows

askmefirst asks before these. If something is missing, put `@askmefirst.ask_first("...")` on your own function, or [open an issue](https://github.com/tokenlesss/askmefirst/issues).

A `DELETE` request to any web service leads to a question too, whether it's listed here or not. The exceptions are AI services, where only deletes of stored data count, and orders at an exchange, which can be placed again.

## Web services

It makes no difference which package your agent uses: `requests`, `httpx`, `aiohttp`, `urllib`, or the service's own.

| | |
|---|---|
| **Payments** | Adyen, Braintree, Checkout.com, GoCardless, Increase, Lemon Squeezy, Mercado Pago, Mercury, Modern Treasury, Mollie, Paddle, PayPal, Plaid, Razorpay, Revolut, Shopify, Square, Stripe, Wise, Xendit |
| **Brokers** | Alpaca, Interactive Brokers, Kalshi, OANDA, Polymarket, Robinhood, Schwab, Tradier |
| **Crypto exchanges** | Backpack, Binance, BingX, bitFlyer, Bitfinex, Bitget, Bithumb, BitMEX, Bitstamp, Bitvavo, BTC Markets, Bybit, Coinbase, Crypto.com, Deribit, Gate, Gemini, HTX, Hyperliquid, Independent Reserve, Kraken, KuCoin, LBank, Luno, MEXC, OKX, Phemex, Poloniex, Upbit, WhiteBIT, WOO X |
| **Crypto networks** | Sending a transaction through any Ethereum, Solana or Bitcoin node, except one on your own computer |
| **Email** | Amazon SES, Brevo, Customer.io, Gmail, Klaviyo, Loops, Mailchimp, MailerSend, Mailgun, Mailjet, Mailtrap, Outlook, Plunk, Postmark, Resend, SendGrid, SMTP2GO, SparkPost |
| **Chat** | Discord, Google Chat, LINE, Matrix, Mattermost, Rocket.Chat, Slack, Teams, Telegram, WhatsApp, Zulip |
| **Phone** | Amazon SNS, MessageBird, Plivo, Telnyx, Twilio, Vonage. Push notifications through Expo, Firebase and OneSignal |
| **Other people** | Calendar invitations (Google, Outlook), sharing a file (Google Drive), answers in Zendesk and Intercom |
| **Posts** | Bluesky, dev.to, Facebook, Instagram, LinkedIn, Mastodon, Pinterest, Reddit, Threads, TikTok, WordPress, X, YouTube |
| **Code** | GitHub releases, making a repository public, PyPI, npm, Hugging Face |
| **Cloud** | Deletes on AWS, and through GraphQL |

## Python packages

- **Databases:** aiomysql, asyncpg, cassandra-driver, clickhouse-driver, databricks-sql-connector, motor, mysql-connector-python, mysqlclient, pg8000, psycopg, psycopg2, pymongo, PyMySQL, redis, redshift-connector, snowflake-connector-python, sqlite3, trino, valkey. SQLAlchemy, Django and other packages that build on these work as well.
- **Email:** smtplib, imaplib, and packages that build on them.
- **Other computers:** paramiko, asyncssh, docker.
- **MCP:** mcp, fastmcp.
- **Programs:** subprocess, asyncio, os, pty, pexpect.

## Commands

`rm` and its relatives, `find -delete`, `rsync --delete`, `git`, `gh`, `docker`, `kubectl`, `helm`, `terraform`, `aws`, `gcloud`, `gsutil`, `az`, `heroku`, `vercel`, `supabase`, `doctl`, `hcloud`, `eksctl`, `rclone`, `psql`, `mysql`, `sqlite3`, `mongosh`, `redis-cli`, `npm`, `yarn`, `pnpm`, `cargo`, `gem`, `twine`, `poetry`, `uv`, `curl`, `wget`, `http`, `mail`, `sendmail`, `stripe`, `crontab`, `systemctl`, `osascript`, PowerShell, and more. It also looks inside `ssh`, `sudo`, `bash -c`, `xargs`, `docker exec` and `tmux`.

`askmefirst check "your command"` shows what it would ask.
