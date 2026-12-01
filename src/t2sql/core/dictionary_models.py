"""Models for the business data dictionary (one YAML file per database).

The dictionary tells the system what words MEAN (churned, revenue, client ...) and warns
about traps the schema cannot express (money in cents, PII columns). These models only
check the file by itself: shape, types, naming, size limits and internal cross-references.
Whether a table/column really exists in the database is checked later, against the DB.

Design rules (see docs/study-guide.html, "Dictionary"):
  * Unknown fields are rejected, so a typo like `synonymns:` fails loudly instead of being ignored.
  * Models are frozen: once loaded, a dictionary cannot be changed by accident.
  * Strict types: YAML turns unquoted on/off/yes/no into booleans; strict strings reject that.
  * Text is length-capped because every character costs prompt tokens on a small model.
"""

import re
import string
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StringConstraints,
    model_validator,
)

# ---- limits (first guesses; tune after measuring real prompt sizes) ----
MAX_DESCRIPTION_CHARS = 200
MAX_SQL_CHARS = 800
MAX_SYNONYM_CHARS = 48
MAX_REGEX_CHARS = 300
MAX_HINT_CHARS = 200

# Placeholders every metric may use. The prompt builder replaces {today} with the pinned date.
GLOBAL_PLACEHOLDERS = frozenset({"today"})

_IDENT_PATTERN = r"^[a-z][a-z0-9_]*$"
_TERM_PATTERN = r"^[a-z][a-z0-9 _-]*$"

Identifier = Annotated[
    str, StringConstraints(strict=True, pattern=_IDENT_PATTERN, max_length=64)
]
TermName = Annotated[
    str, StringConstraints(strict=True, pattern=_TERM_PATTERN, max_length=48)
]
Description = Annotated[
    str,
    StringConstraints(
        strict=True, strip_whitespace=True, min_length=1, max_length=MAX_DESCRIPTION_CHARS
    ),
]
Synonym = Annotated[
    str,
    StringConstraints(
        strict=True, strip_whitespace=True, min_length=1, max_length=MAX_SYNONYM_CHARS
    ),
]
EnumValue = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=64)]
Owner = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=64)
]
SqlText = Annotated[
    str,
    StringConstraints(
        strict=True, strip_whitespace=True, min_length=1, max_length=MAX_SQL_CHARS
    ),
]


def _compiles(pattern: str) -> str:
    """Reject a regex that Python cannot compile (matched case-insensitively, as checkers do)."""
    try:
        re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"invalid regular expression: {exc}") from exc
    return pattern


# A question-side regex the checkers match case-insensitively. Write it in single quotes in YAML.
Regex = Annotated[
    str,
    StringConstraints(strict=True, min_length=1, max_length=MAX_REGEX_CHARS),
    AfterValidator(_compiles),
]
Hint = Annotated[str, StringConstraints(strict=True, max_length=MAX_HINT_CHARS)]


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Meta(_Base):
    id: Identifier
    dialect: Identifier
    version: StrictInt = Field(ge=1)


class GlobalRule(_Base):
    """A rule that applies to every question; always included in the prompt."""

    id: Identifier
    text: Description


class Column(_Base):
    description: Description | None = None
    unit: Identifier | None = None  # e.g. cents, days
    pii: StrictBool = False  # personal/sensitive: kept out of prompts and blocked by the guard
    values: dict[EnumValue, Description] = {}  # allowed value -> what it means

    @model_validator(mode="after")
    def _pii_columns_carry_no_values(self) -> "Column":
        if self.pii and self.values:
            raise ValueError("a pii column must not list values (they could leak into prompts)")
        return self


class Table(_Base):
    description: Description
    synonyms: list[Synonym] = []
    columns: dict[Identifier, Column] = {}

    @model_validator(mode="after")
    def _synonyms_are_unique(self) -> "Table":
        lowered = [s.lower() for s in self.synonyms]
        if len(lowered) != len(set(lowered)):
            raise ValueError("synonyms must be unique within a table")
        return self


class MetricParameter(_Base):
    default: StrictInt
    description: Description


class MetricMatchHints(_Base):
    """Extra words that help a question find this metric (see retrieval/metric_match.py)."""

    synonyms: Hint = ""  # plain words; scored with the metric name and description
    time_phrases: list[TermName] = []  # the only time phrases this metric implements
    accepts_stated_days: StrictBool = False  # True: "last N days" is a window this metric takes


class Metric(_Base):
    """A named business measure with one complete, runnable canonical query."""

    description: Description
    sql: SqlText
    owner: Owner
    rationale: Description
    parameters: dict[Identifier, MetricParameter] = {}
    match: MetricMatchHints = Field(default_factory=MetricMatchHints)

    @model_validator(mode="after")
    def _sql_is_a_single_select_with_known_placeholders(self) -> "Metric":
        sql = self.sql
        if not sql.lower().startswith(("select", "with")):
            raise ValueError("metric sql must start with SELECT or WITH")
        if ";" in sql:
            raise ValueError("metric sql must be a single statement (no ';')")
        used = _placeholders(sql)
        allowed = GLOBAL_PLACEHOLDERS | set(self.parameters)
        unknown = used - allowed
        if unknown:
            raise ValueError(
                f"unknown placeholder(s) {sorted(unknown)}; allowed: {sorted(allowed)}"
            )
        unused = set(self.parameters) - used
        if unused:
            raise ValueError(f"declared parameter(s) never used in sql: {sorted(unused)}")
        return self


def _placeholders(sql: str) -> set[str]:
    """Return the {names} used in sql. Only plain identifiers are allowed as placeholders."""
    names: set[str] = set()
    try:
        parsed = list(string.Formatter().parse(sql))
    except ValueError as exc:
        raise ValueError(
            f"malformed braces in sql ({exc}); write literal braces as {{{{ }}}}"
        ) from exc
    for _literal, field, spec, conversion in parsed:
        if field is None:
            continue
        if spec or conversion or not field.isidentifier() or field != field.lower():
            raise ValueError(f"invalid placeholder {{{field}}}: use plain lowercase names only")
        names.add(field)
    return names


class Term(_Base):
    """A business word that points at a table (client -> organizations)."""

    maps_to: Identifier
    note: Description | None = None


# ---- business checks: the rules the SQL checkers and the trust layer apply -----------------
# Everything here is optional. A dictionary without a `checks:` section makes the checkers
# silent: they raise no business flags and ask no business clarifying question.

# Message placeholders a flag message may use; the checker fills them in.
_FLAG_FIELDS = frozenset({"vals", "bad", "days", "expected"})
_REVENUE_FIELDS = frozenset({"table", "present", "missing", "labels"})


def _check_fields(text: str, allowed: frozenset[str]) -> None:
    try:
        parsed = list(string.Formatter().parse(text))
    except ValueError as exc:
        raise ValueError(f"malformed braces in message ({exc})") from exc
    used = {field for _l, field, _s, _c in parsed if field is not None}
    unknown = used - allowed
    if unknown:
        raise ValueError(f"unknown placeholder(s) {sorted(unknown)}; allowed: {sorted(allowed)}")


class StatusFilter(_Base):
    """The status values a definition needs, as a WHERE filter on one text column."""

    column: Identifier
    required: list[EnumValue] = Field(min_length=1)  # the filter must be exactly this set
    excluded: list[EnumValue] = []  # values that must never be in the filter
    implied_when_not_null: Identifier | None = None  # `col IS NOT NULL` implies `required`
    exempt_question: Regex | None = None  # e.g. a churn question may filter on canceled alone
    exempt_values: list[EnumValue] = []  # the exact filter that exemption accepts
    scope_question: Regex | None = None  # a question naming its own scope silences status_wrong

    @model_validator(mode="after")
    def _consistent(self) -> "StatusFilter":
        if len(set(self.required)) != len(self.required):
            raise ValueError("status.required values must be unique")
        if len(set(self.excluded)) != len(self.excluded):
            raise ValueError("status.excluded values must be unique")
        if set(self.required) & set(self.excluded):
            raise ValueError("a status value cannot be both required and excluded")
        if bool(self.exempt_question) != bool(self.exempt_values):
            raise ValueError("status.exempt_question and status.exempt_values go together")
        return self


class WindowFilter(_Base):
    """A look-back window on one timestamp column; default_days is the definition's length."""

    column: Identifier
    default_days: StrictInt = Field(ge=1, le=3650)


class SuccessFilter(_Base):
    """A boolean column that must have one value (active user: successful login = TRUE)."""

    column: Identifier
    required: StrictBool


class CalendarMonth(_Base):
    """'This month' means the calendar month of the pinned date; the pinned month is YYYY-MM."""

    pinned_month: Annotated[str, StringConstraints(strict=True, pattern=r"^[0-9]{4}-[0-9]{2}$")]


class FlagSpec(_Base):
    code: Identifier  # the flag code the trust layer and the eval see
    message: Description  # plain English shown to the user; may use the rule's placeholders


class DefinitionRule(_Base):
    """One agreed business definition, checked against the SQL (validation/definition_check.py).

    Exactly one shape per rule: a table filtered by `status` and/or `success`, plus an optional
    `window`, and optionally a summed `measure` (`aggregate`, `dollars`); or a `calendar` rule.
    `flags` must name exactly the events that shape can raise (checked below).
    """

    id: Identifier
    question: Regex  # the question is about this definition when this matches
    skip_question: Regex | None = None  # the rule is silent when this matches too
    history_sensitive: StrictBool = False  # silent for questions about history or changes
    table: Identifier | None = None
    measure: Identifier | None = None
    aggregate: StrictBool = False  # the measure must be inside SUM(...)
    dollars: StrictBool = False  # the measure is in cents; the SQL must divide by 100
    status: StatusFilter | None = None
    success: SuccessFilter | None = None
    window: WindowFilter | None = None
    calendar: CalendarMonth | None = None
    flags: dict[Identifier, FlagSpec]

    @model_validator(mode="after")
    def _shape_and_flags(self) -> "DefinitionRule":
        expected: set[str] = set()
        if self.calendar is not None:
            if any(x is not None for x in (self.table, self.measure, self.status, self.success,
                                            self.window)) or self.dollars or self.aggregate:
                raise ValueError("a calendar rule has no table, measure, status, success or window")
            expected |= {"uses_now", "rolling_window", "no_month_bound"}
        else:
            if self.table is None:
                raise ValueError("a rule needs a table (or a calendar block)")
            if self.aggregate and self.measure is None:
                raise ValueError("aggregate needs a measure")
            if self.dollars and self.measure is None:
                raise ValueError("dollars needs a measure")
            if self.status is None and self.success is None and self.window is None:
                raise ValueError("a rule needs a status, success or window check")
            if self.status is not None:
                expected |= {"status_missing", "status_wrong"}
                if self.status.excluded:
                    expected.add("status_excluded")
            if self.success is not None:
                expected |= {"success_missing", "success_wrong"}
            if self.window is not None:
                expected |= {"window_missing", "window_mismatch"}
            if self.dollars:
                expected.add("not_dollars")
        if set(self.flags) != expected:
            raise ValueError(
                f"flags must be exactly {sorted(expected)}; got {sorted(self.flags)}"
            )
        for event, spec in self.flags.items():
            allowed = _REVENUE_FIELDS if event == "not_dollars" else _FLAG_FIELDS
            _check_fields(spec.message, allowed)
        return self


class RevenueSource(_Base):
    column: Identifier  # e.g. order_id on the payments table
    label: Identifier  # the plural noun used in the message, e.g. orders
    scope: Regex  # a question naming only this source is a scoped question


class RevenueSources(_Base):
    """Revenue must read every source (orders and invoices), not just one."""

    question: Regex
    exclude_question: Regex | None = None  # e.g. MRR questions are not revenue questions
    table: Identifier
    sources: list[RevenueSource] = Field(min_length=2, max_length=2)
    code: Identifier
    message: Description

    @model_validator(mode="after")
    def _check(self) -> "RevenueSources":
        if len({s.column for s in self.sources}) != 2:
            raise ValueError("revenue_sources needs two different source columns")
        _check_fields(self.message, _REVENUE_FIELDS)
        return self


class NarrowStatus(_Base):
    """A status filter that allows only some of the values a measure's definition needs."""

    question: Regex
    exempt_question: Regex  # a question that names its own population is not a gap
    table: Identifier
    column: Identifier
    values: list[EnumValue] = Field(min_length=1)  # the filter that is flagged when it equals this
    code: Identifier
    message: Description


class UnitChecks(_Base):
    cents_suffix: Annotated[str, StringConstraints(strict=True, pattern=r"^_[a-z]+$")] | None = None
    money_words: list[TermName] = []  # output names containing these words are money
    revenue_sources: RevenueSources | None = None
    narrow_status: NarrowStatus | None = None


class VagueTerm(_Base):
    """A word that needs a clarifying question unless the question gives a cue."""

    pattern: Regex
    resolves: Literal["time", "measure"]  # time: a time cue or number; measure: a number or measure
    question: Description  # the one question asked back


class Ambiguity(_Base):
    defined_terms: list[TermName] = []  # phrases that never trigger a clarification
    vague_terms: list[VagueTerm] = []


class Checks(_Base):
    history_question: Regex | None = None  # words that make a question about history
    definitions: list[DefinitionRule] = []
    units: UnitChecks = Field(default_factory=UnitChecks)
    ambiguity: Ambiguity = Field(default_factory=Ambiguity)
    hard_flags: list[Identifier] = []  # flag codes that block a 'confident' verdict
    reasons: dict[Identifier, Description] = {}  # plain English per flag code, for the UI

    @model_validator(mode="after")
    def _unique_ids(self) -> "Checks":
        ids = [r.id for r in self.definitions]
        if len(ids) != len(set(ids)):
            raise ValueError("checks.definitions ids must be unique")
        return self


class Dictionary(_Base):
    meta: Meta
    global_rules: list[GlobalRule] = []
    tables: dict[Identifier, Table]
    metrics: dict[Identifier, Metric] = {}
    terms: dict[TermName, Term] = {}
    checks: Checks = Field(default_factory=Checks)

    @model_validator(mode="after")
    def _cross_references(self) -> "Dictionary":
        if not self.tables:
            raise ValueError("tables must not be empty")

        for rule in self.checks.definitions:
            if rule.table is not None and rule.table not in self.tables:
                raise ValueError(f"check '{rule.id}' names unknown table '{rule.table}'")
        revenue = self.checks.units.revenue_sources
        if revenue is not None and revenue.table not in self.tables:
            raise ValueError(f"revenue_sources names unknown table '{revenue.table}'")
        narrow = self.checks.units.narrow_status
        if narrow is not None and narrow.table not in self.tables:
            raise ValueError(f"narrow_status names unknown table '{narrow.table}'")

        rule_ids = [r.id for r in self.global_rules]
        if len(rule_ids) != len(set(rule_ids)):
            raise ValueError("global_rules ids must be unique")

        for term, spec in self.terms.items():
            if spec.maps_to not in self.tables:
                raise ValueError(f"term '{term}' maps_to unknown table '{spec.maps_to}'")

        owners: dict[str, str] = {}
        for table_name, table in self.tables.items():
            for syn in table.synonyms:
                key = syn.lower()
                if key in owners and owners[key] != table_name:
                    raise ValueError(
                        f"synonym '{syn}' is claimed by both '{owners[key]}' and '{table_name}'"
                    )
                owners[key] = table_name
        return self

    def blocked_columns(self) -> frozenset[tuple[str, str]]:
        """(table, column) pairs flagged pii. Feeds the SQL safety guard (layer 4)."""
        return frozenset(
            (table_name, col_name)
            for table_name, table in self.tables.items()
            for col_name, col in table.columns.items()
            if col.pii
        )
