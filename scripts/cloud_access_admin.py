"""Issue, inspect and revoke limited ShiftLens demo access over verified PostgreSQL TLS."""

import argparse
from hashlib import sha256
import getpass
import json
import os
from pathlib import Path
import re
import sys
from uuid import UUID
import warnings

import psycopg
from psycopg import sql

from backend.app.history_access import APPROVED_BUNDLES
from scripts.manage_history_access import instant, read_new_token


INSTALL_VERSION = "cloud-access-sql/v3.1"
INSTALL_TEMPLATE_SHA256 = "ec085fb3e5b4c64907904aea23db3299b694a86cf32087d924d915b1afa9e646"
REVISION = "0005_history_read_grants"
ACTIONS = ("issue", "status", "revoke")
ROLES = ("HISTORY_READER", "MASTER")
IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]{0,62}\Z")
HOST = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,251}[a-zA-Z0-9])?\Z")


class AccessError(ValueError):
    pass


class SafeParser(argparse.ArgumentParser):
    def error(self, _message):
        self.print_usage(sys.stderr)
        self.exit(2, "Invalid arguments. Credentials must be entered in prompts.\n")


def owner_role(installation_id: UUID) -> str:
    return "shiftlens_access_owner_" + installation_id.hex


def install_sql(schema, installer, operator, runtime, installation_id):
    owner = owner_role(installation_id)
    if (not all(IDENTIFIER.fullmatch(v) for v in (schema, installer, operator, runtime))
            or len({installer, operator, runtime, owner}) != 4):
        raise AccessError("Expected separate lowercase installer, operator, runtime and schema identifiers.")
    template = Path(__file__).with_suffix(".sql.in").read_bytes()
    if sha256(template).hexdigest() != INSTALL_TEMPLATE_SHA256:
        raise AccessError("SQL template integrity check failed.")
    replacements = {
        "__SHIFT_SCHEMA__": '"' + schema + '"', "__SCHEMA_NAME__": schema,
        "__INSTALLER_NAME__": installer,
        "__OPERATOR__": '"' + operator + '"', "__OPERATOR_NAME__": operator,
        "__RUNTIME_NAME__": runtime, "__OWNER__": '"' + owner + '"', "__OWNER_NAME__": owner,
        "__APPROVED_BUNDLES__": ",".join("'" + value + "'" for value in sorted(APPROVED_BUNDLES)),
    }
    return re.sub(r"__[A-Z_]+__", lambda match: replacements[match[0]], template.decode("utf-8"))


def db_password(parser):
    try:
        if sys.stdin is None or not sys.stdin.isatty():
            parser.exit(2, "Use an interactive terminal for the database credential.\n")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Database password (hidden): ")
    except KeyboardInterrupt:
        code, message = 130, "Credential entry cancelled.\n"
    except (getpass.GetPassWarning, EOFError, OSError, ValueError):
        code, message = 2, "Unable to guarantee hidden input. Operation stopped.\n"
    else:
        if password:
            return password
        code, message = 2, "A database credential is required.\n"
    parser.exit(code, message)


def connection_parameters(args, password):
    return dict(host=args.host, port=args.port, dbname=args.database, user=args.admin_user, password=password,
                sslmode="verify-full", sslrootcert=str(args.ca_file.resolve()), gssencmode="disable",
                connect_timeout=5, application_name="shiftlens-cloud-access")


def verify_target(connection, args):
    if (not connection.pgconn.ssl_in_use or connection.info.host.casefold() != args.host.casefold()
            or connection.info.port != args.port or connection.info.dbname != args.database
            or connection.info.user != args.admin_user):
        raise AccessError("Target identity or verified TLS was not confirmed.")
    row = connection.execute(sql.SQL("""
        SELECT current_database(), session_user,
               (SELECT array_agg(version_num) FROM {}.alembic_version),
               {}.cloud_access_assert_v3()
    """).format(sql.Identifier(args.schema), sql.Identifier(args.schema))).fetchone()
    expected = [INSTALL_VERSION, args.admin_user, args.runtime_user, owner_role(args.installation_id)]
    if row != (args.database, args.admin_user, [REVISION], expected):
        raise AccessError("Database, administrative role isolation, or Alembic revision did not match.")


def perform(connection, args, digest):
    return connection.execute(sql.SQL("""
        SELECT state, token_id FROM {}.cloud_access_operation(%s,%s,%s,%s,%s,%s,%s)
    """).format(sql.Identifier(args.schema)), (
        args.action, args.operation_id, getattr(args, "role", None), getattr(args, "starts_at", None),
        getattr(args, "expires_at", None), getattr(args, "bundle", None), digest,
    )).fetchone()


def main():
    parser = SafeParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--database", required=True)
    parser.add_argument("--installation-id", required=True, type=UUID)
    parser.add_argument("--schema", default="public")
    parser.add_argument("--revision", choices=(REVISION,), required=True)
    parser.add_argument("--admin-user", required=True)
    parser.add_argument("--runtime-user", required=True)
    parser.add_argument("--ca-file", required=True, type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    for verb in ACTIONS:
        command = commands.add_parser(verb)
        command.add_argument("--operation-id", required=True, type=UUID)
        if verb == "issue":
            command.add_argument("--role", required=True, choices=ROLES)
            command.add_argument("--starts-at", required=True, type=instant)
            command.add_argument("--expires-at", required=True, type=instant)
            command.add_argument("--bundle", action="append", default=[], choices=sorted(APPROVED_BUNDLES))
    args = parser.parse_args()
    if (not HOST.fullmatch(args.host) or args.host.split(".")[0].casefold().endswith("-pooler")
            or not 1 <= args.port <= 65535
            or not all(IDENTIFIER.fullmatch(v) for v in (args.schema, args.database, args.admin_user, args.runtime_user))
            or args.admin_user == args.runtime_user or not args.ca_file.is_file()
            or any(os.getenv(name) for name in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS",
                                                "PGSSLCERT", "PGSSLKEY", "PGSSLPASSWORD"))):
        parser.exit(2, "Invalid target, roles, TLS trust file or inherited PostgreSQL routing options.\n")
    password = db_password(parser)
    digest = None
    if args.action == "issue":
        token = read_new_token(parser)
        if not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", token):
            parser.exit(2, "Provide a newly generated URL-safe token.\n")
        digest = sha256(token.encode()).hexdigest()
        del token
    try:
        with psycopg.connect(**connection_parameters(args, password)) as connection:
            verify_target(connection, args)
            state, token_id = perform(connection, args, digest)
    except AccessError as error:
        message = str(error)
    except (psycopg.Error, OSError, ValueError):
        message = "Operation failed or commit outcome unknown. Check status with the same operation UUID."
    else:
        print(json.dumps({"state": state, "token_id": str(token_id) if token_id else None}))
        return
    parser.exit(2, message + "\n")


if __name__ == "__main__":
    main()
