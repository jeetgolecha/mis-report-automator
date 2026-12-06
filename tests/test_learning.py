#!/usr/bin/env python3
"""Tests the learn-and-update loop in a throwaway copy of the project.

Run: python3 tests/test_learning.py        (offline simulator unless ANTHROPIC_API_KEY is set)
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="mis-test-"))
shutil.copytree(SRC_ROOT, TMP / "p", ignore=shutil.ignore_patterns("history", "proposals.json", "__pycache__"))
P = TMP / "p"
subprocess.run([sys.executable, str(P / "src" / "gen_sample_data.py")], check=True, capture_output=True)
(P / "clients/acme/rules.md").write_text("")
# second client, GBP, to test isolation
shutil.copytree(P / "clients/acme", P / "clients/beta")
shutil.copytree(P / "data/acme", P / "data/beta")
(P / "clients/beta/profile.md").write_text("currency: GBP\n")

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed += 1
        print(f"  FAIL  {name} {detail}")


def mis(*args, env=None):
    import os
    e = {**os.environ, "MIS_LLM": "mock", **(env or {})}  # core tests use the offline simulator
    r = subprocess.run([sys.executable, str(P / "src/mis.py"), *args], capture_output=True, text=True, env=e)
    return r.returncode, r.stdout + r.stderr


def hist(c, p, name):
    return P / "clients" / c / "history" / p / name


def draft(c, p):
    rc, out = mis("draft", c, p)
    assert rc == 0, out
    return hist(c, p, "draft.md").read_text()


def send(c, p, edit=lambda t: t):
    hist(c, p, "final.md").write_text(edit(hist(c, p, "draft.md").read_text()))


def drop(heading):
    return lambda t: re.sub(rf"\n*## {re.escape(heading)}\n.*?(?=\n## |\Z)", "", t, flags=re.S).strip() + "\n"


def rename(a, b):
    return lambda t: t.replace(f"## {a}", f"## {b}")


def both(*fs):
    return lambda t: [t := f(t) for f in fs][-1]


def rules(c="acme"):
    return (P / "clients" / c / "rules.md").read_text()


def props(c="acme"):
    return json.loads((P / "clients" / c / "proposals.json").read_text())


print("\n1. One-off edit must NOT become a rule")
draft("acme", "2026-07"); send("acme", "2026-07", drop("Risks & Watch-list"))
mis("reflect", "acme", "2026-07"); rc, out = mis("promote", "acme")
check("candidate recorded", any(p["rule"] == "Omit section: Risks & Watch-list" for p in props()))
check("not promoted after 1 period", "Risks" not in rules(), out)

print("\n2. Draft sent unchanged teaches nothing")
draft("acme", "2026-08"); send("acme", "2026-08")
rc, out = mis("reflect", "acme", "2026-08")
check("no edits -> nothing learned", "No edits" in out, out)

print("\n3. Same edits twice -> promoted after regression check")
draft("acme", "2026-09"); send("acme", "2026-09", both(drop("Outlook"), rename("Top movers", "Key movers")))
mis("reflect", "acme", "2026-09"); mis("promote", "acme")
check("still waiting after 1 sighting", "Outlook" not in rules() and "Key movers" not in rules())
draft("acme", "2026-10"); send("acme", "2026-10", both(drop("Outlook"), rename("Top movers", "Key movers")))
mis("reflect", "acme", "2026-10"); rc, out = mis("promote", "acme")
check("Outlook rule promoted", "Omit section: Outlook" in rules(), out)
check("Rename rule promoted", "Rename section: Top movers -> Key movers" in rules(), out)
check("one-off Risks rule still not promoted", "Risks" not in rules())
check("promotion reports similarity gain", "similarity" in out, out)

print("\n4. Learned rules change the next draft")
d = draft("acme", "2026-11")
check("Outlook gone", "## Outlook" not in d)
check("Top movers renamed", "## Key movers" in d and "## Top movers" not in d)
check("Risks kept (one-off was not learned)", "## Risks & Watch-list" in d)

print("\n5. Reflect is idempotent")
send("acme", "2026-11", drop("Headline"))
mis("reflect", "acme", "2026-11"); mis("reflect", "acme", "2026-11")
hl = [p for p in props() if p["rule"] == "Omit section: Headline"][0]
check("period counted once", hl["periods"] == ["2026-11"], str(hl))

print("\n6. Harmful rule is blocked by regression check, even when approved")
rc, out = mis("promote", "acme", "--approve", str(hl["id"]))
check("BLOCKED reported", "BLOCKED" in out, out)
check("not written to rules.md", "Headline" not in rules(), rules())
check("stays proposed", [p for p in props() if p["id"] == hl["id"]][0]["status"] == "proposed")

print("\n7. Per-client isolation")
d = draft("beta", "2026-11")
check("beta has no acme rules (Outlook present)", "## Outlook" in d)
check("beta uses its own currency", "£" in d and "$" not in d)
check("acme rules.md untouched by beta", "beta" not in rules().lower())

print("\n8. Safety gates still hold")
bad = P / "data/acme/2026-12.csv"
bad.write_text((P / "data/acme/2026-11.csv").read_text() + "North,Standard,1,1\n")
rc, out = mis("draft", "acme", "2026-12")
check("duplicate row blocks the draft", rc == 2 and "VALIDATION FAILED" in out, out)

print("\n9. Power BI connector (mocked HTTP; real Power BI not reachable here)")
sys.path.insert(0, str(P / "src"))
import io, urllib.request, sources  # noqa: E402
cfg = json.loads((P / "clients/_template/source.powerbi.json").read_text())
cap = {}
fake = {"results": [{"tables": [{"rows": [
    {"Sales[Region]": "North", "Sales[Product]": "Standard", "[Revenue]": 1000.5, "[Units]": 10},
    {"Sales[Region]": "North", "Sales[Product]": "Premium", "[Revenue]": None, "[Units]": 3}]}]}]}


class R(io.BytesIO):
    __enter__ = lambda s: s
    __exit__ = lambda s, *a: None


def fake_urlopen(req, timeout=0):
    cap["url"], cap["body"], cap["auth"] = req.full_url, json.loads(req.data), req.headers.get("Authorization")
    return R(json.dumps(fake).encode())


urllib.request.urlopen = fake_urlopen
import os; os.environ["POWERBI_TOKEN"] = "test-token"
rows = sources.powerbi_rows(cfg, "2026-11")
check("rows mapped to region/product/revenue/units", rows[0] == {"region": "North", "product": "Standard", "revenue": 1000.5, "units": 10}, str(rows))
check("null becomes empty (validation will catch it)", rows[1]["revenue"] == "")
check("DAX placeholders filled", "= 2026" in cap["body"]["queries"][0]["query"] and "@" not in cap["body"]["queries"][0]["query"])
check("bearer token sent", cap["auth"] == "Bearer test-token")
check("hits executeQueries endpoint", cap["url"].endswith("/executeQueries"))
try:
    sources.parse_response({"results": [{"tables": [{"rows": [{"X": 1}]}]}]}, cfg["columns"])
    check("bad column mapping errors clearly", False)
except SystemExit as e:
    check("bad column mapping errors clearly", "not in result" in str(e))

print("\n10. Subscription CLI backend (fake `claude` binary; real login not testable here)")
fakebin = TMP / "fakebin"; fakebin.mkdir()
log = TMP / "args.log"
(fakebin / "claude").write_text(f"""#!/bin/bash
in=$(cat); echo "$@" > "{log}"
if [ -n "$FAKE_FAIL" ]; then echo "Failed to authenticate: OAuth session expired"; exit 0; fi
if echo "$in" | grep -q "diff between an AI draft"; then printf '```json\\n["Omit section: Outlook"]\\n```\\n'
else printf '## Headline\\nTotal was %s.\\n' "$(echo "$in" | grep -o '"revenue": "[^"]*"' | head -1 | cut -d'"' -f4)"; fi
""")
(fakebin / "claude").chmod(0o755)
emptybin = TMP / "emptybin"; emptybin.mkdir()
cli = {"MIS_LLM": "auto", "PATH": f"{fakebin}:/usr/bin:/bin"}
rc, out = mis("draft", "beta", "2026-09", env=cli)
check("auto picks claude-cli when no API key", rc == 0 and "backend: claude-cli" in out, out)
d = hist("beta", "2026-09", "draft.md").read_text()
check("draft comes from the CLI and passes number guard", d.startswith("## Headline") and "WARNING" not in d, d)
a = log.read_text()
check("CLI called headless with no tools, no session, haiku/sonnet alias",
      all(x in a for x in ("-p", "--tools", "--no-session-persistence", "--model sonnet", "--system-prompt")), a)
hist("beta", "2026-09", "final.md").write_text(d + "\n## Outlook\nx\n")
rc, out = mis("reflect", "beta", "2026-09", env=cli)
check("reflection parses fenced JSON from CLI", "Omit section: Outlook" in out, out)
rc, out = mis("draft", "beta", "2026-10", env={**cli, "FAKE_FAIL": "1"})
check("auth failure stops the run loudly", rc != 0 and "failed" in out.lower() and "No draft was written" in out, out)
check("no draft file left behind after auth failure", not hist("beta", "2026-10", "draft.md").exists())
rc, out = mis("draft", "beta", "2026-08", env={"MIS_LLM": "auto", "PATH": f"{emptybin}"})
check("auto falls back to offline simulator when no CLI/key", "backend: mock" in out, out)

print(f"\n{passed} passed, {failed} failed   (scratch copy: {P})")
sys.exit(1 if failed else 0)
