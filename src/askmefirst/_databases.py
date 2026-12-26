"""Watching the methods that database libraries run their statements with."""

from __future__ import annotations

import functools
import inspect
import os
import re
import sys
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import unquote, urlsplit

from . import _core, _files, _sql
from ._core import check, cleared, passed
from ._step import Step, clean, listing
from ._wrap import seen, wrap, wrap_async


def _asking(base: Any, look: Callable[..., Any], *names: str, **extra: Any) -> Any:
    """A subclass whose methods ask first. For classes written in C, whose methods can't be replaced."""

    def method(name: str) -> Any:
        def run(self: Any, *args: Any, **kwargs: Any) -> Any:
            if not _core.state.kinds or passed("sql"):
                return getattr(super(made, self), name)(*args, **kwargs)
            check(seen(look, (self, *args), {}))
            with cleared("sql"):
                return getattr(super(made, self), name)(*args, **kwargs)

        return run

    made: Any = type(base.__name__, (base,), {**{n: method(n) for n in names}, **extra})
    return made


def _sqlite(module: Any) -> None:
    """Questions about a file that was there before. A new one, or one in memory, can be made again."""
    connect = module.connect
    if hasattr(connect, "__askmefirst__"):
        return
    attach = re.compile(r"\s*ATTACH\s+(?:DATABASE\s+)?'([^']+)'", re.I)

    def look(self: Any, sql: Any = "", *_: Any) -> Step | None:
        conn = self.connection if isinstance(self, module.Cursor) else self

        def rows(table: str) -> int | None:
            try:
                found = module.Cursor(conn).execute(f"SELECT count(*) FROM {table}")
                return int(found.fetchone()[0])
            except module.Error:
                return None

        if m := attach.match(sql):
            conn._askmefirst_real = conn._askmefirst_real or matters(m[1])
            conn._askmefirst_name = None  # it can be about either file now
        name = getattr(conn, "_askmefirst_name", None)
        where = f" in {_files.named(name)}" if name else ""
        return _sql.sql_step(sql, rows, where) if getattr(conn, "_askmefirst_real", False) else None

    def file_of(database: Any) -> str | None:
        name = os.fsdecode(database)
        if name.startswith("file:"):
            at = urlsplit(name)
            name = "" if "mode=memory" in at.query else unquote(at.path)
            if os.name == "nt":  # file:///C:/work/shop.db
                name = re.sub(r"^/+(?=[A-Za-z]:)", "", name)
        return _files.full(name) if name and ":memory:" not in name else None

    def matters(database: Any) -> bool:
        path = file_of(database)
        return bool(path) and os.path.exists(path or "") and not _files.is_scratch(path or "")

    names = ("execute", "executemany", "executescript")
    asking_cursor = _asking(module.Cursor, look, *names)

    @functools.lru_cache
    def connection(base: Any) -> Any:
        def cursor(self: Any, factory: Any = None) -> Any:
            if factory is None:
                return base.cursor(self, asking_cursor)
            asks = isinstance(factory, type) and issubclass(factory, module.Cursor)
            return base.cursor(self, _asking(factory, look, *names) if asks else factory)

        return _asking(base, look, *names, cursor=cursor)

    @functools.wraps(connect)
    def connects(database: Any, *args: Any, **kwargs: Any) -> Any:
        if len(args) < 5:  # the fifth is the factory
            kwargs["factory"] = connection(kwargs.get("factory") or module.Connection)
        try:
            real = matters(database)
        except Exception:
            real = True
        conn = connect(database, *args, **kwargs)
        try:
            conn._askmefirst_real = real
            conn._askmefirst_name = file_of(database)
        except AttributeError:
            pass
        return conn

    connects.__askmefirst__ = True  # type: ignore[attr-defined]
    module.connect = connects
    sys.modules["sqlite3"].connect = connects  # type: ignore[attr-defined]


def _query(self: Any, query: Any = "", *_: Any, **__: Any) -> Step | None:
    def where() -> str:
        about = self.connection.info
        return _sql.place(about.host, about.dbname)

    return _sql.sql_step(query.as_string(self) if hasattr(query, "as_string") else query, where=where)


def _where(thing: Any) -> str:
    """The database of a connection or cursor, from what it keeps. Asking for it could run a query."""
    for name in ("connection", "_connection", "_cnx"):
        thing = getattr(thing, name, None) or thing
    if about := getattr(thing, "_params", None):  # asyncpg
        at = getattr(thing, "_addr", "")
        return _sql.place(at if isinstance(at, str) else at[0], about.database)
    kept = vars(thing)
    host, database = (
        next((v for n in names if isinstance(v := kept.get(n), (str, bytes)) and v), "")
        for names in (("host", "_host", "server_host"), ("database", "_database", "db", "_db"))
    )
    return _sql.place(host, database)


def _psycopg(module: Any) -> None:
    for name in ("execute", "executemany"):
        for kind in ("Cursor", "ServerCursor"):
            wrap(getattr(module, kind), name, _query, "sql")
            wrap_async(getattr(module, f"Async{kind}"), name, _query, "sql")


def _psycopg2(module: Any) -> None:
    from psycopg2 import extensions  # type: ignore[import-untyped]

    if hasattr(module.connect, "__askmefirst__"):
        return

    order = ("cursor_factory", "scrollable", "withhold")

    @functools.lru_cache
    def asking_cursor(kind: Any) -> Any:
        return _asking(kind, _query, "execute", "executemany", _askmefirst=True)

    @functools.lru_cache
    def connection(base: Any) -> Any:
        def cursor(self: Any, *args: Any, **kwargs: Any) -> Any:
            made = base.cursor(self, *args, **kwargs)  # only this tells which kind it would be
            kind = type(made)
            if "_askmefirst" in vars(kind):
                return made
            args, kwargs = args[:1], {**dict(zip(order, args[1:], strict=False)), **kwargs}
            return base.cursor(self, *args, **{**kwargs, "cursor_factory": asking_cursor(kind)})

        return type(base.__name__, (base,), {"cursor": cursor})

    original = module.connect

    @functools.wraps(original)
    def connects(dsn: Any = None, connection_factory: Any = None, *args: Any, **kwargs: Any) -> Any:
        return original(dsn, connection(connection_factory or extensions.connection), *args, **kwargs)

    connects.__askmefirst__ = True  # type: ignore[attr-defined]
    module.connect = connects


# Pure Python packages: the class, and the methods that every statement goes through.
PLAIN = {
    "asyncpg.connection": ("Connection", "execute executemany fetch fetchval fetchrow fetchmany"),
    "pymysql.connections": ("Connection", "query"),
    "aiomysql.connection": ("Connection", "query"),
    "MySQLdb.connections": ("Connection", "query"),
    "mysql.connector.cursor": ("MySQLCursor", "execute executemany"),
    "mysql.connector.cursor_cext": ("CMySQLCursor", "execute executemany"),
    "mysql.connector.aio.cursor": ("MySQLCursor", "execute executemany"),
    "pg8000.core": ("CoreConnection", "execute_simple execute_unnamed"),
    "redshift_connector.cursor": ("Cursor", "execute"),
    "snowflake.connector.cursor": ("SnowflakeCursorBase SnowflakeCursor", "execute"),
    "databricks.sql.client": ("Cursor", "execute"),
    "clickhouse_driver.client": ("Client", "execute execute_iter"),
    "trino.dbapi": ("Cursor", "execute"),
    "cassandra.cluster": ("Session", "execute execute_async"),
}


def _plain(name: str) -> Callable[[Any], None]:
    kinds, methods = PLAIN[name]

    def look(self: Any, sql: Any = "", *_: Any, **__: Any) -> Step | None:
        return _sql.sql_step(getattr(sql, "query_string", sql), where=lambda: _where(self))

    def patch(module: Any) -> None:
        for kind in kinds.split():
            if hasattr(module, kind):
                for method in methods.split():
                    _either(getattr(module, kind), method, look, "sql")

    return patch


def _either(owner: Any, name: str, look: Callable[..., Any], layer: str) -> None:
    (wrap_async if inspect.iscoroutinefunction(vars(owner).get(name)) else wrap)(owner, name, look, layer)


def _mongo(module: Any) -> None:
    def named(thing: Any) -> str:
        return clean(getattr(thing, "name", thing), 100)

    def where(client: Any, database: Any = "") -> str:
        try:
            hosts = sorted(host for host, _ in (client or database.client)._topology_settings.seeds)
        except Exception:
            hosts = []
        return _sql.place(listing(hosts) if hosts else "", named(database))

    def drop(self: Any, *_: Any, **__: Any) -> Step:
        return Step("delete", f"Delete the whole collection {named(self)}{where(None, self.database)}")

    def drop_collection(self: Any, which: Any, *_: Any, **__: Any) -> Step:
        return Step("delete", f"Delete the whole collection {named(which)}{where(None, self)}")

    def drop_database(self: Any, which: Any, *_: Any, **__: Any) -> Step:
        return Step("delete", f"Delete the whole database {named(which)}{where(self)}")

    def delete_many(self: Any, filter: Any, *_: Any, **__: Any) -> Step | None:
        if isinstance(filter, Mapping) and filter:
            return None
        return Step("delete", f"Delete every document in {named(self)}{where(None, self.database)}")

    def bulk_write(self: Any, requests: Any, *_: Any, **__: Any) -> Step | None:
        for r in requests if isinstance(requests, (list, tuple)) else ():
            if type(r).__name__ == "DeleteMany" and not getattr(r, "_filter", None):
                return delete_many(self, {})
        return None

    looks = {
        "Collection": (drop, delete_many, bulk_write),
        "Database": (drop_collection,),
        "MongoClient": (drop_database,),
    }
    for kind, those in looks.items():
        for prefix in ("", "Async"):
            if owner := getattr(module, prefix + kind, None):
                for look in those:
                    _either(owner, look.__name__, look, "mongo")


def _redis(module: Any) -> None:
    def look(self: Any, *args: Any, **_: Any) -> Step | None:
        said = " ".join(a.decode() if isinstance(a, bytes) else str(a) for a in args[:1]).upper()
        if not said.startswith(("FLUSHALL", "FLUSHDB")):
            return None
        pool = getattr(self, "connection_pool", None)
        host = (getattr(pool, "connection_kwargs", None) or {}).get("host", "")
        which = "every Redis database" if "ALL" in said else "the Redis database"
        return Step("delete", f"Delete everything in {which}{_sql.place(host) or ' on this server'}")

    for kind in ("Redis", "Valkey", "RedisCluster", "ValkeyCluster", "Pipeline"):
        if owner := getattr(module, kind, None):
            _either(owner, "execute_command", look, "redis")


PATCHES: dict[str, Callable[[Any], None]] = {
    "sqlite3.dbapi2": _sqlite,
    "psycopg": _psycopg,
    "psycopg2": _psycopg2,
    **{name: _plain(name) for name in PLAIN},
    **{
        f"pymongo.{kind}{name}": _mongo
        for kind in ("", "synchronous.", "asynchronous.")
        for name in ("collection", "database", "mongo_client")
    },
    **{
        f"{package}.{name}": _redis
        for package in ("redis", "valkey")
        for name in ("client", "cluster", "asyncio.client", "asyncio.cluster")
    },
}
