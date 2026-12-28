# askmefirst

Your AI agent asks you before it sends, deletes, pays or publishes anything. In the terminal, or on your phone.

<video src="https://github.com/user-attachments/assets/eb8eadfe-b701-48a8-9c3b-32fefe7e7048" controls width="720">
  <a href="https://github.com/user-attachments/assets/eb8eadfe-b701-48a8-9c3b-32fefe7e7048"><img src="https://raw.githubusercontent.com/tokenlesss/askmefirst/main/docs/video.png" alt="Watch the video, 39 seconds: an agent asks its owner before it sends, deletes, pays or publishes." width="720"></a>
</video>

```python
import askmefirst

askmefirst.on()
```

Put those lines at the top of your program. You don't have to list which of your functions are risky. askmefirst notices the risky steps itself, anywhere in your program.

Install it in the same place as your program's other packages:

```
pip install askmefirst
```

If that ends in `externally-managed-environment` or `command not found`, as on many Macs, give your project its own place for packages first, and start your program from the same terminal:

```
python3 -m venv .venv
source .venv/bin/activate
pip install askmefirst
```

With uv it's `uv add askmefirst`, or `uv run --with askmefirst agent.py` for a script that isn't in a project.

## What you see

```
askmefirst  agent.py wants to delete something
        Delete the folder reports and everything in it (214 files, 38 MB)
        y = yes, n = no, or type what it should do instead
        No answer in 5 minutes counts as no.
        >
```

Say yes and the program carries on. Say no and the step doesn't happen. If you type `move them to old/ instead`, that counts as a no, and your agent gets your words.

**No answer counts as no.** So does a phone that can't be reached, or nobody at the terminal.

**The question says which one.** It names the database and its server, the branch and the repository, the Kubernetes cluster, every folder that a loop goes through, the place where a link really leads, and the files attached to an email, as far as they can be told.

In a Jupyter notebook the question shows up under the cell, and in PyCharm in the Run window.

## On your phone

```
askmefirst phone
```

It shows a code to scan and sends a test question. After that, every question also arrives on your phone with **Yes** and **No** buttons, and the first answer counts. On an iPhone, hold the notification down to see the buttons, or open the app. It uses [ntfy](https://ntfy.sh), a free and open source push service, and you don't need an account.

The questions pass through the ntfy.sh server, and anyone who knows your private topic name can read and answer them, so treat that name like a password. You can [run ntfy yourself](https://docs.ntfy.sh/install/): `askmefirst phone --server https://ntfy.example.com`. For an iPhone, your server also needs [this setting](https://docs.ntfy.sh/config/#ios-instant-notifications), or the questions arrive much too late.

## In Claude Code and Codex

They can delete files and push code too. This makes them ask you first:

```
uv tool install askmefirst
askmefirst add claude
askmefirst add codex
```

You need to do it once per computer, and it counts for every project. Start a new conversation afterwards. The first line installs askmefirst apart from your projects. `pipx install askmefirst` does the same.

- **Claude Code** (2.1.295 or newer) shows the question on the screen, also when you allowed all commands. With `askmefirst phone` set up, it goes to your phone as well, and the first answer counts. With nobody at the screen (`claude -p`), only the phone can say yes.
- **Codex** can't show the question, so it only goes to your phone. Do `askmefirst phone` first, because without it every risky step is refused. Then type `/hooks` in Codex and trust the askmefirst hook. Until you do, Codex skips it without a word.

It looks at shell commands and MCP tools. Most commands go ahead without a question, and so does deleting a file that the agent made itself in the same conversation. `askmefirst remove claude` and `askmefirst remove codex` undo it. Do that before you uninstall askmefirst, because without it Claude Code refuses every command.

## What it asks about

| | It notices |
|---|---|
| **Delete** | Files and folders deleted by Python, by a shell command, or over SSH. `git push --force`, `git reset --hard`. Dropping or emptying a table in PostgreSQL, MySQL, SQLite, Snowflake and others, a MongoDB collection, or a Redis database. Emails deleted from a mailbox. `DELETE` requests to any web service. `terraform destroy`, `kubectl delete`, `docker volume rm`, deletes on AWS, and similar. |
| **Send** | Email through any mail server, Gmail, Outlook, or services such as Amazon SES, SendGrid, Resend and Mailgun. Calendar invitations. Text messages and calls through Twilio, Vonage and others. Slack, Teams, Discord, Telegram, WhatsApp and more. Answers to customers in Zendesk and Intercom. |
| **Pay** | Charges, refunds and transfers through Stripe, PayPal, Square, Adyen, Mollie, Razorpay, Wise and others. Orders and withdrawals at brokers and exchanges such as Alpaca, Binance, Coinbase and Kraken. Sending crypto from a wallet. |
| **Publish** | Posts on X, LinkedIn, Bluesky, Mastodon, Reddit, Facebook, Instagram, TikTok and Threads. Pages on WordPress and dev.to. Packages on PyPI, npm and crates.io. GitHub releases, and making a repository public. |
| **MCP tools** | Any tool whose name says it sends, deletes, pays or publishes, such as `send_email` or `create_refund`, and delete commands or SQL passed to a tool. Works with the official `mcp` package and FastMCP. |

[SERVICES.md](https://github.com/tokenlesss/askmefirst/blob/main/SERVICES.md) lists everything it knows.

This goes for your program, and for the scripts that your agent writes and runs. If it writes `cleanup.py` or a test that deletes your files, you get the question before they're gone.

It stays quiet about files your program made itself during the run, temporary files, caches, calls to the AI model, and web services that a test only pretends to call.

To hear about some of these only: `askmefirst.on("pay", "send")`.

For a shell command, `askmefirst check "rm -rf build"` shows what it would ask.

## For your own functions

Some steps only you know are risky, such as booking a flight. Add one line:

```python
@askmefirst.ask_first("Book the {time} to {city} for ${price}?")
def book_flight(city, time, price): ...
```

Or ask in the middle of your code:

```python
if askmefirst.ask("Send the report to the whole team?"):
    send_report()
```

## What your agent is told

A no raises `askmefirst.NotApproved`, with a message written for the agent:

> Not done: Delete the folder reports and everything in it (214 files, 38 MB). The owner said no. Don't try it again or look for another way to do it. Carry on with whatever doesn't need it, and tell the owner what was left undone.

If you wrote the agent loop yourself, catch the error and give its text to the model as the tool result. With a framework:

| | |
|---|---|
| Anthropic tool runner | Nothing to do. The model gets the message. |
| OpenAI Agents SDK | `@function_tool(failure_error_function=askmefirst.tool_error)` |
| LangGraph | `ToolNode(tools, handle_tool_errors=True)` |
| Pydantic AI | A no stops the run, unless your tool catches it and returns `str(error)`. |

## What it doesn't do

askmefirst catches honest mistakes. It isn't a lock, and an agent that sets out to get around it can.

- It watches the Python programs that your agent writes while they run. Scripts for the shell, PowerShell, Node.js, Ruby, Perl and PHP and batch files it only reads before they start, and it can miss something there. It doesn't check programs in other languages, your own older scripts and installed programs beyond the command that starts them, or clicks in a web browser.
- In Claude Code and Codex it reads Python scripts too, instead of watching them. It only checks what they do with commands and MCP tools, so not the changes they make to files directly.
- It judges an MCP tool by its name and arguments, so a tool called `do_task` that deletes something goes ahead.
- It only knows the services in the list. A payment through another one goes ahead without a question, unless it's a `DELETE` request.
- It doesn't ask when a file is overwritten or moved.
- One yes covers one step. "Yes to all" covers what the question says, and only until the program ends. It's never offered for payments.

Good to have as well: a backup, a test key while you build, and an API key that can only do what the agent needs.

## Usage counts

Off, unless you turn them on with `askmefirst usage on`. Then askmefirst counts how often it asks about each kind of step, and how often the answer is yes, no or nothing. It never stores your questions, answers, file names or an ID. There is nowhere to send the counts yet, so for now they stay on your computer. `askmefirst usage` shows exactly what is counted, and `askmefirst usage off` deletes it.

## More

- Run a program without changing it: `askmefirst run my_agent.py`
- Ask from a shell script: `askmefirst ask "Deploy now?" && ./deploy.sh`
- Wait longer: `askmefirst.on(wait=3600)`
- Ask in your own way, such as in your app: `askmefirst.on(answer=my_function)`. It gets the step and returns `True` for yes.
- See every question so far: `askmefirst.history`
- On a server, set `ASKMEFIRST_PHONE` to the link that `askmefirst phone` shows.

Python 3.10 or newer, no other packages needed. MIT licence.

This is an early version, so names and output may still change. The phone questions have been tested with a real ntfy server and its web page, but not yet on an actual phone. Claude Code (2.1.358) and Codex (0.180.0) were tried on Linux, with a pretend AI service. If something doesn't work on yours, please [open an issue](https://github.com/tokenlesss/askmefirst/issues).

## Disclaimer

askmefirst comes as is, without any warranty. You use it at your own risk. As far as the law allows, its author isn't liable for any damage or loss that comes from using it. askmefirst can miss a risky step, so don't make it the only thing that protects what you can't lose. The full terms are in the [LICENSE](https://github.com/tokenlesss/askmefirst/blob/main/LICENSE) file.
