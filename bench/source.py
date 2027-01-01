"""Read-only access to the database behind a WrenAI project, through WrenAI's own connectors.

Queries are written once in DuckDB SQL and translated. `{a}` style placeholders stand for a table or a model's ref_sql,
which is inserted as it is, because the project already writes it in the database's own dialect.
"""
from functools import lru_cache
from pathlib import Path

import pyarrow as pa
import sqlglot
import yaml
from sqlglot import exp
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from wren.connector.factory import get_connector
from wren.context import build_manifest
from wren.mdl.cte_rewriter import get_sqlglot_dialect
from wren.model.data_source import DataSource
from wren.profile import expand_profile_secrets, list_profiles, resolve_profile_for_project

from bench.data import DB

MAX_VALUES = 1000  # columns with more distinct values than this are not read in full


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class Source:
    def __init__(self, data_source: str, connection: dict):
        self.data_source = DataSource(data_source)
        self.dialect = get_sqlglot_dialect(self.data_source)
        self.connector = get_connector(self.data_source, self.data_source.get_connection_info(connection))
        self.columns = lru_cache(None)(self._columns)
        self.values = lru_cache(None)(self._values)
        self.rows = lru_cache(None)(self._rows)  # many rules and measures ask the same thing

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.connector.close()

    def _rows(self, sql: str, **tables: str) -> list[tuple]:
        names = {k: f"src_placeholder_{k}" for k in tables}
        out = sqlglot.transpile(sql.format(**names), read="duckdb", write=self.dialect)[0]
        for k, name in names.items():
            out = out.replace(name, tables[k])
        # by position, because a database may give two columns the same name
        return list(zip(*(c.to_pylist() for c in self.connector.query(out).columns)))

    def one(self, sql: str, **tables: str):
        rows = self.rows(sql, **tables)
        return rows[0][0] if rows else None

    def name(self, table: exp.Table) -> str:
        """A physical table as it has to be written in the database's dialect, always quoted so names can be compared."""
        table = normalize_identifiers(table.copy(), dialect=self.dialect)
        return self.physical({"table": table.name, "schema": table.db, "catalog": table.catalog})

    def physical(self, reference: dict) -> str:
        """The table behind a model's table_reference."""
        parts = [exp.to_identifier(reference.get(k) or None, quoted=True) for k in ("table", "schema", "catalog")]
        return exp.table_(*parts).sql(dialect=self.dialect)

    def _columns(self, table: str) -> dict[str, pa.DataType]:
        schema = self.connector.query(f"SELECT * FROM {table}", limit=0).schema
        return dict(zip(schema.names, schema.types))

    def _values(self, table: str, column: str) -> dict[str, int] | None:
        """Every value of a column as text, with its number of rows. None if there are too many."""
        rows = self.rows(f"select cast({quote(column)} as varchar) v, count(*) n from {{t}} t "
                         f"where {quote(column)} is not null group by 1 limit {MAX_VALUES + 1}", t=table)
        return None if len(rows) > MAX_VALUES else dict(rows)


def local_source() -> Source:
    """The databases that bench/data.py and bench/data_faers.py build."""
    return Source("duckdb", {"url": str(DB.parent), "format": "duckdb"})


def project_source(path: Path, profile: str | None = None) -> Source:
    """The connection a WrenAI project uses: a named profile, the one the project pins, or the active one."""
    if profile:
        found = dict(list_profiles().get(profile) or {})
        name = profile
    else:
        name, found = resolve_profile_for_project(path)
    if not found:
        raise LookupError(f"no connection profile{f' called {name}' if name else ''}. Add one with `wren profile add`")
    found = expand_profile_secrets(found, project_path=path)
    return Source(found.pop("datasource"), found)


def load(path: Path) -> dict:
    """A WrenAI project folder, or one YAML file with models, relationships and cubes."""
    return build_manifest(path) if path.is_dir() else yaml.safe_load(path.read_text(encoding="utf-8"))
