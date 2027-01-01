#!/usr/bin/env python3
"""Keeps one issue that says whether a workflow is failing (action.yml).

It looks at every job of the run, so a job that was cancelled because no machine
took it, or that ran out of time, counts as well: `if: failure()` stays quiet
about those. When something is wrong it opens the issue or comments on it, with
the errors of each job. When all is well again it closes the issue, so an open
one always means red now."""

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "explain-failure"))
import explain  # noqa: E402


def gh(path, method="GET", **fields):
    # The fields go through stdin: a long text is too long for a command line.
    more = ["-X", method, "--input", "-"] if fields else []
    done = subprocess.run(["gh", "api", path, *more], check=True, capture_output=True, text=True,
                          input=json.dumps(fields) if fields else None)
    return json.loads(done.stdout) if done.stdout.strip() else None


def bad(jobs, needs, may_be_cancelled=None):
    """The jobs that went wrong, and those only GitHub had no machine for."""
    wrong, excused = [], []
    for job in jobs:
        if job["status"] != "completed" or job["conclusion"] in ("success", "skipped"):
            continue
        # GitHub calls a job that ran out of time cancelled too, but that one ran.
        no_machine = job["conclusion"] == "cancelled" and not explain.ran(job)
        if no_machine and may_be_cancelled and re.search(may_be_cancelled, job["name"]):
            excused.append(job)
        else:
            wrong.append(job)
    failed = any(need["result"] == "failure" for need in needs.values())
    if not wrong and (failed or not excused):
        # The list of jobs and the results must agree. When they don't, believe
        # the worse one.
        wrong = [
            {"id": None, "name": name, "conclusion": need["result"], "steps": []}
            for name, need in needs.items()
            if need["result"] not in ("success", "skipped")
        ]
    return wrong, excused


def describe(job, annotations, repo):
    where, errors = explain.of_job(repo, job) if job["id"] else ("no step of it ran", [])
    lines = [f"**{job['name']}**: {job['conclusion']}, {where}"]
    if job.get("html_url"):
        lines[0] += f" ([log]({job['html_url']}))"
    # Some of it is in no log, such as a job that ran out of time.
    notes = [
        a["message"].strip() for a in annotations
        if a["annotation_level"] == "failure"
        and not a["message"].startswith("Process completed with exit code")
    ]
    for message in dict.fromkeys([*(n for n in notes if not any(n in e for e in errors)), *errors][:10]):
        # Five backticks, so a message that holds three or four stays inside.
        lines.append("`````text\n" + message[:1500] + "\n`````")
    return "\n".join(lines)


def annotations(repo, job):
    if not job["id"]:
        return []
    try:
        # A job has the same number as its check run.
        return gh(f"{repo}/check-runs/{job['id']}/annotations?per_page=50")
    except subprocess.CalledProcessError:
        return []  # Less to say, but the failure is still reported.


def is_later(repo, issue):
    """Whether this commit holds the one that was last seen red. An older run can
    end after a newer one, or be run again."""
    texts = [issue["body"] or ""]
    for page in range(1, issue["comments"] // 100 + 2):
        texts += [c["body"] or "" for c in gh(f"{repo}/issues/{issue['number']}/comments?per_page=100&page={page}")]
    red = [sha for text in texts for sha in re.findall(r"<!-- red at ([0-9a-f]{40}) -->", text)]
    if not red:
        return True
    return gh(f"{repo}/compare/{red[-1]}...{os.environ['GITHUB_SHA']}")["status"] in ("ahead", "identical")


def main():
    args = argparse.ArgumentParser()
    args.add_argument("title")
    args.add_argument("--may-be-cancelled")
    args = args.parse_args()
    repo = f"repos/{os.environ['GITHUB_REPOSITORY']}"
    run = os.environ["GITHUB_RUN_ID"]
    url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{run}"
    sha = os.environ["GITHUB_SHA"][:7]
    jobs, page = [], 1
    while True:
        found = gh(f"{repo}/actions/runs/{run}/jobs?per_page=100&page={page}")
        jobs += found["jobs"]
        if not found["jobs"] or len(jobs) >= found["total_count"]:
            break
        page += 1
    needs = json.loads(os.environ["NEEDS"])
    wrong, excused = bad(jobs, needs, args.may_be_cancelled)
    for job in excused:
        print(f"::warning::{job['name']} did not run: GitHub had no free machine.")
    issues = gh(f"{repo}/issues?state=open&per_page=100&creator=github-actions%5Bbot%5D")
    issue = next((i for i in issues if i["title"] == args.title and "pull_request" not in i), None)
    if not wrong:
        # What did not run says nothing, so it closes nothing either.
        green = not excused and any(need["result"] == "success" for need in needs.values())
        if issue and green and is_later(repo, issue):
            there = f"{repo}/issues/{issue['number']}"
            gh(f"{there}/comments", "POST", body=f"Green again on {sha}: {url}")
            gh(there, "PATCH", state="closed")
            print(f"Closed #{issue['number']}.")
        return
    parts = [f"{os.environ['GITHUB_WORKFLOW']} failed on {sha}: {url}\n<!-- red at {os.environ['GITHUB_SHA']} -->"]
    parts += [describe(job, annotations(repo, job), os.environ["GITHUB_REPOSITORY"]) for job in wrong]
    body = ""
    for part in parts:
        if len(body) + len(part) > 60000:
            body += "\n\nThere is more in the run."
            break
        body += "\n\n" + part
    body = body.strip()
    print(explain.quote(body))
    if issue:
        gh(f"{repo}/issues/{issue['number']}/comments", "POST", body=body)
    else:
        gh(f"{repo}/issues", "POST", title=args.title, body=body)


if __name__ == "__main__":
    main()
