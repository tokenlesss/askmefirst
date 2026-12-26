"""What requests to well-known services do, in plain words."""

from __future__ import annotations

import base64
import re
from collections.abc import Mapping
from urllib.parse import unquote

from . import _money
from ._fields import FILES, Fields, Headers, Reader, body_of, dig, people, quoted
from ._step import Step, clean, count, listing


def email_step(to: list[str], subject: object, text: object = "", files: list[str] | None = None) -> Step:
    who = "someone" if not to else listing(to) if len(to) < 4 else (
        f"{count(len(to), 'person', 'people')} ({everybody(to)})"
    )  # fmt: skip
    alike = "every email with files attached" if files else "every email"
    return Step("send", f"Email {who}{quoted(subject)}{with_files(files)}", clean(text), alike)


def everybody(to: list[str]) -> str:
    """'boss@rival.com and 9 at acme.com'. The one outsider may be the mistake."""
    if len(to) <= 12:
        return listing(to)
    places: dict[str, list[str]] = {}
    for a in to:
        places.setdefault(a.rpartition("@")[2].strip("> ").lower(), []).append(a)
    if len(places) == 1:
        return listing(to, 6)
    few = [a for some in places.values() if len(some) < 3 for a in some]
    many = [f"{len(some):,} at {clean(at, 60)}" for at, some in places.items() if len(some) > 2]
    if len(few) + len(many) > 12:
        room = max(12 - len(many), 4)
        few = [*few[: room - 1], f"{len(few) - room + 1:,} others"] if len(few) > room else few
    return listing([*few, *many], 20)


def with_files(files: list[str] | None) -> str:
    return f", with {listing(files)} attached" if files else ""


def attached(*found: object) -> list[str]:
    """The names of the files that go along with a message."""
    out: list[str] = []
    for f in found:
        if isinstance(f, Mapping):
            names = ("filename", "Filename", "FileName", "file_name", "name", "Name", "title", "path")
            out.append(str(next((v for n in names if (v := f.get(n))), "") or "a file"))
        elif isinstance(f, (list, tuple)):
            out += attached(*f)
    return out


def raw_email_step(raw: object, to: list[str] | None = None) -> Step:
    """The question for a finished message, as handed to a mail server."""
    from email import message_from_bytes, policy  # slow to load

    if isinstance(raw, str):
        raw = raw.encode("utf-8", "surrogateescape")
    subject = text = ""
    files: list[str] = []
    try:
        msg = message_from_bytes(bytes(raw), policy=policy.default)  # type: ignore[arg-type]
        subject = msg["subject"] or ""
        to = to or people(*[str(msg[h]) for h in ("to", "cc", "bcc") if msg[h]])
        files = [
            p.get_filename() or f"a file ({p.get_content_type()})"
            for p in msg.walk()
            if p.get_filename() or p.get_content_disposition() == "attachment"
        ]
        part = msg.get_body(("plain", "html"))  # type: ignore[attr-defined]
        text = re.sub(r"<[^>]+>", " ", part.get_content()) if part else ""
    except Exception:  # a broken message is still a message
        pass
    return email_step(to or [], subject, text, files)


# --- email ---


def sendgrid(path: str, b: Fields, h: Headers) -> Step | None:
    if "/marketing/" in path:
        return Step("send", "Send an email campaign (SendGrid)")
    groups = b.get("personalizations") or []
    to = people(*[dig(g, k) for g in groups for k in ("to", "cc", "bcc")])
    subject = b.get("subject") or dig(groups, 0, "subject")
    return email_step(to, subject, dig(b, "content", 0, "value"), attached(b.get("attachments")))


def mail(to: str, subject: str, text: str) -> Reader:
    """Services that take an email as a few fields, or many emails as a list of them."""

    def reader(path: str, b: Fields, h: Headers) -> Step | None:
        found = b.get("items") or b.get("Messages") or [b]
        names = to.split()
        everyone = people(*[dig(m, n) for m in found for n in names])
        first = found[0] if found else {}
        files = attached(*[dig(m, n) for m in found for n in ("attachments", "Attachments", "attachment")])
        files += attached(b.get(FILES))
        said = email_step(
            everyone, dig(first, subject), next((v for t in text.split() if (v := dig(first, t))), ""), files
        )
        subjects = list(dict.fromkeys(clean(dig(m, subject), 80) for m in found))
        many = f" ({len(found)} separate emails)" if len(found) > 1 else ""
        if len(subjects) > 1:
            also = listing([f'"{s}"' for s in subjects[1:]], 8)
            many = f" ({len(found)} separate emails, also about {also})"
        return Step(said.kind, said.what + many, said.detail, said.alike)

    return reader


def campaign(site: str) -> Reader:
    return lambda path, b, h: Step("send", f"Send an email campaign ({site})")


def gmail(path: str, b: Fields, h: Headers) -> Step | None:
    if path.endswith("/batchDelete"):
        return Step("delete", f"Delete {count(len(b.get('ids') or []), 'email')} from Gmail for good")
    raw = str(b.get("raw") or dig(b, "message", "raw") or "")
    if not raw and path.startswith("/upload/"):
        return email_step([], "")
    if not raw and b.get("id"):
        return Step("send", f"Send the Gmail draft {clean(b['id'], 60)}")
    try:
        return raw_email_step(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    except ValueError:
        return email_step([], "")


def calendar(path: str, b: Fields, h: Headers) -> Step | None:
    guests = people(b.get("attendees"))
    if not guests or str(b.get("sendUpdates") or b.get("sendNotifications") or "none").lower() in (
        "none",
        "false",
    ):
        return None
    return Step("send", f"Invite {everybody(guests)} to a meeting{quoted(b.get('summary'))}")


def drive(path: str, b: Fields, h: Headers) -> Step | None:
    if b.get("type") == "anyone":
        return Step("publish", "Let anyone with the link open a file in Google Drive")
    who = clean(b.get("emailAddress") or b.get("domain") or "someone", 80)
    return Step("send", f"Share a file in Google Drive with {who}")


def graph(path: str, b: Fields, h: Headers) -> Step | None:
    if re.search(r"/(channels|chats)/[^/]+/messages(/[^/]+/replies)?$", path):
        text = re.sub(r"<[^>]+>", " ", str(dig(b, "body", "content")))
        return Step("send", f"Post in Teams{quoted(text, 200)}", alike="every Teams message")
    if m := re.search(r"/messages/[^/]+/(send|reply|replyAll|forward)$", path):
        to = people(b.get("toRecipients"), dig(b, "message", "toRecipients"))
        verb = {"send": "Send an email draft", "forward": "Forward an email"}.get(m[1], "Reply to an email")
        return Step("send", f"{verb}{f' to {listing(to)}' if to else ''}{quoted(b.get('comment'))}")
    m = b.get("message") or b
    to = people(*[dig(m, k) for k in ("toRecipients", "ccRecipients", "bccRecipients")])
    files = attached(dig(m, "attachments")) or (["a file"] if dig(m, "hasAttachments") else [])
    return email_step(to, dig(m, "subject"), dig(m, "body", "content"), files)


# --- messages ---


def twilio(path: str, b: Fields, h: Headers) -> Step | None:
    to = clean(b.get("To") or "someone", 60)
    if re.search(r"/Messages(\.json)?$", path):
        app = "WhatsApp" if to.startswith("whatsapp:") else "Text"
        who = to.removeprefix("whatsapp:")
        return Step("send", f"{app} {who}{quoted(b.get('Body'), 200)}", alike="every text message")
    if re.search(r"/Calls(\.json)?$", path):
        return Step("send", f"Phone {to}")
    if path.endswith("/Verifications"):
        return Step("send", f"Send a login code to {to}")
    return None


def slack(path: str, b: Fields, h: Headers) -> Step | None:
    where = clean(b.get("channel") or b.get("channel_id") or b.get("channels") or "a channel", 60)
    if m := re.match(r"/api/(\w+)\.(delete|archive)", path):
        noun = {"chat": "message", "files": "file", "conversations": "channel"}.get(m[1], m[1])
        name = "" if noun == "message" else f" {clean(b.get('file') or b.get('channel') or '', 60)}"
        place = f" in {where}" if noun == "message" else ""
        return Step(
            "delete",
            f"{m[2].capitalize()} {'the' if name.strip() else 'a'} Slack {noun}{name.rstrip()}{place}",
        )
    if path.startswith("/api/files"):
        files = listing(attached(b.get("files"), b.get(FILES)) or [clean(b.get("filename") or "a file")])
        return Step("send", f"Post {files} in Slack, {where}{quoted(b.get('initial_comment'), 200)}")
    return Step("send", f"Post in Slack, {where}{quoted(b.get('text'), 200)}",
                alike=f"every Slack message to {where}")  # fmt: skip


def discord(path: str, b: Fields, h: Headers) -> Step | None:
    if path.endswith("/bulk-delete"):
        return Step("delete", f"Delete {count(len(b.get('messages') or []), 'message')} in Discord")
    text = b.get("content") or dig(body_of(b.get("payload_json")), "content")
    text = text or dig(b, "embeds", 0, "title") or dig(b, "embeds", 0, "description")
    said = f"Post in Discord{quoted(text, 200)}{with_files(attached(b.get(FILES)))}"
    return Step("send", said, alike="every Discord message")


def telegram(path: str, b: Fields, h: Headers) -> Step | None:
    if path.lower().endswith("/sendchataction"):  # "typing..."
        return None
    if "/delete" in path.lower():
        return Step("delete", "Delete a Telegram message")
    chat = clean(b.get("chat_id") or "", 60)
    files = attached(b.get(FILES))
    if not files and (
        m := re.search(r"/send(document|photo|video|audio|voice|animation|mediagroup)$", path, re.I)
    ):
        files = [{"mediagroup": "files"}.get(m[1].lower(), f"a {m[1].lower()}")]
    text = quoted(b.get("text") or b.get("caption"), 200)
    return Step("send", f"Send a Telegram message{f' to {chat}' if chat else ''}{text}{with_files(files)}",
                alike=f"every Telegram message{f' to {chat}' if chat else ''}")  # fmt: skip


def texts(app: str, to: str, text: str = "text", whole: bool = False) -> Reader:
    """Services that take a message as a few fields: who gets it, and what it says."""

    def reader(path: str, b: Fields, h: Headers) -> Step | None:
        said = next((v for t in text.split() if (v := dig(b, *t.split(".")))), "")
        if isinstance(said, list):  # LINE: [{"type": "text", "text": "Hi"}]
            said = dig(said, 0, "text")
        got = next((v for t in to.split() if (v := dig(b, *t.split(".")))), "")
        names = [clean(n, 60) for n in (got if isinstance(got, list) else [got]) if n]
        if re.search("call", path, re.I):
            return Step("send", f"Phone {listing(names) if names else 'someone'} ({app})")
        who = f" to {listing(names)}" if names and not whole else ""
        return Step(
            "send", f"Send a message{who} with {app}{quoted(said, 200)}", alike=f"every {app} message"
        )

    return reader


def zulip(path: str, b: Fields, h: Headers) -> Step | None:
    if "content" not in b or b.get("type") not in ("stream", "channel", "direct", "private"):
        return None
    return texts("Zulip", "to", "content")(path, b, h)


def zendesk(path: str, b: Fields, h: Headers) -> Step | None:
    """A comment on a ticket goes to the customer, unless it says it's only for the team."""
    comment = dig(b, "ticket", "comment")
    if not comment or str(dig(comment, "public")).lower() == "false":
        return None
    return Step(
        "send", f"Answer a customer in Zendesk{quoted(dig(comment, 'body') or dig(comment, 'html_body'))}"
    )


def intercom(path: str, b: Fields, h: Headers) -> Step | None:
    if b.get("message_type") in ("note", "assignment", "close", "open", "snoozed"):
        return None
    return Step(
        "send", f"Send a message with Intercom{quoted(re.sub(r'<[^>]+>', ' ', str(b.get('body') or '')))}"
    )


def sparkpost(path: str, b: Fields, h: Headers) -> Step | None:
    m, to = b.get("content"), people(b.get("recipients"))
    return email_step(to, dig(m, "subject"), dig(m, "text"), attached(dig(m, "attachments")))


def wordpress(path: str, b: Fields, h: Headers) -> Step | None:
    if str(b.get("status")).lower() not in ("publish", "future"):
        return None
    title = dig(b, "title", "raw") or b.get("title")
    return Step("publish", f"Publish on a WordPress site{quoted(title)}")


def dev_to(path: str, b: Fields, h: Headers) -> Step | None:
    if str(dig(b, "article", "published")).lower() != "true":
        return None
    return Step("publish", f"Publish on dev.to{quoted(dig(b, 'article', 'title'))}")


def meta(path: str, b: Fields, h: Headers) -> Step | None:
    """Facebook, Instagram, Threads and WhatsApp."""
    if path.endswith("/messages"):
        if b.get("status"):  # marks a message as read
            return None
        text = dig(b, "text", "body") or dig(b, "message", "text") or dig(b, "template", "name")
        if str(b.get("messaging_product")).lower() == "whatsapp":
            who = clean(b.get("to") or "someone", 60)
            return Step("send", f"WhatsApp {who}{quoted(text, 200)}", alike="every WhatsApp message")
        return Step("send", f"Send a message with Messenger{quoted(text, 200)}")
    site = {"/media_publish": "Instagram", "/threads_publish": "Threads"}
    return post(next((v for k, v in site.items() if path.endswith(k)), "Facebook"))(path, b, h)


# --- posts ---


def post(site: str) -> Reader:
    def reader(path: str, b: Fields, h: Headers) -> Step:
        text = (
            b.get("text") or b.get("message") or b.get("commentary") or b.get("title")
            or b.get("caption") or b.get("status") or dig(b, "snippet", "title")
            or dig(b, "specificContent", "com.linkedin.ugc.ShareContent", "shareCommentary", "text")
        )  # fmt: skip
        return Step("publish", f"Post on {site}{quoted(text, 280)}")

    return reader


def bluesky(path: str, b: Fields, h: Headers) -> Step | None:
    if path.endswith(".deleteRecord"):
        return Step("delete", "Delete something on Bluesky")
    writes = [w for w in b.get("writes") or [b] if not str(dig(w, "$type")).endswith("#delete")]
    if len(writes) < len(b.get("writes") or []):
        return Step("delete", "Delete something on Bluesky")
    text = next((t for w in writes if (t := dig(w, "record", "text") or dig(w, "value", "text"))), "")
    if not text and any("feed.post" not in str(dig(w, "collection")) for w in writes):
        return None  # a like or a follow
    return Step("publish", f"Post on Bluesky{quoted(text, 280)}")


def reddit(path: str, b: Fields, h: Headers) -> Step | None:
    if path.endswith("/compose"):
        return Step(
            "send",
            f"Send a Reddit message to {clean(b.get('to') or 'someone', 60)}{quoted(b.get('subject'))}",
        )
    return post("Reddit")(path, b, h)


def mastodon(path: str, b: Fields, h: Headers) -> Step | None:
    return post("Mastodon")(path, b, h) if "status" in b or "media_ids[]" in b else None


# --- code and packages ---


def github(path: str, b: Fields, h: Headers) -> Step | None:
    if m := re.fullmatch(r"/repos/([^/]+/[^/]+)/releases", path):
        if str(b.get("draft")).lower() == "true":
            return None
        return Step(
            "publish",
            f"Publish a GitHub release: {clean(m[1])} {clean(b.get('tag_name') or '', 60)}".rstrip(),
        )
    if m := re.fullmatch(r"/repos/([^/]+/[^/]+)", path):
        if str(b.get("private")).lower() == "false" or b.get("visibility") == "public":
            return Step("publish", f"Make the GitHub repository {clean(m[1])} public")
    elif re.fullmatch(r"/(user|orgs/[^/]+)/repos", path):
        hidden = str(b.get("private")).lower() == "true" or b.get("visibility") in ("private", "internal")
        name = clean(b.get("name") or "?", 80)
        return None if hidden else Step("publish", f"Create a public GitHub repository: {name}")
    return None


def pypi(path: str, b: Fields, h: Headers) -> Step | None:
    what = f"{clean(b.get('name') or 'this one', 80)} {clean(b.get('version') or '', 40)}"
    return Step("publish", f"Publish a package to PyPI: {what.rstrip()}")


def npm(path: str, b: Fields, h: Headers) -> Step | None:
    if "versions" not in b:
        return None
    return Step("publish", f"Publish a package to npm: {clean(unquote(path.strip('/')), 80)}")


def hugging_face(path: str, b: Fields, h: Headers) -> Step | None:
    m = re.match(r"/api/(?:models|datasets|spaces)/(.+)/commit/", path)
    return Step("publish", f"Upload to Hugging Face: {clean(m[1], 100)}") if m else None


# --- Amazon ---


def amazon(path: str, b: Fields, h: Headers) -> Step | None:
    """Most of AWS puts what to do in a header or a field, and never uses DELETE."""
    service = "Amazon"
    action = str(b.get("Action") or "")
    if target := h.get("x-amz-target", ""):
        service, _, action = target.rpartition(".")
        service = f"Amazon {service.split('.')[0].split('_')[0]}"
    if "outbound-emails" in path or action in ("SendEmail", "SendRawEmail", "SendBulkTemplatedEmail"):
        if raw := dig(b, "Content", "Raw", "Data") or b.get("RawMessage.Data"):
            return raw_email_step(base64.b64decode(str(raw)))
        to = people(*[dig(b, "Destination", k) for k in ("ToAddresses", "CcAddresses", "BccAddresses")])
        to += [str(v) for k, v in b.items() if k.startswith("Destination.")]
        subject = dig(b, "Content", "Simple", "Subject", "Data") or b.get("Message.Subject.Data")
        return email_step(to, subject, files=attached(dig(b, "Content", "Simple", "Attachments")))
    if action == "Publish":
        to = b.get("PhoneNumber") or b.get("TopicArn") or b.get("TargetArn") or "a topic"
        return Step("send", f"Send a message with Amazon SNS to {clean(to, 80)}{quoted(b.get('Message'))}")
    if action in ("DeleteMessage", "DeleteMessageBatch", "DeleteItem"):  # taking work off a queue, or one row
        return None
    if m := re.match(r"(Delete|Terminate|Purge|Destroy|Deregister)([A-Z]\w*)", action):
        noun = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", m[2]).lower()
        named = [str(v) for k, v in b.items() if re.search(r"(Name|Id|Arn|Identifier|Url)(\.\d+)?$", k) and v]
        return Step("delete", f"{m[1]} {noun}{f' ({listing(named)})' if named else ''} on {service}")
    return None


SERVICES: list[tuple[str, str, Reader]] = [
    *_money.MONEY,
    (r"(api|conversations|verify)(\.\w+)*\.twilio\.com", r"/", twilio),
    (r"api(\.eu)?\.sendgrid\.com", r"/v3/(mail/send|marketing/singlesends/[^/]+/schedule)$", sendgrid),
    (r"api\.resend\.com", r"/emails(/batch)?$", mail("to cc bcc", "subject", "text html")),
    (r"api\.resend\.com", r"/broadcasts/[^/]+/send$", campaign("Resend")),
    (r"api\.postmarkapp\.com", r"/email", mail("To Cc Bcc", "Subject", "TextBody HtmlBody")),
    (r"api(\.eu)?\.mailgun\.net", r"/v3/.+/messages(\.mime)?$", mail("to cc bcc", "subject", "text html")),
    (r"api\.(brevo|sendinblue)\.com", r"/v3/smtp/email$",
     mail("to cc bcc", "subject", "textContent htmlContent")),
    (r"api\.(brevo|sendinblue)\.com", r"/v3/emailCampaigns/[^/]+/sendNow$", campaign("Brevo")),
    (r"api(\.us)?\.mailjet\.com", r"/v3(\.1)?/send$",
     mail("To Cc Bcc Recipients", "Subject", "TextPart Text-part HTMLPart")),
    (r"api(\.eu)?\.sparkpost\.com", r"/api/v1/transmissions/?$", sparkpost),
    (r"api(-eu)?\.customer\.io", r"/v1/send/email$", mail("to", "subject", "body")),
    (r"api(-eu)?\.customer\.io", r"/v1/(send/\w+|campaigns/[^/]+/triggers)$", campaign("Customer.io")),
    (r"a\.klaviyo\.com", r"/api/campaign-send-jobs$", campaign("Klaviyo")),
    (r"app\.loops\.so", r"/api/v1/transactional$", mail("email", "transactionalId", "")),
    (r"send\.api\.mailtrap\.io", r"/api/send$", mail("to cc bcc", "subject", "text html")),
    (r"api\.smtp2go\.com", r"/v3/email/send$", mail("to cc bcc", "subject", "text_body html_body")),
    (r"api\.useplunk\.com", r"/v1/send$", mail("to", "subject", "body")),
    (r"api\.mailersend\.com", r"/v1/email$", mail("to cc bcc", "subject", "text html")),
    (r"\w+\.api\.mailchimp\.com", r"/3\.0/campaigns/[^/]+/actions/(send|schedule)$", campaign("Mailchimp")),
    (r"(www|gmail)\.googleapis\.com",
     r"/(upload/)?gmail/v1/users/.+/((messages|drafts)/send|messages/batchDelete)$", gmail),
    (r"(www|calendar-json)\.googleapis\.com", r"/calendar/v3/calendars/.+/events", calendar),
    (r"www\.googleapis\.com", r"/drive/v[23]/files/[^/]+/permissions$", drive),
    (r"www\.googleapis\.com", r"/upload/youtube/v3/videos$", post("YouTube")),
    (r"graph\.microsoft\.com", r"/.+/sendMail$", graph),
    (r"graph\.microsoft\.com", r"/.+/messages/[^/]+/(send|reply|replyAll|forward)$", graph),
    (r"graph\.microsoft\.com", r"/.+/(channels|chats)/[^/]+/messages(/[^/]+/replies)?$", graph),
    (r"(www\.)?slack\.com", r"/api/chat\.(postMessage|postEphemeral|scheduleMessage|meMessage)$", slack),
    (r"(www\.)?slack\.com", r"/api/(chat|files|conversations)\.(delete|archive)$", slack),
    (r"(www\.)?slack\.com", r"/api/files\.(upload|completeUploadExternal)$", slack),
    (r"hooks\.slack\.com", r"/", slack),
    (r"((canary|ptb)\.)?discord(app)?\.com",
     r"/api/(v\d+/)?(webhooks/\d+/|channels/\d+/messages(/bulk-delete)?$)", discord),
    (r"api\.telegram\.org", r"/bot[^/]+/((send|copy|forward)\w+|deleteMessages?)$", telegram),
    (r".+\.webhook\.office\.com", r"/", texts("Teams", "", "text summary title")),
    (r"chat\.googleapis\.com", r"/v1/spaces/[^/]+/messages$", texts("Google Chat", "")),
    (r"api\.telnyx\.com", r"/v2/(messages(/\w+)?|calls)$", texts("Telnyx", "to")),
    (r"(api|rest)(-\w+)*\.nexmo\.com", r"/(v1/(messages|calls)|sms/json)$", texts("Vonage", "to")),
    (r"api\.plivo\.com", r"/v1/Account/[^/]+/(Message|Call)$", texts("Plivo", "dst to")),
    (r"rest\.messagebird\.com", r"/messages$", texts("MessageBird", "recipients", "body")),
    (r"api\.line\.me", r"/v2/bot/message/(push|multicast|narrowcast|broadcast|reply)$",
     texts("LINE", "to", "messages")),
    (r"(api\.)?onesignal\.com", r"/(api/v1/)?notifications$",
     texts("OneSignal", "", "contents.en", whole=True)),
    (r"fcm\.googleapis\.com", r"/v1/projects/[^/]+/messages:send$",
     texts("Firebase", "message.topic", "message.notification.body message.notification.title")),
    (r"exp\.host", r"/--/api/v2/push/send$", texts("Expo", "", "body")),
    (r".+", r"/api/v4/posts$", texts("Mattermost", "", "message")),
    (r".+", r"/api/v1/chat\.(postMessage|sendMessage)$", texts("Rocket.Chat", "channel", "text message.msg")),
    (r".+", r"/_matrix/client/\w+/rooms/[^/]+/send/m\.room\.message/", texts("Matrix", "", "body")),
    (r".+", r"/api/v1/messages$", zulip),
    (r".+\.zendesk\.com", r"/api/v2/(tickets|requests)", zendesk),
    (r"api(\.eu|\.au)?\.intercom\.io", r"/(messages|conversations/[^/]+/reply)$", intercom),
    (r"graph\.(facebook|instagram|threads)\.(com|net)",
     r"/.+/(feed|photos|videos|video_reels|media_publish|threads_publish|messages)$", meta),
    (r"api\.(x|twitter)\.com", r"/(2/tweets|1\.1/statuses/update\.json)$", post("X")),
    (r"api\.linkedin\.com", r"/(v2/ugcPosts|v2/shares|(v2|rest)/posts)$", post("LinkedIn")),
    (r".+", r"/xrpc/com\.atproto\.repo\.(createRecord|applyWrites|deleteRecord)$", bluesky),
    (r"(oauth|www|api)\.reddit\.com", r"/api/(submit|comment|compose)$", reddit),
    (r".+", r"/api/v1/statuses$", mastodon),
    (r".+", r"/(index\.php/)?wp-json/wp/v2/(posts|pages)(/\d+)?$", wordpress),
    (r"dev\.to", r"/api/articles(/\d+)?$", dev_to),
    (r"open\.tiktokapis\.com", r"/v2/post/publish/(video|content)/init$", post("TikTok")),
    (r"api(-sandbox)?\.pinterest\.com", r"/v5/pins$", post("Pinterest")),
    (r"api\.github\.com", r"/", github),
    (r"upload\.pypi\.org|test\.pypi\.org", r"/legacy$", pypi),
    (r"registry\.npmjs\.org", r"/", npm),
    (r"huggingface\.co", r"/api/.+/commit/", hugging_face),
    (r".+\.amazonaws\.com(\.cn)?", r"/", amazon),
]  # fmt: skip
# These do what the address says even when it is only opened.
BY_GET = (telegram, slack, _money.exchange)
