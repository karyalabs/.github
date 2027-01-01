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
ASIDE = re.compile(r"\s*(note: run with `RUST_BACKTRACE|note: Some details are omitted|= note: `#\[)")
STEP = "##[group]Run "
STOPPED = re.compile(r"##\[error\](Process completed with exit code|The operation was canceled|The action .* has timed out)")


def gh(path, text=False):
    command = ["gh", "api", path]
    done = None
    if text:
        # A log has colors, which a newer gh refuses to print without this flag and
        # an older one doesn't know.
        done = subprocess.run([*command, "--allow-escape-sequences"], capture_output=True)
    if done is None or done.returncode:
        done = subprocess.run(command, check=True, capture_output=True)
    out = done.stdout.decode(errors="replace")
    return out if text else json.loads(out)


def clean(log):
    return [COLOR.sub("", TIME.sub("", line)).replace("\0", "").rstrip()[:WIDTH] for line in log.splitlines()]


def failed_steps(lines):
    """Only what the steps that failed printed: an earlier one may have said
    "error" and gone on."""
    start, kept = 0, []
    for at, line in enumerate(lines):
        if line.startswith(STEP):
            start = at
        elif STOPPED.match(line):
            kept += lines[start:at + 1]
            start = at + 1
    return kept or lines


def block(lines, start, ends):
    """The lines from `start` until one that `ends`."""
    found = [lines[start]]
    for at in range(start + 1, min(len(lines), start + 300)):
        line = lines[at]
        if line.startswith(("##[error]", "##[group]", "##[endgroup]")) or ends(at):
            break
        if not ASIDE.match(line):
            found.append(line)
    while found and not found[-1].strip():
        found.pop()
    if len(found) > LINES:
        found = found[:LINES] + [f"… {len(found) - LINES} more lines"]
    return "\n".join(found)


def explain(log):
    """The errors in a log, each a short text, none of them twice."""
    lines = failed_steps(clean(log))
    found = {}
    in_command = False
    skip_to = 0

    def ends_error(at):
        # Cargo gives its reasons after an empty line.
        return not lines[at].strip() and not (at + 1 < len(lines) and lines[at + 1].startswith("Caused by:"))

    def ends_test(at):
        return lines[at] in ("failures:", "stack backtrace:") or re.match(r"---- .+ ----$", lines[at])

    for at, line in enumerate(lines):
        text = None
        # The command itself is printed before it runs, and can look like output.
        if line.startswith(STEP):
            in_command = True
        elif line.startswith("##[endgroup]"):
            in_command = False
        if in_command or at < skip_to or NOISE.match(line):
            continue
        if re.match(r"error(\[[^\]]+\])?: ", line):
            text = block(lines, at, ends_error)
            if re.match(r"error\[[a-z-]+\]: ", line):
                # cargo-deny: as far as the next one, the place, the number and the cure.
                near = []
                for other in lines[at + 1:at + 200]:
                    if re.match(r"(error|warning)\b|##\[", other):
                        break
                    if re.search(r"├ (ID|Solution):|┌─ ", other):
                        near.append(other.strip(" │├└─"))
                if near:
                    text = "\n".join([line, *dict.fromkeys(near[:4])])
        elif re.match(r"---- .+ ----$", line):
            # From its first panic on: what it printed before is its own.
            first = at + 1
            while first < len(lines) and not ends_test(first) and not re.match(r"thread '.*' .*panicked at ", lines[first]):
                first += 1
            panicked = first < len(lines) and not ends_test(first)
            rest = block(lines, first, ends_test) if panicked else block(lines, at, ends_test).partition("\n")[2]
            text = f"{line}\n{rest}"
            skip_to = first + 1 if panicked else first
        elif line.startswith("Diff in "):
            text = block(lines, at, lambda i: lines[i].startswith("Diff in "))
        elif line.startswith("##[group]❌"):
            # Flutter folds each failure into a group of its own.
            first = at + 1
            while first < len(lines) and not lines[first].startswith("##[") and "EXCEPTION CAUGHT" not in lines[first]:
                first += 1
            if first == len(lines) or lines[first].startswith("##["):
                first = at
            rest = block(lines, first, lambda i: lines[i].startswith("When the exception")).partition("\n")[2]
            text = line.removeprefix("##[group]❌ ") + "\n" + rest
        elif re.match(r"(FAIL|ERROR): \S+ \(", line):
            text = block(lines, at, lambda i: re.match(r"={20}|Ran \d+ test", lines[i]))
        elif line.startswith("##[error]"):
            text = line.removeprefix("##[error]")
        if text:
            found[text] = True
    found = list(found)
    if not found:
        # What the step printed, after its command and environment.
        stop = next((i for i, l in enumerate(lines) if STOPPED.match(l)), len(lines))
        start = max((i + 1 for i in range(stop) if lines[i] == "##[endgroup]"), default=0)
        last = [l for l in lines[start:stop] if l.strip()][-LINES:]
        found = ["\n".join(last)] if last else []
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


def ran(job):
    """Whether a machine took it."""
    return any(s["conclusion"] not in (None, "skipped") or s.get("status") == "in_progress" for s in job["steps"])


def of_job(repo, job):
    """What a job died of. Never raises: it must not hide the failure itself."""
    if not ran(job):
        return "no step of it ran", []
    wrong = (s["name"] for s in job["steps"] if s["conclusion"] not in ("success", "skipped"))
    where = f'in "{next(wrong, "its end")}"'
    try:
        return where, explain(gh(f"repos/{repo}/actions/jobs/{job['id']}/logs", text=True))
    except Exception as error:  # noqa: BLE001
        said = getattr(error, "stderr", None)
        said = said.decode(errors="replace").strip() if said else repr(error)
        return where, [f"Its log could not be read: {said[:200]}"]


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
    summary, notes = [], []
    for job in failed_jobs(repo, run):
        where, errors = of_job(repo, job)
        summary.append(f"### {job['name']}: {job['conclusion']}, {where}\n\n[Log]({job['html_url']})\n")
        print(f"\n{job['name']}: {job['conclusion']}, {where}")
        for rank, error in enumerate(errors):
            # More backticks than any error has.
            summary.append(f"`````text\n{error}\n`````\n")
            print(quote(error))
            notes.append((rank, len(notes), job["name"], error))
    # GitHub keeps ten of a step, so each job's first comes before any second.
    # An annotation can be read without the log.
    for _, _, name, error in sorted(notes)[:10]:
        print(f"::error title={escape(name).replace(',', '%2C').replace(':', '%3A')}::{escape(error)}")
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a") as out:
            out.write("\n".join(summary)[:900_000])


if __name__ == "__main__":
    sys.exit(main())
