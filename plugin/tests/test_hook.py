#!/usr/bin/env python3
"""The hook, end to end, as a subprocess with a synthetic HOME.

Run as a real process against real files, because the thing being asserted is what Claude Code
receives on stdout and what ends up on disk, and an in-process call proves neither.

`HOME` is the whole test fixture: the legacy scripts, the settings that wire them and the session
registry are all found relative to it, so pointing it at a tmpdir isolates every one of them without
the plugin needing a test-only switch to let it happen.

The two assertions that matter most are the negative ones. A migration warning that fires
unconditionally would satisfy every positive check here, and so would a hook that injects something
on every session regardless of whether there is anything to say.
"""

import io
import json
import os
import pathlib
import pty
import subprocess
import sys
import tempfile

LIB = pathlib.Path(__file__).resolve().parents[1] / "lib"
sys.path.insert(0, str(LIB))

# A wiring in the shape of the one being replaced. The lane argument is invented: the point of
# the assertion below is that this string never reaches the injected context.
LEGACY_COMMAND = 'bash "$HOME/.claude/hooks/session-exchange-active-now.sh" a-lane-arg'

failures = []


def check(name, got, want):
    if got == want:
        print(f"  ok    {name}")
    else:
        print(f"  FAIL  {name}: got {got!r}, want {want!r}")
        failures.append(name)


def read_json_or_empty(path):
    """The JSON object at `path`, or `{}` when it is missing or does not parse.

    A claim a mutated hook failed to write is a failed check on what it says, not a
    `FileNotFoundError` that ends the file and leaves every later check unrun (#107).
    """
    try:
        return json.loads(pathlib.Path(path).read_text())
    except (OSError, ValueError):
        return {}


def mtime_or_none(path):
    """When `path` was last written, or `None` when it is missing.

    The same reason as `read_json_or_empty`: a state file a mutated hook never wrote is a failed
    check, not an exception that ends the file (#158).
    """
    try:
        return pathlib.Path(path).stat().st_mtime_ns
    except OSError:
        return None


def seed(path, text):
    """Write `text` at `path`, making its directory first.

    For setup that edits a file SessionStart should have written: the directory is made here so a
    mutated SessionStart that wrote nothing fails the checks after, not the setup (#158).
    """
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def fixture(tmp, *, wire_legacy, wire_under_root=False):
    """A synthetic HOME, a marked root, and a repo inside it.

    `wire_legacy` wires the user's own settings, which is a machine-wide wiring: it fires for every
    session on the machine whatever root that session belongs to. `wire_under_root` wires a
    `settings.local.json` under the root instead, which fires for this root only. The two are
    different faults and the hook says different things about them, so a fixture that can only
    produce one of them can only ever assert half of it - which is how the machine-wide case came to
    be asserted as a doubled fire for as long as it was.
    """
    tmp = pathlib.Path(tmp).resolve()
    home = tmp / "home"
    hooks = home / ".claude" / "hooks"
    hooks.mkdir(parents=True)
    (home / ".claude" / "sessions").mkdir()

    # Shaped like the scripts being replaced. Named by shape rather than copied: the real pair
    # carries one environment's project prefix and this repo does not take that on.
    (hooks / "session_exchange_handoffs.py").write_text("# legacy\n")
    (hooks / "session-exchange-active-now.sh").write_text("# legacy\n")
    # Present, unrelated, and must not be mistaken for legacy. Without this the globs could match
    # anything and every positive check below would still pass.
    (hooks / "review-requests-check.sh").write_text("# unrelated, working, staying\n")

    wiring = {
        "hooks": {
            "SessionStart": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": LEGACY_COMMAND,
                        }
                    ]
                }
            ]
        }
    }
    (home / ".claude" / "settings.json").write_text(
        json.dumps(wiring if wire_legacy else {"hooks": {}})
    )

    root = tmp / "area"
    (root / ".claude").mkdir(parents=True)
    (root / ".claude" / "exchange.json").write_text(json.dumps({"name": "area"}))
    if wire_under_root:
        (root / ".claude" / "settings.local.json").write_text(json.dumps(wiring))
    repo = root / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    return home, root, repo


def run(event, payload, home, env=None, cwd=None):
    """Fire the hook. Returns `(exit code, injected context or None)`.

    `cwd` is the process's own working directory, which only matters for the one case where the
    payload does not carry one and the module has to fall back to it.
    """
    environ = dict(os.environ, HOME=str(home))
    environ.pop("CC_EXCHANGE_ROOT", None)
    environ.update(env or {})
    done = subprocess.run(
        [sys.executable, str(LIB / "hook.py"), event],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=environ,
        cwd=None if cwd is None else str(cwd),
        timeout=30,
    )
    if not done.stdout.strip():
        return done.returncode, None
    return done.returncode, json.loads(done.stdout)


print("session start, with a legacy hook still wired")

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=True)
    code, out = run(
        "SessionStart",
        {
            "hook_event_name": "SessionStart",
            "session_id": "sess-1",
            "cwd": str(repo),
            "source": "startup",
        },
        home,
    )
    context = (out or {}).get("hookSpecificOutput", {}).get("additionalContext", "")

    check("exits 0", code, 0)
    check(
        "echoes back the event that fired",
        (out or {}).get("hookSpecificOutput", {}).get("hookEventName"),
        "SessionStart",
    )
    # The wiring here is in the user's own settings, so what it warns about is a hook that fires for
    # every session on this machine - not this root being rendered twice. Asserted as a pair so that
    # the two cannot silently collapse back into one message: the machine-wide half read as a
    # doubled fire until a real migration showed a session handed another root's rows.
    check(
        "warns that a legacy hook is wired machine-wide, and does not call it a doubled fire",
        ("wired machine-wide" in context, "rendered twice" in context),
        (True, False),
    )
    check("names the wired script", "session-exchange-active-now.sh" in context, True)
    # The one on disk but not wired is inert, so it is not what the warning is about.
    check(
        "does not name a script that is only on disk",
        "session_exchange_handoffs.py" in context,
        False,
    )
    check("does not mistake an unrelated hook for legacy", "review-requests" in context, False)
    check(
        "says nothing about the command string it found the wiring in",
        "a-lane-arg" in context,
        False,
    )

    claim = root / ".claude" / "exchange" / "sessions" / "sess-1.json"
    check("seeded a claim under the root, not under the repo", claim.is_file(), True)
    written = read_json_or_empty(claim)
    check(
        "the claim knows where the session is and on what branch",
        (written.get("cwd"), written.get("git_branch")),
        (str(repo), "main"),
    )

    print("session end")
    code, out = run(
        "SessionEnd",
        {
            "hook_event_name": "SessionEnd",
            "session_id": "sess-1",
            "cwd": str(repo),
            "reason": "clear",
        },
        home,
    )
    check("exits 0 and says nothing", (code, out), (0, None))
    check("the claim is gone, with nobody having had to remember", claim.exists(), False)

print("session start, with a legacy hook wired under this root")

with tempfile.TemporaryDirectory() as tmp:
    # The other fault: a wiring in a `settings.local.json` under the root fires for this root, so
    # this root really is rendered twice. Nothing machine-wide here, which is the half that has to
    # stay out of the message - a session told both things at once learns neither.
    home, root, repo = fixture(tmp, wire_legacy=False, wire_under_root=True)
    code, out = run(
        "SessionStart",
        {"hook_event_name": "SessionStart", "session_id": "sess-4", "cwd": str(repo)},
        home,
    )
    context = (out or {}).get("hookSpecificOutput", {}).get("additionalContext", "")
    check(
        "warns that this root is rendered twice, and says nothing about machine-wide",
        ("rendered twice" in context, "machine-wide" in context),
        (True, False),
    )
    check("and names the script it found", "session-exchange-active-now.sh" in context, True)

print("session start, with one wired each way")

with tempfile.TemporaryDirectory() as tmp:
    # Both faults at once, which is the state a half-finished step 7 leaves, and the only one where
    # the two warnings can be told apart by what they name. Two different scripts on purpose: with
    # the same one wired twice, a warning naming everything it found reads identically to one naming
    # only its own half, and two inputs that agree cannot say which was read.
    home, root, repo = fixture(tmp, wire_legacy=True, wire_under_root=True)
    (root / ".claude" / "settings.local.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": 'bash "$HOME/.claude/hooks/alpha-session-lane.sh"',
                                }
                            ]
                        }
                    ]
                }
            }
        )
    )
    code, out = run(
        "SessionStart",
        {"hook_event_name": "SessionStart", "session_id": "sess-5", "cwd": str(repo)},
        home,
    )
    context = (out or {}).get("hookSpecificOutput", {}).get("additionalContext", "")
    doubled = [line for line in context.splitlines() if "rendered twice" in line]
    crossing = [line for line in context.splitlines() if "machine-wide" in line]
    check(
        "both faults are warned about, not the first one found",
        (len(doubled), len(crossing)),
        (1, 1),
    )
    check(
        "the doubled-fire line names only the wiring under this root",
        doubled
        and (
            "alpha-session-lane.sh" in doubled[0],
            "session-exchange-active-now.sh" in doubled[0],
            "1 legacy hook" in doubled[0],
        ),
        (True, False, True),
    )
    check(
        "and the machine-wide line names only the one in the user's own settings",
        crossing
        and (
            "session-exchange-active-now.sh" in crossing[0],
            "alpha-session-lane.sh" in crossing[0],
        ),
        (True, False),
    )

print("session start, with nothing wired and nothing wrong")

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=False)
    code, out = run(
        "SessionStart",
        {
            "hook_event_name": "SessionStart",
            "session_id": "sess-2",
            "cwd": str(repo),
        },
        home,
    )
    # Break it: the warning above must be conditional. An unconditional one passes every positive
    # check and turns the injected section into something a reader learns to skip.
    check("injects nothing at all", (code, out), (0, None))
    check(
        "but still seeded the claim",
        (root / ".claude" / "exchange" / "sessions" / "sess-2.json").is_file(),
        True,
    )

print("a store with something wrong in it, which the session is told about")

with tempfile.TemporaryDirectory() as tmp:
    # #32. `show` named these by filename and the hook said nothing, so the one place every session
    # is guaranteed to look was the one place a corrupt store was invisible. Both record types,
    # because claims were what the issue reported and the handoff half is the same silence one
    # directory over.
    home, root, repo = fixture(tmp, wire_legacy=False)
    exchange = root / ".claude" / "exchange"
    (exchange / "sessions").mkdir(parents=True, exist_ok=True)
    (exchange / "handoffs").mkdir(parents=True, exist_ok=True)
    (exchange / "sessions" / "wrecked.json").write_text("{ not json")
    (exchange / "handoffs" / "20260101T000000Z-aaaaaa.json").write_text(
        json.dumps({"id": "20260101T000000Z-aaaaaa", "status": "closed"})
    )
    code, out = run(
        "SessionStart",
        {"hook_event_name": "SessionStart", "session_id": "sess-corrupt", "cwd": str(repo)},
        home,
    )
    context = (out or {}).get("hookSpecificOutput", {}).get("additionalContext", "")
    check("an unreadable claim is named, by the filename it is in", "wrecked.json" in context, True)
    check(
        "and an invalid handoff record too, not only the claims",
        "20260101T000000Z-aaaaaa.json" in context,
        True,
    )
    # Rule 2. A fault in the store is somebody else's record being wrong, not this session failing.
    check("and the session still starts", code, 0)
    check(
        "and it still seeded its own claim",
        (root / ".claude" / "exchange" / "sessions" / "sess-corrupt.json").is_file(),
        True,
    )

with tempfile.TemporaryDirectory() as tmp:
    # Past the cap the remainder is counted rather than dropped. A report that quietly stops at
    # three reads exactly like a store with three faults in it, which is this repo's recurring
    # shape.
    home, root, repo = fixture(tmp, wire_legacy=False)
    sessions = root / ".claude" / "exchange" / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    for n in range(6):
        (sessions / f"wrecked-{n}.json").write_text("{ not json")
    code, out = run(
        "SessionStart",
        {"hook_event_name": "SessionStart", "session_id": "sess-many", "cwd": str(repo)},
        home,
    )
    context = (out or {}).get("hookSpecificOutput", {}).get("additionalContext", "")
    check("six faults are not six lines", context.count("wrecked-"), 3)
    check("and the remainder is counted", "3 more problem(s)" in context, True)
    check("and names where to read the rest", "`exchange show`" in context, True)

with tempfile.TemporaryDirectory() as tmp:
    # The negative half, which is the one that matters: a store with nothing wrong in it says
    # nothing. Every check above passes just as well against a hook that reports unconditionally.
    home, root, repo = fixture(tmp, wire_legacy=False)
    code, out = run(
        "SessionStart",
        {"hook_event_name": "SessionStart", "session_id": "sess-clean", "cwd": str(repo)},
        home,
    )
    check("a store with nothing wrong in it injects nothing", (code, out), (0, None))

print("rule 3: no root, no output, no files")

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=True)
    outside = pathlib.Path(tmp) / "elsewhere"
    outside.mkdir()
    code, out = run(
        "SessionStart",
        {
            "hook_event_name": "SessionStart",
            "session_id": "sess-3",
            "cwd": str(outside),
        },
        home,
    )
    check("silent where there is no exchange", (code, out), (0, None))
    check("and creates nothing", list(outside.iterdir()), [])

print("a root that was pointed at deliberately and is wrong")

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=False)
    code, out = run(
        "SessionStart",
        {"hook_event_name": "SessionStart", "session_id": "s", "cwd": str(repo)},
        home,
        env={"CC_EXCHANGE_ROOT": str(pathlib.Path(tmp) / "nowhere")},
    )
    context = (out or {}).get("hookSpecificOutput", {}).get("additionalContext", "")
    check(
        "says so rather than falling back to the walk",
        (code, "CC_EXCHANGE_ROOT" in context),
        (0, True),
    )
    # `problem()` existed to mark its own output in a wall of context somebody else also writes to,
    # and nothing asserted the mark: the whole body could be `return text` and the suite stayed
    # green. Asserted on a live path rather than on the function, because the thing that matters is
    # that the prefix survives to the reader.
    check("and marks the line as coming from this plugin", "[session-exchange]" in context, True)

print("what session start does when a step of it goes wrong")

# Seven rules in `hook.py` with nothing behind them, every one found by sweeping the module rather
# than by reading it, and all of them the same shape: a problem gets computed correctly and then
# dropped. The suite had no case for it because every run in it was a run where nothing went wrong -
# which is the comfortable half to write and the half that asserts least.

# A claim that could not be written, because a payload with no session id has nothing to name the
# file after. Without the line, the session starts looking exactly like one that is on the board.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=False)
    code, out = run("SessionStart", {"hook_event_name": "SessionStart", "cwd": str(repo)}, home)
    context = (out or {}).get("hookSpecificOutput", {}).get("additionalContext", "")
    check("a claim that could not be seeded says so", "session id" in context, True)
    check("and the session still starts", code, 0)

# The registry is the only place a display name comes from: the payload has no such field, so a
# claim seeded without the lookup is a row every other session sees as a bare id. `pid` is this
# process because the lookup is by id and does not care, but a row without one is skipped.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=False)
    (home / ".claude" / "sessions" / "reg.json").write_text(
        json.dumps({"sessionId": "sess-named", "name": "pane-a", "pid": os.getpid()})
    )
    code, out = run(
        "SessionStart",
        {"hook_event_name": "SessionStart", "session_id": "sess-named", "cwd": str(repo)},
        home,
    )
    seeded = root / ".claude" / "exchange" / "sessions" / "sess-named.json"
    check(
        "the claim carries the name the registry knows this session by",
        read_json_or_empty(seeded).get("name"),
        "pane-a",
    )

# A background job fires SessionStart with an id of its own, and it is not a second session.
# Seeding for it gives the root two claims for what the user sees as one, both carrying the same
# registry `name`, and `SessionEnd` clears only the one that ended - so the leftover renders as a
# peer with a duplicate name and nothing says which is which. Live on this machine when #31 was
# measured: two rows for one session, same name, different ids. Both halves are asserted: no claim
# written, and nothing injected either, with the legacy wiring in place so "nothing injected" is a
# real answer rather than the answer this fixture gives anyway.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=True)
    (home / ".claude" / "sessions" / "bg.json").write_text(
        json.dumps(
            {"sessionId": "sess-bg", "name": "shared-name", "pid": os.getpid(), "kind": "bg"}
        )
    )
    code, out = run(
        "SessionStart",
        {"hook_event_name": "SessionStart", "session_id": "sess-bg", "cwd": str(repo)},
        home,
    )
    check(
        "a background job seeds no claim of its own",
        (root / ".claude" / "exchange" / "sessions" / "sess-bg.json").is_file(),
        False,
    )
    check("and injects nothing into a context it shares with its session", out, None)
    check("and the session still starts", code, 0)

    # The same fixture with the kind removed, which is the version of Claude Code that predates the
    # field. It has to seed: treating an unknown kind as not-a-peer renders nobody present at all,
    # which is worse than rendering one row too many. Without this check the guard above passes just
    # as well when it drops every session on that version.
    (home / ".claude" / "sessions" / "bg.json").write_text(
        json.dumps({"sessionId": "sess-nokind", "name": "shared-name", "pid": os.getpid()})
    )
    code, out = run(
        "SessionStart",
        {"hook_event_name": "SessionStart", "session_id": "sess-nokind", "cwd": str(repo)},
        home,
    )
    check(
        "a row with no kind at all is still a session",
        (root / ".claude" / "exchange" / "sessions" / "sess-nokind.json").is_file(),
        True,
    )

# A marker that exists and does not parse is still a root, because `resolve` only asks whether the
# file is there. So the run continues on defaults, and this line is the only thing between that and
# a correctly configured exchange - a cap read as its default is not visibly a cap not read at all.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=False)
    (root / ".claude" / "exchange.json").write_text("{ not json")
    code, out = run(
        "SessionStart",
        {"hook_event_name": "SessionStart", "session_id": "s", "cwd": str(repo)},
        home,
    )
    context = (out or {}).get("hookSpecificOutput", {}).get("additionalContext", "")
    check(
        "config that could not be read is reported, not defaulted over",
        "exchange.json" in context,
        True,
    )

# A settings file that could not be read is not a settings file with nothing wired in it, and the
# difference lands harder here than anywhere: the whole double-fire answer is only as good as the
# files the scan managed to open.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=False)
    (root / ".claude" / "settings.local.json").write_text("{ not json")
    code, out = run(
        "SessionStart",
        {"hook_event_name": "SessionStart", "session_id": "s", "cwd": str(repo)},
        home,
    )
    context = (out or {}).get("hookSpecificOutput", {}).get("additionalContext", "")
    check(
        "whatever else the scan could not do is injected too",
        "wiring there is unknown" in context,
        True,
    )

# One script, wired in two settings files, is one script. Counted as a list it reads "2 legacy hook
# script(s) still wired" and names the same file twice, which is a migration report nobody can act
# on: the reader goes looking for a second wiring that is not there.
#
# Both wirings have to sit in the same bucket for this to be the assertion it is meant to be. With
# one machine-wide and one under the root, the script is named once per warning because it is two
# faults, and counting two names would be counting the two warnings rather than the dedupe.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=False, wire_under_root=True)
    (repo / ".claude").mkdir(parents=True)
    (repo / ".claude" / "settings.local.json").write_text(
        json.dumps(
            {"hooks": {"SessionEnd": [{"hooks": [{"type": "command", "command": LEGACY_COMMAND}]}]}}
        )
    )
    code, out = run(
        "SessionStart",
        {"hook_event_name": "SessionStart", "session_id": "s", "cwd": str(repo)},
        home,
    )
    context = (out or {}).get("hookSpecificOutput", {}).get("additionalContext", "")
    check("the same script wired in two files is counted once", "1 legacy hook" in context, True)
    check("and named once", context.count("session-exchange-active-now.sh"), 1)

# `cwd` is in every real payload, so the fallback only matters when one arrives malformed - and with
# it gone that is a TypeError out of `resolve`, which the catch-all in `main` turns into a line
# about the hook instead of a session that started and got itself on the board.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=False)
    code, out = run(
        "SessionStart",
        {"hook_event_name": "SessionStart", "session_id": "sess-cwd"},
        home,
        cwd=repo,
    )
    check("a payload with no cwd falls back to where the process is", (code, out), (0, None))
    check(
        "and the claim it seeded says where that was",
        read_json_or_empty(root / ".claude" / "exchange" / "sessions" / "sess-cwd.json").get("cwd"),
        str(repo),
    )

print("session end, when the claim will not clear")

# The one rule in `session_end`, and the comment in the module says why it is worth a line nobody
# may read: a claim that outlives its session shows up to everybody else as a live peer.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=False)
    code, out = run("SessionEnd", {"hook_event_name": "SessionEnd", "cwd": str(repo)}, home)
    context = (out or {}).get("hookSpecificOutput", {}).get("additionalContext", "")
    check("a claim that could not be cleared says so", "session id" in context, True)
    check("and the session still ends cleanly", code, 0)

print("wired under an event the plugin does not handle")

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=False)
    code, out = run(
        "PreCompact", {"hook_event_name": "PreCompact", "session_id": "s", "cwd": str(repo)}, home
    )
    context = (out or {}).get("hookSpecificOutput", {}).get("additionalContext", "")
    check(
        "reports the mismatch instead of doing nothing quietly",
        (code, "does not handle" in context),
        (0, True),
    )
    check(
        "and replies under the event that actually fired",
        (out or {}).get("hookSpecificOutput", {}).get("hookEventName"),
        "PreCompact",
    )

print("the payload disagrees with the wiring about which event fired")

# The rule `hookio` exists to enforce, and until this section there was no check behind it: every
# other case here passes the same event name in argv and in the payload, so the whole suite stayed
# green with `event_name` reduced to `return default`. That is the defect that made one lane's
# handoffs invisible, reintroducible without a single failing test.
#
# Legacy wiring is on so that the run has something to inject. A reply only exists when there is a
# line to put in it, which is `emit`'s own rule, so an event name cannot be read off a session that
# correctly said nothing.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=True)
    code, out = run(
        "PreCompact",
        {
            "hook_event_name": "SessionStart",
            "session_id": "s",
            "cwd": str(repo),
            "source": "startup",
        },
        home,
    )
    context = (out or {}).get("hookSpecificOutput", {}).get("additionalContext", "")
    check(
        "the payload wins, so the reply is one Claude Code will accept",
        (out or {}).get("hookSpecificOutput", {}).get("hookEventName"),
        "SessionStart",
    )
    # Which handler ran is the other half: echoing the right name while running the wrong handler
    # would satisfy the check above and still do nothing.
    check(
        "and the payload's handler ran, not the one argv named",
        (code, "does not handle" in context),
        (0, False),
    )

print("the payload does not say which event fired")

# The fallback, and the reason `event_name` takes a default at all. Without this, the rule above
# could be satisfied by dropping the default entirely, which turns a missing field into a reply
# addressed to `None` and no injected context at all.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=False)
    code, out = run("PreCompact", {"session_id": "s", "cwd": str(repo)}, home)
    context = (out or {}).get("hookSpecificOutput", {}).get("additionalContext", "")
    check(
        "the wiring is the fallback, and it still replies under a real event name",
        (
            (out or {}).get("hookSpecificOutput", {}).get("hookEventName"),
            "does not handle" in context,
        ),
        ("PreCompact", True),
    )

# A non-string is the same case as absent: the field cannot be echoed back, and a reply whose event
# name is a number is dropped without comment.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=True)
    code, out = run(
        "SessionStart", {"hook_event_name": 7, "session_id": "s", "cwd": str(repo)}, home
    )
    check(
        "a payload event that is not a string falls back too",
        (out or {}).get("hookSpecificOutput", {}).get("hookEventName"),
        "SessionStart",
    )

print("stdin is not JSON at all")

# `payload()` is called *outside* `main`'s try block, so its own swallowing of a bad parse is the
# only thing between a malformed payload and a traceback on a non-zero exit - which is precisely
# what rule 2 says a hook must never do. Nothing asserted it until here.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=True)
    environ = dict(os.environ, HOME=str(home))
    environ.pop("CC_EXCHANGE_ROOT", None)
    done = subprocess.run(
        [sys.executable, str(LIB / "hook.py"), "SessionStart"],
        input="not json {",
        capture_output=True,
        text=True,
        env=environ,
        # Inside the fixture, because a payload that does not parse carries no `cwd` either, so the
        # root walk starts from the process's own directory. Left alone it starts in the repo and
        # walks the real filesystem, which is the one thing this file's HOME substitution is for.
        cwd=str(tmp),
        timeout=30,
    )
    check(
        "exits 0 with nothing on stderr rather than reporting a parse it cannot reply to",
        (done.returncode, done.stderr.strip()),
        (0, ""),
    )

print("stdin is JSON, but not an object")

# Valid JSON and still unusable, which the parse guard above does not cover: a non-object gets
# through `json.loads` and then every `.get` on it raises, outside `hook.main`'s own try block.
# Exit 1 with a traceback on a SessionStart hook is the one thing this plugin says it will never do,
# and it was two characters away with the whole suite green.
#
# Every JSON type, not just `null`. The first fix here was `or {}` and the first check was `null`,
# which is the one truthy-test case `or {}` happens to handle - so the check was green while `5`,
# `true`, `"x"` and `[1]` all still exited 1. One example per branch of a guard is not a test of the
# guard, it is a test of the example, and this is the second time in this diff that agreement
# between a check and a fix hid the rest of the rule.
for literal in ("null", "5", "true", '"x"', "[1]", "[]"):
    with tempfile.TemporaryDirectory() as tmp:
        home, root, repo = fixture(tmp, wire_legacy=True)
        environ = dict(os.environ, HOME=str(home))
        environ.pop("CC_EXCHANGE_ROOT", None)
        done = subprocess.run(
            [sys.executable, str(LIB / "hook.py"), "SessionStart"],
            input=literal,
            capture_output=True,
            text=True,
            env=environ,
            cwd=str(tmp),  # Same reason as above: no payload means no `cwd` in it.
            timeout=30,
        )
        check(
            f"a payload of {literal} is the same as no payload, not a traceback",
            (done.returncode, done.stderr.strip()),
            (0, ""),
        )

print("stdin is not open at all")

# The same guarantee through the real process, for an input that has no `read` rather than the
# wrong kind of payload. Reached by closing fd 0, which `subprocess` has no argument for: `DEVNULL`
# is an open fd that reads as empty, and the parse guard covers that already. So a one-line
# interpreter closes it and execs the hook, rather than a shell doing the same with a redirect.
# Found by running the handler this way, not by reading the module: it exited 1 with an
# AttributeError traceback out of `main` while every check above was green.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=True)
    environ = dict(os.environ, HOME=str(home))
    environ.pop("CC_EXCHANGE_ROOT", None)
    hook_py = str(LIB / "hook.py")
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "import os;os.close(0);"
            f"os.execv({sys.executable!r},[{sys.executable!r},{hook_py!r},'SessionStart'])",
        ],
        capture_output=True,
        text=True,
        env=environ,
        cwd=str(tmp),
        timeout=30,
    )
    check(
        "a closed stdin is no payload, rather than a traceback out of main",
        (done.returncode, done.stderr.strip()),
        (0, ""),
    )

print("stdin is a terminal, because somebody ran the handler by hand")

# The guard whose absence is a hang rather than a wrong answer, which is why it needs a pty to
# assert at all: with no payload coming, `read()` on a terminal waits forever, and a SessionStart
# hook that never returns is a session that never starts. A timeout is caught and reported as a
# failure rather than left to propagate, because a test that dies mid-run names nothing.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=True)
    environ = dict(os.environ, HOME=str(home))
    environ.pop("CC_EXCHANGE_ROOT", None)
    controller, follower = pty.openpty()
    try:
        done = subprocess.run(
            [sys.executable, str(LIB / "hook.py"), "SessionStart"],
            stdin=follower,
            capture_output=True,
            text=True,
            env=environ,
            cwd=str(tmp),  # And here, where there is no payload at all.
            timeout=15,
        )
        result = done.returncode
    except subprocess.TimeoutExpired:
        result = "hung waiting for a payload that a terminal is never going to send"
    finally:
        os.close(follower)
        os.close(controller)
    check("returns instead of waiting on a payload nobody is going to type", result, 0)

print("what emit does with the lines it is given")

import hookio  # noqa: E402

# Two rules of `emit` that no end-to-end case reaches, because every one of them happens to inject a
# single line. Joining with a space instead of a newline, and dropping the empty-line filter, both
# left the suite green. A unit check is the honest place for them: composing a hook run that emits
# three lines including a blank one would be testing the caller, not the join.


def injected(lines):
    """What `emit` would inject for these lines, or a description of why there is nothing.

    Not `json.loads(sink.getvalue())`. A regression that makes `emit` go quiet leaves that empty,
    the parse raises at module level, and this file stops before the three rule-2 checks below - so
    the mutation scores as caught by a crash that took its neighbours with it. The comment under
    the next call warns about that shape for the `None` case; this is the same hazard through the
    output rather than the input.
    """
    sink = io.StringIO()
    hookio.emit("SessionStart", lines, out=sink)
    raw = sink.getvalue()
    if not raw.strip():
        return "nothing was injected at all"
    try:
        return json.loads(raw)["hookSpecificOutput"]["additionalContext"]
    except Exception as exc:
        return f"the reply was not the shape a hook reply has: {type(exc).__name__}"


check(
    "lines are separated by a newline, not run together",
    injected(["first", "second"]),
    "first\nsecond",
)

# A bare `""` and not a `None` alongside it. `None` would make the unfiltered case raise inside
# `"\n".join` rather than return a wrong answer, so the mutation would score as caught by a crash
# rather than by this assertion.
check(
    "an empty line is dropped rather than injected as a gap",
    injected(["first", "", "second"]),
    "first\nsecond",
)

# The narrowing on the redirect below, which `if True:` satisfied with the whole suite green. `out=`
# is a test seam, and pointing fd 1 at devnull because a caller's in-memory stream would not flush
# is a guess dressed as a guard: the caller keeps its own stdout.


class FlushFails(io.StringIO):
    """A handed-in stream that raises where a dead pipe raises, in memory."""

    def flush(self):
        raise OSError("no reader here either")


def fd1_across_a_failed_flush():
    """What became of fd 1 when `emit` was handed a stream that will not flush.

    fd 1 is saved and put back around the call, and the comparison is made before it is put back.
    Without that, the regression this exists for reports nothing: `if True:` makes `emit` dup2
    devnull onto fd 1, `sys.stdout` still holds fd 1, and every `check` below prints into the dark.
    Measured, rather than reasoned about - the file went to zero bytes on stdout, zero on stderr and
    exit 1, so the sweep scored it as caught by a file that crashed rather than by this rule, and
    roughly a hundred and fifty later checks went dark with it.

    Shielded for the same reason `injected` and `read_by` are. `FlushFails` exists to make `emit`'s
    guard fire, so any change to that guard raises here, at module level, and would take the three
    end-to-end checks below with it.

    fd 1 by identity rather than by name, and a run where it is already devnull is reported as
    proving nothing rather than passing: under `run.py` it is a pipe, but a suite run with stdout
    sent to devnull by hand would otherwise be green for the wrong reason.
    """
    saved = os.dup(1)
    try:
        before = os.fstat(1)
        try:
            hookio.emit("SessionStart", ["a line"], out=FlushFails())
        except Exception as exc:
            return f"emit raised {type(exc).__name__}"
        after = os.fstat(1)
        null = os.stat(os.devnull)
        if (before.st_dev, before.st_ino) == (null.st_dev, null.st_ino):
            return "fd 1 was already devnull, so this proves nothing"
        same = (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
    finally:
        os.dup2(saved, 1)
        os.close(saved)
    return "fd 1 is untouched" if same else "fd 1 was redirected"


check(
    "a stream the caller handed in never gets fd 1 redirected out from under it",
    fd1_across_a_failed_flush(),
    "fd 1 is untouched",
)

print("and a reader that has gone away does not take the session down with it")

# The module docstring calls the guarantee absolute: anything that goes wrong becomes a line of
# injected context and an exit status of 0. It held for every input and not for every *reader*. With
# the read end of stdout closed before the hook writes, the process exited 120 with a
# `BrokenPipeError` on stderr - and not from the `print`, which returns fine. The bytes sat in the
# buffer and the interpreter's own shutdown flush was what failed, after `main` had already returned
# 0, where nothing can catch it.
#
# End to end against the real handler rather than through `emit(out=...)`, because the whole failure
# is in a real fd and a real buffer. An in-memory sink cannot have a reader that went away, so a
# unit check here would pass against the broken version.
#
# Three states of it, not one. The first fix here guarded the flush, this file asserted the buffered
# pipe, and the docstring claimed every reader - which is the `or {}` shape from CONTRIBUTING.md, a
# check fed back exactly the input that showed the bug and reading as cover for the rest of the
# rule. The other two both still exited 1 with a traceback: unbuffered, the write raises during the
# `print` rather than in the shutdown flush, and with fd 1 closed CPython puts `None` in
# `sys.stdout`, so the flush is an AttributeError. All three reach a real session -
# `PYTHONUNBUFFERED` in somebody's environment is enough for the second.
#
# The read end is closed before the process starts, so the write is broken from its first byte and
# there is no race to lose.


def run_into_a_dead_pipe(event, payload, home, env=None, close_stdout=False):
    """Fire the hook with no reader on stdout. Returns `(exit code, stderr)`.

    `close_stdout` is fd 1 gone rather than merely unread, which `subprocess` has no argument for -
    `DEVNULL` is an open fd. Same trick as the closed-stdin check above: a one-line interpreter
    closes it and execs the hook.
    """
    environ = dict(os.environ, HOME=str(home))
    environ.pop("CC_EXCHANGE_ROOT", None)
    # Scrubbed for the same reason `CC_EXCHANGE_ROOT` is, and it matters more. Exported in the
    # shell, it makes the block-buffered case below a second copy of the unbuffered one, and then
    # removing the whole `dup2` body leaves every check here green - the central fix of this change
    # unasserted, and the sweep naming a live rule as untested. Nothing in `ci.yml` sets it, which
    # is the green-CI-is-necessary-but-not-sufficient case again: the hole only opens on a machine.
    environ.pop("PYTHONUNBUFFERED", None)
    environ.update(env or {})
    if close_stdout:
        hook_py = str(LIB / "hook.py")
        argv = [
            sys.executable,
            "-c",
            "import os;os.close(1);"
            f"os.execv({sys.executable!r},[{sys.executable!r},{hook_py!r},{event!r}])",
        ]
        stdout = subprocess.DEVNULL
    else:
        argv = [sys.executable, str(LIB / "hook.py"), event]
        read_fd, write_fd = os.pipe()
        os.close(read_fd)
        stdout = write_fd
    try:
        done = subprocess.run(
            argv,
            input=json.dumps(payload),
            stdout=stdout,
            stderr=subprocess.PIPE,
            text=True,
            env=environ,
            timeout=30,
        )
    finally:
        if not close_stdout:
            os.close(write_fd)
    return done.returncode, done.stderr


# Legacy wiring in every case, so there is a line to inject. With nothing to say `emit` returns
# before it writes, and every check below would pass on any version of this module.
for label, env, closed in (
    ("whose reader has closed stdout", None, False),
    ("writing unbuffered into the same dead pipe", {"PYTHONUNBUFFERED": "1"}, False),
    ("with no stdout at all", None, True),
):
    with tempfile.TemporaryDirectory() as tmp:
        home, root, repo = fixture(tmp, wire_legacy=True)
        code, err = run_into_a_dead_pipe(
            "SessionStart",
            {
                "hook_event_name": "SessionStart",
                "session_id": "sess-dead-pipe",
                "cwd": str(repo),
                "source": "startup",
            },
            home,
            env=env,
            close_stdout=closed,
        )
        # Both halves, and stderr is the half that matters more. `session-start.sh` ends
        # `|| exit 0`, so the exit status never reached Claude Code; the traceback did, and the
        # module docstring calls that louder and less useful than the problem it reports.
        check(f"a hook {label} still exits 0", code, 0)
        check(f"and a hook {label} leaves nothing on stderr", err, "")
        # And still did the work, which is the half a user notices. The reply is dropped by design
        # when there is no stdout to put it on, so without this a future early return further up -
        # in `hook.main` rather than in `emit` - would stop seeding claims with both checks above
        # green, and "silence, not a traceback" would have become silence and nothing else.
        check(
            f"and a hook {label} still seeded its claim",
            (root / ".claude" / "exchange" / "sessions" / "sess-dead-pipe.json").is_file(),
            True,
        )

print("what payload does with a stream it is handed")

# The other half of a pair this file only asserted one side of. `emit` takes `out=` and is checked
# through it; `payload` takes `stream=` and nothing had ever passed one, so the parameter could be
# reduced to `stream = sys.stdin` with the suite green - a parameter with no user is not a seam, it
# is decoration that reads like one.
#
# `sys.stdin` is swapped for an empty stream across the calls rather than left alone. A version that
# ignores the argument would fall back to the real stdin, and the real stdin under a test runner is
# whatever the runner was launched with: a pipe nobody is writing to blocks, and a sweep scores a
# hang as a survivor rather than as a catch. Substituted, the wrong answer is `{}` and arrives at
# once.


def read_by(stream):
    """What `payload` makes of this stream, or the name of the exception it let escape.

    Same reasoning as `injected`: the regressions these checks are for are exceptions, and an
    exception at module level stops the file before everything below it, so the mutation scores as
    caught by a crash that took its neighbours with it.

    `Exception` and not the guard's own list of types, which is what this was and which defeated the
    point of it. A helper that catches exactly what the code under test catches lets through exactly
    the escape the checks below are looking for, and it took the rest of the file with it.
    """
    try:
        return hookio.payload(stream)
    except Exception as exc:
        return f"it raised {type(exc).__name__}"


class Bare:
    """A stream with a read and no isatty, which is what a wrapper around a pipe can look like."""

    def read(self):
        return '{"a": 1}'


class ReadsNothing:
    """A stream whose `read` answers `None`, which is what a non-blocking stdin with nothing ready
    does."""

    def read(self):
        return None


shut = io.StringIO()
shut.close()

stdin = sys.stdin
sys.stdin = io.StringIO("")
try:
    handed = read_by(io.StringIO('{"a": 1}'))
    empty = read_by(io.StringIO(""))
    bare = read_by(Bare())
    closed = read_by(shut)
    nothing = read_by(ReadsNothing())
    deep = read_by(io.StringIO("[" * 200000 + "]" * 200000))
    # `sys.stdin` itself, because `None` is what CPython puts there when fd 0 is not open and it is
    # the one input that gets through the `isatty` guard and then has no `read` either. Passed as
    # `None` rather than directly, since the argument means "whatever stdin is" and stdin being
    # absent is the case.
    sys.stdin = None
    absent = read_by(None)
finally:
    sys.stdin = stdin

check("a payload is read from the stream it was given", handed, {"a": 1})
# The behaviour the deleted `or "{}"` read as providing, which the ValueError below it already did.
check("and an empty stream is no payload, not a crash", empty, {})
# The two arms of the guard around `isatty`, which nothing reached: narrowing it to
# `except ZeroDivisionError` left the whole suite green. Both arms are real - a stream with no
# `isatty` raises AttributeError, a closed one raises ValueError - and in both cases what a hook may
# not do is propagate it.
check("a stream that has no isatty is read anyway, not refused", bare, {"a": 1})
check("and a closed stream is no payload, rather than an exception", closed, {})
# The gap between those two arms, which they were both wide enough to miss: tolerating a stream that
# cannot answer `isatty` and then reading it regardless only works while everything with no `isatty`
# has a `read`, and `None` has neither.
check("and no stdin at all is no payload either, not an AttributeError", absent, {})
# The two inputs that got through the version of that guard which named its types. Both of them
# reach a hook the ordinary way rather than by contrivance, and neither is an exception type anybody
# would have thought to list: a non-blocking stdin with nothing ready reads as `None`, and enough
# nesting exhausts the stack inside the decoder. Which is why the guard now names none of them.
check("and a stream with nothing ready is no payload, not a TypeError", nothing, {})
check("and a payload too nested to decode is no payload, not a RecursionError", deep, {})

print("a hook may not take a session down with it")

import handoffs  # noqa: E402
import hook  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=False)
    stdin, stdout = sys.stdin, sys.stdout
    captured = io.StringIO()

    def explode(data, root, lines):
        raise RuntimeError("deliberate")

    original = hook.HANDLERS["SessionStart"]
    hook.HANDLERS["SessionStart"] = explode
    try:
        sys.stdin = io.StringIO(
            json.dumps(
                {
                    "hook_event_name": "SessionStart",
                    "session_id": "s",
                    "cwd": str(repo),
                }
            )
        )
        sys.stdout = captured
        try:
            code = hook.main("SessionStart")
        except Exception as exc:
            code = f"raised {type(exc).__name__}"
    finally:
        sys.stdin, sys.stdout = stdin, stdout
        hook.HANDLERS["SessionStart"] = original

    try:
        out = json.loads(captured.getvalue())
    except ValueError:
        out = {}
    context = (out.get("hookSpecificOutput") or {}).get("additionalContext", "")
    check("an exception is reported, not raised", code, 0)
    check(
        "and it names what broke",
        ("RuntimeError" in context, "deliberate" in context),
        (True, True),
    )
    check("and says the session is unaffected", "Session unaffected" in context, True)


# Presence, #79. The claims are written straight to disk rather than through `claims.update`, so a
# fixture can hold what a hand edit or an older writer could leave there: a control character in a
# path, and more paths than the cap.
def register(home, session_id, pid, **fields):
    row = {"sessionId": session_id, "name": session_id, "pid": pid}
    row.update(fields)
    (home / ".claude" / "sessions" / f"{session_id}.json").write_text(json.dumps(row))


def put_claim(root, session_id, **fields):
    sessions = root / ".claude" / "exchange" / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    claim = {"session_id": session_id, "cwd": str(root), "updated_at": "2026-09-30T01:02:03Z"}
    claim.update(fields)
    (sessions / f"{session_id}.json").write_text(json.dumps(claim))


def dead_pid():
    """A pid that belonged to a process and no longer does, which is what a crash leaves behind."""
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def presence_fixture(tmp, *, wire_legacy=False):
    home, root, repo = fixture(tmp, wire_legacy=wire_legacy)
    # Caps well under the schema defaults, so a render reading the default instead of the marker
    # shows up as a longer row rather than an identical one.
    (root / ".claude" / "exchange.json").write_text(
        json.dumps({"name": "are\x07a", "max_hot_paths": 3, "max_focus_chars": 20})
    )
    register(home, "me", os.getpid())
    register(home, "peer", os.getpid())
    register(home, "gone", dead_pid())
    register(home, "job", os.getpid(), kind="bg")
    put_claim(
        root,
        "peer",
        name="pane-\x1bb",
        focus="the \x1bimporter, and then a great deal more than twenty characters",
        repos=["repo-one"],
        paths=["p1", "a\x1bb", "p3", "p4", "p5"],
        tickets=["T-1"],
    )
    put_claim(root, "gone", name="pane-gone", focus="long finished")
    # Held by a background job that is still running: not a peer to coordinate with, and not a
    # session that has stopped either. #68 is where such a claim comes from.
    put_claim(root, "job", name="pane-job", focus="background work")
    return home, root, repo


def context_rows(out):
    if not out:
        return []
    return (out.get("hookSpecificOutput") or {}).get("additionalContext", "").splitlines()


print("presence, with nobody else under the root")
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=False)
    # Registered and live, so a render that forgot to leave this session out would show it as a
    # peer rather than counting it as stale - which is the version of the mistake that looks right.
    register(home, "me", os.getpid())
    code, out = run("SessionStart", {"session_id": "me", "cwd": str(repo)}, home)
    check("a session alone under its root is injected nothing at all", out, None)

print("presence, with a live peer, a crashed session and a background job")
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = presence_fixture(tmp)
    code, out = run("SessionStart", {"session_id": "me", "cwd": str(repo)}, home)
    rows = context_rows(out)
    check(
        "the block is headed by the root's name, with what a terminal acts on stripped",
        "[session-exchange] 1 other session(s) under area:" in rows,
        True,
    )
    check(
        "a peer is shown by its stripped name, its focus stripped and capped per the marker",
        "- pane-b: the importer, and th +43 more chars" in rows,
        True,
    )
    check(
        "and with every list it claims",
        ("  repos: repo-one" in rows, "  tickets: T-1" in rows),
        (True, True),
    )
    check(
        "a list is stripped per element and cut at the marker's cap, saying how many it left out",
        "  paths: p1, ab, p3, +2 more" in rows,
        True,
    )
    check("a session is not shown its own claim", any(r.startswith("- me") for r in rows), False)
    check(
        "a claim whose session's pid is dead is not rendered as current",
        any("pane-gone" in r for r in rows),
        False,
    )
    check(
        "a live background job's claim is not rendered as a peer",
        any("pane-job" in r for r in rows),
        False,
    )
    sessions = root / ".claude" / "exchange" / "sessions"
    state = root / ".claude" / "exchange" / "state"
    check(
        "the dead one is counted, the job is not, and the line says where both halves are",
        "[session-exchange] 1 claim(s) left by sessions no longer running. `exchange show` lists "
        f"them; once sure they are gone, delete their files under {sessions} and under {state}"
        in rows,
        True,
    )

print("presence, with a claim whose session's pid now belongs to another process (#66)")
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = fixture(tmp, wire_legacy=False)
    register(home, "me", os.getpid())
    # A live pid, written into a row by a process that started long ago: a recycled pid.
    register(home, "recycled", os.getpid(), procStart="Sat Jan  1 00:00:00 2000")
    put_claim(root, "recycled", name="pane-recycled", focus="long finished")
    code, out = run("SessionStart", {"session_id": "me", "cwd": str(repo)}, home)
    rows = context_rows(out)
    check(
        "its claim is counted as left behind, and not rendered as a peer's",
        (
            any("pane-recycled" in r for r in rows),
            any("1 claim(s) left by sessions no longer running" in r for r in rows),
        ),
        (False, True),
    )

print("presence, under a root whose path a terminal would act on")
with tempfile.TemporaryDirectory() as tmp:
    # The path comes off the filesystem rather than out of anything this plugin wrote, and a
    # directory name can carry an escape or a newline as easily as a marker can.
    odd = pathlib.Path(tmp) / "we\x1bird"
    odd.mkdir()
    home, root, repo = presence_fixture(odd)
    code, out = run("SessionStart", {"session_id": "me", "cwd": str(repo)}, home)
    stale = [r for r in context_rows(out) if "left by sessions no longer running" in r]
    check(
        "the stale line's path is stripped too",
        (len(stale), "\x1b" in "".join(stale), "weird" in "".join(stale)),
        (1, False, True),
    )


def handoff_fixture(tmp, **marker):
    """A root with one handoff per way of being, or not being, for the session `me`.

    `me` sits in `repo/plugin` and has claimed nothing, which is the ordinary session: everything
    that reaches it has to reach it from its cwd alone, and being in `plugin` narrows nothing.
    """
    home, root, repo = fixture(tmp, wire_legacy=False)
    (root / ".claude" / "exchange.json").write_text(json.dumps({"name": "area", **marker}))
    (repo / "plugin").mkdir()
    register(home, "me", os.getpid())

    def post(handoff_id, to, minute, status=None, **sender):
        _, problem = handoffs.post(
            root,
            to,
            f"body of {handoff_id}",
            str(root),
            handoff_id=handoff_id,
            at=f"2026-09-30T01:{minute:02d}:00Z",
            **sender,
        )
        assert problem is None, problem
        if status:
            handoffs.set_status(root, handoff_id, status, by="someone")

    post("h-spelt", {"repo": "./repo/"}, 1)
    post("h-narrowed-in", {"repo": "repo", "paths": ["plugin//lib"]}, 2)
    post("h-named", {"session_id": "me"}, 3)
    post("h-narrowed-out", {"repo": "repo", "paths": ["docs"]}, 4)
    post("h-other-repo", {"repo": "other"}, 5)
    post("h-closed", {"repo": "repo"}, 6, status=handoffs.CLOSED)
    post("h-own", {"repo": "repo"}, 7, session_id="me")
    post("h-someone", {"session_id": "someone"}, 8)
    post("h-accepted", {"repo": "repo"}, 9, status=handoffs.ACCEPTED, name="pane-\x1bx")
    return home, root, repo


print("handoffs for this session, matched from where it is")
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    code, out = run("SessionStart", {"session_id": "me", "cwd": str(repo / "plugin")}, home)
    rows = context_rows(out)
    listed = [r.split()[1] for r in rows if r.startswith("- h-")]
    check(
        "every handoff for this session is listed, newest first, and nothing else is",
        listed,
        ["h-accepted", "h-narrowed-out", "h-named", "h-narrowed-in", "h-spelt"],
    )
    check(
        "under a heading that counts them and says how to take one on",
        "[session-exchange] 5 handoff(s) for this session, newest first. "
        "`exchange handoff accept <id>` takes one on:" in rows,
        True,
    )
    check(
        "each row gives status, a stripped sender, the scope and the body's first line",
        "- h-accepted (accepted) from pane-x, to repo: body of h-accepted" in rows,
        True,
    )
    check(
        "and the ones for somebody else are not mentioned at all",
        [r for r in rows if "handoff" in r and not r.startswith(("- h-", "[session-exchange] 5"))],
        [],
    )

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp, max_handoffs_listed=2, max_focus_chars=12)
    code, out = run("SessionStart", {"session_id": "me", "cwd": str(repo / "plugin")}, home)
    rows = context_rows(out)
    check(
        "the marker's cap keeps the newest and counts the rest",
        (
            [r.split()[1] for r in rows if r.startswith("- h-")],
            "  +3 older not shown: `exchange handoff list` has them" in rows,
        ),
        (["h-accepted", "h-narrowed-out"], True),
    )
    check(
        "and the marker's width bounds the body",
        any(
            r.startswith("- h-narrowed-out") and r.endswith("body of h-na +10 more chars")
            for r in rows
        ),
        True,
    )

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    # Two posted in the same second, which the id orders so the listing is stable across runs.
    for handoff_id in ("h-tie-a", "h-tie-b"):
        handoffs.post(
            root,
            {"repo": "repo"},
            "tied",
            str(root),
            handoff_id=handoff_id,
            at="2026-09-30T02:00:00Z",
        )
    code, out = run("SessionStart", {"session_id": "me", "cwd": str(repo)}, home)
    listed = [r.split()[1] for r in context_rows(out) if r.startswith("- h-")]
    check(
        "a tie on time is broken by id, newest-first the same way",
        listed[:2],
        ["h-tie-b", "h-tie-a"],
    )

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    # Below the repo's top, in `plugin`, which is not what narrows: the claimed path is.
    put_claim(root, "me", paths=["docs/./"])
    code, out = run("SessionStart", {"session_id": "me", "cwd": str(repo / "plugin")}, home)
    listed = [r.split()[1] for r in context_rows(out) if r.startswith("- h-")]
    check(
        "a claimed path narrows, and the cwd does not",
        ("h-narrowed-out" in listed, "h-narrowed-in" in listed, "h-spelt" in listed),
        (True, False, True),
    )

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    # Under the root but in no repo, and claiming one by a spelling the handoff did not use.
    put_claim(root, "me", repos=["repo/"])
    code, out = run("SessionStart", {"session_id": "me", "cwd": str(root)}, home)
    listed = [r.split()[1] for r in context_rows(out) if r.startswith("- h-")]
    check(
        "a claimed repo reaches a session whose cwd is in none",
        listed,
        ["h-accepted", "h-narrowed-out", "h-named", "h-narrowed-in", "h-spelt"],
    )

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    code, out = run("SessionStart", {"session_id": "me", "cwd": str(root)}, home)
    listed = [r.split()[1] for r in context_rows(out) if r.startswith("- h-")]
    check("in no repo and claiming none, only what names the session", listed, ["h-named"])

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    # A root that is itself a repo, which `.` addresses. The enclosing git root is then the root,
    # and its name relative to itself is the one a `.` spells to.
    (root / ".git").mkdir()
    handoffs.post(root, {"repo": "."}, "the whole thing", str(root), handoff_id="h-root")
    code, out = run("SessionStart", {"session_id": "me", "cwd": str(root)}, home)
    listed = [r.split()[1] for r in context_rows(out) if r.startswith("- h-")]
    check("a root that is a repo is reached by '.'", "h-root" in listed, True)

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    # Pointed at the root by the override from a repo that is not under it. That repo has no name
    # relative to the root, so nothing scope-addressed is for it - and asking for one is a
    # ValueError, which the hook would report as the whole start having failed.
    outside = pathlib.Path(tmp).resolve() / "outside"
    (outside / ".git").mkdir(parents=True)
    code, out = run(
        "SessionStart",
        {"session_id": "me", "cwd": str(outside)},
        home,
        env={"CC_EXCHANGE_ROOT": str(root)},
    )
    rows = context_rows(out)
    check(
        "a repo outside the root is no repo, not an exception",
        ([r.split()[1] for r in rows if r.startswith("- h-")], any("Error" in r for r in rows)),
        (["h-named"], False),
    )

# Not as root, where a read-only directory is writable anyway and the seed cannot be made to fail.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    # A claim on disk whose state the seed then cannot write, because that directory is read-only.
    # The claim still says where the session is working, and the start still says the seed failed.
    put_claim(root, "me", repos=["repo"])
    state = root / ".claude" / "exchange" / "state"
    state.mkdir(parents=True)
    state.chmod(0o500)
    try:
        code, out = run("SessionStart", {"session_id": "me", "cwd": str(root)}, home)
    finally:
        state.chmod(0o700)
    rows = context_rows(out)
    if os.geteuid() != 0:
        check(
            "a claim that could not be reseeded still places the session",
            (
                "h-spelt" in [r.split()[1] for r in rows if r.startswith("- h-")],
                any("refusing to write" in r or "could not" in r for r in rows),
            ),
            (True, True),
        )

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    # No session id in the payload, and a handoff whose sender had none either. `None` is not an
    # identity, so it does not make the handoff this session's own.
    handoffs.post(root, {"repo": "repo"}, "anonymous", str(root), handoff_id="h-anon")
    code, out = run("SessionStart", {"cwd": str(repo)}, home)
    listed = [r.split()[1] for r in context_rows(out) if r.startswith("- h-")]
    check("a session with no id is not shown nothing for it", "h-anon" in listed, True)

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    # A linked worktree beside the repo, its `.git` a file pointing into the repo's own `.git`, by a
    # relative path - which is how `git worktree add` writes it with `worktree.useRelativePaths`.
    (repo / ".git" / "worktrees" / "wt").mkdir(parents=True, exist_ok=True)
    tree = root / "wt"
    tree.mkdir()
    (tree / ".git").write_text("gitdir: ../repo/.git/worktrees/wt\n")
    code, out = run("SessionStart", {"session_id": "me", "cwd": str(tree)}, home)
    listed = [r.split()[1] for r in context_rows(out) if r.startswith("- h-")]
    check("a worktree is in the repo it belongs to", "h-spelt" in listed, True)

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    # A worktree under the root of a main clone that is not, which is what `git worktree add` into
    # the root from a clone kept elsewhere makes. Its own name is the only one it has here.
    main = pathlib.Path(tmp).resolve() / "elsewhere" / "foo"
    (main / ".git" / "worktrees" / "foo").mkdir(parents=True)
    tree = root / "foo"
    tree.mkdir()
    (tree / ".git").write_text(f"gitdir: {main}/.git/worktrees/foo\n")
    handoffs.post(root, {"repo": "foo"}, "for the worktree", str(root), handoff_id="h-foo")
    code, out = run("SessionStart", {"session_id": "me", "cwd": str(tree)}, home)
    listed = [r.split()[1] for r in context_rows(out) if r.startswith("- h-")]
    check(
        "a worktree whose main clone is outside the root keeps its own name",
        "h-foo" in listed,
        True,
    )

with tempfile.TemporaryDirectory() as tmp:
    # #129: a root that is itself one repo, its work areas plain folders. A session there is in `.`
    # and also in the top-level folder its cwd is under, so a handoff to that folder reaches it from
    # any depth, one to `.` still reaches everyone, and one to another folder does not.
    home, root, repo = handoff_fixture(tmp)
    (root / ".git").mkdir()
    (root / "area-a" / "deep").mkdir(parents=True)
    (root / "area-b").mkdir()
    # A repo nested inside a folder stays its own scope, and is not the folder too.
    (root / "area-a" / "inner" / ".git").mkdir(parents=True)
    # Started in a subfolder named like another scope, which a wrong rule would place it in.
    (root / "area-a" / "inner" / "area-b").mkdir()
    # A linked worktree of the root, kept outside it: its sessions are placed by folder as well.
    (root / ".git" / "worktrees" / "wt").mkdir(parents=True)
    tree = pathlib.Path(tmp).resolve() / "wt"
    (tree / "area-a").mkdir(parents=True)
    (tree / ".git").write_text(f"gitdir: {root}/.git/worktrees/wt\n")
    ids = ("h-a", "h-dot", "h-b", "h-sub")
    for hid, to in (
        ("h-a", {"repo": "area-a"}),
        ("h-dot", {"repo": "."}),
        ("h-b", {"repo": "area-b"}),
        ("h-sub", {"repo": "area-a", "paths": ["sub"]}),
    ):
        handoffs.post(root, to, hid, str(root), handoff_id=hid)

    def seen(cwd, session="me"):
        # The root by name, since a worktree kept outside it cannot find it by walking up.
        payload = {"session_id": session, "cwd": str(cwd)}
        _, out = run("SessionStart", payload, home, env={"CC_EXCHANGE_ROOT": str(root)})
        return sorted(
            r.split()[1] for r in context_rows(out) if r.split()[1:2] and r.split()[1] in ids
        )

    check(
        "a session under a top-level folder of a root that is one repo is in that folder and .",
        seen(root / "area-a" / "deep"),
        ["h-a", "h-dot", "h-sub"],
    )
    check("a session at the root itself is in . only", seen(root), ["h-dot"])
    check(
        "a repo nested inside a folder is its own scope, not the folder, and gets only what is "
        "for everyone",
        seen(root / "area-a" / "inner" / "area-b"),
        ["h-dot"],
    )
    check(
        "a worktree of the root places its sessions by folder too",
        seen(tree / "area-a"),
        ["h-a", "h-dot", "h-sub"],
    )

    # A claim's paths are relative to the root; a handoff to the folder names them relative to it.
    put_claim(root, "pathed", paths=["area-a/sub"])
    register(home, "pathed", os.getppid())
    check(
        "a session that claimed a path under its folder still gets a handoff to that folder's path",
        "h-sub" in seen(root / "area-a", session="pathed"),
        True,
    )

with tempfile.TemporaryDirectory() as tmp:
    # #149: a handoff to every session, in a root that holds several repos. It reaches a session
    # wherever it is, in a repo or in none, except the one that posted it. Once somebody has taken
    # it, it is shown to nobody.
    home, root, repo = handoff_fixture(tmp)
    (root / "elsewhere").mkdir()
    ids = ("h-any", "h-any-own", "h-any-taken", "h-any-closed", "h-any-docs")
    for hid, to, status, sender in (
        ("h-any", {"repo": "."}, None, {}),
        ("h-any-own", {"repo": "."}, None, {"session_id": "me"}),
        ("h-any-taken", {"repo": "."}, handoffs.ACCEPTED, {}),
        ("h-any-closed", {"repo": "."}, handoffs.CLOSED, {}),
        ("h-any-docs", {"repo": ".", "paths": ["docs"]}, None, {}),
    ):
        handoffs.post(root, to, hid, str(root), handoff_id=hid, **sender)
        if status:
            handoffs.set_status(root, hid, status, by="the-taker")

    def seen(cwd, session="me"):
        _, out = run("SessionStart", {"session_id": session, "cwd": str(cwd)}, home)
        return sorted(
            r.split()[1] for r in context_rows(out) if r.split()[1:2] and r.split()[1] in ids
        )

    check(
        "a handoff to every session reaches one in a repo, and a taken or closed one does not",
        seen(repo / "plugin"),
        ["h-any"],
    )
    check("and one in a plain folder", seen(root / "elsewhere"), ["h-any"])
    check("and one at the root itself", seen(root), ["h-any"])
    register(home, "peer", os.getppid())
    check(
        "another session is shown the one `me` posted, which `me` is not",
        seen(root / "elsewhere", session="peer"),
        ["h-any", "h-any-own"],
    )
    check(
        "it is rendered as who it reaches",
        any(
            r.startswith("- h-any (open)") and ", to any session: " in r
            for r in context_rows(
                run("SessionStart", {"session_id": "me", "cwd": str(repo / "plugin")}, home)[1]
            )
        ),
        True,
    )
    # Nobody, the taker included: a move records a name, which does not find that session again.
    put_claim(root, "taker", name="the-taker")
    register(home, "taker", os.getppid(), name="the-taker")
    check(
        "nor is the session that took one shown it",
        seen(repo / "plugin", session="taker"),
        ["h-any", "h-any-own"],
    )
    # A scoped one is different, and stays on as before: whoever took it is placed in the scope.
    handoffs.post(root, {"repo": "repo"}, "scoped", str(root), handoff_id="h-scoped")
    handoffs.set_status(root, "h-scoped", handoffs.ACCEPTED, by="the-taker")
    ids += ("h-scoped",)
    check(
        "an accepted handoff to a repo is still shown there",
        seen(repo / "plugin"),
        ["h-any", "h-scoped"],
    )

with tempfile.TemporaryDirectory() as tmp:
    # Direct, because a rendered start cannot show an empty or extra scope that matches nothing.
    root = pathlib.Path(tmp).resolve()
    (root / ".git").mkdir()
    (root / ".claude").mkdir()
    check("where() at the root of a root-repo is . alone", hook.where(root, {}, root)[0], ["."])
    check("and a dot-folder is no scope", hook.where(root, {}, root / ".claude")[0], ["."])

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    # A submodule's `.git` is a file too, into `.git/modules`, and it is a repo of its own.
    (repo / ".git" / "modules" / "sub").mkdir(parents=True, exist_ok=True)
    sub = repo / "sub"
    sub.mkdir()
    (sub / ".git").write_text("gitdir: ../.git/modules/sub\n")
    handoffs.post(root, {"repo": "repo/sub"}, "for the submodule", str(root), handoff_id="h-sub")
    code, out = run("SessionStart", {"session_id": "me", "cwd": str(sub)}, home)
    listed = [r.split()[1] for r in context_rows(out) if r.startswith("- h-")]
    check(
        "a submodule is its own repo, not its superproject",
        ("h-sub" in listed, "h-spelt" in listed),
        (True, False),
    )

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    # A bare repo's worktree, which points into `bare.git/worktrees`. There is no main tree to be
    # in, and taking the bare repo's parent for one would make it the root. Asked of `where`
    # directly: a handoff to `.` used to show it, and since #149 that reaches every session.
    (root / "bare.git" / "worktrees" / "wt").mkdir(parents=True)
    tree = root / "wt"
    tree.mkdir()
    (tree / ".git").write_text("gitdir: ../bare.git/worktrees/wt\n")
    check("a bare repo's worktree is not taken for the root", hook.where(root, {}, tree)[0], ["wt"])

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    # A `.git` file holding a NUL, which `resolve` refuses with a ValueError rather than an OSError.
    tree = root / "odd"
    tree.mkdir()
    (tree / ".git").write_text("gitdir: \x00\n")
    code, out = run("SessionStart", {"session_id": "me", "cwd": str(tree)}, home)
    rows = context_rows(out)
    check(
        "an unreadable .git file is the tree as found, not a failed start",
        ([r.split()[1] for r in rows if r.startswith("- h-")], any("Error" in r for r in rows)),
        (["h-named"], False),
    )

print("presence comes before the migration guard that refers to it")
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = presence_fixture(tmp, wire_legacy=True)
    code, out = run("SessionStart", {"session_id": "me", "cwd": str(repo)}, home)
    rows = context_rows(out)
    heading = [i for i, r in enumerate(rows) if "other session(s) under" in r]
    guard = [i for i, r in enumerate(rows) if "wired machine-wide" in r]
    check(
        "the machine-wide warning's 'presence shown above' has presence above it",
        bool(heading and guard and heading[0] < guard[0]),
        True,
    )

print("stop, after every turn: said once, silent after")


# #123. Whatever a Stop hook prints makes Claude continue, so an unchanged set said again each turn
# is a forced turn each time, until Claude Code overrides the hook after eight in a row. Every check
# here is about what is NOT said, and the first one is the positive that keeps the rest honest: a
# handler that never says anything would pass all of them.
def stop_payload(repo, **extra):
    return {"hook_event_name": "Stop", "session_id": "me", "cwd": str(repo / "plugin"), **extra}


def post_later(root, handoff_id, to, minute, **sender):
    _, problem = handoffs.post(
        root,
        to,
        f"body of {handoff_id}",
        str(root),
        handoff_id=handoff_id,
        at=f"2026-09-30T02:{minute:02d}:00Z",
        **sender,
    )
    assert problem is None, problem


with tempfile.TemporaryDirectory() as tmp:
    # #149: one for every session is news once, like any other, and not at all once it is taken.
    home, root, repo = handoff_fixture(tmp)
    run("SessionStart", {"session_id": "me", "cwd": str(repo / "plugin")}, home)
    post_later(root, "h-any", {"repo": "."}, 1)
    code, out = run("Stop", stop_payload(repo), home)
    check(
        "a handoff to every session posted mid-session is reported",
        [r.split()[1] for r in context_rows(out) if r.startswith("- ")],
        ["h-any"],
    )
    code, out = run("Stop", stop_payload(repo), home)
    check("once", (code, out), (0, None))
    post_later(root, "h-any-taken", {"repo": "."}, 2)
    handoffs.set_status(root, "h-any-taken", handoffs.ACCEPTED, by="someone")
    code, out = run("Stop", stop_payload(repo), home)
    check("and one somebody else took first is not reported at all", (code, out), (0, None))

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    run("SessionStart", {"session_id": "me", "cwd": str(repo / "plugin")}, home)
    seen = read_json_or_empty(root / ".claude" / "exchange" / "state" / "me.json")
    check(
        "session start records the ids it showed, in the hooks' file and not the claim (#153)",
        seen.get("handoffs_seen"),
        ["h-accepted", "h-named", "h-narrowed-in", "h-narrowed-out", "h-spelt"],
    )
    code, out = run("Stop", stop_payload(repo), home)
    check("the first Stop after start has nothing to add", (code, out), (0, None))
    mine = root / ".claude" / "exchange" / "sessions" / "me.json"
    hooks_own = root / ".claude" / "exchange" / "state" / "me.json"
    before = mtime_or_none(hooks_own)
    code, out = run("Stop", stop_payload(repo), home)
    check("and neither does the second, with the set unchanged", (code, out), (0, None))
    check("which does not rewrite the state file", mtime_or_none(hooks_own), before)

    # Losing a handoff for a turn and getting it back is not a new handoff.
    claim = read_json_or_empty(mine)
    claim["paths"] = ["docs"]
    seed(mine, json.dumps(claim))
    code, out = run("Stop", stop_payload(repo), home)
    check("a handoff narrowed out of the set is not news", (code, out), (0, None))
    claim = read_json_or_empty(mine)
    claim.pop("paths")
    seed(mine, json.dumps(claim))
    code, out = run("Stop", stop_payload(repo), home)
    check("and is not announced again when it comes back", (code, out), (0, None))

    post_later(root, "h-new", {"repo": "repo"}, 1)
    code, out = run("Stop", stop_payload(repo), home)
    rows = context_rows(out)
    check(
        "a handoff posted mid-session is reported, and only that one",
        [r for r in rows if r.startswith("- ")],
        [r for r in rows if r.startswith("- h-new ")],
    )
    check(
        "the report says it is the new ones",
        bool(rows) and rows[0].startswith("[session-exchange] 1 new handoff(s)"),
        True,
    )
    check(
        "and replies under Stop, which is the event Claude Code will accept it for",
        (out or {}).get("hookSpecificOutput", {}).get("hookEventName"),
        "Stop",
    )
    code, out = run("Stop", stop_payload(repo), home)
    check("said once, then silent", (code, out), (0, None))

    post_later(root, "h-late", {"repo": "repo"}, 2)
    code, out = run("Stop", stop_payload(repo, stop_hook_active=True), home)
    check("a Stop that is itself a forced continuation says nothing", (code, out), (0, None))
    code, out = run("Stop", stop_payload(repo), home)
    check(
        "and what it held back is still reported at the next real Stop",
        [r for r in context_rows(out) if r.startswith("- ")][:1],
        [r for r in context_rows(out) if r.startswith("- h-late ")],
    )

    handoffs.set_status(root, "h-new", handoffs.CLOSED, by="someone")
    code, out = run("Stop", stop_payload(repo), home)
    check("a handoff leaving the set is not news", (code, out), (0, None))

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    code, out = run("Stop", stop_payload(repo), home)
    check("no claim, so nothing to compare with and nothing said", (code, out), (0, None))
    check(
        "and it does not make a claim up",
        (root / ".claude" / "exchange" / "sessions" / "me.json").exists(),
        False,
    )

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    run("SessionStart", {"session_id": "me", "cwd": str(repo / "plugin")}, home)
    # Since #153 the list is in the hooks' own file, so that is where its absence goes.
    mine = root / ".claude" / "exchange" / "state" / "me.json"
    claim = read_json_or_empty(mine)
    claim.pop("handoffs_seen", None)
    seed(mine, json.dumps(claim))
    code, out = run("Stop", stop_payload(repo), home)
    check(
        "a session with no seen list yet records the set without reporting it",
        (code, out),
        (0, None),
    )
    check(
        "and has it recorded after",
        bool(read_json_or_empty(mine).get("handoffs_seen")),
        True,
    )

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    run("SessionStart", {"session_id": "me", "cwd": str(repo / "plugin")}, home)
    mine = root / ".claude" / "exchange" / "sessions" / "me.json"
    seed(mine, "{ not json")
    post_later(root, "h-new", {"repo": "repo"}, 1)
    code, out = run("Stop", stop_payload(repo), home)
    check("an unreadable claim is silence, not a problem line every turn", (code, out), (0, None))

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    run("SessionStart", {"session_id": "me", "cwd": str(repo / "plugin")}, home)
    state = root / ".claude" / "exchange" / "state" / "me.json"
    seed(state, "{ not json")
    post_later(root, "h-new", {"repo": "repo"}, 1)
    code, out = run("Stop", stop_payload(repo), home)
    check(
        "an unreadable state file is silence, and records nothing it did not show",
        (code, out, state.read_text() if state.exists() else None),
        (0, None, "{ not json"),
    )

with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    (root / ".claude" / "exchange.json").write_text("{ not json")
    code, out = run("Stop", stop_payload(repo), home)
    check("an unresolvable root is silence at Stop too", (code, out), (0, None))

# A crash inside the handler is reported at session start and must not be at Stop, where it would be
# said again after every turn. A cwd that is not a path is the cheapest input that raises.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    code, out = run("SessionStart", {"session_id": "me", "cwd": 7}, home)
    check(
        "the same crash is reported at session start",
        (code, "in the SessionStart hook" in " ".join(context_rows(out))),
        (0, True),
    )
    code, out = run("Stop", {"hook_event_name": "Stop", "session_id": "me", "cwd": 7}, home)
    check("and is silence at Stop", (code, out), (0, None))

# If the record of what was shown cannot be kept, reporting would repeat: nothing remembers it was
# said. So it is not said, however new the handoff is.
with tempfile.TemporaryDirectory() as tmp:
    home, root, repo = handoff_fixture(tmp)
    run("SessionStart", {"session_id": "me", "cwd": str(repo / "plugin")}, home)
    post_later(root, "h-new", {"repo": "repo"}, 1)
    # The state directory, which is where the record lives since #153.
    state = root / ".claude" / "exchange" / "state"
    state.mkdir(parents=True, exist_ok=True)
    state.chmod(0o555)
    try:
        code, out = run("Stop", stop_payload(repo), home)
        check("a record that cannot be written means nothing is said", (code, out), (0, None))
    finally:
        state.chmod(0o755)
    code, out = run("Stop", stop_payload(repo), home)
    check(
        "and once it can be, the handoff is still news",
        [r for r in context_rows(out) if r.startswith("- ")][:1],
        [r for r in context_rows(out) if r.startswith("- h-new ")],
    )

print()
if failures:
    print(f"{len(failures)} failure(s): {', '.join(failures)}")
    raise SystemExit(1)
print("all checks passed")
