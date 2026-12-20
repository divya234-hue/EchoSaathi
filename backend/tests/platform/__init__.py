"""Accounts, isolation, limits and failure handling. No network, no credentials.

Uses SQLite unless TEST_DATABASE_URL names a disposable PostgreSQL database,
whose tables these tests empty.
"""
