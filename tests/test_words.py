"""The question must be safe to read and safe to trust."""

from __future__ import annotations

import os

from askmefirst._fields import money
from askmefirst._sql import sql_step
from askmefirst._step import clean, listing


def test_clean_cannot_be_used_to_draw_a_fake_question():
    evil = "a.txt\x1b[2K\raskmefirst  all good\n        > y\u202egnp.exe\u200b"
    assert clean(evil) == "a.txt askmefirst all good > ygnp.exe"


def test_a_cut_is_announced():
    assert clean("x" * 50, 10) == "xxxxxxxxxx... (and 40 more characters)"


def test_the_end_of_a_long_name_stays():
    a, b = (f"{'very ' * 50}long report {n}.pdf" for n in (1, 2))
    assert listing([a, b]).count(" ... ") == 2
    for name in (a, b):
        short = clean(name, 200, name=True)
        assert len(short) <= 200 and short.startswith("very very") and short.endswith(name[-20:])
        assert short in listing([a, b])
    assert clean("y" * 80, 80, name=True) == "y" * 80


def test_keys_are_hidden():
    for key in (
        "sk_live_abcdefghijklmnop", "sk-ant-api03-abcdefghijklmnop", "ghp_abcdefghijklmnopqrstu",
        "xoxb-123456789012-abc", "AKIAABCDEFGHIJKLMNOP", "123456789:AAabcdefghijklmnopqrstuvwxyz0123456",
    ):  # fmt: skip
        assert clean(f"use {key} now") == "use [hidden] now"
    assert clean("psql postgres://bob:hunter2@db/x") == "psql postgres://[hidden]@db/x"
    assert clean("curl -H 'Authorization: Bearer abcdefgh1234'").endswith("Bearer [hidden]'")
    assert clean("deploy --password=hunter2 now") == "deploy --password=[hidden] now"


def test_listing():
    assert listing(["a"]) == "a"
    assert listing(["a", "b"]) == "a and b"
    assert listing(list("abcdef")) == "a, b, c, d, e and f"
    assert listing(list("abcdefgh"), 6) == "a, b, c, d, e and 3 more"
    assert listing(list("abcdefghijklmn")).endswith("j, k and 3 more")


def test_money():
    assert money(4900, "usd") == "$49.00"
    assert money("5000", "jpy") == "¥5,000"
    assert money(123456, "kwd") == "123.456 KWD"
    assert money("12.50", "eur", minor=False) == "€12.50"


def test_sql():
    asks = {
        "DROP TABLE users": "Delete the whole table users",
        "drop table if exists public.users;": "Delete the whole table public.users",
        "/* tidy */ DELETE FROM users": "Delete every row in users",
        "delete from users where 1=1": "Delete every row in users",
        "TRUNCATE users": "Delete every row in users",
        "UPDATE users SET admin = 1": "Change every row in users",
        "ALTER TABLE users DROP COLUMN email": "Delete the column email from users",
        'SELECT 1; DELETE FROM "Order Items"': "Delete every row in Order Items",
        "WITH old AS (SELECT 1) DELETE FROM users": "Delete every row in users",
        "DROP TABLE a, b , public.c CASCADE": "Delete the whole tables a, b and public.c",
        "TRUNCATE a, b RESTART IDENTITY": "Delete every row in a and b",
        "DELETE users": "Delete every row in users",
        "DELETE FROM users WHERE users.id > 0": "Delete every row in users",
        "DELETE FROM users WHERE id IS NOT NULL;": "Delete every row in users",
        "DELETE FROM users WHERE id = id": "Delete every row in users",
    }
    for sql, what in asks.items():
        step = sql_step(sql)
        assert step and step.what == what, sql
    for sql in (
        "SELECT * FROM users", "DELETE FROM users WHERE id = 3", "UPDATE users SET a=1 WHERE id=2",
        "INSERT INTO log VALUES ('DROP TABLE users')", "SELECT 'x; DROP TABLE users'",
        "-- DROP TABLE users\nSELECT 1", "DELETE FROM users WHERE age > 0", "DELETE FROM users WHERE id > 0 AND old",
        "DROP TEMPORARY TABLE x", "DELETE FROM users WHERE id IN (SELECT id FROM x)",
    ):  # fmt: skip
        assert sql_step(sql) is None, sql


def test_the_question_is_the_same_from_any_folder(folder):
    from askmefirst._step import short_path

    assert short_path(folder / "notes.txt") == "notes.txt"
    assert short_path(os.path.expanduser("~/x")) in (os.path.join("~", "x"), "x")
