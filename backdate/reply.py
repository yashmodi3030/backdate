"""A reply the maintainer can copy. Filled in by code from the saved runs, so it cannot claim more than they show."""
from . import judge


def today_line(state):
    now = state.get("today")
    if not now or now["outcome"] not in ("matches", "passes"):
        return ""
    where = f"{state['package']} {now['version']} and dependencies as of {now['date']}"
    return f"It still happens with {where}." if now["outcome"] == "matches" else f"It no longer happens with {where}."


def mixed_line(mixed):
    return f"{' and '.join(mixed['newer'])} {'is' if len(mixed['newer']) == 1 else 'are'} current and the other packages are older (as of {mixed['cutoff'][:10]})"


def tested(state):
    run = state["attempts"][-1]["run"]
    return f"{state['package']} {run['packages'].get(state['package'], '')} on Python {run['python']}".replace("  ", " ")


def draft(state):
    name, parts = state["verdict"], ["Thanks for the report!"]
    if name == judge.NEED_DETAIL:
        parts.append(f"To look into this I need one more thing: {state['missing'][0]}. Could you add it?")
        return "\n\n".join(parts)
    if name == judge.NOT_REPRODUCED:
        run = state["attempts"][-1]["run"]
        tried = f"I tried with {tested(state)}, but" if run and run["packages"] else "I tried, but"
        parts.append(f"{tried} could not get the same error yet. That does not mean it isn't there.")
        parts.append("Could you share the output of `pip freeze` and the shortest script that shows the problem?")
        return "\n\n".join(parts)
    mixed = state.get("mixed")
    parts.append(f"I can reproduce this with {tested(state)}{', when ' + mixed_line(mixed) if mixed else ''}.")
    if name == judge.UPSTREAM:
        s = next(s for s in state["suspects"] if judge.pair(s) == "cause")
        parts.append(f"It is triggered by {s['package']} {s['new']}, released on {s['released'][:10]}. The same script fails with that "
                     f"release and passes with {s['package']} {s['old']}.")
        if s["quote"]:
            parts.append(f"The upstream notes say: \"{s['quote']}\"\n{s['url']}")
        if judge.stacked(s):
            parts.append(f"I saw this with the other packages as they were on {s['cross_date']}. Going back to {s['package']} {s['old']} alone is not enough "
                         "today, because another error then appears.")
        else:
            parts.append(f"Until this is fixed, going back should help:\n```\npip install \"{s['package']}=={s['old']}\"\n```")
    elif name == judge.NOT_UPSTREAM:
        if (state.get("rollback") or {}).get("outcome") == "matches":
            parts.append(f"The error also appears with dependencies as they were on {state['rollback']['date']}, so a later dependency "
                         "release is not the cause.")
        else:
            parts.append(f"{state['package']} installs no other packages, so no dependency release caused it.")
    else:
        parts.append("I have not found the cause yet.")
    parts += [today_line(state)] if today_line(state) else []
    parts.append(f"<details><summary>Script I used</summary>\n\n```python\n{state['script'].strip()}\n```\n</details>")
    return "\n\n".join(parts)
