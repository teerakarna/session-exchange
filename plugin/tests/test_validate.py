#!/usr/bin/env python3
"""The validator, and the shipped schemas it has to cover.

The load-bearing check here is the last one: every keyword that appears anywhere in the schemas is
implemented in the validator. A hand-rolled partial validator is only safe with that property,
because without it the failure mode is a constraint that quietly does not get checked, and a
constraint that does not run looks exactly like a constraint that passed.

Everything else in here is a rule broken deliberately once, on the principle that a check which
cannot fail is not a check.
"""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "lib"))

import store
import validate

failures = []


def check(name, got, want):
    if got == want:
        print(f"  ok    {name}")
    else:
        print(f"  FAIL  {name}: got {got!r}, want {want!r}")
        failures.append(name)


CLAIM = {"session_id": "abc-123", "cwd": "/tmp/x", "updated_at": "2026-09-25T01:02:03Z"}
HANDOFF = {
    "id": "h1",
    "from": {"cwd": "/tmp/x"},
    "to": {"repo": "repo-one"},
    "created": "2026-09-25T01:02:03Z",
    "body": "please look at the thing",
}
TRANSITION = {"at": "2026-09-25T01:02:04Z", "status": "accepted", "after": 0}
MARKER = {"name": "personal"}

print("the shipped schemas accept what the plugin writes")

for label, instance in (
    ("exchange", MARKER),
    ("claim", CLAIM),
    ("state", CLAIM),
    ("handoff", HANDOFF),
    ("transition", TRANSITION),
):
    check(f"a minimal valid {label}", validate.validate(instance, validate.load(label)), [])

check(
    "a handoff addressed to a session rather than a scope",
    validate.validate(dict(HANDOFF, to={"session_id": "abc-123"}), validate.load("handoff")),
    [],
)
check(
    "an imported handoff needs no date",
    validate.validate(
        dict(HANDOFF, imported={"route": "a/b", "headline": "the thing"}), validate.load("handoff")
    ),
    [],
)

print("and reject what it must not")

handoff_schema = validate.load("handoff")
claim_schema = validate.load("claim")

# Exactly one addressing mode. Both at once is the mistake worth catching, because it reads as
# more specific and is actually ambiguous.
check(
    "a handoff addressed both ways is refused",
    len(validate.validate(dict(HANDOFF, to={"repo": "x", "session_id": "abc"}), handoff_schema)),
    1,
)
check(
    "a handoff addressed no way at all is refused",
    len(validate.validate(dict(HANDOFF, to={}), handoff_schema)),
    1,
)
check(
    "an unknown status is refused",
    len(validate.validate(dict(TRANSITION, status="done"), validate.load("transition"))),
    1,
)
# A handoff written before #44 carried `status` and `history` in the record. `additionalProperties`
# being false is what turns that into a named refusal rather than a half-read row, and this is the
# check that says so out loud: the old shape must not validate, or a record whose status nothing
# reads any more would list as open forever.
check(
    "a handoff from before status moved out of the record is refused by name",
    validate.validate(dict(HANDOFF, status="open"), handoff_schema),
    ["value: unexpected key 'status'"],
)
# Ordering is read from `after`, so a move without one has no position, and a reader that fell back
# to the clock is exactly the version that read a closed handoff back as accepted.
check(
    "a move with no position is refused",
    validate.validate({"at": TRANSITION["at"], "status": "closed"}, validate.load("transition")),
    ["value: missing required key 'after'"],
)
# The id of the session that made a move is read one release before anything writes it (#150), so
# these two are what the following release relies on being installed everywhere already.
check(
    "a move may carry the id of the session that made it",
    validate.validate(dict(TRANSITION, session_id="abc-123"), validate.load("transition")),
    [],
)
check(
    "and a session id on a move that could climb out of a directory is refused",
    len(validate.validate(dict(TRANSITION, session_id="../x"), validate.load("transition"))),
    1,
)
check(
    "a session id that could climb out of its directory is refused",
    len(validate.validate(dict(CLAIM, session_id="../../etc/passwd"), claim_schema)),
    1,
)
check(
    "an unexpected key is refused",
    len(validate.validate(dict(CLAIM, lane="platform"), claim_schema)),
    1,
)
# The location prefix is the caller's to supply, and `store` passes the filename so a problem read
# off disk says which file it came from. Both spellings are asserted, because a problem that cannot
# say where it is is not actionable.
check(
    "a missing required key is named",
    validate.validate({"cwd": "/tmp/x"}, claim_schema),
    ["value: missing required key 'session_id'", "value: missing required key 'updated_at'"],
)
check(
    "and carries the location the caller gave it",
    validate.validate({"cwd": "/tmp/x"}, claim_schema, "s1.json")[0],
    "s1.json: missing required key 'session_id'",
)
check(
    "a loosely spelt timestamp is refused",
    len(validate.validate(dict(CLAIM, updated_at="2026-9-5 01:02"), claim_schema)),
    1,
)

# Every pattern in every shipped schema is `^...$`, and Python's `$` matches before a trailing
# newline where ECMA-262's does not. So all eight accepted one trailing newline they were written to
# exclude, and the two below are the ones that get rendered into a markdown table, where a newline
# ends the row. The id has a second guard in `store.safe_id`; the timestamp has only this one.
check(
    "a session id with a trailing newline is refused",
    len(validate.validate(dict(CLAIM, session_id="sess-1\n"), claim_schema)),
    1,
)
check(
    "so is a timestamp with one",
    len(validate.validate(dict(CLAIM, updated_at="2026-09-25T10:00:00Z\n"), claim_schema)),
    1,
)
# And the anchoring still has to work in the ordinary direction, or the fix above could be a pattern
# that matches nothing at all and every check here would still pass.
check(
    "while the exact spelling still passes",
    validate.validate(dict(CLAIM, updated_at="2026-09-25T10:00:00Z"), claim_schema),
    [],
)
# The other direction, and it needs schemas the repo does not ship, because every shipped pattern
# ends in exactly one `$`. Without these, the rewrite could anchor patterns that were never anchored
# and every check above would still pass: a JSON Schema pattern is a partial match, so deciding for
# the schema where a string ends is the validator overreaching, not tightening.
check(
    "an unanchored pattern still matches in the middle, the way JSON Schema says",
    validate.validate("xx-abc-xx", {"type": "string", "pattern": "abc"}),
    [],
)
check(
    "and a literal dollar at the end is not mistaken for an anchor",
    validate.validate("costs $", {"type": "string", "pattern": r"costs \$"}),
    [],
)

# `bool` is a subclass of `int` in Python, so an integer check written the obvious way accepts
# `true`. Asserted because it is the kind of thing that passes review and then lets a cap of `true`
# through into a renderer.
check(
    "true is not an integer",
    len(validate.validate({"name": "x", "stale_days": True}, validate.load("exchange"))),
    1,
)
check(
    "but a real integer is",
    validate.validate({"name": "x", "stale_days": 14}, validate.load("exchange")),
    [],
)

print("an unimplemented keyword raises rather than silently not applying")

try:
    validate.validate("anything", {"type": "string", "maxLength": 3})
    check("a keyword the validator does not implement", "no exception", "UnsupportedSchema")
except validate.UnsupportedSchema as exc:
    check("a keyword the validator does not implement", "maxLength" in str(exc), True)

try:
    validate.validate("anything", {"type": "uuid"})
    check("a type the validator does not implement", "no exception", "UnsupportedSchema")
except validate.UnsupportedSchema:
    check("a type the validator does not implement", True, True)


def keywords(schema, seen):
    """Every keyword used anywhere in a schema.

    Mirrors the validator's own traversal on purpose. If the two ever disagree about where a schema
    node is, this check stops being meaningful, and that is a thing worth having to notice.
    """
    if not isinstance(schema, dict):
        return seen
    seen |= set(schema)
    for child in schema.get("properties", {}).values():
        keywords(child, seen)
    extra = schema.get("additionalProperties")
    if isinstance(extra, dict):
        keywords(extra, seen)
    if isinstance(schema.get("items"), dict):
        keywords(schema["items"], seen)
    for child in schema.get("oneOf", []):
        keywords(child, seen)
    return seen


# #60. A key under `additionalProperties` came out of the file, not the schema, and its problem is
# rendered at session start, so it is quoted rather than spliced into the location raw.
problems = validate.validate({"a\033[2Kb": 1}, {"additionalProperties": {"type": "string"}}, "x")
check(
    "a key the file supplied is quoted in the location, not spliced in raw",
    [("\033" in p, p.startswith("x.'a\\x1b[2Kb': ")) for p in problems],
    [(False, True)],
)


# Every schema the plugin ships, read off the directory rather than listed: a list here is how the
# state schema arrived in #153 with neither this check nor the id check below looking at it.
SHIPPED = sorted(p.name[: -len(".schema.json")] for p in validate.SCHEMA_DIR.glob("*.schema.json"))
check(
    "the schemas are found, so the loops below are not over nothing",
    {"claim", "state", "handoff"} <= set(SHIPPED),
    True,
)

used = set()
for name in SHIPPED:
    keywords(validate.load(name), used)
check("every keyword the schemas use is implemented", sorted(used - validate.IMPLEMENTED), [])

print("the id rule is written in seven places, and they agree")

# Every id-shaped field in the schemas, by path. A schema that grows another must be added here on
# purpose, so a copy of the rule cannot appear, or drift, without a check naming it.
ID_FIELDS = {
    ("claim", "properties", "session_id"),
    ("state", "properties", "session_id"),
    ("handoff", "properties", "id"),
    ("handoff", "properties", "to", "oneOf", 1, "properties", "session_id"),
    ("handoff", "properties", "from", "properties", "session_id"),
    ("transition", "properties", "session_id"),
}


def id_patterns(name, node, path=()):
    found = {}
    if isinstance(node, dict):
        for key, value in node.items():
            here = (*path, key)
            if key in ("session_id", "id") and isinstance(value, dict) and "pattern" in value:
                found[(name, *here)] = value["pattern"]
            found.update(id_patterns(name, value, here))
    elif isinstance(node, list):
        for i, value in enumerate(node):
            found.update(id_patterns(name, value, (*path, i)))
    return found


found = {}
for schema in SHIPPED:
    found.update(id_patterns(schema, validate.load(schema)))

check("the id-shaped fields are the six on the list", set(found), ID_FIELDS)
check(
    "and every one is the id rule, store.SAFE_ID",
    {path: pattern for path, pattern in found.items() if pattern != store.SAFE_ID.pattern},
    {},
)

print()
if failures:
    print(f"{len(failures)} failure(s): {', '.join(failures)}")
    raise SystemExit(1)
print("all checks passed")
