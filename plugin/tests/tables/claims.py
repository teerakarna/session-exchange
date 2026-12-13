"""The rules `claims.py` has to keep, one broken way each."""

from .shape import Mutation

# Claims are the only genuinely new state this plugin keeps, and the only state another session
# reads. The registry can say a session is alive; nothing but a claim can say what it is doing, and
# a wrong claim is worse than none - it is a peer confidently reported as working somewhere it is
# not, which is the failure the whole exchange exists to remove.
MUTATIONS = [
    Mutation(
        module="claims",
        rule="claims live in the store, not loose in the root",
        old='    return store.sessions_dir(root) / f"{session_id}.json"',
        new='    return pathlib.Path(root) / f"{session_id}.json"',
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="the branch is found from a subdirectory, not only from the repo root",
        old="    for candidate in (pathlib.Path(cwd), *pathlib.Path(cwd).parents):",
        new="    for candidate in (pathlib.Path(cwd),):",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="the ref prefix is stripped, so the field holds a branch and not a ref",
        old=(
            '        return text[len("ref: refs/heads/") :] '
            'if text.startswith("ref: refs/heads/") else None'
        ),
        new='        return text if text.startswith("ref: refs/heads/") else None',
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="a detached head is no branch, not a sha wearing the name of one",
        old=(
            '        return text[len("ref: refs/heads/") :] '
            'if text.startswith("ref: refs/heads/") else None'
        ),
        new=(
            '        return text[len("ref: refs/heads/") :] '
            'if text.startswith("ref: refs/heads/") else text'
        ),
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="a HEAD that cannot be read is no branch, and not an exception either",
        old="        except (OSError, UnicodeDecodeError):\n            return None",
        new="        except (OSError, UnicodeDecodeError):\n            raise",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="a HEAD that is not text is one of the ways it cannot be read",
        old="        except (OSError, UnicodeDecodeError):",
        new="        except OSError:",
        caught_by="test_store_claims.py",
    ),
    # #153. The claim is the session's and the state file is its hooks', and each rule below is one
    # way of letting a writer back into the other's file, which is the bug.
    Mutation(
        module="claims",
        rule="re-seeding never rewrites a claim that reads, so what the session said is kept",
        # The pre-#153 behaviour exactly: every start writes a fresh claim over whatever is there.
        old=(
            "    if claim is None:\n"
            "        claim = _fresh(session_id, cwd, name)\n"
            "        write = store.write_json if problem else store.create_json"
        ),
        new=(
            "    if True:\n"
            "        claim = _fresh(session_id, cwd, name)\n"
            "        write = store.write_json"
        ),
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="a seed that finds no claim creates one rather than writing over one made that moment",
        old="        write = store.write_json if problem else store.create_json",
        new="        write = store.write_json",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="and when it loses that race it reads the winner rather than failing",
        old="        if written and written.endswith(store.EXISTS):",
        new="        if False:",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="a seed that makes the claim does not carry a leftover state's seen list over",
        old="    previous = None if made else store.read_json(",
        new="    previous = None if False else store.read_json(",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="an update echoes the claim as readers see it, with the hooks' name over its own",
        old="    return merged(claim, state), None",
        new="    return claim, None",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="the first start after the split carries the claim's seen list into the state file",
        old="    carried = previous or claim",
        new="    carried = previous or {}",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="a seeded state carries the session it is about",
        old="    state.update(session_id=session_id, cwd=str(cwd), updated_at=store.now())",
        new="    state.update(cwd=str(cwd), updated_at=store.now())",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="a branch that has gone away is not read back off the claim",
        old='if k not in ("git_branch", "handoffs_seen")}',
        new='if k not in ("handoffs_seen",)}',
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="where the session is now comes from its hooks, over what the claim was made with",
        old="    view.update((field, state[field]) for field in STATE_FIELDS if field in state)",
        new="    pass",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="a seed whose state could not be written returns the problem, not the claim",
        old=(
            "    return (None, write_problem) if write_problem else (merged(claim, state), problem)"
        ),
        new="    return merged(claim, state), problem",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="the Stop hook writes its seen list into its own file, never back over the claim",
        old="    return store.write_json(state_path(root, session_id), state, STATE_SCHEMA)",
        new=(
            "    return store.write_json(path(root, session_id), "
            'dict(claim, handoffs_seen=state["handoffs_seen"]), SCHEMA)'
        ),
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="a session with no state file yet has one built from its claim, not refused",
        old="    if state is None:\n        state = {",
        new="    if state is None:\n        state = {} and {",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="states are matched to their claims, or nothing a hook learned is ever read",
        old="    states = {p.stem: state for p, state in found}",
        new="    states = {}",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="a state file with its claim beside it is not a leftover",
        old="        if not (store.sessions_dir(root) / state.name).exists():",
        new="        if True:",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="an unreadable state file is reported to doctor",
        old='        if problem:\n            problems.append(f"state/{problem}")',
        new="        pass",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="and not passed to load_all's callers as an unreadable claim",
        old="    found, _ = store.read_each(store.state_dir(root), STATE_SCHEMA)",
        new="    found, problems = store.read_each(store.state_dir(root), STATE_SCHEMA)",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="replacing an unreadable claim is not making one, so the session's state is kept",
        old="        made = written is None and not problem",
        new="        made = written is None",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="a half-written state file is litter, not a leftover",
        old="        if state.name.startswith(store.TMP_PREFIX):\n            continue",
        new="        pass",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="an unusable session id is refused by update too, not only by seed",
        old=(
            "    session_id = store.safe_id(session_id)\n"
            "    if session_id is None:\n"
            '        return None, "session id is not usable as a filename"'
        ),
        new=(
            "    session_id = store.safe_id(session_id)\n"
            "    if session_id is None:\n"
            "        return None, None"
        ),
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="updating a claim that is not there explains itself rather than half-succeeding",
        old=(
            "        return None, problem or "
            '"no claim for this session yet; it is seeded at session start"'
        ),
        new="        return claim, None",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="an empty focus is a focus being cleared, not an argument that was not passed",
        old="    if focus is not None:",
        new="    if focus:",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="replacing a list deduplicates it, the same as adding does",
        old="        claim[field] = list(dict.fromkeys(values))",
        new="        claim[field] = list(values)",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="adding keeps what was already there",
        old="        claim[field] = list(dict.fromkeys(list(claim.get(field, [])) + list(values)))",
        new="        claim[field] = list(dict.fromkeys(list(values)))",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="adding deduplicates rather than repeating a repo the session already named",
        old="        claim[field] = list(dict.fromkeys(list(claim.get(field, [])) + list(values)))",
        new="        claim[field] = list(claim.get(field, [])) + list(values)",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="clearing a field removes it rather than emptying it",
        old="        claim.pop(field, None)",
        new="        claim[field] = []",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="a clear applies before a replace or an add, so a value given with it survives (#146)",
        old="""    for field in clear_fields:
        claim.pop(field, None)
    for field, values in (replace or {}).items():
        claim[field] = list(dict.fromkeys(values))
    for field, values in (add or {}).items():
        claim[field] = list(dict.fromkeys(list(claim.get(field, [])) + list(values)))
""",
        new="""    for field, values in (replace or {}).items():
        claim[field] = list(dict.fromkeys(values))
    for field, values in (add or {}).items():
        claim[field] = list(dict.fromkeys(list(claim.get(field, [])) + list(values)))
    for field in clear_fields:
        claim.pop(field, None)
""",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="an update touches the timestamp, or a session that just spoke reads as stale",
        old='    claim["updated_at"] = store.now()',
        new="    pass",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="clearing a claim that is already gone is success, because session end fires twice",
        old="        path(root, session_id).unlink(missing_ok=True)",
        new="        path(root, session_id).unlink()",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="clearing a claim removes its state file too",
        old=(
            "        state_path(root, session_id).unlink(missing_ok=True)\n"
            "    except OSError as exc:\n"
            '        return f"could not clear the claim\'s state file: {exc}"'
        ),
        new=(
            "        pass\n"
            "    except OSError as exc:\n"
            '        return f"could not clear the claim\'s state file: {exc}"'
        ),
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="a state file that could not be cleared says so",
        old='        return f"could not clear the claim\'s state file: {exc}"',
        new="        return None",
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="a claim that could not be cleared says so, rather than looking like a live peer",
        old='        return f"could not clear claim: {exc}"',
        new="        return None",
        caught_by="test_store_claims.py",
    ),
    # #47's claim half. One per field again, for the reason the handoff half records: a single check
    # over three fields passes as soon as one of them is stripped, and the other two then have no
    # check at all. `show` renders five claim fields and none of them carries a pattern.
    Mutation(
        module="claims",
        rule="a focus another session wrote goes through the stripper",
        old=(
            "    return store.capped_text("
            'store.printable(claim.get("focus") or "(no focus stated)"), cap)'
        ),
        new=('    return store.capped_text((claim.get("focus") or "(no focus stated)"), cap)'),
        caught_by="test_store_claims.py",
    ),
    # Stripping after capping is the subtle half, and it is a separate entry because a check that
    # only asserts the escape is gone passes either way. What it costs is a row shorter than the cap
    # by however many invisible characters the writer put in front of the text.
    Mutation(
        module="claims",
        rule="and is stripped before it is capped, so the cap counts what the reader sees",
        old=(
            "    return store.capped_text("
            'store.printable(claim.get("focus") or "(no focus stated)"), cap)'
        ),
        new=(
            "    return store.printable("
            'store.capped_text(claim.get("focus") or "(no focus stated)", cap))'
        ),
        caught_by="test_store_claims.py",
    ),
    # And that it is capped at all. The two above both cap, so either of them passing says nothing
    # about the bound existing - which is how the one render with no bound at all went unnoticed
    # until #61 was filed about a different field.
    Mutation(
        module="claims",
        rule="and it is capped, a focus being free text with no length limit in the schema",
        old=(
            "    return store.capped_text("
            'store.printable(claim.get("focus") or "(no focus stated)"), cap)'
        ),
        new='    return store.printable(claim.get("focus") or "(no focus stated)")',
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="so does a display name, which is copied out of another session's registry entry",
        old='    return store.printable(claim.get("name") or claim["session_id"])',
        new='    return claim.get("name") or claim["session_id"]',
        caught_by="test_store_claims.py",
    ),
    Mutation(
        module="claims",
        rule="and every element of a list field, not the first one",
        old="    return [store.printable(v) for v in values]",
        new="    return [store.printable(values[0])] + list(values[1:])",
        caught_by="test_store_claims.py",
    ),
    # The echo, which is the second render of a claim and the one the four above missed. `exchange
    # claim --session` reads back a record belonging to another session, so these are the same three
    # fields one command over. Caught in `test_cli.py` because the echo only exists as a command's
    # output: there is no other caller to assert against.
    Mutation(
        module="claims",
        rule="the echo confirming a claim strips the focus it reads back",
        old="        lines.append(f\"  focus: {store.printable(claim['focus'])}\")",
        new="        lines.append(f\"  focus: {claim['focus']}\")",
        caught_by="test_cli.py",
    ),
    Mutation(
        module="claims",
        rule="and the name it leads with",
        old='    lines = [f"claimed as {describe_name(claim)}"]',
        new="    lines = [f\"claimed as {claim.get('name') or claim['session_id']}\"]",
        caught_by="test_cli.py",
    ),
    Mutation(
        module="claims",
        rule="and every list field in it",
        old="            lines.append(f\"  {field}: {', '.join(describe_list(claim[field]))}\")",
        new="            lines.append(f\"  {field}: {', '.join(claim[field])}\")",
        caught_by="test_cli.py",
    ),
    Mutation(
        module="claims",
        rule="a claim's scope is every list field it holds",
        old="        for field in LIST_FIELDS\n        if claim.get(field)\n    ]",
        new="        for field in LIST_FIELDS[:1]\n        if claim.get(field)\n    ]",
        caught_by="test_hook.py",
    ),
    Mutation(
        module="claims",
        rule="each element of a claim's scope is stripped",
        old="        (field, store.capped_list(describe_list(claim[field]), cap))",
        new="        (field, store.capped_list(list(claim[field]), cap))",
        caught_by="test_hook.py",
    ),
    Mutation(
        module="claims",
        rule="a claim's scope is capped",
        old="        (field, store.capped_list(describe_list(claim[field]), cap))",
        new="        (field, store.capped_list(describe_list(claim[field]), 10**9))",
        caught_by="test_hook.py",
    ),
]
