"""Shared fixtures. Tests run against a Postgres on localhost:5433 (README, "Development"), or TEST_DATABASE_URL.

They use a database of their own, `ps_test`, never the one holding your notes. Tests that need a server
make their own throwaway databases.
"""

import os

import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from priorset import db

ADMIN_URL = os.environ.get("TEST_DATABASE_URL", db.DEFAULT_URL)
DATABASE_URL = make_conninfo(ADMIN_URL, dbname="ps_test")


@pytest.fixture(scope="session", autouse=True)
def schema():
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        try:
            admin.execute("CREATE DATABASE ps_test")
        except psycopg.errors.DuplicateDatabase:
            pass  # made by an earlier run, or by another run starting at the same time
    db.migrate(DATABASE_URL)


@pytest.fixture
async def conn():
    """A connection whose transaction is rolled back after the test, so nothing is left behind."""
    connection = await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row)
    try:
        yield connection
    finally:
        await connection.rollback()
        await connection.close()
