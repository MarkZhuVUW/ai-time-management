"""Canonical IBKR account ID validation, independent of login credentials.

Keep the entire broker-reported identifier as the account key. DUR is a
Paper identifier variant; it must never be normalized to DU or classified
as a live account.
"""
import re

_ACCOUNT = re.compile(r"(?:U|DU|DUR)[0-9]+")
_PAPER = re.compile(r"(?:DU|DUR)[0-9]+")


def valid_account_id(value):
    return isinstance(value, str) and _ACCOUNT.fullmatch(value) is not None


def paper_account_id(value):
    return isinstance(value, str) and _PAPER.fullmatch(value) is not None
