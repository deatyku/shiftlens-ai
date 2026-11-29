from alembic import context

from backend.app.persistence import engine_from_env, postgres_url


def migrate(connection):
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(url=postgres_url(), dialect_name="postgresql", literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    connection = context.config.attributes.get("connection")
    if connection is not None:
        migrate(connection)
    else:
        engine = engine_from_env()
        if engine is None:
            raise RuntimeError("Set DATABASE_URL or the local POSTGRES_PASSWORD before migration")
        with engine.connect() as connection:
            migrate(connection)
