#!/usr/bin/env python3
"""The few lines of a failed job's log that say what went wrong (action.yml).

    explain.py --log FILE          try it on a saved log
    explain.py --run OWNER/REPO ID every failed job of a run

It knows the output of rustc, clippy, rustfmt, cargo test, cargo-deny, Flutter's
tests and Python's. Of anything else it takes the end of the step that failed. It
only reads logs: what passes and fails is decided by the jobs themselves."""

import argparse
import json
import os
import re
import subprocess
import sys

LINES = 14  # of one error
ERRORS = 25  # of one job
WIDTH = 400  # of one line

TIME = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ?")
COLOR = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# Rust's last words repeat what came before them.
NOISE = re.compile(
    r"error: (could not compile|test failed|aborting due to|\d+ targets? failed|process didn't exit)"
    r"|error: build failed|error: `.*` failed|##\[error\]Process completed with exit code"
)
BACKTRACE = re.compile(r"\s*(\d+: |at /|at \./|stack backtrace|note: run with|note: Some details)")
WARNED = re.compile(r"\s*= note: `#\[")


def gh(path, text=False):
    done = subprocess.run(["gh", "api", path], check=True, capture_output=True)
    out = done.stdout.decode(errors="replace")
    return out if text else json.loads(out)


def clean(log):
    return [COLOR.sub("", TIME.sub("", line)).rstrip()[:WIDTH] for line in log.splitlines()]


def block(lines, start, ends):
    """The lines from `start` until one that `ends`, without a backtrace."""
    found = [lines[start]]
    for line in lines[start + 1:]:
        if ends(line) or line.startswith(("##[error]", "##[group]", "##[endgroup]")):
            break
        if not BACKTRACE.match(line) and not WARNED.match(line):
            found.append(line)
    while found and not found[-1].strip():
        found.pop()
    if len(found) > LINES:
        found = found[:LINES] + [f"… {len(found) - LINES} more lines"]
    return "\n".join(found)


def rust_test(lines, at):
    """A failed test's output, from its panic on when it says much before."""
    end = next(
        (i for i in range(at + 1, len(lines)) if re.match(r"---- .* ----$|failures:$|##\[", lines[i])), len(lines)
    )
    panics = [i for i in range(at, end) if re.match(r"thread '.*' .*panicked at ", lines[i])]
    own = lines[:at + 1] + lines[panics[-1]:end] if panics else lines[:end]
    return block(own, at, lambda _: False)


def explain(log):
    """The errors in a log, each a short text, none of them twice."""
    lines, found = clean(log), []
    in_command = False
    for at, line in enumerate(lines):
        text = None
        # The command itself is printed before it runs, and can look like output.
        if line.startswith("##[group]Run "):
            in_command = True
        elif line.startswith("##[endgroup]"):
            in_command = False
        if in_command or NOISE.match(line):
            continue
        if re.match(r"error(\[[^\]]+\])?: ", line):
            deny = re.match(r"error\[(vulnerability|unmaintained|unsound|yanked|banned|rejected|[a-z-]+)\]", line)
            if deny:
                # As far as the next one.
                end = next((i for i in range(at + 1, len(lines)) if re.match(r"(error|warning)\b|##\[", lines[i])), len(lines))
                whole = lines[at:end]
                keep = [l.strip(" │├└─") for l in whole if re.search(r"├ (ID|Solution):|lock file|┌─ ", l)]
                text = "\n".join([line, *dict.fromkeys(keep[:4])])
            else:
                text = block(lines, at, lambda l: not l.strip())
        elif re.match(r"---- .+ (stdout )?----$", line):
            text = rust_test(lines, at)
        elif line.startswith("Diff in "):
            text = block(lines, at, lambda l: l.startswith("Diff in "))
        elif line.startswith("##[group]❌"):
            # Flutter folds each failure into a group of its own.
            end = next((i for i in range(at + 1, len(lines)) if lines[i].startswith("##[")), len(lines))
            thrown = next((i for i in range(at, end) if "EXCEPTION CAUGHT" in lines[i]), at)
            own = [line.removeprefix("##[group]❌ "), *lines[thrown + 1:end]]
            text = block(own, 0, lambda l: l.startswith("When the exception"))
        elif re.match(r"(FAIL|ERROR): \S+ \(", line):
            text = block(lines, at, lambda l: re.match(r"={20}|Ran \d+ test", l))
        elif line.startswith("##[error]"):
            text = line.removeprefix("##[error]")
        elif re.match(r"::error.*::", line):
            text = line
        if text and text not in found:
            found.append(text)
    if not found:
        stop = next((i for i, l in enumerate(lines) if NOISE.match(l) and l.startswith("##[error]")), len(lines))
        # What the last step printed, after its command and environment.
        start = max((i + 1 for i in range(stop) if lines[i] == "##[endgroup]"), default=0)
        found = ["\n".join([l for l in lines[start:stop] if l.strip()][-LINES:])]
    if len(found) > ERRORS:
        found = found[:ERRORS] + [f"… and {len(found) - ERRORS} more errors"]
    return found


def failed_jobs(repo, run):
    jobs, page = [], 1
    while True:
        part = gh(f"repos/{repo}/actions/runs/{run}/jobs?per_page=100&page={page}")
        jobs += part["jobs"]
        if not part["jobs"] or len(jobs) >= part["total_count"]:
            return [j for j in jobs if j["conclusion"] not in (None, "success", "skipped")]
        page += 1


def of_job(repo, job):
    """What a job died of. Never raises: it must not hide the failure itself."""
    step = next((s["name"] for s in job["steps"] if s["conclusion"] in ("failure", "cancelled")), None)
    if not step:
        return "no step of it ran", []
    try:
        return f'in "{step}"', explain(gh(f"repos/{repo}/actions/jobs/{job['id']}/logs", text=True))
    except subprocess.CalledProcessError as error:
        return f'in "{step}"', [f"Its log could not be read: {error.stderr.decode(errors='replace').strip()[:200]}"]


def escape(text):
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def quote(text):
    """Printed so that the runner takes no line of it for a command of its own."""
    return "\n".join("| " + line.replace("##[", "# #[") for line in text.splitlines())


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--log")
    args.add_argument("--run", nargs=2, metavar=("REPO", "ID"))
    args = args.parse_args()
    if args.log:
        print("\n\n".join(explain(open(args.log, encoding="utf-8", errors="replace").read())))
        return
    repo, run = args.run
    summary, shown = [], 0
    for job in failed_jobs(repo, run):
        where, errors = of_job(repo, job)
        summary.append(f"### {job['name']}: {job['conclusion']}, {where}\n\n[Log]({job['html_url']})\n")
        print(f"\n{job['name']}: {job['conclusion']}, {where}")
        for error in errors:
            # More backticks than any error has.
            summary.append(f"`````text\n{error}\n`````\n")
            print(quote(error))
            # GitHub keeps ten of a step. An annotation can be read without
            # the log, and without signing in.
            if shown < 10:
                shown += 1
                print(f"::error title={escape(job['name']).replace(',', '%2C').replace(':', '%3A')}::{escape(error)}")
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a") as out:
            out.write("\n".join(summary)[:900_000])


if __name__ == "__main__":
    sys.exit(main())
