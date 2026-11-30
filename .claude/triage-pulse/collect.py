"""Collect Open Library triage numbers from GitHub into JSON files for the Triage Pulse dashboard.

Usage: python3 collect.py OUT_DIR [PREV_DIR]
PREV_DIR holds last run's queue.json / staff.json, whose rows are kept (history).
"""

import json
import statistics
import subprocess
import sys
import urllib.parse
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

REPO = "internetarchive/openlibrary"
R = f"repo:{REPO}"
STAFF = ["mekarpeles", "cdrini", "scottbarnes", "seabelis", "RayBB", "hornc", "lokesh", "mheiman", "rebecca-shoptaw"]
STAFF_LC = {s.lower() for s in STAFF}
FLOW_WEEKS = 26
RESPONSE_WEEKS = 12

out_dir = Path(sys.argv[1])
prev_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else None
out_dir.mkdir(parents=True, exist_ok=True)
today = datetime.now(UTC).date()
snap = datetime.now().date().isoformat()  # local date
# Weeks run Monday..Sunday; the last complete one ends the most recent Sunday before today.
last_sunday = today - timedelta(days=today.isoweekday() % 7 or 7)


def gql(query, **variables):
    args = ["gh", "api", "graphql", "-f", f"query={query}"]
    for k, v in variables.items():
        args += ["-F" if isinstance(v, int) else "-f", f"{k}={v}"]
    res = json.loads(subprocess.run(args, capture_output=True, text=True, check=True).stdout)
    if res.get("errors"):
        raise RuntimeError(res["errors"])
    return res["data"]


def counts(queries):
    """Map key -> issueCount for many search queries, batched as aliases."""
    out, items = {}, list(queries.items())
    for i in range(0, len(items), 40):
        chunk = items[i : i + 40]
        body = " ".join(f'q{j}: search(type: ISSUE, query: {json.dumps(q)}, first: 0) {{ issueCount }}' for j, (_, q) in enumerate(chunk))
        data = gql(f"{{ {body} }}")
        for j, (k, _) in enumerate(chunk):
            out[k] = data[f"q{j}"]["issueCount"]
    return out


def search_url(q, kind="issues"):
    return f"https://github.com/{REPO}/{kind}?q=" + urllib.parse.quote_plus(q)


def rest(path):
    res = subprocess.run(["gh", "api", path], capture_output=True, text=True)
    return json.loads(res.stdout) if res.returncode == 0 else None


# --- Weekly flow: opened / closed / open at week end, issues and PRs -------------
weeks = [last_sunday - timedelta(days=6 + 7 * n) for n in range(FLOW_WEEKS)][::-1]
q = {}
for start in weeks:
    end = start + timedelta(days=6)
    for kind in ("issue", "pr"):
        q[(start, kind, "opened")] = f"{R} is:{kind} created:{start}..{end}"
        q[(start, kind, "closed")] = f"{R} is:{kind} closed:{start}..{end}"
        q[(start, kind, "created_total")] = f"{R} is:{kind} created:<={end}"
        q[(start, kind, "closed_total")] = f"{R} is:{kind} closed:<={end}"
c = counts(q)
weekly = []
for start in weeks:
    row = {"week": start.isoformat()}
    for kind, name in (("issue", "issues"), ("pr", "prs")):
        row[f"{name}_opened"] = c[(start, kind, "opened")]
        row[f"{name}_closed"] = c[(start, kind, "closed")]
        row[f"open_{name}"] = c[(start, kind, "created_total")] - c[(start, kind, "closed_total")]
    weekly.append(row)

# --- Agenda queue snapshot ---------------------------------------------------------
milestones = rest(f"repos/{REPO}/milestones?state=open&sort=due_on&direction=asc") or []
sprint = next((m for m in milestones if m.get("due_on") and m["title"].startswith("Sprint")), None)

AGENDA = [
    ("security", "Security", "Open security issues", f'{R} is:open is:issue label:"Theme: Security"'),
    ("review_assignee", "Secretary duties", "Needs: Review Assignee", f'{R} is:open is:issue label:"Needs: Review Assignee"'),
    ("assignee_check", "Secretary duties", "Needs: Assignee Check-in", f'{R} is:open label:"Needs: Assignee Check-in"'),
    ("p0", "High priority", "Priority 0", f'{R} is:open is:issue label:"Priority: 0"'),
    ("p1", "High priority", "Priority 1", f'{R} is:open is:issue label:"Priority: 1"'),
    ("needs_triage", "Untriaged issues", "Needs: Triage", f'{R} is:open is:issue label:"Needs: Triage"'),
    ("needs_lead", "Untriaged issues", "Needs: Lead", f'{R} is:open is:issue label:"Needs: Lead"'),
    ("needs_priority", "Untriaged issues", "Needs: Priority", f'{R} is:open is:issue label:"Needs: Priority"'),
    ("issue_needs_response", "Untriaged issues", "Needs: Response", f'{R} is:open is:issue label:"Needs: Response"'),
    ("pr_unassigned", "Untriaged PRs", "No assignee (non-draft)", f"{R} is:open is:pr draft:false no:assignee"),
    ("pr_needs_response", "Untriaged PRs", "Needs: Response", f'{R} is:open is:pr label:"Needs: Response"'),
    ("pr_needs_staff", "Untriaged PRs", "Needs: Staff / Internal", f'{R} is:open is:pr label:"Needs: Staff / Internal"'),
]
if sprint:
    AGENDA.append(("milestone", "Milestone", f"Open in {sprint['title']}", f'{R} is:open milestone:"{sprint["title"]}"'))
ac = counts({k: qq for k, _, _, qq in AGENDA})
queue = [
    {
        "date": snap,
        "key": k,
        "group": g,
        "item": label,
        "count": ac[k],
        "url": search_url(qq.replace(f"{R} ", ""), "pulls" if "is:pr" in qq else "issues"),
    }
    for k, g, label, qq in AGENDA
]
alerts = rest(f"repos/{REPO}/code-scanning/alerts?state=open&per_page=100")
if alerts is not None:
    queue.insert(1, {"date": snap, "key": "code_scanning", "group": "Security", "item": "Code scanning alerts", "count": len(alerts),
                     "url": f"https://github.com/{REPO}/security/code-scanning"})
advisories = rest(f"repos/{REPO}/security-advisories?state=triage")
if advisories is not None:
    queue.insert(1, {"date": snap, "key": "advisories", "group": "Security", "item": "Advisories in triage", "count": len(advisories),
                     "url": f"https://github.com/{REPO}/security/advisories"})

# PRs with no linked issue (for "Needs: Issues")
no_issue, cursor = 0, None
while True:
    d = gql(
        """query($q: String!, $c: String) { search(type: ISSUE, query: $q, first: 100, after: $c) {
             pageInfo { hasNextPage endCursor }
             nodes { ... on PullRequest { closingIssuesReferences(first: 1) { totalCount } } } } }""",
        q=f"{R} is:open is:pr draft:false",
        **({"c": cursor} if cursor else {}),
    )["search"]
    no_issue += sum(1 for n in d["nodes"] if n and n["closingIssuesReferences"]["totalCount"] == 0)
    if not d["pageInfo"]["hasNextPage"]:
        break
    cursor = d["pageInfo"]["endCursor"]
queue.insert(
    next(i for i, r in enumerate(queue) if r["key"] == "pr_needs_staff") + 1,
    {"date": snap, "key": "pr_no_issue", "group": "Untriaged PRs", "item": "No linked issue (non-draft)", "count": no_issue,
     "url": search_url("is:open is:pr draft:false -linked:issue", "pulls")},
)

# --- Per-staff load -----------------------------------------------------------------
sq = {}
for s in STAFF:
    sq[(s, "issues_assigned")] = f"{R} is:open is:issue assignee:{s}"
    sq[(s, "lead_issues")] = f'{R} is:open is:issue label:"Lead: @{s}"'
    sq[(s, "lead_needs_response")] = f'{R} is:open label:"Needs: Response" label:"Lead: @{s}"'
    sq[(s, "prs_assigned")] = f"{R} is:open is:pr draft:false assignee:{s}"
    sq[(s, "review_requests")] = f"{R} is:open is:pr draft:false review-requested:{s}"
    sq[(s, "prs_authored")] = f"{R} is:open is:pr author:{s}"
scnt = counts(sq)
staff = [{"date": snap, "staff": s, **{m: scnt[(s, m)] for (ss, m) in sq if ss == s}} for s in STAFF]

# --- Response time to community issues & PRs ------------------------------------------
ITEM = """
  number title url createdAt state author { login __typename }
  comments(first: 50) { nodes { createdAt author { login } } }
"""
RESP_Q = f"""query($q: String!, $c: String) {{ search(type: ISSUE, query: $q, first: 50, after: $c) {{
  pageInfo {{ hasNextPage endCursor }}
  nodes {{
    ... on Issue {{ __typename {ITEM} }}
    ... on PullRequest {{ __typename isDraft {ITEM} reviews(first: 30) {{ nodes {{ submittedAt author {{ login }} }} }} }}
  }} }} }}"""

now = datetime.now(UTC)
response, waiting = [], []
for n in range(RESPONSE_WEEKS):
    start = last_sunday - timedelta(days=6 + 7 * n)
    end = start + timedelta(days=6)
    hours = {"issue": [], "pr": []}
    tallies = {"issue": [0, 0, 0], "pr": [0, 0, 0]}  # [community items, responded, responded within 48h]
    cursor = None
    while True:
        d = gql(RESP_Q, q=f"{R} created:{start}..{end}", **({"c": cursor} if cursor else {}))["search"]
        for it in d["nodes"]:
            if not it or not it.get("author"):
                continue
            login = it["author"]["login"]
            if it["author"]["__typename"] == "Bot" or login.endswith("[bot]") or login.lower() in STAFF_LC:
                continue
            kind = "pr" if it["__typename"] == "PullRequest" else "issue"
            if it.get("isDraft"):
                continue
            created = datetime.fromisoformat(it["createdAt"].replace("Z", "+00:00"))
            times = [c["createdAt"] for c in it["comments"]["nodes"] if c["author"] and c["author"]["login"].lower() in STAFF_LC]
            times += [r["submittedAt"] for r in (it.get("reviews") or {}).get("nodes", []) if r["author"] and r["author"]["login"].lower() in STAFF_LC and r["submittedAt"]]
            tallies[kind][0] += 1
            if times:
                first = min(datetime.fromisoformat(t.replace("Z", "+00:00")) for t in times)
                hours[kind].append((first - created).total_seconds() / 3600)
                tallies[kind][1] += 1
                tallies[kind][2] += hours[kind][-1] <= 48
            elif it["state"] == "OPEN" and (now - created).days >= 7:
                waiting.append({"number": it["number"], "kind": "PR" if kind == "pr" else "Issue", "title": it["title"],
                                "author": login, "opened": it["createdAt"][:10], "age_days": (now - created).days, "url": it["url"]})
        if not d["pageInfo"]["hasNextPage"]:
            break
        cursor = d["pageInfo"]["endCursor"]
    row = {"week": start.isoformat()}
    for kind, name in (("issue", "issues"), ("pr", "prs")):
        row[f"{name}_community"] = tallies[kind][0]
        row[f"{name}_responded"] = tallies[kind][1]
        row[f"{name}_within_2d"] = tallies[kind][2]
        row[f"{name}_median_hours"] = round(statistics.median(hours[kind]), 1) if hours[kind] else None
    response.append(row)
response.reverse()
waiting.sort(key=lambda w: -w["age_days"])


# --- Merge history and write ----------------------------------------------------------
def with_history(name, rows):
    if prev_dir and (p := prev_dir / name).exists():
        old = [r for r in json.loads(p.read_text()) if r["date"] != snap]
        return old + rows
    return rows


files = {
    "weekly.json": weekly,
    "queue.json": with_history("queue.json", queue),
    "staff.json": with_history("staff.json", staff),
    "response.json": response,
    "waiting.json": waiting,
}
for name, rows in files.items():
    (out_dir / name).write_text(json.dumps(rows, indent=1))
    print(name, len(rows))
