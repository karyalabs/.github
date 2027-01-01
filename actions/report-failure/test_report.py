#!/usr/bin/env python3
"""Tests actions/report-failure/report.py with a stand-in for `gh`. Run:
python3 -B actions/report-failure/test_report.py"""

import json
import os
import pathlib
import subprocess
import tempfile
import unittest

REPORT = pathlib.Path(__file__).with_name("report.py")
GH = """#!/usr/bin/env python3
import json, pathlib, sys
here = pathlib.Path(__file__).parent
path, args = sys.argv[2], sys.argv[3:]
if args:
    with open(here / "sent", "a") as out:
        out.write(json.dumps([path, args[1], json.load(sys.stdin)]) + "\\n")
    sys.exit()
data = json.loads((here / "data").read_text())
if "/jobs?" in path:
    print(json.dumps({"total_count": len(data["jobs"]), "jobs": data["jobs"]}))
elif path.endswith("/logs"):
    print("2026-12-31T20:00:00.0000000Z error[E0061]: this function takes 1 argument\\n  --> src/a.rs:5:6")
elif "/comments?" in path:
    print(json.dumps([{"body": c} for c in data["comments"]]))
elif "/compare/" in path:
    print(json.dumps({"status": data["compare"]}))
elif "/annotations" in path:
    if data["annotations"] is None:
        sys.exit("HTTP 502")
    print(json.dumps(data["annotations"]))
else:
    print(json.dumps(data["issues"]))
"""
TITLE = "Master is failing"


def job(name, conclusion, step=None):
    status = "completed" if conclusion else "in_progress"
    steps = [{"name": step, "conclusion": conclusion}] if step else []
    return {"id": 1, "name": name, "status": status, "conclusion": conclusion, "steps": steps, "html_url": "L"}


class Report(unittest.TestCase):
    def run_it(self, jobs, needs=None, issues=(), annotations=(), args=(), comments=(), compare="ahead"):
        """What it sent to GitHub."""
        with tempfile.TemporaryDirectory() as tmp:
            here = pathlib.Path(tmp)
            (here / "gh").write_text(GH)
            (here / "gh").chmod(0o755)
            notes = annotations and [{"annotation_level": "failure", "message": m} for m in annotations]
            (here / "data").write_text(json.dumps({
                "jobs": [*jobs, job("report", None)],
                "issues": [{"number": n, "title": t, "body": "", "comments": len(comments)} for n, t in issues],
                "annotations": notes, "comments": comments, "compare": compare,
            }))
            env = {
                **os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "GITHUB_REPOSITORY": "a/b",
                "GITHUB_RUN_ID": "7", "GITHUB_SERVER_URL": "https://x", "GITHUB_SHA": "a" * 40,
                "GITHUB_WORKFLOW": "After merge",
                "NEEDS": json.dumps({k: {"result": v} for k, v in (needs or {"web": "success"}).items()}),
            }
            subprocess.run([REPORT, TITLE, *args], env=env, check=True, stdout=subprocess.PIPE)
            sent = here / "sent"
            return [json.loads(line) for line in sent.read_text().splitlines()] if sent.exists() else []

    def test_opens_an_issue_with_the_error(self):
        sent = self.run_it([job("web", "failure", "build")], annotations=["E0425", "Process completed with exit code 1."])
        self.assertEqual([s[0] for s in sent], ["repos/a/b/issues"])
        self.assertEqual(sent[0][2]["title"], TITLE)
        self.assertIn('**web**: failure, in "build"', sent[0][2]["body"])
        self.assertIn("E0425", sent[0][2]["body"])
        self.assertIn("E0061", sent[0][2]["body"])
        self.assertIn("src/a.rs:5:6", sent[0][2]["body"])
        self.assertNotIn("exit code", sent[0][2]["body"])

    def test_comments_on_the_open_one(self):
        sent = self.run_it([job("web", "failure")], issues=[(3, "Other"), (4, TITLE)])
        self.assertEqual([s[0] for s in sent], ["repos/a/b/issues/4/comments"])

    def test_a_job_no_machine_took_is_a_failure(self):
        for conclusion in ("cancelled", "timed_out", "abandoned"):
            self.assertEqual(len(self.run_it([job("linux", conclusion)])), 1, conclusion)

    def test_unless_it_may_be(self):
        args = ("--may-be-cancelled", "^build .iphone")
        iphone = job("build (iphone)", "cancelled")
        late = job("build (iphone)", "cancelled", "Build")
        # Nothing said, and nothing closed: it was not checked.
        self.assertEqual(self.run_it([iphone], needs={"build": "cancelled"}, issues=[(4, TITLE)], args=args), [])
        self.assertEqual(len(self.run_it([iphone, job("build (android)", "cancelled")], args=args)), 1)
        self.assertEqual(len(self.run_it([job("build (iphone)", "failure")], args=args)), 1)
        self.assertEqual(len(self.run_it([late], args=args)), 1, "it ran, and ran out of time")
        hidden = self.run_it([iphone], needs={"build": "cancelled", "web": "failure"}, args=args)
        self.assertEqual(len(hidden), 1)

    def test_says_so_even_when_github_does_not_answer(self):
        self.assertEqual(len(self.run_it([job("web", "failure", "build")], annotations=None)), 1)

    def test_a_long_report_arrives(self):
        jobs = [job(f"web {n}", "failure", "build") for n in range(200)]
        sent = self.run_it(jobs, annotations=["\u2501" * 1500 + "\0"])
        self.assertLess(len(sent[0][2]["body"]), 65536)

    def test_an_older_green_run_closes_nothing(self):
        red = [f"x <!-- red at {'b' * 40} -->"]
        green = {"jobs": [job("web", "success")], "issues": [(4, TITLE)], "comments": red}
        self.assertEqual(self.run_it(**green, compare="behind"), [])
        self.assertEqual(len(self.run_it(**green, compare="identical")), 2)

    def test_believes_the_results_when_the_list_looks_fine(self):
        self.assertEqual(len(self.run_it([job("web", "success")], needs={"web": "failure"})), 1)

    def test_closes_the_issue_when_green(self):
        sent = self.run_it([job("web", "success")], issues=[(4, TITLE)])
        self.assertEqual(sent[1], ["repos/a/b/issues/4", "PATCH", {"state": "closed"}])
        self.assertEqual(self.run_it([job("web", "success")]), [])
        partly = self.run_it([job("web", "success"), job("night", "skipped")],
                             needs={"web": "success", "night": "skipped"}, issues=[(4, TITLE)])
        self.assertEqual(len(partly), 2)
        skipped = self.run_it([job("web", "skipped")], needs={"web": "skipped"}, issues=[(4, TITLE)])
        self.assertEqual(skipped, [])


if __name__ == "__main__":
    unittest.main()
