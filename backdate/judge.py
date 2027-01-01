"""Decides verdicts from saved runs. No model is involved anywhere in this file."""
import ast
import re
import sys

UPSTREAM = "Caused by upstream release"
NOT_UPSTREAM = "Reproduced, not caused by the releases tested"
NOT_REPRODUCED = "Not reproduced here"
NEED_DETAIL = "Need one detail"
INCONCLUSIVE = "Inconclusive"

ERROR_LINE = re.compile(r"^([A-Za-z_][\w.]*)(?:: ?(.*))?$")


def last_error(log):
    """(type, message) of the exception that ended the script, or None."""
    log = re.sub(r"^INTERNALERROR> ?", "", log, flags=re.M)
    in_pytest = re.findall(r"(?:^E   .*\n?)+", log, re.M)  # pytest prints errors its own way
    if in_pytest:
        lines = [line[4:] for line in in_pytest[-1].splitlines()]
        match = ERROR_LINE.match(lines[0])
        return (match[1].rsplit(".", 1)[-1], "\n".join([match[2] or "", *lines[1:]]).strip()) if match else None
    if "Traceback (most recent call last)" not in log:
        return None
    lines = log[log.rindex("Traceback (most recent call last)"):].splitlines()[1:]
    for i, line in enumerate(lines):
        match = ERROR_LINE.match(line)
        if match:
            return match[1].rsplit(".", 1)[-1], "\n".join([match[2] or "", *lines[i + 1:]]).strip()
    return None


def normalise(message):
    message = re.sub(r"0x[0-9a-fA-F]+", "<address>", message)
    message = re.sub(r"\([^()]*\.(?:py|pyd|so)\)", "(<path>)", message)  # reporters shorten these: (.../jinja2/__init__.py)
    message = re.sub(r"(?:[A-Za-z]:\\|(?:~|\.{2,3}|…)?/)[^\s'\"()]+", "<path>", message)
    message = re.sub(r"\b[\w.]+\.(\w+\(\))", r"\1", message)  # Client.__init__() was __init__() before Python 3.10
    message = re.sub(r"[`'\"‘’“”]", "'", message)
    return re.sub(r"\s+", " ", message).strip().lower()


def only_imports(script, modules):
    """The script uses the package under test and no other installed package by name."""
    roots = set()
    for node in ast.walk(ast.parse(script)):
        if isinstance(node, ast.Import):
            roots |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            roots.add((node.module or "").split(".")[0])
    outside = roots - sys.stdlib_module_names
    return bool(outside) and outside <= set(modules)


def outcome(run, facts, modules, script=""):
    """What one run showed: "run_failed", "matches", "passes" or "other_error".

    `modules` are the import names of the package under test. An error only counts if it came through them,
    or if `script` touches nothing else, so a script cannot "reproduce" a bug by calling a dependency directly."""
    if run["status"] != "ran":
        return "run_failed"
    log = run["log"]
    if facts.get("error_type") or facts.get("error_message"):
        error = last_error(log) if run["exit_code"] else None
        if error:
            kind, message = error
            want_kind = (facts.get("error_type") or {}).get("value")
            want = normalise((facts.get("error_message") or {}).get("value") or "")
            got = normalise(message)
            through = any(f"site-packages/{m}/" in log or f"site-packages/{m}.py" in log
                          or re.search(rf"\b{re.escape(m)}\b", message) for m in modules)
            through = through or bool(script) and only_imports(script, modules)
            same_kind = not want_kind or want_kind.rsplit(".", 1)[-1] == kind
            same_text = want == got or (len(want) >= 8 and want in got) or (len(got) >= 20 and got in want)
            if same_kind and (same_text or not want) and through:
                return "matches"
            return "other_error"
    by_assert = (facts.get("error_type") or {}).get("value") == "AssertionError"  # the reporter's own test, not the package's error
    if facts.get("wrong_output") and run["exit_code"] == 0 and (by_assert or not (facts.get("error_type") or facts.get("error_message"))):
        # Whole lines only, and all of them in a row, so part of a longer value does not count.
        plain = lambda text: [line.strip().strip("'\"") for line in text.splitlines() if line.strip()]
        wrong, shown = plain(facts["wrong_output"]["value"].strip().strip("'\"")), plain(log)
        if wrong and any(shown[i:i + len(wrong)] == wrong for i in range(len(shown))):
            return "matches"
    return "passes" if run["exit_code"] == 0 else "other_error"


def alters(node, about, tree):
    """The script removes or replaces a part of an installed library that the error names. Stand-ins for other things are fine."""
    if isinstance(node, ast.Delete):
        return any(isinstance(t, ast.Attribute) for t in node.targets)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("delattr", "setattr"):
        name = node.args[1] if len(node.args) > 1 else None
        return node.func.id == "delattr" or not isinstance(name, ast.Constant) or name.value in about
    if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(node.ctx, ast.Store):
        if isinstance(node, ast.Subscript):  # sys.modules["jinja2"] = ...
            key = node.slice.value if isinstance(node.slice, ast.Constant) else None
            return ast.unparse(node.value) in ("sys.modules", "modules") and (not isinstance(key, str) or key.split(".")[0] in about)
        root = node
        while isinstance(root, ast.Attribute):
            root = root.value
        imported = {(a.asname or a.name).split(".")[0] for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names
                    if (a.name if isinstance(n, ast.Import) else n.module or "").split(".")[0] not in sys.stdlib_module_names}
        return node.attr in about and isinstance(root, ast.Name) and root.id in imported
    return False


def script_problem(script, facts):
    """Why a script cannot be trusted as a test, or None."""
    try:
        tree = ast.parse(script)
    except (SyntaxError, ValueError) as e:
        return f"it is not valid Python: {e}"
    if not tree.body:
        return "it is empty"
    about = set(re.findall(r"\w+", (facts.get("error_message") or {}).get("value") or ""))
    for node in ast.walk(tree):
        # A stand-in for the very thing the error is about fails the same way whatever is installed.
        if isinstance(node, ast.ClassDef) and node.name in about or isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) \
                and node.attr in ("__init__", "__name__", "__qualname__", "__module__"):
            return "it imitates what the error is about"
        if alters(node, about, tree):
            return "it changes the library the error is about"
        text = node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""
        if isinstance(node, ast.Raise) or re.search(r"^\s*raise\b", text, re.M):  # also inside a file the script writes
            return "it raises an error itself"
        if isinstance(node, ast.ExceptHandler):
            names = {n.id for n in ast.walk(node.type) if isinstance(n, ast.Name)} if node.type else {"Exception"}
            if names & {"Exception", "BaseException"}:
                return "it hides errors with a broad except"
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print":
            printed = [a.value for a in node.args if isinstance(a, ast.Constant)]
            wrong = (facts.get("wrong_output") or {}).get("value", "").strip().strip("'\"")
            if wrong and any(str(p).strip().strip("'\"") == wrong for p in printed):
                return "it prints the wrong output as fixed text"
    return None


def stacked(suspect):
    """With the old release, the script meets another problem among today's packages. Among older ones, the pair is clean."""
    o = suspect["outcomes"]
    return (o["A"], o["B"], o.get("C"), o.get("D")) == ("matches", "other_error", "passes", "matches")


def pair(suspect):
    """What the before and after runs of one suspect say."""
    new, old = suspect["outcomes"]["A"], suspect["outcomes"]["B"]
    if new == "matches" and old == "passes":
        return "cause"
    if new == "matches" and old == "matches":
        return "not_cause"
    if stacked(suspect):
        return "cause"
    return "unclear"


def verdict(missing, reproduced, suspects, rollback=None):
    if missing:
        return NEED_DETAIL, f"The report does not include {missing[0]}."
    if not reproduced:
        return NOT_REPRODUCED, "No script gave the reported error in the environment we built. That does not make the report wrong."
    results = [pair(s) for s in suspects]
    if results.count("cause") == 1:
        s = suspects[results.index("cause")]
        if stacked(s):
            return UPSTREAM, (f"With other packages as of {s['cross_date']}, the same script fails with {s['package']} {s['new']} and passes with "
                              f"{s['package']} {s['old']}. Among the packages in the report, going back to {s['old']} uncovers a second, different error.")
        old, new = s["outcomes"].get("C"), s["outcomes"].get("D")  # the same two versions among older packages
        if new == "passes":
            return INCONCLUSIVE, (f"{s['package']} {s['new']} breaks this only together with another newer package, "
                                  "so it is not the whole cause.")
        if old == "matches":
            return INCONCLUSIVE, (f"Going back to {s['package']} {s['old']} helps today, but with older packages around it the error "
                                  "is there too, so something else is involved.")
        twice = " The same happened a second time, among older packages." if (old, new) == ("passes", "matches") else ""
        return UPSTREAM, (f"The same script fails with {s['package']} {s['new']} and passes with {s['package']} {s['old']}.{twice}")
    if results.count("cause") > 1:
        return INCONCLUSIVE, "Changing any one of several releases makes the error go away, so we cannot name one."
    if "unclear" in results:
        return INCONCLUSIVE, "At least one check could not be completed cleanly, so we do not name a cause."
    if rollback and rollback["outcome"] == "no_dependencies":
        return NOT_UPSTREAM, "The error is real, and this package installs no other packages that could have caused it."
    if rollback and rollback["outcome"] == "matches":
        return NOT_UPSTREAM, (f"The error also appears with every dependency as it was on {rollback['date']}. "
                              "Anything released before that date is not ruled out.")
    if rollback and rollback["outcome"] == "passes":
        return INCONCLUSIVE, (f"The error goes away with dependencies as they were on {rollback['date']}, so something released "
                              "since then matters, but we could not name it.")
    return INCONCLUSIVE, "The error is real, but the checks on upstream releases could not be completed."
