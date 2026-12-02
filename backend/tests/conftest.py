"""Test-only shims for optional server bindings not present in this sandbox.

The application talks to PostgreSQL through ``psycopg_pool.ConnectionPool`` and
to Redis through the installed ``redis`` client. The local sandbox has neither a
database server nor the ``psycopg_pool`` wheel, so a minimal pool stub is
registered before any application import. Service tests replace
``pool.connection`` with an in-memory fake, so the stub is never used to open a
real socket.
"""
import sys
import types


if "psycopg_pool" not in sys.modules:
    module = types.ModuleType("psycopg_pool")

    class ConnectionPool:
        def __init__(self, *args, **kwargs):
            self._args = args
            self._kwargs = kwargs

        def open(self, wait=False):
            return None

        def close(self):
            return None

        def connection(self):  # pragma: no cover - replaced by fakes in tests
            raise RuntimeError("No database server is available in this test environment.")

    module.ConnectionPool = ConnectionPool
    module.PoolTimeout = type("PoolTimeout", (Exception,), {})
    sys.modules["psycopg_pool"] = module
