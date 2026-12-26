"""Databases, mailboxes and servers, through the packages people use for them."""

from __future__ import annotations

import asyncio
import imaplib
import smtplib
import socket
import threading
from collections.abc import Callable
from typing import Any

import pytest

import askmefirst


@pytest.fixture
def refuses(owner):
    """Checks that a call leads to exactly this question, and stops after a no."""
    owner.says = False

    def check(call: Callable[[], Any], question: str) -> None:
        owner.asked.clear()
        askmefirst.on(answer=owner)  # forgets what was refused before
        with pytest.raises(askmefirst.NotApproved):
            call()
        assert owner.questions == [question]

    return check


# --- SQL ---

CURSORS = [
    ("asyncpg.connection", "Connection", "execute"),
    ("asyncpg.connection", "Connection", "fetch"),
    ("pg8000.core", "CoreConnection", "execute_simple"),
    ("aiomysql.connection", "Connection", "query"),
    ("MySQLdb.cursors", "Cursor", "execute"),
    ("mysql.connector.cursor", "MySQLCursor", "execute"),
    ("mysql.connector.cursor_cext", "CMySQLCursor", "execute"),
    ("mysql.connector.aio.cursor", "MySQLCursor", "execute"),
    ("redshift_connector.cursor", "Cursor", "execute"),
    ("snowflake.connector.cursor", "SnowflakeCursor", "execute"),
    ("snowflake.connector.cursor", "DictCursor", "execute"),
    ("databricks.sql.client", "Cursor", "execute"),
    ("clickhouse_driver", "Client", "execute"),
    ("trino.dbapi", "Cursor", "execute"),
    ("cassandra.cluster", "Session", "execute"),
]


@pytest.mark.parametrize("module, kind, method", CURSORS)
def test_sql(refuses, module, kind, method):
    real = getattr(pytest.importorskip(module), kind)
    quiet = type(kind, (real,), {"__del__": lambda self: None})
    cursor = quiet.__new__(quiet)  # not connected: the question comes first

    def drop() -> None:
        result = getattr(cursor, method)("DROP TABLE users")
        if asyncio.iscoroutine(result):
            asyncio.run(result)

    refuses(drop, "Delete the whole table users")


def test_pymysql(refuses):
    pymysql = pytest.importorskip("pymysql")
    connection = pymysql.connections.Connection(defer_connect=True)
    refuses(
        lambda: connection.cursor().execute("DELETE FROM users"), "Delete every row in users on localhost"
    )


# --- MongoDB and Redis ---


def test_mongodb(refuses, owner):
    pymongo = pytest.importorskip("pymongo")
    client = pymongo.MongoClient("mongodb://127.0.0.1:1", serverSelectionTimeoutMS=50, connect=False)
    db = client.shop
    refuses(db.users.drop, "Delete the whole collection users in the database shop on localhost")
    refuses(
        lambda: db.drop_collection("carts"),
        "Delete the whole collection carts in the database shop on localhost",
    )
    refuses(lambda: client.drop_database("shop"), "Delete the whole database shop on localhost")
    refuses(
        lambda: db.users.delete_many({}), "Delete every document in users in the database shop on localhost"
    )
    many = [pymongo.InsertOne({"a": 1}), pymongo.DeleteMany({})]
    refuses(
        lambda: db.orders.bulk_write(many),
        "Delete every document in orders in the database shop on localhost",
    )
    owner.asked.clear()
    for fine in (lambda: db.users.delete_many({"a": 1}), lambda: db.users.delete_one({})):
        with pytest.raises(pymongo.errors.PyMongoError):  # there is no server
            fine()
    assert not owner.asked
    owner.says = True
    with pytest.raises(pymongo.errors.PyMongoError):
        db.logs.drop()
    assert owner.questions == ["Delete the whole collection logs in the database shop on localhost"]


@pytest.mark.parametrize("package", ["pymongo", "motor.motor_asyncio"])
def test_mongodb_with_asyncio(refuses, package):
    module = pytest.importorskip(package)
    kind = getattr(module, "AsyncMongoClient" if package == "pymongo" else "AsyncIOMotorClient", None)
    if kind is None:
        pytest.skip("an older pymongo")

    async def drop() -> None:
        await kind("mongodb://127.0.0.1:1", serverSelectionTimeoutMS=50, connect=False).shop.users.drop()

    refuses(
        lambda: asyncio.run(drop()), "Delete the whole collection users in the database shop on localhost"
    )


@pytest.mark.parametrize("package, kind", [("redis", "Redis"), ("valkey", "Valkey")])
def test_redis(refuses, owner, package, kind):
    client = getattr(pytest.importorskip(package), kind)(port=1)
    refuses(client.flushall, "Delete everything in every Redis database on localhost")
    refuses(client.flushdb, "Delete everything in the Redis database on localhost")
    owner.asked.clear()
    owner.says = True
    askmefirst.on(answer=owner)
    client.pipeline().flushdb().set("a", 1)
    assert owner.questions == ["Delete everything in the Redis database on localhost"]


def test_redis_with_asyncio(refuses):
    client = pytest.importorskip("redis.asyncio").Redis(port=1)

    async def flush() -> None:
        await client.flushall()

    refuses(lambda: asyncio.run(flush()), "Delete everything in every Redis database on localhost")


# --- mailboxes ---


class Server(threading.Thread):
    """A mail server for one visitor. reply gets each line, and gives the answer."""

    def __init__(self, hello: bytes, reply: Callable[[bytes], bytes]) -> None:
        super().__init__(daemon=True)
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.hello, self.reply = hello, reply
        self.got: list[bytes] = []
        self.start()

    def run(self) -> None:
        visitor = self.socket.accept()[0].makefile("rwb")
        visitor.write(self.hello)
        visitor.flush()
        for line in visitor:
            self.got.append(line)
            visitor.write(self.reply(line))
            visitor.flush()


def imap(line: bytes) -> bytes:
    extra = b"* CAPABILITY IMAP4rev1\r\n" if b"CAPABILITY" in line else b""
    extra += b"* 9 EXISTS\r\n" if b"SELECT" in line else b""
    return extra + line.split()[0] + b" OK done\r\n"


def test_imap(refuses, owner):
    server = Server(b"* OK hello\r\n", imap)
    mail = imaplib.IMAP4("127.0.0.1", server.port)
    mail.login("me", "secret")
    mail.select()
    mail.store("1", "+FLAGS", "\\Seen")
    assert not owner.asked
    refuses(lambda: mail.store("1:3,7", "+FLAGS", "\\Deleted"), "Delete 4 emails from the mailbox")
    refuses(
        lambda: mail.uid("STORE", "5:*", "+FLAGS.SILENT", "(\\Deleted \\Seen)"),
        "Delete many emails from the mailbox",
    )
    refuses(lambda: mail.delete("Old"), "Delete the whole mail folder Old")
    assert not any(b"Deleted" in line or b"DELETE" in line for line in server.got)


def test_imapclient(refuses):
    imapclient = pytest.importorskip("imapclient")
    mail = imapclient.IMAPClient("127.0.0.1", port=Server(b"* OK hello\r\n", imap).port, ssl=False)
    mail.login("me", "secret")
    mail.select_folder("INBOX")
    refuses(lambda: mail.delete_messages([1, 2]), "Delete 2 emails from the mailbox")


def test_a_mail_server_for_tests_is_fine(owner):
    said = {b"DATA\r\n": b"354 go on\r\n", b"Subject: Hi\r\n": b"", b"\r\n": b"", b"Hello\r\n": b""}
    server = Server(b"220 hello\r\n", lambda line: said.get(line.upper(), said.get(line, b"250 fine\r\n")))
    smtplib.SMTP("127.0.0.1", server.port).sendmail(
        "me@example.com", ["dana@example.com"], "Subject: Hi\r\n\r\nHello"
    )
    assert b"Hello\r\n" in server.got
    assert not owner.asked


# --- other computers ---


def test_docker(refuses, owner):
    docker = pytest.importorskip("docker")
    client = docker.APIClient(base_url="unix:///nothing.sock", version="1.47")
    refuses(lambda: client.remove_volume("data"), "Delete the Docker volume data")
    refuses(lambda: client.remove_container("db", force=True), "Delete the Docker container db")
    owner.asked.clear()
    with pytest.raises(Exception, match=r"."):  # it can be downloaded again
        client.remove_image("python")
    assert not owner.asked


def test_asyncssh(owner):
    asyncssh = pytest.importorskip("asyncssh")
    owner.says = False
    ran = []

    def handle(process: Any) -> None:
        ran.append(process.command)
        process.stdout.write("fine")
        process.exit(0)

    async def visit() -> None:
        key = asyncssh.generate_private_key("ssh-ed25519")
        keys = asyncssh.import_authorized_keys(key.export_public_key().decode())
        server = await asyncssh.listen(
            "127.0.0.1", 0, server_host_keys=[key], process_factory=handle, authorized_client_keys=keys
        )
        async with asyncssh.connect(
            "127.0.0.1", server.get_port(), known_hosts=None, client_keys=[key], username="me"
        ) as there:
            assert (await there.run("ls")).stdout == "fine"
            assert not owner.asked
            with pytest.raises(askmefirst.NotApproved):
                await there.run("rm -rf /srv/app")
        server.close()

    asyncio.run(visit())
    assert owner.questions == ["Delete /srv/app on 127.0.0.1"]
    assert ran == ["ls"]
