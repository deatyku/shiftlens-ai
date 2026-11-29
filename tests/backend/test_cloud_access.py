from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from backend.app.history_access import APPROVED_BUNDLES
from test_history_api import imported_history
from test_http_import import bundle, db
from test_phase42_migrations import migration_database, upgrade


def install_id(schema):
    return uuid5(NAMESPACE_URL, schema)


def logins(schema):
    return schema + "_operator", schema + "_runtime"


@contextmanager
def installed(engine):
    from scripts.cloud_access_admin import install_sql, owner_role

    with engine.begin() as conn:
        schema = conn.scalar(text("SELECT current_schema()"))
        operator, runtime = logins(schema)
        for role in (operator, runtime):
            conn.execute(text(f'CREATE ROLE "{role}" LOGIN'))
        conn.connection.driver_connection.execute(install_sql(schema, conn.scalar(text("SELECT current_user")), operator, runtime, install_id(schema)))
    try:
        yield engine, schema
    finally:
        with engine.begin() as conn:
            for role in (operator, runtime, owner_role(install_id(schema))):
                conn.execute(text(f'DROP OWNED BY "{role}"'))
                conn.execute(text(f'DROP ROLE "{role}"'))


@pytest.fixture
def ledger(migration_database):
    upgrade(migration_database, "0005_history_read_grants")
    with installed(migration_database) as value:
        yield value


def operation(ledger, action, operation_id, *, role=None, begins=None, ends=None, bundles=None, digest=None):
    engine, schema = ledger
    with engine.begin() as conn:
        conn.execute(text(f'SET LOCAL ROLE "{logins(schema)[0]}"'))
        return conn.execute(text(f"""
            SELECT state, token_id FROM "{schema}".cloud_access_operation(
                :action,:id,:role,:begins,:ends,:bundles,:digest)
        """), dict(action=action,id=operation_id,role=role,begins=begins,ends=ends,bundles=bundles,digest=digest)).one()


def options(role="HISTORY_READER", token="synthetic cloud access test"):
    now = datetime.now(timezone.utc)
    return dict(role=role, begins=now-timedelta(minutes=1), ends=now+timedelta(hours=1),
                bundles=sorted(APPROVED_BUNDLES) if role=="HISTORY_READER" else [],
                digest=sha256(token.encode()).hexdigest())


def counts(ledger):
    with ledger[0].connect() as conn:
        return tuple(conn.scalar(text(f"SELECT count(*) FROM {name}"))
                     for name in ("actors","access_tokens","history_read_grants","cloud_access_operations"))


def test_replay_after_unobserved_commit_has_no_duplicate(ledger):
    operation_id=uuid4()
    args=options()
    first=operation(ledger,"issue",operation_id,**args)
    second=operation(ledger,"issue",operation_id,**{**args,"bundles":list(reversed(args["bundles"]))})
    assert first == second == operation(ledger,"status",operation_id)
    assert first.state=="ACTIVE"
    assert counts(ledger)==(1,1,2,1)
    for changed in ({"digest":"a"*64},{"ends":args["ends"]+timedelta(minutes=1)},{"bundles":args["bundles"][:1]}):
        with pytest.raises(DBAPIError):
            operation(ledger,"issue",operation_id,**{**args,**changed})
    assert counts(ledger)==(1,1,2,1)
    assert operation(ledger,"revoke",operation_id).state=="REVOKED"
    assert operation(ledger,"issue",operation_id,**args).state=="REVOKED"


def test_parallel_retry_creates_a_single_identity(ledger):
    operation_id=uuid4()
    params=options()
    with ThreadPoolExecutor(max_workers=4) as pool:
        calls=[pool.submit(operation,ledger,"issue",operation_id,**params) for _ in range(4)]
        assert len({f.result() for f in calls})==1
    assert counts(ledger)==(1,1,2,1)


def test_partial_failure_rolls_back_actor_token_receipt_and_grants(ledger):
    with ledger[0].begin() as conn:
        conn.execute(text("ALTER TABLE history_read_grants ADD CHECK (false)"))
    with pytest.raises(DBAPIError):
        operation(ledger,"issue",uuid4(),**options())
    assert counts(ledger)==(0,0,0,0)


def test_grant_roles_and_window_closed_by_default(ledger):
    master=options("MASTER")
    rec=operation(ledger,"issue",uuid4(),**master)
    assert rec.state=="ACTIVE" and counts(ledger)==(1,1,0,1)
    for bad in ({**master,"role":"MAINTAINER"}, {**master,"bundles":sorted(APPROVED_BUNDLES)},
                {**options(),"bundles":["c"*64]}, {**master,"ends":master["ends"]+timedelta(days=3)}):
        with pytest.raises(DBAPIError):
            operation(ledger,"issue",uuid4(),**bad)
    scheduled={**options("MASTER","separate fixture"),
               "begins":master["begins"]+timedelta(minutes=10)}
    assert operation(ledger,"issue",uuid4(),**scheduled).state=="SCHEDULED"
    assert counts(ledger)==(2,2,0,2)



def test_cli_fail_closed_on_getpass_warning_without_attempting_connection(monkeypatch, tmp_path, capsys):
    import getpass
    import sys
    import warnings
    from io import StringIO
    from unittest.mock import Mock

    from scripts import cloud_access_admin as cli

    secret = "synthetic test value must never appear"
    terminal = StringIO(secret)
    monkeypatch.setattr(terminal, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stdin", terminal)
    ca = tmp_path / "unused-ca.pem"
    ca.touch()
    monkeypatch.setattr(sys, "argv", [
        "cloud_access_admin", "--host", "localhost", "--database", "technical", "--admin-user", "admin_test",
        "--runtime-user", "runtime_test", "--revision", cli.REVISION, "--ca-file", str(ca),
        "--installation-id", str(uuid4()), "status", "--operation-id", str(uuid4()),
    ])
    connect = Mock()
    monkeypatch.setattr(cli.psycopg, "connect", connect)

    def warn(_prompt):
        warnings.warn(secret, getpass.GetPassWarning)
        pytest.fail("fallback continued")

    monkeypatch.setattr(getpass, "getpass", warn)
    with pytest.raises(SystemExit) as failed:
        cli.main()
    assert failed.value.code == 2 and failed.value.__context__ is None
    output = capsys.readouterr()
    assert secret not in output.err and not output.out and terminal.tell() == 0
    connect.assert_not_called()


def test_connection_settings_pin_target_ca_and_tls(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts import cloud_access_admin as cli

    args = SimpleNamespace(host="localhost", port=55432, database="technical", admin_user="admin_test",
                           runtime_user="runtime_test", ca_file=tmp_path/"ca.pem", schema="public", installation_id=uuid4())
    parameters = cli.connection_parameters(args,"synthetic")
    assert (parameters["sslmode"],parameters["gssencmode"]) == ("verify-full","disable")
    assert parameters["sslrootcert"] == str(args.ca_file.resolve())
    connection = Mock(
        info=SimpleNamespace(host=args.host,port=args.port,dbname="different",user=args.admin_user),
        pgconn=SimpleNamespace(ssl_in_use=True),
    )
    with pytest.raises(cli.AccessError,match="Target identity"):
        cli.verify_target(connection,args)
    connection.execute.assert_not_called()
    connection.info.dbname = args.database
    connection.pgconn.ssl_in_use = False
    with pytest.raises(cli.AccessError,match="verified TLS"):
        cli.verify_target(connection,args)
    connection.pgconn.ssl_in_use = True
    connection.execute.return_value.fetchone.side_effect = [
        (args.database, args.admin_user, [cli.REVISION],
         [cli.INSTALL_VERSION, args.admin_user, args.runtime_user, cli.owner_role(args.installation_id)]),
    ]
    cli.verify_target(connection,args)


def test_issued_reader_cannot_write_and_revoke_closes_all_gets(db, imported_history):
    from fastapi.testclient import TestClient
    from backend.app.main import app

    with installed(db) as configured:
        assert_active_then_revoked(configured, imported_history, app)


def assert_active_then_revoked(configured, imported_history, app):
    import os
    from fastapi.testclient import TestClient
    from unittest.mock import patch

    token="synthetic_reader_for_integrated_cloud_admin_tests"
    identifier=uuid4()
    operation(configured,"issue",identifier,**options(token=token))
    headers={"Authorization":"Bearer "+token}
    root="/api/v1/history/shifts"
    shift=f"{root}/{imported_history['S10']['shift_id']}"
    paths=(root,shift,shift+"/timeline",shift+"/slow-cycles")
    event=f"/api/v1/stop-events/{uuid4()}"
    with TestClient(app) as client:
        # Only the server-side configured bundle allowlist grants effective visibility.
        assert client.get(root,headers=headers).status_code==403
    with patch.dict(os.environ,SHIFTLENS_HISTORY_READ_BUNDLE_SHA256=",".join(sorted(APPROVED_BUNDLES))):
        with TestClient(app,headers=headers) as client:
            assert [client.get(path).status_code for path in paths]==[200,200,200,200]
            assert client.post("/api/v1/imports").status_code==403
            assert client.put(event+"/decision",json={"category":"OTHER","expected_version":0}).status_code==403
            assert client.post(event+"/analyses",headers={**headers,"Idempotency-Key":str(uuid4())}).status_code==403
            master="synthetic_master_for_integrated_cloud_admin_tests"
            master_id=uuid4()
            operation(configured,"issue",master_id,**options(role="MASTER",token=master))
            signed={"Authorization":"Bearer "+master}
            assert client.get(root,headers=signed).status_code==403
            events=client.get(f"/api/v1/shifts/{imported_history['S01']['shift_id']}/stop-events",headers=signed).json()["items"]
            decision=client.put("/api/v1/stop-events/"+events[0]["event_id"]+"/decision",
                                headers=signed,json={"category":"OTHER","expected_version":0})
            assert decision.status_code==200
            from backend.app import analysis
            from unittest.mock import Mock
            transport = Mock(side_effect=AssertionError("External provider must remain closed"))
            with patch.object(analysis, "_groq_request", transport):
                result = client.post("/api/v1/stop-events/"+events[0]["event_id"]+"/analyses",
                                     headers={**signed,"Idempotency-Key":str(uuid4())})
            assert result.status_code == 201 and result.json()["status"] == "PROVIDER_UNAVAILABLE"
            transport.assert_not_called()
            # Revoke while both credentials are still active.
            assert operation(configured, "status", identifier).state == "ACTIVE"
            assert operation(configured, "status", master_id).state == "ACTIVE"
            assert operation(configured, "revoke", identifier).state == "REVOKED"
            assert all(client.get(path).status_code == 401 for path in paths)
            assert operation(configured, "revoke", master_id).state == "REVOKED"
            assert client.put("/api/v1/stop-events/"+events[0]["event_id"]+"/decision",
                              headers=signed,json={"category":"OTHER","expected_version":1}).status_code == 401


def test_cli_redacts_invalid_argv_and_database_error(monkeypatch, tmp_path, capsys):
    import sys
    from unittest.mock import Mock

    from scripts import cloud_access_admin as cli

    synthetic = "synthetic-private-input-for-redaction-tests"
    ca = tmp_path / "test-ca.pem"
    ca.touch()
    args = [
        "cloud_access_admin", "--host", "localhost", "--database", "technical", "--admin-user", "admin_test",
        "--runtime-user", "runtime_test", "--revision", cli.REVISION, "--ca-file", str(ca),
        "--installation-id", str(uuid4()), "status", "--operation-id", str(uuid4()),
    ]
    connect = Mock(side_effect=cli.psycopg.OperationalError(synthetic))
    monkeypatch.setattr(cli.psycopg, "connect", connect)
    monkeypatch.setattr(cli, "db_password", lambda _parser: synthetic)
    monkeypatch.setattr(sys, "argv", args + [synthetic])
    with pytest.raises(SystemExit) as failed:
        cli.main()
    assert failed.value.code == 2
    connect.assert_not_called()
    assert synthetic not in capsys.readouterr().err

    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit) as failed:
        cli.main()
    assert failed.value.code == 2 and failed.value.__context__ is None
    output = capsys.readouterr()
    assert not output.out and synthetic not in output.err
    assert "same operation UUID" in output.err
def test_installer_renders_an_explicit_separate_owner_and_logins():
    from scripts.cloud_access_admin import install_sql
    sql = install_sql("technical", "technical_installer", "technical_operator", "technical_runtime", uuid4())
    assert "NOLOGIN" in sql and "OWNER TO" in sql
    assert '"technical_operator"' in sql and "'technical_runtime'" in sql
def catalog_audit(conn, schema):
    return conn.scalar(text(f'SELECT "{schema}".cloud_access_assert_v3()'))


def test_owner_is_exactly_scoped_and_public_is_denied(ledger):
    from scripts.cloud_access_admin import owner_role

    engine, schema = ledger
    operator, runtime = logins(schema)
    owner = owner_role(install_id(schema))
    with engine.begin() as conn:
        assert catalog_audit(conn, schema) == ["cloud-access-sql/v3.1", operator, runtime, owner]
        result = conn.execute(text("""
            SELECT rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls
            FROM pg_roles WHERE rolname=:role
        """), {"role": owner}).one()
        assert tuple(result) == (False,) * 6
        assert conn.scalar(text("SELECT has_column_privilege(:role,:table,'label','INSERT')"),
                           {"role": owner, "table": f"{schema}.actors"})
        assert not conn.scalar(text("SELECT has_table_privilege(:role,:table,'SELECT')"),
                               {"role": owner, "table": f"{schema}.actors"})
        assert not conn.scalar(text("SELECT has_column_privilege(:role,:table,'label','UPDATE')"),
                               {"role": owner, "table": f"{schema}.actors"})


@pytest.mark.parametrize("unsafe_acl", [
    'GRANT EXECUTE ON FUNCTION {function} TO PUBLIC',
    'GRANT EXECUTE ON FUNCTION {function} TO {runtime}',
    'GRANT {owner} TO {runtime} WITH INHERIT FALSE, SET TRUE',
    'GRANT {operator} TO {runtime} WITH INHERIT TRUE, SET FALSE',
    'GRANT INSERT (label) ON {schema}.actors TO {operator}',
    'GRANT UPDATE (revoked_at) ON {schema}.access_tokens TO {operator}',
    'GRANT SELECT (id) ON {schema}.cloud_access_operations TO {operator}',
    'GRANT SELECT ON {schema}.cloud_access_operations TO {runtime}',
    'GRANT UPDATE (label) ON {schema}.actors TO {owner}',
    'GRANT SELECT (id) ON {schema}.cloud_access_operations TO PUBLIC',
    'ALTER TABLE {schema}.actors OWNER TO {operator}',
])
def test_effective_permissions_fail_closed(ledger, unsafe_acl):
    from scripts.cloud_access_admin import owner_role

    engine, schema = ledger
    operator, runtime = logins(schema)
    statement = unsafe_acl.format(schema=schema, operator=operator, runtime=runtime, owner=owner_role(install_id(schema)),
        function=f"{schema}.cloud_access_operation(text,uuid,text,timestamptz,timestamptz,text[],text)")
    with pytest.raises(DBAPIError) as problem:
        with engine.begin() as conn:
            conn.execute(text(statement))
            catalog_audit(conn, schema)
    assert problem.value.orig.sqlstate == "42501"
    assert counts(ledger) == (0, 0, 0, 0)


def test_master_analysis_off_never_reaches_provider(ledger, monkeypatch):
    from backend.app import analysis
    from backend.app.groq_approval import APPROVED_REPORT_SHA256
    from unittest.mock import Mock

    assert APPROVED_REPORT_SHA256 is None
    transport = Mock(side_effect=AssertionError("Provider transport must remain closed"))
    monkeypatch.setattr(analysis, "_groq_request", transport)
    monkeypatch.setenv("SHIFTLENS_GROQ_ADMISSION", "synthetic_invalid_admission")
    assert analysis.budget_from_environment() is None
    transport.assert_not_called()


@pytest.mark.parametrize(("role_index", "membership"), [
    (0, "SET"), (0, "INHERIT"), (0, "ADMIN"),
    (1, "SET"), (1, "INHERIT"), (1, "ADMIN"),
    (0, "INDIRECT"),
])
def test_reverse_membership_blocks_operations_until_revoke(ledger, role_index, membership):
    from psycopg import sql

    engine, schema = ledger
    operational = logins(schema)[role_index]
    outsider = "access_outsider_" + uuid4().hex
    intermediary = "access_bridge_" + uuid4().hex
    record = uuid4()
    params = options()
    assert operation(ledger, "issue", record, **params).state == "ACTIVE"

    with engine.begin() as conn:
        pg = conn.connection.driver_connection
        pg.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(outsider)))
        pg.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(intermediary)))
        member = intermediary if membership == "INDIRECT" else outsider
        if membership == "INDIRECT":
            pg.execute(sql.SQL("GRANT {} TO {} WITH SET TRUE, INHERIT TRUE").format(
                sql.Identifier(intermediary), sql.Identifier(outsider)))
        options_sql = sql.SQL("ADMIN {}, INHERIT {}, SET {}").format(
            sql.Literal(membership == "ADMIN"),
            sql.Literal(membership in {"INHERIT", "INDIRECT"}),
            sql.Literal(membership in {"SET", "INDIRECT"}),
        )
        pg.execute(sql.SQL("GRANT {} TO {} WITH {}").format(
            sql.Identifier(operational), sql.Identifier(member), options_sql))
        if role_index == 1 and membership == "INHERIT":
            pg.execute(sql.SQL("GRANT SELECT ON {}.actors TO {}").format(
                sql.Identifier(schema), sql.Identifier(operational)))

    def inherited_runtime_read():
        with engine.connect() as conn:
            return conn.scalar(text("SELECT has_table_privilege(:member,:relation,'SELECT')"),
                               {"member": outsider, "relation": f"{schema}.actors"})

    try:
        with pytest.raises(DBAPIError) as failure:
            operation(ledger, "revoke", record)
        assert failure.value.orig.sqlstate == "42501"
        if role_index == 1 and membership == "INHERIT":
            assert inherited_runtime_read()
        with engine.begin() as conn:
            pg = conn.connection.driver_connection
            pg.execute(sql.SQL("REVOKE {} FROM {}").format(sql.Identifier(operational), sql.Identifier(member)))
        assert operation(ledger, "status", record).state == "ACTIVE"
        if role_index == 1 and membership == "INHERIT":
            assert not inherited_runtime_read()
        assert operation(ledger, "revoke", record).state == "REVOKED"
    finally:
        with engine.begin() as conn:
            pg = conn.connection.driver_connection
            for role in (outsider, intermediary):
                pg.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_installation_rolls_back_on_reverse_membership(migration_database):
    from psycopg import errors, sql
    from scripts.cloud_access_admin import install_sql, owner_role

    engine = migration_database
    upgrade(engine, "0005_history_read_grants")
    with engine.connect() as conn:
        schema, installer = conn.execute(text("SELECT current_schema(),current_user")).one()
        operator, runtime = logins(schema)
        outsider = "access_install_" + uuid4().hex
        pg = conn.connection.driver_connection
        for role in (operator, runtime, outsider):
            pg.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
        pg.execute(sql.SQL("GRANT {} TO {} WITH ADMIN TRUE, INHERIT FALSE, SET FALSE").format(
            sql.Identifier(runtime), sql.Identifier(outsider)))
        identity = install_id(schema)
        with pytest.raises(errors.InsufficientPrivilege) as rejected:
            with conn.begin_nested():
                pg.execute(install_sql(schema, installer, operator, runtime, identity))
        assert rejected.value.sqlstate == "42501"
        assert conn.scalar(text("SELECT to_regrole(:owner)"), {"owner": owner_role(identity)}) is None
        assert conn.scalar(text("SELECT to_regclass(:ledger)"), {"ledger": f"{schema}.cloud_access_operations"}) is None
