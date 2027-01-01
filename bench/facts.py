"""What a SQL query really depends on: the physical columns it reads and the conditions on the way.

Conditions in parts that do not influence the result, such as unused columns of a subquery, are left out.
"""
from collections.abc import Iterator
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, build_scope

from bench.source import Source

WRAPPERS = (exp.Cast, exp.TryCast, exp.Paren, exp.Lower, exp.Upper, exp.Trim)
RANGE = {exp.GT: ">", exp.GTE: ">=", exp.LT: "<", exp.LTE: "<="}
FLIP = {">": "<", ">=": "<=", "<": ">", "<=": ">="}


@dataclass(frozen=True)
class Column:
    table: str  # as written in the database's dialect
    name: str

    def __str__(self) -> str:
        return f"{self.table.replace(chr(34), '').split('.')[-1]}.{self.name}"


@dataclass(frozen=True)
class Text:
    """A column compared with a text."""
    column: Column
    text: str
    any_case: bool  # the column goes through lower() or upper() first
    in_list: bool  # one of several in an IN list


@dataclass
class Facts:
    tables: set[str] = field(default_factory=set)
    attached: set[str] = field(default_factory=set)  # left joined, whether or not anything is read from them
    columns: set[Column] = field(default_factory=set)
    texts: list[Text] = field(default_factory=list)
    cutoffs: list[tuple[str, Column | None, str]] = field(default_factory=list)  # name, column, "> 7"
    pairs: list[tuple[Column, Column, bool]] = field(default_factory=list)  # column > column, compared as whole days
    windows: set[str] = field(default_factory=set)  # lengths of time such as 90 DAY


def read(sql: str, source: Source) -> Facts:
    tree = sqlglot.parse_one(sql, read=source.dialect)
    ctes = {c.alias.lower() for c in tree.find_all(exp.CTE)}
    schema: dict = {}
    for t in tree.find_all(exp.Table):
        if t.name.lower() in ctes and not t.db or not isinstance(t.this, exp.Identifier):
            continue
        level = schema
        for part in (t.catalog, t.db):
            if part:
                level = level.setdefault(part, {})
        level[t.name] = {c: "text" for c in source.columns(source.name(t))}
    tree = qualify(tree, schema=schema if same_depth(schema) else None, dialect=source.dialect,
                   validate_qualify_columns=False, quote_identifiers=False)
    facts = Facts()
    walk(build_scope(tree), None, facts, source, {})
    return facts


def same_depth(schema: dict) -> bool:
    def depth(x) -> int:
        return 1 + max(map(depth, x.values()), default=0) if isinstance(x, dict) else 0
    return len({depth(v) for v in schema.values()}) == 1


def walk(scope: Scope, needed: set[str] | None, facts: Facts, source: Source, done: dict) -> None:
    """Visit a query, then the subqueries it reads from, asking them only for the columns that are used."""
    if scope.set_operation_scopes:
        names = scope.expression.named_selects
        places = None if needed is None else {i for i, n in enumerate(names) if n in needed}
        for part in scope.set_operation_scopes:
            own = part.expression.named_selects
            walk(part, None if places is None else {own[i] for i in places if i < len(own)}, facts, source, done)
        return
    query = scope.expression
    if not isinstance(query, exp.Select):
        for inner in scope.subquery_scopes + scope.derived_table_scopes:
            walk(inner, needed, facts, source, done)
        return
    parts = [p for p in query.selects if needed is None or p.alias_or_name in needed]
    parts += [query.args[k] for k in ("where", "having", "qualify") if query.args.get(k)]
    optional = set()
    for join in query.args.get("joins") or []:
        if join.side == "LEFT":
            optional.add(join.alias_or_name)
            if isinstance(scope.sources.get(join.alias_or_name), exp.Table):
                facts.attached.add(source.name(scope.sources[join.alias_or_name]))
        elif join.args.get("on"):
            parts.append(join.args["on"])
    use: dict[str, set[str]] = {name: set() for name in scope.selected_sources if name not in optional}
    for part in parts:
        for node in inside(part):
            if isinstance(node, exp.Column) and node.table in scope.sources:
                use.setdefault(node.table, set()).add(node.name)
            conditions(node, scope, facts, source)
    for name, columns in use.items():
        origin = scope.sources[name]
        if isinstance(origin, exp.Table):
            table = source.name(origin)
            facts.tables.add(table)
            facts.columns |= {Column(table, c) for c in columns if c != "*"}
        elif not columns <= done.get(id(origin), set()) or id(origin) not in done:
            done.setdefault(id(origin), set()).update(columns)
            walk(origin, columns, facts, source, done)
    used = {id(q) for p in parts for q in p.find_all(exp.Query)}
    for inner in scope.subquery_scopes:
        if id(inner.expression) in used:
            walk(inner, None, facts, source, done)


def inside(node: exp.Expression) -> Iterator[exp.Expression]:
    """The node and what is below it, stopping at subqueries."""
    yield from (n for n in node.walk(prune=lambda n: isinstance(n, exp.Query)) if not isinstance(n, exp.Query))


def bare(node: exp.Expression) -> exp.Expression:
    while isinstance(node, WRAPPERS):
        node = node.this
    return node


def physical(node: exp.Expression, scope: Scope, source: Source) -> Column | None:
    """The stored column behind an expression, if it is a plain copy of one."""
    node = bare(node)
    if not isinstance(node, exp.Column):
        return None
    while scope:
        if node.table in scope.sources:
            origin = scope.sources[node.table]
            break
        scope = scope.parent
    else:
        return None
    if isinstance(origin, exp.Table):
        return Column(source.name(origin), node.name)
    if not isinstance(origin.expression, exp.Select):
        return None
    hit = next((p for p in origin.expression.selects if p.alias_or_name == node.name), None)
    return physical(hit.unalias(), origin, source) if hit is not None else None


def number(node: exp.Expression) -> str | None:
    node = bare(node)
    if isinstance(node, exp.Neg):
        inner = number(node.this)
        return inner and f"-{inner}"
    return node.this if isinstance(node, exp.Literal) and not node.is_string else None


def text(node: exp.Expression) -> str | None:
    return node.this if isinstance(node, exp.Literal) and node.is_string else None


def conditions(node: exp.Expression, scope: Scope, facts: Facts, source: Source) -> None:
    if isinstance(node, exp.Interval):
        facts.windows.add(f"{node.this.name if node.this else ''} {node.text('unit')}".strip().lower())
    elif isinstance(node, (exp.EQ, exp.NEQ, exp.In)) or isinstance(node, exp.Case) and node.this:
        if isinstance(node, exp.Case):
            others = [i.this for i in node.args["ifs"]]
        else:
            others = node.expressions if isinstance(node, exp.In) else [node.expression]
        left = node.this
        if text(left) is not None and not isinstance(node, exp.In):
            left, others = others[0], [left]
        if isinstance(bare(left), exp.Column):
            stored = physical(left, scope, source)
            any_case = left.find(exp.Lower, exp.Upper) is not None
            for o in others:
                if stored and text(o) is not None:
                    facts.texts.append(Text(stored, text(o), any_case, isinstance(node, exp.In)))
                elif isinstance(node, (exp.In, exp.EQ)) and number(o) not in (None, "0", "1"):
                    facts.cutoffs.append((bare(left).name, stored, f"= {number(o)}"))
    elif type(node) in RANGE:
        left, right, sign = node.this, node.expression, RANGE[type(node)]
        if number(left) is not None:
            left, right, sign = right, left, FLIP[sign]
        if number(right) is not None:
            if float(number(right)) not in (0, 1) and isinstance(bare(left), exp.Column):
                facts.cutoffs.append((bare(left).name, physical(left, scope, source), f"{sign} {number(right)}"))
        else:
            a, b = physical(left, scope, source), physical(right, scope, source)
            if a and b:
                facts.pairs.append((a, b, any(n.find(exp.Cast, exp.Date, exp.TimestampTrunc, exp.DateTrunc)
                                              for n in (left, right))))
    elif isinstance(node, exp.Between) and number(node.args["low"]) and isinstance(bare(node.this), exp.Column):
        facts.cutoffs.append((bare(node.this).name, physical(node.this, scope, source),
                              f"between {number(node.args['low'])} and {number(node.args['high'])}"))
