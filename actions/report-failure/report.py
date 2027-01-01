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


def gh(path, *args):
    out = subprocess.run(["gh", "api", path, *args], check=True, capture_output=True, text=True).stdout
    return json.loads(out) if out.strip() else None


def bad(jobs, needs, may_be_cancelled=None):
    """The jobs that went wrong, and those only GitHub had no machine for."""
    wrong, excused = [], []
    for job in jobs:
        if job["status"] != "completed" or job["conclusion"] in ("success", "skipped"):
            continue
        cancelled = job["conclusion"] == "cancelled"
        if cancelled and may_be_cancelled and re.search(may_be_cancelled, job["name"]):
            excused.append(job)
        else:
            wrong.append(job)
    if not wrong and not excused:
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
    issue = next((i["number"] for i in issues if i["title"] == args.title and "pull_request" not in i), None)
    if not wrong:
        # What did not run says nothing, so it closes nothing either.
        if issue and not excused and any(need["result"] == "success" for need in needs.values()):
            gh(f"{repo}/issues/{issue}/comments", "-f", f"body=Green again on {sha}: {url}")
            gh(f"{repo}/issues/{issue}", "-X", "PATCH", "-f", "state=closed")
            print(f"Closed #{issue}.")
        return
    parts = [f"{os.environ['GITHUB_WORKFLOW']} failed on {sha}: {url}"]
    for job in wrong:
        # A job has the same number as its check run, which holds its errors.
        notes = gh(f"{repo}/check-runs/{job['id']}/annotations?per_page=50") if job["id"] else []
        parts.append(describe(job, notes, os.environ['GITHUB_REPOSITORY']))
    body = "\n\n".join(parts)[:60000]
    print(body)
    if issue:
        gh(f"{repo}/issues/{issue}/comments", "-f", f"body={body}")
    else:
        gh(f"{repo}/issues", "-f", f"title={args.title}", "-f", f"body={body}")


if __name__ == "__main__":
    main()
