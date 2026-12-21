#!/usr/bin/env python3
"""The CLI, run as a real command.

`HOME` is pointed at a tmpdir throughout, which isolates the session registry, the legacy scripts
and the user settings in one move. The registry fixture names this test process as the session's
pid, because that is how the CLI works out who is calling it: it walks up the process tree until a
pid matches a registry row, since a command run through a tool call has no other way to learn its
own session id and matching on cwd picks the wrong session the moment two of them share a directory.
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

PLUGIN = pathlib.Path(__file__).resolve().parents[1]
CLI = PLUGIN / "lib" / "cli.py"

# One open entry and one closed, so a plan has something to create and something to skip.
LEDGER = (
    "## Open questions / handoffs\n\n"
    "**[Lane A \u2192 Lane B]** 2026-01-02 - still open\n\nbody\n\n"
    "**[Lane A \u2192 Lane B]** 2026-01-03 - finished **Status:** DONE\n\nbody\n"
)

failures = []


def check(name, got, want):
    if got == want:
        print(f"  ok    {name}")
    else:
        print(f"  FAIL  {name}: got {got!r}, want {want!r}")
        failures.append(name)


def forge_json(path, data):
    """Write `data` at `path` to set up a check, or do nothing when `path` cannot be written.

    The path comes from an id that `posted_id` read off a post, and when the post did not land that
    is a description rather than an id. Writing there raises and ends the file (#107); skipping it
    leaves the checks that follow to fail on what is missing, which is what they are for.
    """
    try:
        pathlib.Path(path).write_text(json.dumps(data))
    except OSError:
        pass


class Absent(dict):
    """A dict that answers `{}` for a key it lacks, so a missing field fails the check about it.

    Indexing a field a mutated write never produced raises `KeyError` and ends the file, and every
    check after it goes unrun on the mutation that most needs them (#107).
    """

    def __missing__(self, key):
        return Absent()


def read_json_or_empty(path):
    """The JSON object at `path` as an `Absent`, or an empty one when it is missing or unreadable.

    What the CLI wrote is read back to check it. When a mutation stops the write, the read itself
    raises, which is the same crash one step earlier.
    """
    try:
        data = json.loads(pathlib.Path(path).read_text())
    except (OSError, ValueError):
        return Absent()
    return Absent(data) if isinstance(data, dict) else data


def entries_or_none(path):
    """What is in the directory at `path`, or `None` when there is no such directory.

    A directory the CLI should have made and did not is a failed check, not the `OSError` that ends
    the file (#165).
    """
    try:
        return list(pathlib.Path(path).iterdir())
    except OSError:
        return None


def scope_of(text, script):
    """The scope marker on `doctor`'s `wired:` line for `script`.

    Returns a description instead of raising when there is not exactly one such line, so a missing
    or duplicated line is a failed check with the count in it rather than a traceback that stops the
    rest of the file running.
    """
    lines = [line for line in text.splitlines() if "wired:" in line and script in line]
    if len(lines) != 1:
        return f"{len(lines)} wired lines naming {script}"
    return lines[0].rsplit("(", 1)[-1].strip().rstrip(")")


def fixture(tmp):
    """A synthetic HOME whose registry knows this test process, and an unmarked area with a repo."""
    tmp = pathlib.Path(tmp).resolve()
    sessions = tmp / "home" / ".claude" / "sessions"
    sessions.mkdir(parents=True)
    (tmp / "home" / ".claude" / "hooks").mkdir()
    (sessions / f"{os.getpid()}.json").write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "sessionId": "real-one",
                "name": "the-caller",
                "cwd": str(tmp),
                "status": "busy",
            }
        )
    )
    area = tmp / "area"
    (area / "repo" / ".git").mkdir(parents=True)
    (area / "repo" / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (area / "CLAUDE.md").write_text("area\n")
    return tmp / "home", area, area / "repo"


def run(home, cwd, *args, exchange_root="", stdin=None):
    done = subprocess.run(
        [sys.executable, str(CLI), "--cwd", str(cwd), *args],
        capture_output=True,
        text=True,
        timeout=30,
        input=stdin,
        env={**os.environ, "HOME": str(home)} | {"CC_EXCHANGE_ROOT": str(exchange_root)},
    )
    return done.returncode, done.stdout + done.stderr


print("with no root, every command explains itself rather than guessing")

with tempfile.TemporaryDirectory() as tmp:
    home, area, repo = fixture(tmp)
    code, out = run(home, repo, "show")
    check(
        "show says there is no exchange here",
        (code, "no environment root" in out.lower()),
        (1, True),
    )
    check("and names what init would mark", str(area) in out, True)

print("init")

with tempfile.TemporaryDirectory() as tmp:
    home, area, repo = fixture(tmp)
    code, out = run(home, repo, "init")
    check(
        "marks the area above the repo, not the repo",
        (code, (area / ".claude" / "exchange.json").is_file()),
        (0, True),
    )
    check("and not the repo itself", (repo / ".claude" / "exchange.json").exists(), False)
    check("and creates the store", (area / ".claude" / "exchange" / "handoffs").is_dir(), True)

    code, out = run(home, repo, "init")
    check(
        "running it again reports rather than rewrites", (code, "Already marked" in out), (0, True)
    )

with tempfile.TemporaryDirectory() as tmp:
    home, area, repo = fixture(tmp)
    # Two sibling areas that are not repos: marking the directory holding them would give each
    # sight of the other's sessions and handoffs, which is the one thing root resolution prevents.
    container = pathlib.Path(tmp) / "container"
    for name in ("one", "two"):
        (container / name).mkdir(parents=True)
        (container / name / "CLAUDE.md").write_text("area\n")
    (container / "CLAUDE.md").write_text("container\n")
    inner = container / "one" / "repo"
    (inner / ".git").mkdir(parents=True)

    code, out = run(home, inner, "init")
    check(
        "defaults to the area rather than the container",
        (code, (container / "one" / ".claude" / "exchange.json").is_file()),
        (0, True),
    )
    code, out = run(home, inner, "init", str(container))
    check(
        "and refuses the container when asked for it by name",
        (code, "Refusing to mark" in out, "separate workspaces" in out),
        (1, True, True),
    )
    check("nothing was written to the container", (container / ".claude").exists(), False)
    code, out = run(home, inner, "init", str(container), "--force")
    check(
        "--force is the only way past it",
        (code, (container / ".claude" / "exchange.json").is_file()),
        (0, True),
    )

with tempfile.TemporaryDirectory() as tmp:
    # The same container, wearing a `.git`. #33 asked for that to be an automatic pass, on the
    # grounds that a repo storing `CLAUDE.md` files looks like a directory of areas; it was built
    # and reverted, because the exemption also let this tree through with no `--force`. The refusal
    # stays and a note says which case it may be, since only a human can tell. This check is the one
    # that was missing when the exemption shipped: the fixture above has no `.git`, so it passed.
    home, area, repo = fixture(tmp)
    container = pathlib.Path(tmp) / "container"
    for name in ("one", "two"):
        (container / name).mkdir(parents=True)
        (container / name / "CLAUDE.md").write_text("area\n")
    (container / "CLAUDE.md").write_text("container\n")
    (container / ".git").mkdir()
    inner = container / "one" / "repo"
    (inner / ".git").mkdir(parents=True)

    code, out = run(home, inner, "init", str(container))
    check(
        "a container that is also a git root is still refused",
        (code, "Refusing to mark" in out, (container / ".claude").exists()),
        (1, True, False),
    )
    check(
        "and the refusal says it is a git root, rather than only repeating itself",
        "git root" in out,
        True,
    )

    # And the default never offers it either, which is the route that would have marked it silently.
    code, out = run(home, inner, "init")
    check(
        "and the default is the area, not the container it sits in",
        (code, (container / "one" / ".claude" / "exchange.json").is_file()),
        (0, True),
    )
    check("still nothing in the container", (container / ".claude").exists(), False)

with tempfile.TemporaryDirectory() as tmp:
    # A repo directly inside another, with nothing above either (#39). `init_candidates` and the
    # "nothing found" message have to agree on which repo is the ceiling, or the message can name
    # the inner one while the search it is explaining actually started above the outer one.
    base = pathlib.Path(tmp).resolve()
    home = base / "home"
    home.mkdir()
    outer = base / "outer"
    inner = outer / "nested"
    (inner / ".git").mkdir(parents=True)
    (outer / ".git").mkdir()

    code, out = run(home, inner, "init")
    check("nothing to mark, with neither repo offered", code, 1)
    check("names the outer repo, not the inner one", f"above {outer}" in out, True)
    check("not the repo init was run from", f"above {inner}" in out, False)

print("claim")

with tempfile.TemporaryDirectory() as tmp:
    home, area, repo = fixture(tmp)
    run(home, repo, "init")

    code, out = run(
        home, repo, "claim", "--focus", "the hooks manifest", "--path", "a", "--path", "b"
    )
    check("claims as the calling session, by name", (code, "the-caller" in out), (0, True))
    written = read_json_or_empty(area / ".claude" / "exchange" / "sessions" / "real-one.json")
    check(
        "and records what it was told",
        tuple(written.get(k) for k in ("name", "focus", "paths", "git_branch")),
        ("the-caller", "the hooks manifest", ["a", "b"], "main"),
    )

    code, out = run(home, repo, "claim", "--path", "c")
    written = read_json_or_empty(area / ".claude" / "exchange" / "sessions" / "real-one.json")
    check("a second claim adds rather than replacing", written["paths"], ["a", "b", "c"])

    # Break it: the display name must come from the id being claimed as, not from whoever is
    # calling. Borrowing it labels someone else's claim with this session's name, and then shows
    # everybody a stale row under it.
    code, out = run(home, repo, "claim", "--session", "someone-else", "--focus", "other work")
    other_path = area / ".claude" / "exchange" / "sessions" / "someone-else.json"
    other = read_json_or_empty(other_path)
    check(
        "an explicit session id does not borrow the caller's name",
        ("name" in other, other["focus"]),
        (False, "other work"),
    )

    # Every list field, not just paths. These three are accepted, validated and written, so a
    # reader that renders one of them reports a subset of the claim as if it were the claim.
    run(home, repo, "claim", "--repo", "one", "--ticket", "T-1", "--ticket", "T-2")
    code, out = run(home, repo, "show")
    check(
        "show renders every claimed list, not only paths",
        ("repos: one" in out, "tickets: T-1, T-2" in out),
        (True, True),
    )

    # #146: through the command, where the two flags are typed together. Every pairing, because the
    # flag-to-field list in `cmd_claim` is written by hand and nothing else types these flags. Each
    # is put back in two calls, which works under either order, so a regression fails its own check
    # here and not the checks further down that read this claim.
    for clear, flag, label, new, old, restore in (
        ("--clear-repos", "--repo", "repos", "two", "one", ["--repo", "one"]),
        (
            "--clear-tickets",
            "--ticket",
            "tickets",
            "T-9",
            "T-1",
            ["--ticket", "T-1", "--ticket", "T-2"],
        ),
        ("--clear-paths", "--path", "paths", "z", "a", None),
        (
            "--clear-paths",
            "--set-path",
            "paths",
            "y",
            "a",
            ["--path", "a", "--path", "b", "--path", "c"],
        ),
    ):
        run(home, repo, "claim", clear, flag, new)
        code, out = run(home, repo, "show")
        check(
            f"claim {clear} {flag} replaces the list and keeps the new value",
            (f"{label}: {new}" in out, f"{label}: {old}" in out),
            (True, False),
        )
        if restore:
            run(home, repo, "claim", clear)
            run(home, repo, "claim", *restore)
    code, out = run(home, repo, "show")
    check(
        "and the claim is back as it was for the checks below",
        ("repos: one" in out, "tickets: T-1, T-2" in out, "paths: a, b, c" in out),
        (True, True, True),
    )

    # The cap is real and so is what it hides. Counting the remainder is the difference between a
    # short render and a render that looks complete.
    marker = area / ".claude" / "exchange.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"name": "area", "max_hot_paths": 2}))
    code, out = run(home, repo, "show")
    check("a capped list counts what it left out", "paths: a, b, +1 more" in out, True)

    marker.write_text(json.dumps({"name": "area"}))
    code, out = run(home, repo, "show")
    check("show lists both claims", (code, "claims    2" in out), (0, True))
    check(
        "with each session's focus",
        ("the hooks manifest" in out, "other work" in out),
        (True, True),
    )
    check("and marks the one with no live session as stale", "no longer running" in out, True)

    # A running background job holding that claim is not a stopped session. The hook's stale line
    # sends the reader here before deleting files, so marking the job's claim `!` would get a live
    # claim deleted on this command's word.
    job = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    bg_row = pathlib.Path(home) / ".claude" / "sessions" / "bg.json"
    bg_row.write_text(json.dumps({"sessionId": "someone-else", "pid": job.pid, "kind": "bg"}))
    try:
        code, out = run(home, repo, "show")
    finally:
        job.kill()
        job.wait()
        bg_row.unlink()
    check("a live background job's claim is not marked stale", "no longer running" in out, False)

    # #46 on the other side of the comparison it was filed about. The guard was on `handoff post`
    # alone for one commit, which contains nothing: the matcher compares `to.repo` against a claim's
    # `repos`, so an absolute path refused on one route arrives by the other. Three flags, because
    # `--set-path` writes the field `--path` appends to and a guard on two of the three is the same
    # bug one flag over.
    for flag, value in (
        ("--repo", "/etc"),
        ("--repo", "../../../../etc"),
        ("--path", "/etc/shadow"),
        ("--path", "a/../../b"),
        ("--set-path", "/etc"),
    ):
        code, out = run(home, repo, "claim", flag, value)
        check(
            f"claim {flag} {value} is refused, as it is on a handoff",
            (code, "problem:" in out),
            (1, True),
        )
    code, out = run(home, repo, "claim", "--repo", "\t/etc")
    check(
        "and so is one that only renders as an absolute path",
        (code, "cannot hold characters a terminal does not show" in out),
        (1, True),
    )
    # The codepoint, not only the shape it renders as. `/etc` on its own is a string the typist can
    # see nothing wrong with, so a refusal carrying that alone is one they cannot act on.
    check("and the refusal names what to remove", "U+0009" in out, True)
    written = read_json_or_empty(area / ".claude" / "exchange" / "sessions" / "real-one.json")
    check("and none of them reached the record", written["repos"], ["one"])
    code, out = run(home, repo, "claim", "--repo", "two/../two")
    check("a .. in the middle is refused as well as one at the front", code, 1)
    # Not a blanket refusal of anything with dots in it, which is the way a guard like this usually
    # goes wrong: `..` is a whole component or it is nothing.
    code, out = run(home, repo, "claim", "--repo", "a..b")
    check("an ordinary repo whose name merely contains dots still claims", code, 0)

print("another session's claim does not get to drive the reader's terminal")

with tempfile.TemporaryDirectory() as tmp:
    # The claim half of #47. `show` renders five fields off someone else's claim and none of them
    # carries a pattern in the schema - `focus` is described as "in its own words". It rendered all
    # five raw. The hook's presence block reads the same fields through the same functions (#79),
    # so what this protects is a model's context as well as a human's terminal.
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    nasty = "HARMLESS\033[2K\033[1;31mURGENT\007"
    code, out = run(
        home, repo, "claim", "--session", "peer-1", "--focus", nasty, "--ticket", "T\0071"
    )
    peer = area / ".claude" / "exchange" / "sessions" / "peer-1.json"
    stored = read_json_or_empty(peer)
    # Stored verbatim, like a handoff body: the store is not the place to edit someone's prose.
    check("the claim keeps the focus exactly as it was written", stored["focus"], nasty)
    # The echo is a render too, and it was the one the first cut of this block missed while it fixed
    # `show`. With `--session` the record being read back belongs to another session, so these lines
    # carry that session's text, and `--focus` is the flag whose whole job is free text.
    check(
        "and the echo confirming it is inert as well",
        ("\033" in out, "\007" in out, "focus: HARMLESS[2K[1;31mURGENT" in out),
        (False, False, True),
    )
    check("including a list field in that echo", ("T1" in out, "\007" in out), (True, False))

    code, out = run(home, repo, "show")
    check(
        "and show renders it inert",
        ("\033" in out, "\007" in out, "HARMLESS[2K[1;31mURGENT" in out),
        (False, False, True),
    )
    # The name comes out of the registry, which is another session's process rather than this one's.
    stored["name"] = "peer\033[2Kx"
    forge_json(peer, stored)
    code, out = run(home, repo, "show")
    check(
        "a display name another session chose renders inert too",
        ("\033" in out, "peer[2Kx" in out),
        (False, True),
    )
    # And in the echo, which is the other render of the same field. The claim already holds the name
    # by now, so `claim` echoes it back without the registry being involved a second time.
    code, out = run(home, repo, "claim", "--session", "peer-1", "--ticket", "T2")
    check(
        "and in the line the echo leads with",
        ("\033" in out, "claimed as peer[2Kx" in out),
        (False, True),
    )
    # A list field, and not only its first element. Re-read before editing: the `claim` above wrote
    # a ticket and a fresh timestamp, and putting back the dict that was read before it would drop
    # both, leaving a check further down asserting against a record this file had already replaced.
    stored = read_json_or_empty(peer)
    stored["paths"] = ["ok", "two\033[2K"]
    forge_json(peer, stored)
    code, out = run(home, repo, "show")
    check(
        "and so does every element of a list field",
        ("\033" in out, "ok, two[2K" in out),
        (False, True),
    )
    # And that same field through the echo, which is where the guard on the way in stops being the
    # answer: `--path` is held by `store.scope_fault`, but this `paths` was written into the file
    # directly, the way an older record or a hand edit does, and the way step 4's importer will.
    code, out = run(home, repo, "claim", "--session", "peer-1")
    check(
        "a scope the guard never saw is still inert when the echo reads it back",
        ("\033" in out, "paths: ok, two[2K" in out),
        (False, True),
    )

print("doctor")

with tempfile.TemporaryDirectory() as tmp:
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    code, out = run(home, repo, "doctor")
    check("reports the root and the rule that found it", (code, "by marker" in out), (0, True))
    # #38, both halves. A root with no `legacy_ledger` has nothing to import, so step 4 is not
    # applicable and `next` moves past it. Asserting only that half would pass for a build that
    # hardcoded step 4 as never applicable, so the same root is then given a ledger and has to go
    # back to outstanding.
    check(
        "a root that never had a ledger has nothing to import, and says so",
        ("  [-] 4." in out, "not applicable: no `legacy_ledger`" in out),
        (True, True),
    )
    check("and step 4 is not what comes next", "next      step 4" in out, False)
    check("and says how to declare one that was missed", "name it there" in out, True)
    marker = area / ".claude" / "exchange.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    written = read_json_or_empty(marker)
    marker.write_text(json.dumps(dict(written, legacy_ledger={"path": "ledger.md"})))
    code, out = run(home, repo, "doctor")
    check(
        "a ledger named and not there is unknown, not finished",
        ("  [?] 4." in out, "cannot be read: FileNotFoundError" in out),
        (True, True),
    )
    (area / "ledger.md").write_text(LEDGER)
    code, out = run(home, repo, "doctor")
    check(
        "a root that names a ledger has an import outstanding",
        ("  [ ] 4." in out, "next      step 4" in out, "outstanding: 1 problem(s)" in out),
        (True, True, True),
    )
    # A broken marker hands back defaults, and the defaults have no `legacy_ledger`, so reading
    # them as the answer would call this root finished because its marker was unreadable.
    marker.write_text(json.dumps(dict(written, legacy_ledger={})))
    code, out = run(home, repo, "doctor")
    check(
        "an unreadable marker leaves step 4 unknown, not finished",
        ("  [?] 4." in out, "  [-] 4." in out, code),
        (True, False, 1),
    )
    marker.write_text(json.dumps(written))
    code, out = run(home, repo, "doctor")
    # A diagnostic that quietly omits a check reads exactly like one that passed it.
    check("prints the checks it cannot answer rather than skipping them", "[?]" in out, True)
    check("says why each one is unanswerable", "not checkable here" in out, True)
    check("no legacy scripts in this synthetic home", "0 script(s) on disk" in out, True)
    # #49. The host caches an install by this version, so it is the one thing that says which copy
    # is running, and the path says whether that is the cache or a clone.
    version = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())["version"]
    check(
        "names the running version and where it runs from, first",
        out.splitlines()[0],
        f"plugin    {version}, running from {PLUGIN}",
    )

# A manifest missing, unparseable, too deep to parse, with no version, not an object, or with a
# version that is not a string: a broken install rather than a reason to stop, each one a different
# way there, and the whole line asserted so the path it names is checked on this branch too.
for label, manifest, want in (
    ("missing", None, "version unreadable (FileNotFoundError)"),
    ("not JSON", "{", "version unreadable (JSONDecodeError)"),
    ("nested past the parser", "[" * 200000, "version unreadable (RecursionError)"),
    ("with no version", "{}", "version unreadable (KeyError)"),
    ("not an object", "[]", "version unreadable (TypeError)"),
    ("with a null version", '{"version": null}', "version unreadable (TypeError)"),
    ("with an escape in the version", '{"version": "0.0.1\\u001b[2K"}', "0.0.1[2K"),
):
    with tempfile.TemporaryDirectory() as tmp:
        home, area, repo = fixture(tmp)
        run(home, repo, "init")
        bare = pathlib.Path(tmp).resolve() / "bare"
        for part in ("lib", "schemas"):
            shutil.copytree(PLUGIN / part, bare / part)
        if manifest is not None:
            (bare / ".claude-plugin").mkdir()
            (bare / ".claude-plugin" / "plugin.json").write_text(manifest)
        done = subprocess.run(
            [sys.executable, str(bare / "lib" / "cli.py"), "--cwd", str(repo), "doctor"],
            capture_output=True,
            text=True,
            timeout=30,
            env={**os.environ, "HOME": str(home), "CC_EXCHANGE_ROOT": ""},
        )
        first = (done.stdout.splitlines() or [""])[0]
        check(
            f"a manifest {label} is said as such, and doctor carries on",
            (first, "by marker" in done.stdout),
            (f"plugin    {want}, running from {bare}", True),
        )

with tempfile.TemporaryDirectory() as tmp:
    home, area, repo = fixture(tmp)
    # The override is the only way to a root with no marker, since the walk finds a root by finding
    # one. `store.config` hands back the defaults and no problem, which is correct for a renderer
    # and must not be printed as a marker that was read.
    code, out = run(home, repo, "doctor", exchange_root=area)
    check(
        "a root with no marker is reported absent, not valid",
        ("marker    absent" in out, "marker    valid" in out),
        (True, False),
    )
    check("and it agrees with step 5 instead of contradicting it", "[ ] 5." in out, True)
    # Defaults with no problem have no `legacy_ledger` either, so without its own guard step 4
    # would read as not applicable on a root that has declared nothing yet.
    check(
        "and step 4 is unknown there, not not applicable",
        ("  [?] 4." in out, "  [-] 4." in out),
        (True, False),
    )
    check("an unconfigured root is not a fault on its own", code, 0)

with tempfile.TemporaryDirectory() as tmp:
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    LEGACY_COMMAND = 'python3 "$HOME/.claude/hooks/session_exchange_handoffs.py"'
    hooks = home / ".claude" / "hooks"
    (hooks / "session_exchange_handoffs.py").write_text("# legacy\n")
    (hooks / "review-requests-check.sh").write_text("# unrelated\n")
    (home / ".claude" / "settings.json").write_text(
        json.dumps(
            {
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
        )
    )

    code, out = run(home, repo, "doctor")
    check("a wired legacy script is a fault, not a note", code, 1)
    # The wiring is in the user's own settings and `home` is not under `area`, so this is the
    # machine-wide fault rather than this root being rendered twice. Matching on `DOUBLE FIRE:` with
    # the colon rather than bare: the CROSS ROOT message names DOUBLE FIRE to say it is *not* that
    # one, so the bare substring passed against the wrong message for as long as it was written that
    # way, which is a check that had stopped being able to fail.
    check(
        "a machine-wide wiring is called that, and not a doubled fire",
        ("CROSS ROOT" in out, "DOUBLE FIRE:" in out),
        (True, False),
    )
    check(
        "the wiring is marked with the scope it has",
        scope_of(out, "session_exchange_handoffs.py"),
        "machine-wide",
    )
    check("the unrelated hook is left out of it", "review-requests" in out, False)
    check("step 7 is outstanding while it is wired", "next      step 7" in out, True)

    # The same script, wired again in a settings file under the root. Now both faults are live, and
    # each warning has to name only the wiring that is its own - a DOUBLE FIRE naming the user's
    # settings sends the reader hunting through files under the root that never mention it.
    (area / ".claude").mkdir(exist_ok=True)
    (area / ".claude" / "settings.local.json").write_text(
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
    code, out = run(home, repo, "doctor")
    check(
        "both faults are reported, not whichever was found first",
        (code, "DOUBLE FIRE:" in out, "CROSS ROOT" in out),
        (1, True, True),
    )
    # Read off each script's own line rather than from the whole output: two markers present
    # somewhere is what a swap of the two would also look like, and the marker is the only thing
    # here that says which file to go and edit.
    check(
        "and each wiring line carries the scope of its own settings file",
        (scope_of(out, "alpha-session-lane.sh"), scope_of(out, "session_exchange_handoffs.py")),
        ("this root", "machine-wide"),
    )

print("handoff")


def posted_id(text):
    """The id out of `posted <id> to ...`, or a description of why there is not one."""
    lines = [line for line in text.splitlines() if line.startswith("posted ")]
    if len(lines) != 1:
        return f"{len(lines)} posted lines in {text!r}"
    return lines[0].split()[1]


with tempfile.TemporaryDirectory() as tmp:
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    store_dir = area / ".claude" / "exchange" / "handoffs"

    code, out = run(home, repo, "handoff", "post", "--body", "look at the hooks manifest")
    check(
        "post with no addressing refuses and says which flags exist",
        (code, "--repo" in out and "--session" in out),
        (1, True),
    )
    check("and writes nothing", entries_or_none(store_dir), [])

    code, out = run(home, repo, "handoff", "post", "--repo", "one", "--session", "s", "--body", "x")
    check("a scope and a session at once is refused", (code, "not both" in out), (1, True))

    code, out = run(home, repo, "handoff", "post", "--path", "a", "--body", "x")
    check("--path without --repo is refused too", (code, "needs --repo" in out), (1, True))

    # #149: --any is its own addressing, and is refused next to each of the others.
    for other in (["--repo", "one"], ["--session", "s"], ["--path", "a"]):
        code, out = run(home, repo, "handoff", "post", "--any", *other, "--body", "x")
        check(
            f"--any with {other[0]} is refused", (code, "--any is every session" in out), (1, True)
        )
    check("and none of those wrote anything", entries_or_none(store_dir), [])

    code, out = run(home, repo, "handoff", "post", "--repo", "one", "--body", "   ")
    check("an empty body is refused", (code, "says nothing" in out), (1, True))

    # The same refusal, by the other route a body can arrive by. Two different messages for the
    # same mistake would mean a script could not tell "no body" from a second kind of problem by
    # text alone (#48) - asserted as the same message, not just the same exit code.
    code, out = run(home, repo, "handoff", "post", "--repo", "one", "--body", "-", stdin="   \n")
    check(
        "the same refusal, with the empty body on stdin instead",
        (code, "says nothing" in out),
        (1, True),
    )

    code, out = run(
        home,
        repo,
        "handoff",
        "post",
        "--repo",
        "repo",
        "--path",
        "plugin/lib",
        "--body",
        "-",
        stdin="the manifest is wired twice\n\nsee `doctor`\n",
    )
    first = posted_id(out)
    check("a body on stdin is posted", (code, (store_dir / f"{first}.json").is_file()), (0, True))
    written = read_json_or_empty(store_dir / f"{first}.json")
    # `.d`, not the bare id: an id may contain a dot, and a directory named after the bare id would
    # then sit exactly where another id's record goes.
    moves = store_dir / f"{first}.d"
    check(
        "recorded whole, as the caller, with no state in the record and no moves beside it",
        (
            written["from"].get("name"),
            written["to"],
            "status" in written,
            "history" in written,
            moves.exists(),
            str(written["body"]).endswith("see `doctor`"),
        ),
        ("the-caller", {"repo": "repo", "paths": ["plugin/lib"]}, False, False, False, True),
    )

    code, out = run(home, repo, "handoff", "list")
    check(
        "list shows it with its scope and first line",
        (code, first in out, "repo: plugin/lib" in out, "the manifest is wired twice" in out),
        (0, True, True, True),
    )

    code, out = run(home, repo, "handoff", "accept", first, "--note", "taking it")
    check("accept moves it without closing it", (code, "is now accepted" in out), (0, True))
    # Read off the filesystem rather than through `handoffs`, because the point is the layout: one
    # new file under the id, and the record the sender wrote left exactly as it was.
    recorded = [json.loads(p.read_text()) for p in sorted(moves.glob("*.json"))]
    check(
        "by writing one move beside the record rather than into it",
        (
            [e["status"] for e in recorded],
            # `.get` through an index that may not exist. When the rule under test is the one that
            # broke there is no move to index, and an IndexError would report one broken rule as a
            # broken test file and take the rest of this fixture down with it.
            recorded[0].get("by") if recorded else None,
            read_json_or_empty(store_dir / f"{first}.json") == written,
        ),
        (["accepted"], "the-caller", True),
    )

    code, out = run(home, repo, "handoff", "close", first)
    check("close then hides it from the default list", (code, "is now closed" in out), (0, True))
    code, out = run(home, repo, "handoff", "list")
    check("which counts what it is not showing", "1 stored, 0 shown" in out, True)
    code, out = run(home, repo, "handoff", "list", "--all")
    check("--all brings it back", first in out, True)

    # Closing a closed handoff is not absorbed as a no-op: it means a stale render or two sessions
    # answering the same thing, and a second identical move would hide both.
    code, out = run(home, repo, "handoff", "close", first)
    check("closing it again is refused", (code, "already closed" in out), (1, True))
    check("and no third move was written", len(list(moves.glob("*.json"))), 2)

    code, out = run(home, repo, "handoff", "accept", "no-such-id")
    check("an unknown id is named, not swallowed", (code, "no handoff" in out), (1, True))

with tempfile.TemporaryDirectory() as tmp:
    # Two moves made against the same state - what two sessions closing one handoff at the same
    # moment leave behind. Both are kept, because neither write is a rewrite of the other's file,
    # and the contradiction is reported rather than resolved in favour of whichever sorted last.
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    code, out = run(home, repo, "handoff", "post", "--repo", "repo", "--body", "first")
    handoff_id = posted_id(out)
    run(home, repo, "handoff", "close", handoff_id)
    moves = area / ".claude" / "exchange" / "handoffs" / f"{handoff_id}.d"
    forged = {"at": "2026-01-02T03:04:05Z", "status": "accepted", "after": 0}
    # `handoff_id` is whatever `posted_id` found, which is a description rather than an id when the
    # post failed, and writing under that path ends the file on an `OSError` (#107). The checks
    # below then fail on what is missing, which is the point.
    try:
        moves.mkdir(parents=True, exist_ok=True)
        (moves / "0000-forged.json").write_text(json.dumps(forged))
    except OSError:
        pass

    code, out = run(home, repo, "handoff", "list")
    check(
        "two moves at one position are a fault, and the row is still shown",
        (code, "position 0" in out, handoff_id in out),
        (1, True, True),
    )
    code, out = run(home, repo, "handoff", "accept", handoff_id)
    check(
        "and a move is refused rather than filed after a position with no last entry",
        (code, "cannot be worked out" in out),
        (1, True),
    )
    code, out = run(home, repo, "show")
    check("show reports it too, rather than rendering a count over it", code, 1)

    # #52. Until `resolve` there was no verb that answered this and nothing in the docs that said
    # what to do, in a repo whose whole argument is that hand-editing the store is how things go
    # wrong.
    code, out = run(home, repo, "doctor")
    check(
        "doctor calls it frozen and prints the verb that clears it",
        (code, "is frozen at position 0" in out, f"handoff resolve {handoff_id}" in out),
        (1, True, True),
    )

    code, out = run(home, repo, "handoff", "resolve", handoff_id, "--status", "closed")
    check(
        "resolving with no reason given is refused, a judgement being no use without one",
        (code, "--note" in out, len(list(moves.glob("*.json")))),
        (2, True, 2),
    )
    code, out = run(
        home, repo, "handoff", "resolve", handoff_id, "--status", "closed", "--note", "mine stands"
    )
    check(
        "with one, it moves and says plainly that nothing was removed",
        (code, "resolved at position 1" in out, "still on disk" in out),
        (0, True, True),
    )
    declared = read_json_or_empty(next(iter(sorted(moves.glob("0001-*.json"))), moves / "absent"))
    check(
        "the move records who decided and why, which is what those fields are for",
        (declared["status"], declared["by"], declared["note"], declared["after"]),
        ("closed", "the-caller", "mine stands", 1),
    )
    code, out = run(home, repo, "handoff", "accept", handoff_id)
    check("and the everyday verbs work on it again", (code, "is now accepted" in out), (0, True))
    # Still exit 1, for as long as the handoff exists. That is the design and not a leftover: the
    # two moves that disagree are a thing that happened, and `resolve` records a decision on top of
    # them rather than making them go away.
    code, out = run(home, repo, "handoff", "list")
    check(
        "while the tie itself is still reported by every reader",
        (code, "position 0" in out, handoff_id in out),
        (1, True, True),
    )
    code, out = run(
        home, repo, "handoff", "resolve", handoff_id, "--status", "open", "--note", "no"
    )
    check(
        "and resolve refuses a handoff that is no longer frozen",
        (code, "nothing to resolve" in out),
        (1, True),
    )

with tempfile.TemporaryDirectory() as tmp:
    # A record from before #44, with `status` and `history` in it. `additionalProperties` is false,
    # so it is refused by name rather than half-read - the row leaves the list and a problem says
    # which file and which key. The alternative was reading the record and ignoring the two
    # fields, which would silently reopen every handoff that had been closed under the old shape.
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    code, out = run(home, repo, "handoff", "post", "--repo", "repo", "--body", "first")
    handoff_id = posted_id(out)
    path = area / ".claude" / "exchange" / "handoffs" / f"{handoff_id}.json"
    legacy = read_json_or_empty(path)
    legacy["status"] = "closed"
    legacy["history"] = [{"at": legacy["created"], "status": "closed"}]
    forge_json(path, legacy)

    code, out = run(home, repo, "handoff", "list")
    check(
        "a record carrying its own status is refused by name, not read around",
        (code, "unexpected key 'status'" in out, "0 stored" in out),
        (1, True, True),
    )

print("doctor, on the files under the store rather than the records in it")

with tempfile.TemporaryDirectory() as tmp:
    # The negative half first, because every check below this one passes just as well against a
    # doctor that reports unconditionally, and this is the only one that would notice.
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    run(home, repo, "handoff", "post", "--repo", "repo", "--body", "nothing wrong with this")
    code, out = run(home, repo, "doctor")
    check(
        "a store with nothing wrong in it says so, and is not a fault",
        (code, "store     0 fault(s)" in out),
        (0, True),
    )

with tempfile.TemporaryDirectory() as tmp:
    # #51. The same pre-#44 record as above, seen by `doctor` rather than by `list`. `list` says
    # which file and which key, which is all a reader needs to delete a handoff and nothing they
    # need to keep one.
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    code, out = run(home, repo, "handoff", "post", "--repo", "repo", "--body", "posted long ago")
    handoff_id = posted_id(out)
    path = area / ".claude" / "exchange" / "handoffs" / f"{handoff_id}.json"
    legacy_record = read_json_or_empty(path)
    legacy_record["status"] = "closed"
    legacy_record["history"] = [{"at": legacy_record["created"], "status": "closed"}]
    forge_json(path, legacy_record)

    code, out = run(home, repo, "doctor")
    check(
        "a record from before #44 is a fault, named by the file it is in",
        (code, f"{handoff_id}.json" in out),
        (1, True),
    )
    # The pair is the point: the generic refusal is what every other reader shows, and the second
    # line is the only place that says the record can be kept.
    check(
        "reported as that rather than only as an invalid file",
        ("written before #44" in out, "unexpected key 'status'" in out),
        (True, True),
    )
    check("naming both of the keys that date it", "status, history" in out, True)
    check(
        "and the conversion, including where the moves it describes go",
        (f"{handoff_id}.d/" in out, '"after"' in out),
        (True, True),
    )
    # Nothing was rewritten. A diagnostic that fixed it would be option 3 in #51, which was refused:
    # `post` is the only thing here that writes a record, and it writes it once.
    check("and the record is left exactly as it was", read_json_or_empty(path), legacy_record)

with tempfile.TemporaryDirectory() as tmp:
    # #53. A moves directory whose record has gone. `rm handoffs/<id>.json` is the route in, there
    # being no `handoff delete`, and nothing that walks records can see what is left.
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    code, out = run(home, repo, "handoff", "post", "--repo", "repo", "--body", "soon orphaned")
    handoff_id = posted_id(out)
    run(home, repo, "handoff", "close", handoff_id)
    (area / ".claude" / "exchange" / "handoffs" / f"{handoff_id}.json").unlink(missing_ok=True)

    code, out = run(home, repo, "handoff", "list")
    check(
        "the readers that walk records see nothing at all, which is the fault",
        (code, handoff_id in out),
        (0, False),
    )
    code, out = run(home, repo, "doctor")
    check(
        "doctor names the directory and counts what is sitting in it",
        (code, f"{handoff_id}.d" in out, "1 move(s)" in out),
        (1, True, True),
    )
    check(
        "and says the id is spent, which is what it costs",
        "posted under that id again" in out,
        True,
    )

with tempfile.TemporaryDirectory() as tmp:
    # #53's other half. A writer killed between `_staged`'s write and the link leaves one of these
    # behind, and `read_each` filters the name, so the move is lost rather than miscounted - right,
    # and the reason nothing has ever said the file is there. Both directories, because `claims`
    # goes through `_staged` too and a sweep of the handoffs alone would be a fix narrower than the
    # fault.
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    code, out = run(home, repo, "handoff", "post", "--repo", "repo", "--body", "fine")
    handoff_id = posted_id(out)
    check(
        "the post this setup leaves a stray file beside printed an id",
        "posted lines in" not in handoff_id,
        True,
    )
    run(home, repo, "handoff", "accept", handoff_id)
    exchange = area / ".claude" / "exchange"
    # Made here, since a post that printed no id has no directory of that name (#165).
    (exchange / "handoffs" / f"{handoff_id}.d").mkdir(parents=True, exist_ok=True)
    (exchange / "handoffs" / f"{handoff_id}.d" / ".tmp-999-0001-abcdef.json").write_text("{")
    (exchange / "sessions").mkdir(parents=True, exist_ok=True)
    (exchange / "sessions" / ".tmp-999-real-one.json").write_text("{")
    # And the hooks' half of a claim, which is a third directory since #153.
    (exchange / "state").mkdir(parents=True, exist_ok=True)
    (exchange / "state" / ".tmp-999-state-one.json").write_text("{")
    # And the directory above both, which is where the marker is staged. An `init` killed between
    # the write and the link leaves this one, and it was the case the first cut of the sweep missed
    # while its own docstring said "every directory this store writes into".
    (area / ".claude").mkdir(exist_ok=True)
    (area / ".claude" / ".tmp-999-marker-x.json").write_text("{")

    code, out = run(home, repo, "handoff", "list")
    check(
        "neither file is read, so the handoff reads as accepted and nothing is said",
        (code, "accepted" in out, ".tmp-" in out),
        (0, True, False),
    )
    code, out = run(home, repo, "doctor")
    check(
        "doctor names all four: the moves, the claims, their state and the marker's directory",
        (
            code,
            ".tmp-999-0001-abcdef.json" in out,
            ".tmp-999-real-one.json" in out,
            ".tmp-999-state-one.json" in out,
            ".tmp-999-marker-x.json" in out,
        ),
        (1, True, True, True, True),
    )
    check("and says it is safe to delete them", "Safe to delete" in out, True)
    check(
        "the orphan count is not confused by one, there being no orphan here",
        "move(s) with no" in out,
        False,
    )

with tempfile.TemporaryDirectory() as tmp:
    # #153's one leftover race: a Stop hook that read the claim just before SessionEnd removed it
    # writes the state back afterwards. Nothing reads it, so doctor is the only place it shows.
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    exchange = area / ".claude" / "exchange"
    (exchange / "state").mkdir(parents=True, exist_ok=True)
    (exchange / "sessions").mkdir(parents=True, exist_ok=True)
    for sid in ("ghost", "alive"):
        (exchange / "state" / f"{sid}.json").write_text(
            json.dumps({"session_id": sid, "cwd": str(repo), "updated_at": "2026-12-13T00:00:00Z"})
        )
    (exchange / "sessions" / "alive.json").write_text(
        json.dumps({"session_id": "alive", "cwd": str(repo), "updated_at": "2026-12-13T00:00:00Z"})
    )
    code, out = run(home, repo, "doctor")
    check(
        "doctor names a state file with no claim, and not one that has its claim",
        (code, "state/ghost.json has no claim" in out, "alive.json has no claim" in out),
        (1, True, False),
    )
    code, out = run(home, repo, "show")
    check("and show does not render it as a session", "ghost" in out, False)


print("a --repo no session would be placed in says so when posted (#129)")

with tempfile.TemporaryDirectory() as tmp:
    # A session that never claimed anything is matched by the repo `hook.where` places it in, so a
    # scope it would not be placed in reaches nobody but a session that claims it by hand. Both
    # halves are checked: a note that also fires on a real repo says nothing.
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    (repo / "sub").mkdir()
    (area / "plain").mkdir()
    # A linked worktree of `repo`: `hook.checkout` places its sessions in the main checkout.
    (repo / ".git" / "worktrees" / "wt").mkdir(parents=True)
    (area / "wt").mkdir()
    (area / "wt" / ".git").write_text(f"gitdir: {repo}/.git/worktrees/wt\n")
    # A repo outside the root, reached through a symlink under it.
    outside = pathlib.Path(tmp) / "outside"
    (outside / ".git").mkdir(parents=True)
    (area / "ext").symlink_to(outside)

    def post(scope):
        return run(home, repo, "handoff", "post", "--repo", scope, "--body", "hi")

    code, out = post("repo")
    check("a real repo gets no note", (code, "note:" in out), (0, False))
    cases = [
        ("repo/sub", "a session started in repo/sub is placed in repo,"),
        ("plain", "a session started in plain is placed in no repo here,"),
        ("wt", "a session started in wt is placed in repo,"),
        ("ext", "a session started in ext is placed in no repo here,"),
        ("missing", "there is no folder missing under this root"),
    ]
    for scope, said in cases:
        code, out = post(scope)
        check(
            f"--repo {scope} is posted with the note",
            (code, "posted" in out, said in out),
            (0, True, True),
        )

with tempfile.TemporaryDirectory() as tmp:
    # The layout #129 was found in: the root is itself one repo and the work areas are folders.
    # A top-level folder there is a scope of its own, so it gets no note; one level down is not.
    home, area, repo = fixture(tmp)
    (area / ".git").mkdir()
    (area / "area-a" / "sub").mkdir(parents=True)
    (area / ".claude").mkdir(exist_ok=True)

    def post_here(scope):
        return run(
            home,
            area / "area-a",
            "handoff",
            "post",
            "--repo",
            scope,
            "--body",
            "hi",
            exchange_root=area,
        )

    code, out = post_here("area-a")
    check(
        "a top-level folder of a root that is one repo gets no note",
        (code, "note:" in out),
        (0, False),
    )
    code, out = post_here("area-a/sub")
    check(
        "a folder below that names both scopes its sessions are placed in",
        (code, "a session started in area-a/sub is placed in . and area-a," in out),
        (0, True),
    )

print("a handoff addressed to a session nobody is running says so while it can")

with tempfile.TemporaryDirectory() as tmp:
    # #45 decided that addressing is a hint rather than access control, so the mistyped id is the
    # only real failure left in it, and a note at post time is the whole fix. Both halves are
    # checked here: the note when nothing holds the id, and no note when something does - a warning
    # that fires either way says nothing, and that is the easier of the two to ship by accident.
    home, area, repo = fixture(tmp)
    run(home, repo, "init")

    code, out = run(home, repo, "handoff", "post", "--session", "no-such-session", "--body", "hi")
    check(
        "an unheld id is a note, not a refusal, and the handoff is posted",
        (code, "no-such-session is no id or name of any session" in out, "posted" in out),
        (0, True, True),
    )
    check(
        "and the note says any session can move it, since that is what was decided",
        "any session can" in out,
        True,
    )

    # The fixture registers this test process as `real-one`, live, with no claim under this root:
    # a session elsewhere on the machine, which never reads this root's handoffs.
    code, out = run(home, repo, "handoff", "post", "--session", "real-one", "--body", "hi")
    check(
        "a live id with no claim here says it does not read this root",
        (code, "real-one is a live session with no claim under this root" in out),
        (0, True),
    )

    # And with a claim here it is a session on this root that is running, which gets no note at
    # all, or the warning means nothing.
    claimed = area / ".claude" / "exchange" / "sessions"
    claimed.mkdir(parents=True, exist_ok=True)
    (claimed / "real-one.json").write_text(
        json.dumps(
            {"session_id": "real-one", "cwd": str(repo), "updated_at": "2026-01-01T00:00:00Z"}
        )
    )
    code, out = run(home, repo, "handoff", "post", "--session", "real-one", "--body", "hi")
    check("a live id with a claim here gets no note", (code, "note:" in out), (0, False))

print("a session name given to --session is addressed to that session's id (#126)")

with tempfile.TemporaryDirectory() as tmp:
    # The name is what `show` prints first, so it is what gets typed. Before #126 it was stored as
    # the id, matched nobody, and the only signal was the unheld-id note, which reads as "that
    # session is not running". So each record is read back, not only the output: a note that says
    # the right thing over a record still holding the name is the bug with a better message.
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    stored = area / ".claude" / "exchange" / "handoffs"
    claimed = area / ".claude" / "exchange" / "sessions"
    claimed.mkdir(parents=True, exist_ok=True)

    def claim(session_id, name, cwd):
        record = {"session_id": session_id, "cwd": str(cwd), "updated_at": "2026-01-01T00:00:00Z"}
        (claimed / f"{session_id}.json").write_text(json.dumps({**record, "name": name}))

    def post(*scope):
        before = set(stored.glob("*.json")) if stored.is_dir() else set()
        code, out = run(home, repo, "handoff", "post", *scope, "--body", "hi")
        new = [json.loads(p.read_text())["to"] for p in set(stored.glob("*.json")) - before]
        return code, out, new

    claim("alpha", "beta", repo)
    claim("beta", "gamma", repo)
    claim("t-1", "twin", repo)
    claim("t-2", "twin", area)

    code, out, new = post("--session", "gamma")
    check(
        "a claim's name here resolves to its id, says so, and says that session is not running",
        (
            code,
            "addressed to its id beta" in out,
            "no live session is registered as beta" in out,
            new,
        ),
        (0, True, True, [{"session_id": "beta"}]),
    )

    code, out, new = post("--session", "beta")
    check(
        "an id is taken as an id first, and the claim it also names is pointed out",
        (code, "is a session name" in out, "beta is also the name of alpha" in out, new),
        (0, False, True, [{"session_id": "beta"}]),
    )

    # `the-caller` is the registry's name for the live `real-one`, but no claim here carries it.
    # The registry is machine-wide, so resolving against it can reach a session under another root.
    code, out, new = post("--session", "the-caller")
    check(
        "a name only the registry knows is not resolved, and the note says nothing here has it",
        (code, "the-caller is no id or name of any session under this root" in out, new),
        (0, True, [{"session_id": "the-caller"}]),
    )

    code, out, new = post("--session", "twin")
    check(
        "a name two claims share is refused with each id and cwd, and nothing is posted",
        (code, f"t-1 in {repo} (not running); t-2 in {area} (not running)" in out, new),
        (1, True, []),
    )

    # A live session takes its name over the claim a session of that name left behind. `real-one`
    # is live in the fixture's registry.
    claim("real-one", "fixer", repo)
    claim("gone", "fixer", repo)
    code, out, new = post("--session", "fixer")
    check(
        "among claims of one name, the single live one is meant, with no unheld note",
        (code, "addressed to its id real-one" in out, "no live session" in out, new),
        (0, True, False, [{"session_id": "real-one"}]),
    )

    # A second live `fixer`: now the live ones are the choice, and the ended one is not offered.
    sessions = pathlib.Path(home) / ".claude" / "sessions"
    twin = {"pid": os.getppid(), "sessionId": "also-live", "name": "x", "status": "idle"}
    (sessions / f"{os.getppid()}.json").write_text(json.dumps(twin))
    claim("also-live", "fixer", area)
    code, out, new = post("--session", "fixer")
    check(
        "two live claims of one name are refused, listing only the live ones",
        (code, f"also-live in {area}; real-one in {repo}" in out, "gone" in out, new),
        (1, True, False, []),
    )
    (sessions / f"{os.getppid()}.json").unlink()

    # Compared as `show` prints it. The name is free text from another process, and the stripped
    # form is the only one anybody can type.
    claim("bidi", "\u202eworker", repo)
    code, out, new = post("--session", "worker")
    check(
        "a name is matched in the form show prints, without characters the stripper removes",
        (code, new),
        (0, [{"session_id": "bidi"}]),
    )

    # A claim file that cannot be read may be the session the name meant, so the lookup says it
    # did not search it rather than reading as complete.
    (claimed / "broken.json").write_text("{")
    code, out, new = post("--session", "nobody")
    check(
        "an unreadable claim is said to be unsearched",
        (code, "1 claim file(s) here could not be read" in out, new),
        (0, True, [{"session_id": "nobody"}]),
    )
    code, out, new = post("--session", "gamma")
    check(
        "and a name is not resolved past it, since it could be a second session of that name",
        (code, "could not be read, so gamma may name more than one session" in out, new),
        (1, True, []),
    )

print("a handoff to every session under the root (#149)")

with tempfile.TemporaryDirectory() as tmp:
    # Stored as the root's own scope, so each record is read back as well as the output. With
    # nobody else here the post says so, that being the last moment the sender is looking.
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    stored = area / ".claude" / "exchange" / "handoffs"
    claimed = area / ".claude" / "exchange" / "sessions"
    claimed.mkdir(parents=True, exist_ok=True)

    code, out = run(home, repo, "handoff", "post", "--any", "--body", "a second pair of eyes")
    first = posted_id(out)
    check(
        "--any posts to the root's own scope and says who that is",
        (code, read_json_or_empty(stored / f"{first}.json").get("to"), "to any session" in out),
        (0, {"repo": "."}, True),
    )
    check(
        "with no other session here it says nobody has been shown it",
        ("no other session is running under this root" in out, "exchange claim --repo" in out),
        (True, False),
    )
    code, out = run(home, repo, "handoff", "list")
    check("the list says who it is for", "    to any session, from the-caller" in out, True)

    # The poster's own claim is not somebody else, and every real session has one. Without it in
    # the fixture, counting the poster as company would pass every check here.
    (claimed / "real-one.json").write_text(
        json.dumps(
            {"session_id": "real-one", "cwd": str(repo), "updated_at": "2026-01-01T00:00:00Z"}
        )
    )
    code, out = run(home, repo, "handoff", "post", "--any", "--body", "with a claim of my own")
    check("the poster's own claim is not another session", "no other session" in out, True)

    # A background job is running and holds a claim, and is still not a session that reads what a
    # hook injects.
    (claimed / "job-1.json").write_text(
        json.dumps({"session_id": "job-1", "cwd": str(repo), "updated_at": "2026-01-01T00:00:00Z"})
    )
    (home / ".claude" / "sessions" / "job-1.json").write_text(
        json.dumps({"pid": os.getppid(), "sessionId": "job-1", "kind": "bg", "cwd": str(repo)})
    )
    code, out = run(home, repo, "handoff", "post", "--any", "--body", "beside a job")
    check("a background job is not another session", "no other session" in out, True)

    # A claim that will not read may be a live session's, so nothing is said about who is here.
    (claimed / "broken.json").write_text("{")
    code, out = run(home, repo, "handoff", "post", "--any", "--body", "past a broken claim")
    check("an unreadable claim is not read as nobody", "no other session" in out, False)
    (claimed / "broken.json").unlink()

    # A session that ended still has a claim file. Only a live one has been shown anything.
    record = {"cwd": str(repo), "updated_at": "2026-01-01T00:00:00Z"}
    (claimed / "gone.json").write_text(json.dumps({**record, "session_id": "gone"}))
    code, out = run(home, repo, "handoff", "post", "--any", "--body", "again")
    check("a claim left by a session that ended is nobody here", "no other session" in out, True)

    (claimed / "peer-live.json").write_text(json.dumps({**record, "session_id": "peer-live"}))
    (home / ".claude" / "sessions" / f"{os.getppid()}.json").write_text(
        json.dumps({"pid": os.getppid(), "sessionId": "peer-live", "cwd": str(repo)})
    )
    code, out = run(home, repo, "handoff", "post", "--any", "--body", "and again")
    check("with another session running there is no note", (code, "note:" in out), (0, False))

    # An empty value next to --any is a variable that was not set, not a reason to tell everyone.
    code, out = run(home, repo, "handoff", "post", "--any", "--session", "", "--body", "x")
    check("--any with an empty --session is refused", (code, "--any is every" in out), (1, True))

    # With paths the root is a place, as it was before, and says what it always said about that.
    code, out = run(home, repo, "handoff", "post", "--repo", ".", "--path", "docs", "--body", "x")
    check(
        "--repo . with a path is a scope, not every session",
        (code, "to any session" in out, "exchange claim --repo ." in out),
        (0, False, True),
    )

    # `--repo .` is the same address typed the long way, and gets the same reply.
    code, out = run(home, repo, "handoff", "post", "--repo", ".", "--body", "the long way")
    check(
        "--repo . is the same address",
        (code, "to any session" in out, "exchange claim --repo" in out),
        (0, True, False),
    )

print("handoff show prints one handoff whole, with its moves (#130)")

with tempfile.TemporaryDirectory() as tmp:
    # The list caps a body to one line; this is the command that does not, so the checks are on
    # what the list would have cut: a second line, and text past the cap.
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    tail = "x" * 400 + "END"
    body = f"first line\n\nsecond \033[2Kline\n\tindented\n{tail}"
    code, out = run(home, repo, "handoff", "post", "--repo", "repo", "--body", body)
    hid = out.split()[1]

    code, out = run(home, repo, "handoff", "show", hid)
    check(
        "every line of the body, uncut, with the status and sender",
        (
            code,
            f"{hid}  open" in out,
            "from the-caller" in out,
            "  first line\n\n  second [2Kline" in out,
            f"  {tail}" in out,
        ),
        (0, True, True, True, True),
    )
    check("a tab keeps its indent as spaces rather than vanishing", "\n      indented" in out, True)
    check("and the body goes through the same stripping as the list", "\033" in out, False)
    check("an empty body line prints no trailing spaces", "\n  \n" in out, False)

    # The mover's name is the registry's free text, so it gets an escape too.
    own = next((pathlib.Path(home) / ".claude" / "sessions").glob("*.json"))
    own.write_text(own.read_text().replace("the-caller", "the-\\u001b[2Kcaller"))
    run(home, repo, "handoff", "accept", hid, "--note", "on \033[2Kit")
    code, out = run(home, repo, "handoff", "show", hid)
    check(
        "a move is listed with its status, who made it, and its note, stripped",
        (code, f"{hid}  accepted" in out, "accepted by the-[2Kcaller: on [2Kit" in out),
        (0, True, True),
    )

    stored = area / ".claude" / "exchange" / "handoffs"
    copy = "20990101T000000Z-aaaaaa"
    forge_json(stored / f"{copy}.json", read_json_or_empty(stored / f"{hid}.json"))
    code, out = run(home, repo, "handoff", "show", copy)
    check(
        "a file named for one id and holding another is a problem, as list says it",
        (code, f"{copy}.json holds the id {hid}" in out),
        (1, True),
    )
    (stored / f"{copy}.json").unlink(missing_ok=True)

    moves = stored / f"{hid}.d"
    moves.mkdir(parents=True, exist_ok=True)
    (moves / "0099-broken.json").write_text("{")
    code, out = run(home, repo, "handoff", "show", hid)
    check(
        "a move that cannot be read is still shown as a problem, with a non-zero exit",
        (code, "0099-broken.json could not be read" in out),
        (1, True),
    )

    code, out = run(home, repo, "handoff", "show", "20990101T000000Z-000000")
    check("an id nothing posted is a problem", (code, "no handoff with id" in out), (1, True))
    code, out = run(home, repo, "handoff", "show", "../escape")
    check(
        "a value that cannot be an id is refused",
        (code, "cannot be a handoff id" in out),
        (1, True),
    )

print("another session's text does not get to drive the reader's terminal")

with tempfile.TemporaryDirectory() as tmp:
    # End to end, and the reason it is here as well as in `test_handoffs.py`: the rule lives in
    # `handoffs` so the sweep can reach it, and nothing stops a later edit inlining the rendering
    # back into `cli`, where it would be correct on the day and unswept afterwards. This check is
    # what would notice. `cli` is in DECLINED on the argument that its output is wrong in front of
    # the person who typed the command, and that argument is exactly what fails here: an erase-line
    # escape makes the output look right to the only witness.
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    nasty = "HARMLESS\033[2K\033[1;31mURGENT\007"
    code, out = run(home, repo, "handoff", "post", "--repo", "repo", "--body", nasty)
    handoff_id = posted_id(out)

    stored = read_json_or_empty(area / ".claude" / "exchange" / "handoffs" / f"{handoff_id}.json")
    # Stored verbatim. The store is not the place to edit someone's prose, and a body that came back
    # altered would be a worse bug than the one being fixed: the record is the evidence.
    check("the record keeps the body exactly as it was posted", stored["body"], nasty)

    code, out = run(home, repo, "handoff", "list")
    check(
        "and the rendered line carries no escape at all",
        (code, "\033" in out, "\007" in out, "HARMLESS[2K[1;31mURGENT" in out),
        (0, False, False, True),
    )
    # Not just the body. Three fields on that block come from the sender. `to` used to be reachable
    # with an escape in it and is not any more: `scope_fault` refuses a scope whose printable form
    # differs from the value, because a stored scope that renders as something else is both a
    # misleading line and two things the matcher cannot tell apart. So the CLI path is a refusal
    # now.
    code, out = run(home, repo, "handoff", "post", "--repo", "r\033[2Kp", "--body", "scope")
    check(
        "a repo with an escape in it is refused rather than posted",
        (code, "\033" in out, "cannot hold characters a terminal does not show" in out),
        (1, False, True),
    )
    check("and that refusal names the codepoint rather than only the shape", "U+001B" in out, True)

    # And the rendering still strips, which is the half that refusal does not cover. Written
    # straight to disk here, because that is the case that remains: a record an importer wrote, or
    # one that predates the guard, or anything else that is not this CLI. Without this the
    # `describe` stripping would have no end-to-end check left at all, since the only caller that
    # could produce the input now refuses to - which is how a guard added upstream quietly retires
    # the one downstream.
    aged = dict(stored, id="20260101T000000Z-aaaaaa", to={"repo": "r\033[2Kp"})
    forge_json(area / ".claude" / "exchange" / "handoffs" / f"{aged['id']}.json", aged)
    code, out = run(home, repo, "handoff", "list")
    check(
        "a record written by something other than this CLI still renders inert",
        (code, "\033" in out, "to r[2Kp" in out),
        (0, False, True),
    )

print("the caps in the marker are caps the list actually applies")

with tempfile.TemporaryDirectory() as tmp:
    # #61. `max_handoffs_listed` was in the schema, had a default, and was asserted to have one by a
    # check on the schema. No code read it. A setting nothing reads is worse than no setting: it is
    # raised, believed, and the rest of the list is still missing.
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    marker = area / ".claude" / "exchange.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"name": "area", "max_handoffs_listed": 2}))
    for n in range(4):
        run(home, repo, "handoff", "post", "--repo", "repo", "--body", f"body {n}")

    code, out = run(home, repo, "handoff", "list")
    check(
        "the list stops where the marker says, not where the default does",
        (code, "4 stored, 2 shown" in out),
        (0, True),
    )
    check(
        "and what it left out is counted, naming the lever and the file it is in",
        ("+2 older not shown" in out, "max_handoffs_listed" in out, str(marker) in out),
        (True, True, True),
    )
    # Which end the cap takes, which is the half a count does not tell you. Written by hand with
    # three distinct `created` values, and not by posting three times: the stamps are seconds, so
    # three posts in one second are one timestamp and a random suffix, and a check over those would
    # be asserting the ordering of `secrets.token_hex`. Seconds is also the real resolution of this
    # ordering, which is worth having in a test rather than only in a comment.
    handoffs_dir = area / ".claude" / "exchange" / "handoffs"
    for created, mark in (("2026-01-01T00:00:00Z", "oldest"), ("2026-06-01T00:00:00Z", "middle")):
        handoff_id = created.replace("-", "").replace(":", "") + "-aaaaaa"
        handoffs_dir.joinpath(f"{handoff_id}.json").write_text(
            json.dumps(
                {
                    "id": handoff_id,
                    "from": {"cwd": "/tmp"},
                    "to": {"repo": "repo"},
                    "created": created,
                    "body": f"the {mark} one",
                }
            )
        )
    code, out = run(home, repo, "handoff", "list")
    check(
        "the cap keeps the newest, those being the ones nobody has read yet",
        (code, "6 stored, 2 shown" in out, "the oldest one" in out, "the middle one" in out),
        (0, True, False, False),
    )

    # The width half, which is the same question asked about one row rather than about the list:
    # what does the reader see when something was left out. A body has `minLength` and no
    # `maxLength`, and one line is no bound at all - the row that went into every session at 23 KB
    # was a single line.
    marker.write_text(json.dumps({"name": "area", "max_focus_chars": 20}))
    run(home, repo, "handoff", "post", "--repo", "repo", "--body", "x" * 400)
    code, out = run(home, repo, "handoff", "list")
    check(
        "a body wider than the cap is cut, with the rest counted rather than dropped",
        (code, "x" * 20 + " +380 more chars" in out, "x" * 21 in out),
        (0, True, False),
    )

    # And the marker the caps come from being unreadable is not a reason to refuse a post. The exit
    # code says something is wrong, as it does everywhere a problem line is printed, so the line has
    # to say the write happened: a caller reading the non-zero as "it did not post" retries, the id
    # is random, and the root ends up with two handoffs for one intent.
    before = len(list(handoffs_dir.glob("*.json")))
    marker.write_text("{not json")
    code, out = run(home, repo, "handoff", "post", "--repo", "repo", "--body", "posted anyway")
    check(
        "an unreadable marker does not cost the post, and the problem line says so",
        (code, len(list(handoffs_dir.glob("*.json"))) - before, "the handoff is written" in out),
        (1, 1, True),
    )

print("migrate --step 4: a dry run first, nothing written on a problem, and a second run idle")

with tempfile.TemporaryDirectory() as tmp:
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    code, out = run(home, repo, "migrate", "--step", "4")
    check(
        "a root with no ledger has nothing to import, and that is not a failure",
        (code, "not applicable" in out),
        (0, True),
    )
    marker = area / ".claude" / "exchange.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    written = read_json_or_empty(marker)
    (area / "ledger.md").write_text(LEDGER)
    marker.write_text(json.dumps(dict(written, legacy_ledger={"path": "ledger.md"})))
    stored = area / ".claude" / "exchange" / "handoffs"

    def count():
        return len(list(stored.glob("*.json"))) if stored.is_dir() else 0

    code, out = run(home, repo, "migrate", "--step", "4", "--apply")
    check(
        "an unrouted recipient refuses --apply and writes nothing",
        (code, "no route for Lane B" in out, count()),
        (1, True, 0),
    )
    code, out = run(home, repo, "migrate", "--step", "4")
    check("and a dry run of a plan with problems exits 1 too", (code, count()), (1, 0))
    block = {"path": "ledger.md", "routes": {"Lane B": {"repo": "repo"}}}
    marker.write_text(json.dumps(dict(written, legacy_ledger=block)))
    code, out = run(home, repo, "migrate", "--step", "4")
    check(
        "a dry run prints the counts and writes nothing",
        (code, "1 to create" in out, "1 closed and skipped" in out, "dry run" in out, count()),
        (0, True, True, True, 0),
    )
    code, out = run(home, repo, "doctor")
    check(
        "a clean plan not yet applied is still outstanding in doctor",
        ("  [ ] 4." in out, "outstanding: 1 write(s) waiting" in out),
        (True, True),
    )
    code, out = run(home, repo, "migrate", "--step", "4", "--apply")
    check("--apply posts it", (code, "posted" in out, count()), (0, True, 1))
    code, out = run(home, repo, "migrate", "--step", "4", "--apply")
    check(
        "and a second --apply changes nothing",
        (code, "0 to create, 0 to close, 1 unchanged" in out, "posted" in out, count()),
        (0, True, False, 1),
    )
    code, out = run(home, repo, "doctor")
    check(
        "and doctor then calls step 4 done",
        ("  [x] 4." in out, "next      step 4" in out),
        (True, False),
    )
    (area / "ledger.md").write_text(LEDGER.split("**[Lane A \u2192 Lane B]** 2026-01-02")[0])
    code, out = run(home, repo, "doctor")
    check(
        "an imported row left open after its entry is gone is outstanding, not done",
        ("  [ ] 4." in out, "1 imported handoff(s) open with no entry left" in out),
        (True, True),
    )
    code, out = run(home, repo, "migrate", "--step", "7")
    check(
        "step 7 with no legacy half has nothing to do, and says so",
        (code, "nothing   to do here" in out),
        (0, True),
    )
    # `handoff` has no default verb: guessing between posting and listing would make a typo do
    # something. Argparse's own exit 2, the only thing exit 2 means now.
    code, out = run(home, repo, "handoff")
    check(
        "handoff with no verb is a usage error naming the verbs",
        (code, "post" in out, "not built yet" in out),
        (2, True, False),
    )

print("migrate --step 7: this root's wiring removed, the machine-wide half left and named")

with tempfile.TemporaryDirectory() as tmp:
    home, area, repo = fixture(tmp)
    hooks = home / ".claude" / "hooks"
    for name in ("alpha-session-lane.sh", "session_exchange_handoffs.py"):
        (hooks / name).write_text("# legacy\n")

    def wiring(script):
        command = f'bash "$HOME/.claude/hooks/{script}"'
        return {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": command}]}]}}

    (home / ".claude" / "settings.json").write_text(
        json.dumps(wiring("session_exchange_handoffs.py"))
    )
    local = area / ".claude" / "settings.local.json"
    local.parent.mkdir()
    local.write_text(json.dumps(wiring("alpha-session-lane.sh")))
    code, out = run(home, repo, "migrate", "--step", "7", "--apply", exchange_root=area)
    check(
        "an unmarked root is refused, as step 5 not done, and nothing is touched",
        (code, "step 5 is not done" in out, "alpha-session-lane.sh" in local.read_text()),
        (1, True, True),
    )
    run(home, repo, "init")
    marker = area / ".claude" / "exchange.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    written = read_json_or_empty(marker)
    marker.write_text(json.dumps(dict(written, legacy_ledger={"path": "gone.md"})))
    code, out = run(home, repo, "migrate", "--step", "7", "--apply")
    # Unwiring the ledger's hooks before its handoffs are in the store loses the only thing that
    # was surfacing them.
    check(
        "a root whose step 4 is not done is refused too",
        (code, "step 4 is not done" in out, (hooks / "alpha-session-lane.sh").is_file()),
        (1, True, True),
    )
    code, out = run(home, repo, "migrate", "--step", "7")
    check("and its dry run exits 1 as well", (code, "dry run" in out), (1, True))
    marker.write_text(json.dumps(written))
    code, out = run(home, repo, "migrate", "--step", "7")
    check(
        "a dry run names what it would remove, keep and leave, and writes nothing",
        (
            code,
            "unwire    alpha-session-lane.sh" in out,
            "machine   session_exchange_handoffs.py" in out,
            "keep      session_exchange_handoffs.py" in out,
            "alpha-session-lane.sh" in local.read_text(),
        ),
        (0, True, True, True, True),
    )
    code, out = run(home, repo, "migrate", "--step", "7", "--apply")
    check(
        "--apply unwires this root and retires the script it freed",
        (code, read_json_or_empty(local), (hooks / "alpha-session-lane.sh").exists()),
        (0, {}, False),
    )
    code, out = run(home, repo, "doctor")
    check(
        "doctor then has no doubled fire, still the machine-wide one, and step 7 outstanding",
        ("DOUBLE FIRE:" in out, "CROSS ROOT" in out, "next      step 7" in out),
        (False, True, True),
    )
    code, out = run(home, repo, "migrate", "--step", "7")
    check(
        "with only the machine-wide half left, it says that half is the rest of the step",
        (code, "machine-wide wiring above is the rest of step 7" in out),
        (0, True),
    )
    (home / ".claude" / "settings.json").write_text("{}")
    code, out = run(home, repo, "migrate", "--step", "7", "--apply")
    code, out = run(home, repo, "doctor")
    check(
        "and once the user's own settings are clean, a second run finishes it",
        ("  [x] 7." in out, list(hooks.glob("*.py")), "CROSS ROOT" in out),
        (True, [], False),
    )

print("a claim from inside a background job (#68)")
with tempfile.TemporaryDirectory() as tmp:
    home, area, repo = fixture(tmp)
    (area / ".claude").mkdir()
    (area / ".claude" / "exchange.json").write_text(json.dumps({"name": "area"}))
    code, out = run(home, repo, "claim", "--focus", "what the person said")
    check("a claim from the session itself, before any job exists, succeeds", code, 0)
    # This process becomes the job, and the one above it the session that spawned it: the chain a
    # subagent's shell has. `claim` would resolve to the session and replace its focus.
    sessions = home / ".claude" / "sessions"
    (sessions / f"{os.getpid()}.json").write_text(
        json.dumps({"pid": os.getpid(), "sessionId": "the-job", "name": "the-caller", "kind": "bg"})
    )
    (sessions / f"{os.getppid()}.json").write_text(
        json.dumps({"pid": os.getppid(), "sessionId": "real-one", "name": "pane-\033x"})
    )
    code, out = run(home, repo, "claim", "--focus", "what the job said")
    check(
        "is refused, naming the session it would have claimed as, stripped, and its id",
        (code, "the session that started it (pane-x)" in out, "--session real-one" in out),
        (1, True, True),
    )
    code, out = run(home, repo, "show")
    check(
        "and that session's focus is what the person said",
        ("what the person said" in out, "what the job said" in out),
        (True, False),
    )
    code, out = run(home, repo, "claim", "--session", "real-one", "--focus", "on purpose")
    check(
        "--session still claims as it, on purpose",
        (code, "on purpose" in run(home, repo, "show")[1]),
        (0, True),
    )
    (sessions / f"{os.getppid()}.json").write_text(
        json.dumps({"pid": os.getppid(), "sessionId": "real-one", "name": ""})
    )
    code, out = run(home, repo, "claim", "--focus", "again")
    check(
        "a session with no name is named by its id",
        (code, "the session that started it (real-one)" in out),
        (1, True),
    )
    (sessions / f"{os.getppid()}.json").unlink()
    code, out = run(home, repo, "claim", "--focus", "again")
    check(
        "a job with no session above it says so rather than naming one",
        (code, "no session above it is in the registry" in out, "started it" in out),
        (1, True, False),
    )

print("the marker's name does not get to drive the reader's terminal either")

with tempfile.TemporaryDirectory() as tmp:
    # #64. The name is hand-typed into a file outside the plugin, and `show` and `init` printed it
    # raw while the hook's presence heading stripped the same value.
    home, area, repo = fixture(tmp)
    run(home, repo, "init")
    (area / ".claude").mkdir(exist_ok=True)
    (area / ".claude" / "exchange.json").write_text(json.dumps({"name": "are\033[2K\007a"}))
    _, shown = run(home, repo, "show")
    _, again = run(home, repo, "init")
    check(
        "show and init both print it with the escape and the bell gone",
        ("name      are[2Ka" in shown, "  name: are[2Ka" in again, "\033" in shown + again),
        (True, True, False),
    )

print()
if failures:
    print(f"{len(failures)} failure(s): {', '.join(failures)}")
    raise SystemExit(1)
print("all checks passed")
