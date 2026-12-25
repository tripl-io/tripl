import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import async_engine_from_config

from tripl.config import settings
from tripl.models import Base

config = context.config
config.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata

# Indexes that only the migrations create: they need pg_trgm, tsvector or pgvector,
# which the SQLite ``create_all`` test schemas cannot build. ``alembic check``
# would otherwise report each as an index to drop.
_MIGRATION_ONLY_INDEXES = frozenset(
    {
        "ix_events_description_trgm",
        "ix_events_name_trgm",
        "ix_events_source_name_trgm",
        "ix_search_documents_embedding_hnsw",
        "ix_search_documents_keywords_trgm",
        "ix_search_documents_text_vector",
        "ix_search_documents_title_trgm",
    }
)


def include_object(obj, name, type_, reflected, compare_to):
    return not (type_ == "index" and reflected and name in _MIGRATION_ONLY_INDEXES)


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection):
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
