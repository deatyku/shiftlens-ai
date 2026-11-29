"""Manage history access in a local PostgreSQL deployment using a trusted DB account."""

import argparse
from datetime import datetime
from getpass import GetPassWarning, getpass
from hashlib import sha256
import re
import sys
from uuid import UUID, uuid4
import warnings

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from backend.app.history_access import allowlist
from backend.app.persistence import engine_from_env


ROLES = ("HISTORY_READER", "OPERATOR", "MASTER")


def instant(value):
    try:
        result = datetime.fromisoformat(value)
        if result.utcoffset() is not None:
            return result
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Provide an ISO 8601 timestamp with a UTC offset.")


def issue(connection, role, label, issued_at, expires_at, token):
    if role not in ROLES or not label.strip() or not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", token):
        raise ValueError("Provide an allowed role, a label, and a newly generated URL-safe token.")
    if expires_at <= issued_at or expires_at <= connection.scalar(text("SELECT statement_timestamp()")):
        raise ValueError("The token window must be ordered and must end in the future.")
    actor_id, token_id = uuid4(), uuid4()
    connection.execute(text("INSERT INTO actors(id,label,roles) VALUES(:id,:label,ARRAY[:role])"),
                       {"id": actor_id, "label": label, "role": role})
    connection.execute(text("""
        INSERT INTO access_tokens(id,actor_id,token_sha256,issued_at,expires_at)
        VALUES(:id,:actor,:digest,:issued_at,:expires_at)
    """), {"id": token_id, "actor": actor_id, "digest": sha256(token.encode()).hexdigest(),
           "issued_at": issued_at, "expires_at": expires_at})
    return token_id


def grant(connection, token_id, bundle_sha256, expires_at):
    if bundle_sha256 not in allowlist():
        raise ValueError("Bundle is outside the configured history allowlist.")
    result = connection.execute(text("""
        INSERT INTO history_read_grants(access_token_id,bundle_sha256,expires_at)
        SELECT t.id,:bundle,:expires FROM access_tokens t JOIN actors a ON a.id=t.actor_id
        WHERE t.id=:token AND a.is_active AND t.revoked_at IS NULL
          AND a.roles && ARRAY['MASTER','OPERATOR','HISTORY_READER']
          AND NOT 'MAINTAINER'=ANY(a.roles)
          AND :expires > greatest(t.issued_at,statement_timestamp()) AND :expires <= t.expires_at
        ON CONFLICT (access_token_id,bundle_sha256) DO UPDATE
        SET expires_at=EXCLUDED.expires_at,revoked_at=NULL
    """), {"token": token_id, "bundle": bundle_sha256, "expires": expires_at})
    if result.rowcount != 1:
        raise ValueError("Token is ineligible or the grant exceeds its validity window.")


def revoke(connection, token_id, bundle_sha256=None):
    if bundle_sha256 is None:
        result = connection.execute(text("""
            UPDATE access_tokens SET revoked_at=statement_timestamp()
            WHERE id=:token AND revoked_at IS NULL
        """), {"token": token_id})
    else:
        result = connection.execute(text("""
            UPDATE history_read_grants SET revoked_at=statement_timestamp()
            WHERE access_token_id=:token AND bundle_sha256=:bundle AND revoked_at IS NULL
        """), {"token": token_id, "bundle": bundle_sha256})
    return result.rowcount == 1


def read_new_token(parser):
    try:
        if sys.stdin is None or not sys.stdin.isatty():
            parser.exit(2, "Issue tokens only from an interactive terminal.\n")
        with warnings.catch_warnings():
            # getpass warns before attempting to read from its echoing fallback.
            warnings.simplefilter("error", GetPassWarning)
            token = getpass("New token (hidden): ")
            confirmation = getpass("Repeat new token (hidden): ")
    except KeyboardInterrupt:
        code, message = 130, "Token entry cancelled.\n"
    except (GetPassWarning, EOFError, OSError, ValueError):
        code, message = 2, "Unable to guarantee hidden input. Token issuance stopped.\n"
    else:
        if token == confirmation:
            return token
        code, message = 2, "The token confirmation differed.\n"
    parser.exit(code, message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="Confirm the exact local database name.")
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("issue")
    new.add_argument("--role", choices=ROLES, required=True)
    new.add_argument("--label", required=True)
    new.add_argument("--starts-at", type=instant, required=True)
    new.add_argument("--expires-at", type=instant, required=True)
    for command in ("grant", "revoke-grant", "revoke-token"):
        sub = commands.add_parser(command)
        sub.add_argument("--token-id", type=UUID, required=True)
        if command != "revoke-token":
            sub.add_argument("--bundle-sha256", required=True)
        if command == "grant":
            sub.add_argument("--expires-at", type=instant, required=True)
    args = parser.parse_args()
    try:
        engine = engine_from_env()
        if (engine is None or engine.url.host not in {"127.0.0.1", "::1", "localhost"}
                or engine.url.database != args.database
                or {"host", "hostaddr", "service"} & engine.url.query.keys()):
            parser.exit(2, "Expected the explicitly confirmed local PostgreSQL database.\n")
        if args.command == "issue":
            token = read_new_token(parser)
        with engine.begin() as connection:
            if connection.scalar(text("SELECT version_num FROM alembic_version")) != "0005_history_read_grants":
                parser.exit(2, "Expected schema 0005_history_read_grants.\n")
            if args.command == "issue":
                message = str(issue(connection, args.role, args.label, args.starts_at, args.expires_at, token))
            elif args.command == "grant":
                grant(connection, args.token_id, args.bundle_sha256, args.expires_at)
                message = "Grant saved."
            else:
                changed = revoke(connection, args.token_id, getattr(args, "bundle_sha256", None))
                message = "Revoked." if changed else "No active record matched."
        print(message)
    except ValueError as error:
        parser.exit(2, f"{error}\n")
    except SQLAlchemyError:
        parser.exit(2, "Database operation failed. No credentials were displayed.\n")


if __name__ == "__main__":
    main()
