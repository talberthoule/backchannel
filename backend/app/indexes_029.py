"""Immutable index definitions for migration 029 and desktop schema repair."""

import logging

from sqlalchemy import Index, text
from sqlalchemy.exc import DBAPIError

# One composite index covers filters on its leading column as well.
LOOKUPS = (
    ("transcript_entries", "session_id", "sequence"),
    ("transcript_entries", "speaker_id"),
    ("questions", "session_id", "dismissed", "item_type", "created_at"),
    ("questions", "speaker_id"),
    ("questions", "directive_id"),
    ("questions", "speaker_mapping_revision_id"),
    ("session_syntheses", "speaker_mapping_revision_id"),
    ("speaker_revalidation_runs", "mapping_revision_id"),
    ("speakers", "session_id", "created_at"),
    ("call_segments", "session_id", "segment_number"),
    ("documents", "session_id"),
    ("directives", "session_id", "active"),
    ("session_agent_overrides", "session_id"),
    ("insight_clusters", "synthesis_id"),
    ("insight_clusters", "session_id"),
    ("knowledge_records", "source_id", "active"),
    ("sessions", "state", "created_at"),
    ("sessions", "group_id"),
    ("offerings", "vendor", "product_name"),
    ("pii_reveal_events", "session_id", "at"),
)

# Only fields already searched on the protected side of the reveal boundary.
SEARCH = (
    ("sessions", "name"),
    ("transcript_entries", "text"),
    ("questions", "question"),
    ("questions", "answer_summary"),
    ("questions", "followup_question"),
    ("questions", "rationale"),
    ("questions", "source_context"),
)
HAS_ICU = text(
    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_collation "
    "WHERE collname = 'und-x-icu' AND collnamespace = 'pg_catalog'::regnamespace)"
)
_TRGM_SCHEMA = text(
    "SELECT n.nspname FROM pg_catalog.pg_extension e "
    "JOIN pg_catalog.pg_namespace n ON e.extnamespace = n.oid "
    "WHERE e.extname = 'pg_trgm' AND pg_catalog.has_schema_privilege(n.oid, 'USAGE')"
)


def _name(parts):
    return "ix_bc_" + "_".join(parts)


def register(metadata):
    for table, *columns in LOOKUPS:
        Index(_name((table, *columns)), *(metadata.tables[table].c[col] for col in columns))


def _trgm_schema(conn):
    existing = conn.scalar(_TRGM_SCHEMA)
    if existing:
        return existing
    # Do not run extension installation scripts in a writable search path.
    # Use a private schema created in this transaction or retain plain LIKE.
    try:
        with conn.begin_nested():
            conn.exec_driver_sql("CREATE SCHEMA backchannel_search")
            conn.exec_driver_sql("CREATE EXTENSION pg_trgm WITH SCHEMA backchannel_search")
    except DBAPIError as exc:
        # No optional binaries, no privileges, or an existing namespace.
        code = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
        if code not in {"0A000", "42501", "58P01", "42P06", "42710"}:
            raise
        logging.getLogger(__name__).info("Trigram indexes unavailable, using standard meeting search")
        return None
    return "backchannel_search"


def install(conn):
    # Identifiers come from the frozen lists above. No input is interpolated.
    for table, *columns in LOOKUPS:
        name = _name((table, *columns))
        conn.exec_driver_sql(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({', '.join(columns)})")
    if conn.dialect.name != "postgresql":
        return
    schema = _trgm_schema(conn)
    if not schema:
        return
    opclass = conn.dialect.identifier_preparer.quote_identifier(schema) + ".gin_trgm_ops"
    collate = ' COLLATE "und-x-icu"' if conn.scalar(HAS_ICU) else ""
    for table, column in SEARCH:
        name = _name((table, column, "trgm"))
        conn.exec_driver_sql(
            f"CREATE INDEX IF NOT EXISTS {name} ON {table} USING gin "
            f"(lower({column}{collate}) {opclass})"
        )


def remove(conn):
    for parts in LOOKUPS:
        conn.exec_driver_sql(f"DROP INDEX IF EXISTS {_name(parts)}")
    if conn.dialect.name == "postgresql":
        for table, column in SEARCH:
            conn.exec_driver_sql(f"DROP INDEX IF EXISTS {_name((table, column, 'trgm'))}")
    # Other applications may depend on an existing extension. Never drop it.
