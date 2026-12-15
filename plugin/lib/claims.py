"""A session's stated intent: seed it, update it, clear it.

Claims exist because the native registry cannot answer the question that matters. The registry
knows a session is alive and whether it is mid-turn; `status: idle` there means "not currently in a
turn", not "finished". So presence rendered from the registry alone can say who is running and
never what they are doing, and "set your row to idle when you are done" stops depending on a
session remembering to.

Claims inform and never block. Every collision on record was someone not reading, and a lock on a
path would be a new failure mode bought with no measured benefit.

A claim is two files with one writer each (#153). `sessions/<id>.json` is what the session said,
and after it is created only `exchange claim` writes it. `state/<id>.json` is what the session's
hooks learned - where it is, its branch, its name, which handoffs it was shown - and only those
hooks write it, SessionStart and Stop, which never run at once. As one file, every hook write was
a read and a whole rewrite, so an `exchange claim` landing in between was lost, or the hook's own
seen list was, and a SessionEnd removal could be written back. Readers get the two put together by
`merged`, and nothing outside this module needs to know there are two.
"""

from __future__ import annotations

import pathlib

import store
import validate

SCHEMA = validate.load("claim")
STATE_SCHEMA = validate.load("state")

LIST_FIELDS = ("repos", "paths", "tickets")

# What a reader takes from the state file over the claim's copy. `handoffs_seen` too, though a claim
# only carries one if a plugin from before the split wrote it.
STATE_FIELDS = ("cwd", "git_branch", "name", "handoffs_seen")


def path(root, session_id):
    return store.sessions_dir(root) / f"{session_id}.json"


def state_path(root, session_id):
    return store.state_dir(root) / f"{session_id}.json"


def merged(claim, state):
    """The claim as a reader sees it: the session's own words, with the hooks' facts over them.

    A missing `git_branch` or `handoffs_seen` in the state file is an answer, not a gap: the
    session is detached now, or has not been shown anything yet, and the claim's older copy would
    say otherwise. With no state file at all the claim is all there is, which is how a claim written
    before the split still reads.
    """
    if state is None:
        return claim
    view = {k: v for k, v in claim.items() if k not in ("git_branch", "handoffs_seen")}
    view.update((field, state[field]) for field in STATE_FIELDS if field in state)
    return view


def _fresh(session_id, cwd, name):
    """A new claim, from what the payload knows."""
    claim = {"session_id": session_id, "cwd": str(cwd), "updated_at": store.now()}
    if name:
        claim["name"] = name
    branch = git_branch(cwd)
    if branch:
        claim["git_branch"] = branch
    return claim


def create(root, session_id, cwd, name=None):
    """Write a claim for a session that has none. Returns a problem, or None.

    For `exchange claim` before its update, so that a claim made before SessionStart has seeded one
    still lands. Create-only, so a claim the hook wrote in the same moment is kept rather than
    replaced, and either way only one of the two ever exists.

    A leftover state file for this id (see `state_faults`) is left where it is, and is laid over
    this claim until a seed replaces it. Removing it here was tried, and it can remove the state a
    seed for the same id has just written, which is the lost write this split exists to stop. The
    leftover needs a Stop hook to lose a race with SessionEnd and then `--session` naming the ended
    id, and `doctor` names it.
    """
    session_id = store.safe_id(session_id)
    if session_id is None:
        return "session id is missing or not usable as a filename; claim not written"
    problem = store.create_json(path(root, session_id), _fresh(session_id, cwd, name), SCHEMA)
    return None if problem and problem.endswith(store.EXISTS) else problem


def git_branch(cwd):
    """The branch name from `.git/HEAD`, or None.

    Read rather than shelled out: a hook runs on every session start, and `git` is both slower and
    one more thing that can be missing. Detached HEAD holds a bare sha, which is not a branch, so it
    reads as None rather than as a 40-character branch name.

    `UnicodeDecodeError` is next to `OSError` because it is the same shape of failure and was not
    covered: a real HEAD is ASCII, but a truncated or corrupt one holds whatever is on disk, and
    decoding is not an `OSError`. This runs inside `seed`, so an exception here is not a missing
    branch, it is a session with no claim at all and no presence for anyone else to read.
    """
    for candidate in (pathlib.Path(cwd), *pathlib.Path(cwd).parents):
        head = candidate / ".git" / "HEAD"
        if not head.is_file():
            continue
        try:
            text = head.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return None
        return text[len("ref: refs/heads/") :] if text.startswith("ref: refs/heads/") else None
    return None


def seed(root, session_id, cwd, name=None):
    """Make sure a session has a claim, and record what the hook payload knows in its state file.

    Never rewrites a claim that reads. SessionStart fires on resume and on compact as well as on
    startup, and wiping what the session said about itself because its context was compacted would
    be a regression the session cannot see; rewriting it to refresh the branch was how an `exchange
    claim` made in the same moment got lost (#153). A claim that cannot be read is replaced, as it
    always was, and the problem is still returned.

    Returns `(claim, problem)`, the claim being what `load` would give.
    """
    session_id = store.safe_id(session_id)
    if session_id is None:
        return None, "session id is missing or not usable as a filename; claim not written"

    claim, problem = store.read_json(path(root, session_id), SCHEMA)
    made = False
    if claim is None:
        claim = _fresh(session_id, cwd, name)
        write = store.write_json if problem else store.create_json
        written = write(path(root, session_id), claim, SCHEMA)
        made = written is None and not problem
        if written and written.endswith(store.EXISTS):
            claim, written = store.read_json(path(root, session_id), SCHEMA)
        if written or claim is None:
            return None, written or "claim was removed while it was being seeded"

    # The name and the seen list carry over from the last start, or from the claim when this is
    # the first start since the split: a session that was running across the upgrade has its seen
    # list on the claim, and dropping it would announce every handoff it has already been shown.
    #
    # Not from a state file that was here before this call made the claim, though: with no claim it
    # was a leftover from an ended session, and its seen list would hide handoffs that are new. A
    # claim that was unreadable and has been replaced is not that: its state is this session's.
    previous = None if made else store.read_json(state_path(root, session_id), STATE_SCHEMA)[0]
    carried = previous or claim
    state = {k: carried[k] for k in ("name", "handoffs_seen") if k in carried}
    state.update(session_id=session_id, cwd=str(cwd), updated_at=store.now())
    if name:
        state["name"] = name
    branch = git_branch(cwd)
    if branch:
        state["git_branch"] = branch

    write_problem = store.write_json(state_path(root, session_id), state, STATE_SCHEMA)
    return (None, write_problem) if write_problem else (merged(claim, state), problem)


def update(root, session_id, focus=None, add=None, replace=None, clear_fields=()):
    """Change what a session says about itself. Returns `(claim, problem)`.

    `add` and `replace` both map a list field to values; adding is the default because a session
    picking up a second repo mid-task is the common case and having to restate the first one is how
    a claim goes stale.

    A clear applies first, so a clear and a value for the same field in one call leaves the value.
    The command has no `--set-repo` or `--set-ticket`, which makes clear-and-add the way to replace
    one from there, and applied last the clear dropped what was given alongside it without a word
    (#146).
    """
    session_id = store.safe_id(session_id)
    if session_id is None:
        return None, "session id is not usable as a filename"

    claim, problem = store.read_json(path(root, session_id), SCHEMA)
    if claim is None:
        return None, problem or "no claim for this session yet; it is seeded at session start"

    if focus is not None:
        claim["focus"] = focus
    for field in clear_fields:
        claim.pop(field, None)
    for field, values in (replace or {}).items():
        claim[field] = list(dict.fromkeys(values))
    for field, values in (add or {}).items():
        claim[field] = list(dict.fromkeys(list(claim.get(field, [])) + list(values)))
    claim["updated_at"] = store.now()

    write_problem = store.write_json(path(root, session_id), claim, SCHEMA)
    if write_problem:
        return None, write_problem
    # Echoed back to the person who typed the command, so it has to be what `show` would say: the
    # claim's own `name` is from when it was created, and a rename since is in the state file.
    state, _ = store.read_json(state_path(root, session_id), STATE_SCHEMA)
    return merged(claim, state), None


def mark_seen(root, session_id, ids):
    """Record which handoffs this session has been shown. Returns a problem, or None.

    Not `update`: that is a session saying something about itself, and bumps `updated_at`. This is
    the hook keeping its own place, so it goes in the state file and the claim is only read. A state
    file that is missing or unreadable is rebuilt from the claim rather than refused, which is the
    first Stop after the upgrade for a session that was already running.

    Reads the claim first so that a session with none still gets the problem it always did. That
    leaves one window: a SessionEnd landing between the read and the write leaves a state file with
    no claim. Nothing renders it, and `state_faults` reports it.
    """
    session_id = store.safe_id(session_id)
    if session_id is None:
        return "session id is not usable as a filename"
    claim, problem = store.read_json(path(root, session_id), SCHEMA)
    if claim is None:
        return problem or "no claim for this session yet; it is seeded at session start"
    state, _ = store.read_json(state_path(root, session_id), STATE_SCHEMA)
    if state is None:
        state = {
            k: claim[k]
            for k in ("session_id", "cwd", "updated_at", "name", "git_branch")
            if k in claim
        }
    state = dict(state, handoffs_seen=sorted(ids))
    return store.write_json(state_path(root, session_id), state, STATE_SCHEMA)


def clear(root, session_id):
    """Remove a session's claim. Returns a problem, or None.

    Missing is success: SessionEnd can fire for a session that never claimed anything, and it can
    fire more than once.
    """
    session_id = store.safe_id(session_id)
    if session_id is None:
        return "session id is not usable as a filename"
    try:
        path(root, session_id).unlink(missing_ok=True)
    except OSError as exc:
        return f"could not clear claim: {exc}"
    # The claim first: once it is gone nothing renders the session, so a state file this fails to
    # remove is a leftover `state_faults` reports rather than a session that reads as live.
    try:
        state_path(root, session_id).unlink(missing_ok=True)
    except OSError as exc:
        return f"could not clear the claim's state file: {exc}"
    return None


def load(root, session_id):
    """One session's claim with its state laid over it, or None. Returns `(claim, problem)`.

    An unreadable state file is reported and the claim is still returned on its own, which is what
    a reader got before the split: the session said where it is working whatever its hooks did.
    """
    claim, problem = store.read_json(path(root, session_id), SCHEMA)
    if claim is None:
        return None, problem
    state, state_problem = store.read_json(state_path(root, session_id), STATE_SCHEMA)
    return merged(claim, state), state_problem


def load_all(root):
    """Every claim under this root, plus the ones that would not read. Never one without the other.

    States are matched to claims by filename, which is the session id both were written under, and
    a state with no claim is not a session: SessionEnd removed the claim.

    A state file that cannot be read is not in the problems. Callers read these as "a claim could
    not be read, so a session may be missing", and a claim with a bad state is not missing: it reads
    as its own words, as it did before the split. `state_faults` reports it, for `doctor`.
    """
    held, problems = store.read_all(store.sessions_dir(root), SCHEMA)
    found, _ = store.read_each(store.state_dir(root), STATE_SCHEMA)
    states = {p.stem: state for p, state in found}
    return [merged(claim, states.get(claim["session_id"])) for claim in held], problems


def state_faults(root):
    """State files that are wrong, as problems: unreadable, or with no claim beside them.

    The second has more than one cause, so the line does not guess at one: the race the split leaves
    (#153), where a Stop hook that read the claim just before SessionEnd removed it writes the state
    back afterwards, or a claim deleted by hand without its state, after a crash or for any other
    reason. Nothing reads such a file until a claim is made for the same id. Reported here for
    `doctor` rather than on every session start, like every fault in a file nothing renders.
    """
    found, problems = store.names(store.state_dir(root), "*.json")
    for state in found:
        if state.name.startswith(store.TMP_PREFIX):
            continue
        if not (store.sessions_dir(root) / state.name).exists():
            problems.append(
                f"state/{store.printable(state.name)} has no claim beside it: its claim is gone. "
                "Nothing reads it. Safe to delete."
            )
            continue
        _, problem = store.read_json(state, STATE_SCHEMA)
        if problem:
            problems.append(f"state/{problem}")
    return problems


# The four below are the claim half of #47, and they are here for the same reason the handoff half
# is in `handoffs`: `cli` is in `DECLINED` on the argument that its output is wrong in front of the
# person who typed the command, and that argument is unavailable for a field some other session
# wrote. A claim is exactly that field. `exchange show` renders another session's `focus`, `name`,
# `repos`, `paths` and `tickets`, none of which carry a pattern in the schema and one of which the
# schema describes as "in its own words", and it rendered all five raw for as long as the command
# existed. The handoff half landed one commit earlier with the same reasoning and did not reach
# these, which is the narrower-fix-than-problem shape this repo keeps catching: the commit subject
# said "a record one session writes is data to every other one" and a claim is the other record.
# `describe_settings` is the same shape a third time, one commit later again: the first cut of these
# three fixed `show` and left `claim`'s own echo, which renders the same fields off the same record.
#
# These were written while only a human's terminal read them, ahead of the hook rendering presence
# (#79), so that the stripper was in place before the first injection rather than after it. The
# hook's presence block now reads claims through the same three functions, so the model's context
# is on this path too.


def describe_focus(claim, cap):
    """What a claim says it is doing, in one line, capped and safe to print.

    Stripped before capping, not after. The cap is there to bound what one row can take out of a
    terminal, and counting characters that render as nothing spends the budget on invisible ones -
    so the two operations in the other order give a row shorter than the cap, by an amount the
    reader cannot see and the writer chose.

    Through `store.capped_text` rather than `[:cap]`, so what was cut off is counted. A focus line
    that stops at 240 characters with nothing to say so reads as the whole of what that session
    claimed to be doing, which is the same silent-truncation shape as the lists (#61).
    """
    return store.capped_text(store.printable(claim.get("focus") or "(no focus stated)"), cap)


def describe_name(claim):
    """What to call a claim's session: its name, or the id if it has none.

    `session_id` is held by `store.SAFE_ID` and cannot carry anything the stripper removes; `name`
    is free text copied out of the registry, which is a different session's process. The stripper is
    applied to the result rather than to the `name` branch alone, for the reason `handoffs.describe`
    gives about one rule in one place, and with the same caveat: the id branch is a no-op and is not
    what makes the id safe.
    """
    return store.printable(claim.get("name") or claim["session_id"])


def describe_list(values):
    """A claim's list field, element by element, safe to print.

    Every element rather than the first, which is the same mistake `to_scope` had for one commit and
    is easier to make here: these fields are usually one entry long, so a stripper applied to
    `values[0]` looks right in every case anyone tries by hand.
    """
    return [store.printable(v) for v in values]


def describe_scope(claim, cap):
    """Each list field a claim holds, as `(field, rendered)`, stripped and capped.

    One copy for the two renders of another session's claim, `exchange show` and the hook's
    presence block, so a field or a stripper added to one cannot miss the other the way
    `describe_settings` once missed `show`'s fix.
    """
    return [
        (field, store.capped_list(describe_list(claim[field]), cap))
        for field in LIST_FIELDS
        if claim.get(field)
    ]


def describe_settings(claim):
    """The lines confirming what a claim now holds, for the session that just changed it.

    A second render of a claim, and the one the first cut of the three above missed: `exchange
    claim` echoes what it wrote, and with `--session` the record it echoes belongs to a different
    session, so `focus`, `name` and `tickets` in these lines are that session's text. `repos` and
    `paths` go through `describe_list` too, and not as belt-and-braces: `store.scope_fault` holds
    `--repo`, `--path` and `--set-path` on the way in, but what this echoes is the whole record read
    back off disk, so a scope written before that guard existed, or edited into the file by hand,
    arrives here having passed through nothing. `test_cli.py` writes exactly such a record. The
    importer that arrives with migration step 4 will be a third route, reading scopes out of the
    legacy markdown rather than off a flag - and it is named here as a route that does not exist yet
    rather than one that does, this docstring having already overclaimed once. Missing all of it
    while fixing `show` is the same narrower-than-the-problem shape one command over, twice in one
    branch.

    Uncapped, unlike `describe_focus`. The cap bounds one row of a block that lists every session,
    and this is a session reading back its own write: a confirmation that silently truncated would
    read as a record that had been truncated, which is a worse lie than a long line.
    """
    lines = [f"claimed as {describe_name(claim)}"]
    if claim.get("focus"):
        lines.append(f"  focus: {store.printable(claim['focus'])}")
    for field in LIST_FIELDS:
        if claim.get(field):
            lines.append(f"  {field}: {', '.join(describe_list(claim[field]))}")
    return lines
