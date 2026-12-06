#!/usr/bin/env python3
"""Self-improving MIS agent.

Numbers come from code (never the model). The model writes commentary using the
client's learned rules. Your edits to each draft become candidate rules, which
are promoted only after they recur (or you approve them) AND pass a regression
check against reports you already sent.

Commands:
  draft   CLIENT PERIOD [--force]   compute metrics, validate, write draft.md
  reflect CLIENT PERIOD             diff draft.md vs final.md -> candidate rules
  promote CLIENT [--approve ID..]   gate + promote candidate rules into rules.md
  status  CLIENT                    show rules, candidates, history

LLM (env MIS_LLM, default auto): ANTHROPIC_API_KEY -> `claude` CLI (Claude subscription)
-> `codex` CLI (ChatGPT subscription) -> offline simulator (plumbing test only, NOT real learning).
Set MIS_LLM=claude-cli | codex-cli | api | mock to force one.
"""
import argparse
import csv
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DRAFT_MODEL = os.getenv("MIS_DRAFT_MODEL", "claude-sonnet-5-5")
REFLECT_MODEL = os.getenv("MIS_REFLECT_MODEL", "claude-haiku-5-5")
SWING_LIMIT = 40.0  # % total revenue change MoM that blocks a run
PROMOTE_AFTER = 2  # a rule must recur in this many periods to auto-qualify
SYMBOLS = {"USD": "$", "GBP": "£", "EUR": "€", "INR": "₹"}


# ---------------------------------------------------------------- LLM layer
class LLMError(SystemExit):
    pass


def backend():
    """Which LLM to use. MIS_LLM = api | claude-cli | codex-cli | mock | auto (default).

    auto: API key -> `claude` CLI (your Claude subscription) -> `codex` CLI (ChatGPT
    subscription) -> offline simulator.
    """
    choice = os.getenv("MIS_LLM", "auto").lower()
    if choice != "auto":
        return choice
    if os.getenv("ANTHROPIC_API_KEY"):
        return "api"
    if shutil.which("claude"):
        return "claude-cli"
    if shutil.which("codex"):
        return "codex-cli"
    return "mock"


CLI_FAILURES = ("failed to authenticate", "invalid api key", "usage limit", "rate limit",
                "not logged in", "please run /login", "credit balance", "oauth")


def run_cli(cmd, prompt, label, outfile=None):
    try:
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=300,
                           cwd=tempfile.gettempdir())  # neutral cwd: don't load this repo's settings
    except FileNotFoundError:
        raise LLMError(f"`{cmd[0]}` not found. Install it and log in, or set MIS_LLM=mock to test offline.")
    except subprocess.TimeoutExpired:
        raise LLMError(f"{label} timed out after 300s.")
    out = (Path(outfile).read_text() if outfile and Path(outfile).exists() else r.stdout).strip()
    head = out[:200].lower()
    if r.returncode != 0 or not out or any(s in head for s in CLI_FAILURES):
        raise LLMError(f"{label} failed (exit {r.returncode}): {(out or r.stderr).strip()[:300]}\n"
                       f"Fix the login (run `{cmd[0]}` once interactively) or set MIS_LLM=mock. "
                       "No draft was written.")
    return re.sub(r"^```\w*\n|\n```$", "", out)  # strip accidental code fences


def llm(model, system_blocks, user, max_tokens=1500):
    """Run one completion on the chosen backend. Returns None only for the offline simulator."""
    b = backend()
    if b == "mock":
        return None
    system = "\n\n".join(s["text"] for s in system_blocks)
    if b == "claude-cli":  # uses your Claude subscription login; counts against its usage limits
        alias = "haiku" if "haiku" in model else "opus" if "opus" in model else "sonnet"
        return run_cli(["claude", "-p", "--model", alias, "--tools", "", "--no-session-persistence",
                        "--setting-sources", "", "--system-prompt", system], user, "claude CLI")
    if b == "codex-cli":  # uses your ChatGPT subscription login via the Codex CLI
        out = Path(tempfile.mkdtemp()) / "out.txt"
        return run_cli(["codex", "exec", "--skip-git-repo-check", "-s", "read-only", "-o", str(out), "-"],
                       f"{system}\n\n---\n\n{user}", "codex CLI", outfile=out)
    key = os.getenv("ANTHROPIC_API_KEY")
    if not key:
        raise LLMError("MIS_LLM=api needs ANTHROPIC_API_KEY.")
    body = {
        "model": model,
        "max_tokens": max_tokens,
        "system": system_blocks,
        "messages": [{"role": "user", "content": user}],
    }
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps(body).encode(),
        headers={
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        data = json.load(r)
    return "".join(b["text"] for b in data["content"] if b["type"] == "text")


# ------------------------------------------------------------------- paths
def cdir(client):
    d = ROOT / "clients" / client
    if not d.exists():
        sys.exit(f"Unknown client '{client}' (no folder {d})")
    return d


def hdir(client, period):
    d = cdir(client) / "history" / period
    d.mkdir(parents=True, exist_ok=True)
    return d


def read(p):
    return p.read_text() if p.exists() else ""


def prev_period(period):
    y, m = map(int, period.split("-"))
    return f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"


# ------------------------------------------------- deterministic layer (no AI)
def load_rows(client, period):
    import sources  # CSV or Power BI, chosen per client in clients/<client>/source.json
    return sources.load_rows(ROOT, client, period)


def validate(rows, prev_rows):
    errs, seen = [], set()
    if not rows:
        return ["no data rows"]
    for i, r in enumerate(rows, 2):
        for k in ("region", "product", "revenue", "units"):
            if r.get(k) in (None, ""):
                errs.append(f"row {i}: missing {k}")
        try:
            if float(r["revenue"]) < 0 or float(r["units"]) < 0:
                errs.append(f"row {i}: negative value")
        except (ValueError, KeyError):
            errs.append(f"row {i}: non-numeric revenue/units")
        key = (r.get("region"), r.get("product"))
        if key in seen:
            errs.append(f"row {i}: duplicate {key}")
        seen.add(key)
    if prev_rows and not errs:
        cur = sum(float(r["revenue"]) for r in rows)
        old = sum(float(r["revenue"]) for r in prev_rows)
        if old and abs((cur - old) / old * 100) > SWING_LIMIT:
            errs.append(f"total revenue swing {(cur - old) / old * 100:+.1f}% exceeds {SWING_LIMIT}% - check source")
    return errs


def by_region(rows):
    agg = defaultdict(lambda: [0.0, 0.0])
    for r in rows:
        agg[r["region"]][0] += float(r["revenue"])
        agg[r["region"]][1] += float(r["units"])
    return agg


def pct(new, old):
    return (new - old) / old * 100 if old else 0.0


def compute_metrics(client, period, rows, prev_rows):
    prof = read(cdir(client) / "profile.md")
    m = re.search(r"currency:\s*(\w+)", prof, re.I)
    cur = m.group(1).upper() if m else "USD"
    sym = SYMBOLS.get(cur, cur + " ")
    cur_r, old_r = by_region(rows), by_region(prev_rows or [])
    total = sum(v[0] for v in cur_r.values())
    units = sum(v[1] for v in cur_r.values())
    old_total = sum(v[0] for v in old_r.values())
    regions = []
    for name, (rev, _) in sorted(cur_r.items(), key=lambda kv: -kv[1][0]):
        regions.append({
            "name": name,
            "revenue": f"{sym}{rev:,.0f}",
            "share": f"{rev / total * 100:.1f}%",
            "mom": f"{pct(rev, old_r[name][0]):+.1f}%" if name in old_r else "n/a",
            "_mom_val": pct(rev, old_r[name][0]) if name in old_r else 0.0,
        })
    mover = max(regions, key=lambda r: abs(r["_mom_val"]))
    return {
        "client": client,
        "period": period,
        "prev_period": prev_period(period),
        "currency": cur,
        "total": {
            "revenue": f"{sym}{total:,.0f}",
            "units": f"{units:,.0f}",
            "mom": f"{pct(total, old_total):+.1f}%" if old_total else "n/a",
        },
        "regions": regions,
        "top_region": regions[0]["name"],
        "biggest_mover": {"name": mover["name"], "mom": mover["mom"]},
    }


NUM = re.compile(r"\d[\d,]*\.?\d*")


def norm(n):
    return n.replace(",", "").rstrip(".")


def strip(m):
    """Metrics as shown to the model / saved to disk (no private helper fields)."""
    return {**m, "regions": [{k: v for k, v in r.items() if not k.startswith("_")} for r in m["regions"]]}


def unverified_numbers(text, metrics):
    allowed = {norm(n) for n in NUM.findall(json.dumps(strip(metrics)))}
    allowed |= {norm(n) for n in NUM.findall(metrics["period"] + " " + metrics["prev_period"])}
    allowed |= {str(int(n)) for n in NUM.findall(metrics["period"] + metrics["prev_period"]) if n.isdigit()}
    return sorted({norm(n) for n in NUM.findall(text)} - allowed)


# ----------------------------------------------------------- drafting (LLM)
def rule_lines(text):
    return [l[2:].strip() for l in text.splitlines() if l.startswith("- ")]


def all_rules(client):
    return read(ROOT / "global" / "rules.md") + "\n" + read(cdir(client) / "rules.md")


def mock_draft(m, rules_text):
    """Offline stand-in for the model. Honors 'Omit section: X' rules."""
    omit = {r.split(":", 1)[1].strip().lower() for r in rule_lines(rules_text)
            if r.lower().startswith("omit section:")}
    rename = {}
    for r in rule_lines(rules_text):
        if r.lower().startswith("rename section:") and "->" in r:
            a, b = r.split(":", 1)[1].split("->")
            rename[a.strip().lower()] = b.strip()
    t = m["total"]
    sec = {
        "Headline": f"{m['client'].title()} generated {t['revenue']} in {m['period']} "
                    f"({t['mom']} vs {m['prev_period']}) on {t['units']} units.",
        "Regional performance": "\n".join(
            f"- {r['name']}: {r['revenue']} ({r['share']} of total, {r['mom']} MoM)" for r in m["regions"]),
        "Top movers": f"{m['top_region']} was the largest region. "
                      f"{m['biggest_mover']['name']} moved most at {m['biggest_mover']['mom']} MoM.",
        "Risks & Watch-list": "\n".join(
            f"- {r['name']} fell {r['mom']} MoM; worth watching." for r in m["regions"] if r["_mom_val"] < -5
        ) or "- No region had a material decline MoM.",
        "Outlook": "Expect broadly stable performance next period, subject to seasonality.",
    }
    return "\n\n".join(f"## {rename.get(h.lower(), h)}\n{b}"
                       for h, b in sec.items() if h.lower() not in omit) + "\n"


def draft_text(client, m, rules_text, feedback=""):
    system = [
        {"type": "text",
         "text": "CLIENT PROFILE:\n" + read(cdir(client) / "profile.md")
                 + "\nKNOWN DATA GOTCHAS:\n" + read(cdir(client) / "gotchas.md")
                 + "\nRULES (follow strictly):\n" + rules_text,
         "cache_control": {"type": "ephemeral"}},
        {"type": "text",
         "text": "Write the MIS commentary as markdown with '## ' section headings. "
                 "Default sections: Headline, Regional performance, Top movers, Risks & Watch-list, Outlook. "
                 "Use ONLY numbers that appear in the metrics JSON, copied exactly as written. "
                 "Never compute, round, or invent figures."},
    ]
    user = json.dumps(strip(m), indent=1) + feedback
    out = llm(DRAFT_MODEL, system, user)
    return out if out is not None else mock_draft(m, rules_text)


def cmd_draft(a):
    rows = load_rows(a.client, a.period)
    if rows is None:
        sys.exit(f"No data file data/{a.client}/{a.period}.csv")
    prev_rows = load_rows(a.client, prev_period(a.period))
    errs = validate(rows, prev_rows)
    if errs and not a.force:
        print("VALIDATION FAILED - no draft written:")
        [print("  -", e) for e in errs]
        sys.exit(2)
    m = compute_metrics(a.client, a.period, rows, prev_rows)
    h = hdir(a.client, a.period)
    (h / "metrics.json").write_text(json.dumps(strip(m), indent=1))
    rules_text = all_rules(a.client)
    text = draft_text(a.client, m, rules_text)
    bad = unverified_numbers(text, m)
    if bad:  # one retry with feedback, then flag for the human
        text = draft_text(a.client, m, rules_text,
                          f"\n\nYour previous draft contained numbers not in the metrics: {bad}. Remove them.")
        bad = unverified_numbers(text, m)
    if bad:
        text = f"<!-- WARNING: unverified numbers {bad} - check before sending -->\n" + text
    (h / "draft.md").write_text(text)
    print(f"Draft written: {h / 'draft.md'}")
    print(f"Rules applied: {len(rule_lines(rules_text))}"
          f" | LLM backend: {backend()}")
    if bad:
        print(f"WARNING unverified numbers: {bad}")
    print(f"\nNext: edit and save the version you send as {h / 'final.md'}, then run reflect.")


# --------------------------------------------------------------- reflection
def headings(text):
    return re.findall(r"^## (.+)$", text, re.M)


def mock_reflect(draft, final):
    gone = [h for h in headings(draft) if h not in headings(final)]
    new = [h for h in headings(final) if h not in headings(draft)]
    rules = []
    for old in gone:  # a heading that vanished AND a new one appeared at the same position = rename
        i = headings(draft).index(old)
        hf = headings(final)
        if new and i < len(hf) and hf[i] in new:
            rules.append(f"Rename section: {old} -> {hf[i]}")
            new.remove(hf[i])
        else:
            rules.append(f"Omit section: {old}")
    return rules


def cmd_reflect(a):
    h = hdir(a.client, a.period)
    if not (h / "final.md").exists():
        sys.exit(f"Save your sent version as {h / 'final.md'} first.")
    draft, final = read(h / "draft.md"), read(h / "final.md")
    diff = "\n".join(difflib.unified_diff(draft.splitlines(), final.splitlines(), "draft", "final", lineterm=""))
    if not diff:
        print("No edits - draft was sent as-is (good sign; nothing to learn).")
        return
    out = llm(REFLECT_MODEL,
              [{"type": "text", "text": "You extract reusable style/structure rules from an analyst's edits."}],
              "Below is a diff between an AI draft and the version the analyst sent to the client.\n"
              "Return a JSON array (max 3) of short, generalizable imperative rules (style, content, structure). "
              "Ignore one-off factual corrections. Prefix section removals as 'Omit section: <heading>'. "
              "Return [] if nothing generalizes.\n\n" + diff)
    if out is None:
        rules = mock_reflect(draft, final)
    else:
        mt = re.search(r"\[.*\]", out, re.S)
        try:
            rules = [str(r) for r in json.loads(mt.group(0))] if mt else []
        except json.JSONDecodeError:
            rules = []
            print("Reflection output was not valid JSON; nothing learned this time.")
    prop_path = cdir(a.client) / "proposals.json"
    props = json.loads(read(prop_path) or "[]")
    for r in rules:
        hit = next((p for p in props if p["rule"].lower() == r.lower()), None)
        if hit:
            if a.period not in hit["periods"]:
                hit["periods"].append(a.period)
        else:
            props.append({"id": max([p["id"] for p in props], default=0) + 1,
                          "rule": r, "periods": [a.period], "status": "proposed"})
    prop_path.write_text(json.dumps(props, indent=1))
    print(f"Candidate rules from {a.period} edits: {rules or 'none'}")
    print("Run: mis.py promote", a.client)


# ---------------------------------------------------- promotion + regression
def score(client, rules_text, last=3):
    """Mean similarity between re-drafts and the versions you actually sent."""
    sims = []
    periods = sorted(p.name for p in (cdir(client) / "history").iterdir()
                     if (p / "final.md").exists() and (p / "metrics.json").exists())[-last:]
    for p in periods:
        m = json.loads(read(cdir(client) / "history" / p / "metrics.json"))
        for r in m["regions"]:
            r["_mom_val"] = float(r["mom"].strip("%+")) if r["mom"] != "n/a" else 0.0
        d = draft_text(client, m, rules_text)
        f = read(cdir(client) / "history" / p / "final.md")
        # autojunk=False: the default heuristic distorts ratios on texts over 200 chars
        sims.append(difflib.SequenceMatcher(None, d, f, autojunk=False).ratio())
    return sum(sims) / len(sims) if sims else None, len(sims)


def cmd_promote(a):
    prop_path = cdir(a.client) / "proposals.json"
    props = json.loads(read(prop_path) or "[]")
    rules_path = cdir(a.client) / "rules.md"
    current = all_rules(a.client)
    for p in props:
        if p["status"] != "proposed":
            continue
        approved = p["id"] in (a.approve or [])
        if not approved and len(p["periods"]) < PROMOTE_AFTER:
            print(f"[#{p['id']}] waiting ({len(p['periods'])}/{PROMOTE_AFTER} periods): {p['rule']}")
            continue
        before, n = score(a.client, current)
        after, _ = score(a.client, current + f"\n- {p['rule']}")
        if before is not None and after < before - 1e-9:
            print(f"[#{p['id']}] BLOCKED by regression check ({before:.3f} -> {after:.3f}): {p['rule']}")
            continue
        with rules_path.open("a") as f:
            f.write(f"- {p['rule']}\n")
        p["status"] = "promoted"
        current += f"\n- {p['rule']}"
        why = "approved" if approved else f"recurred in {len(p['periods'])} periods"
        delta = f", similarity to sent reports {before:.3f} -> {after:.3f} over {n} periods" if before is not None else ""
        print(f"[#{p['id']}] PROMOTED ({why}{delta}): {p['rule']}")
    prop_path.write_text(json.dumps(props, indent=1))


def cmd_status(a):
    print("RULES:\n" + (read(cdir(a.client) / "rules.md") or "(none)"))
    props = json.loads(read(cdir(a.client) / "proposals.json") or "[]")
    print("CANDIDATES:")
    for p in props:
        print(f"  #{p['id']} [{p['status']}] {p['rule']}  periods={p['periods']}")
    hist = cdir(a.client) / "history"
    print("HISTORY:", sorted(p.name for p in hist.iterdir()) if hist.exists() else [])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("draft", cmd_draft), ("reflect", cmd_reflect)):
        s = sub.add_parser(name)
        s.add_argument("client")
        s.add_argument("period")
        if name == "draft":
            s.add_argument("--force", action="store_true")
        s.set_defaults(fn=fn)
    s = sub.add_parser("promote")
    s.add_argument("client")
    s.add_argument("--approve", type=int, nargs="*")
    s.set_defaults(fn=cmd_promote)
    s = sub.add_parser("status")
    s.add_argument("client")
    s.set_defaults(fn=cmd_status)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
