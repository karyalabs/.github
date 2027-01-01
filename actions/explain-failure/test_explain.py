#!/usr/bin/env python3
"""Tests explain.py on lines from real logs. Run:
python3 -B actions/explain-failure/test_explain.py"""

import contextlib
import io
import unittest
from unittest import mock

import explain

HEAD = """##[group]Run cargo test --workspace --locked
cargo test --workspace --locked
error: this is the command, not its output
shell: /usr/bin/bash -e {0}
##[endgroup]
"""
END = "##[error]Process completed with exit code 101.\n"


def log(text):
    return "".join(f"2026-12-31T20:00:00.1234567Z {line}\n" for line in (HEAD + text + END).splitlines())


class Explain(unittest.TestCase):
    def one(self, text):
        found = explain.explain(log(text))
        self.assertEqual(len(found), 1, found)
        return found[0]

    def test_rustc_and_clippy(self):
        text = self.one("\x1b[1m\x1b[91merror\x1b[0m: function `badly` is never used\n"
                        "  --> crates/a/src/lib.rs:52:4\n   |\n52 | fn badly( ) {}\n\n"
                        "error: could not compile `a` (lib) due to 1 previous error\n")
        self.assertTrue(text.startswith("error: function `badly` is never used\n  --> crates/a/src/lib.rs:52:4"))
        self.assertNotIn("could not compile", text)

    def test_an_error_printed_twice_is_said_once(self):
        self.one("error[E0425]: no `x`\n --> a.rs:1:1\n\nerror[E0425]: no `x`\n --> a.rs:1:1\n\n")

    def test_a_failed_test(self):
        text = self.one("test a::b ... FAILED\n\nfailures:\n\n---- a::b stdout ----\nchatter\n\n"
                        "thread 'a::b' (41) panicked at crates/a/tests/suite/b.rs:30:17:\nassertion failed\n  left: 1\n"
                        "note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace\n\n\n"
                        "failures:\n    a::b\n\ntest result: FAILED. 312 passed; 1 failed\n\n"
                        "error: test failed, to rerun pass `-p a --test suite`\n")
        self.assertEqual(text, "---- a::b stdout ----\nthread 'a::b' (41) panicked at crates/a/tests/suite/b.rs:30:17:\n"
                               "assertion failed\n  left: 1")

    def test_the_first_panic_and_numbers_in_it(self):
        text = self.one("---- a stdout ----\nthread 'a' (1) panicked at a.rs:1:1:\n640: Bounds { x: 1 }\n"
                        "stack backtrace:\n   0: std::x\n             at ./a.rs\n\nfailures:\n    a\n")
        self.assertTrue(text.endswith("640: Bounds { x: 1 }"), text)
        text = self.one("---- a stdout ----\nthread 'a' (1) panicked at a.rs:1:1:\nleft: 1\n\n"
                        "thread 'w' (2) panicked at w.rs:1:1:\nchannel closed\n\nfailures:\n    a\n")
        self.assertIn("left: 1", text)

    def test_cargo_says_why(self):
        text = self.one("error: failed to run custom build command for `a`\n\nCaused by:\n  no clang\n\nmore\n")
        self.assertIn("no clang", text)

    def test_only_the_step_that_failed(self):
        before = "##[group]Run a\na\n##[endgroup]\nerror: attempt 1 failed, trying again\nfine\n"
        found = explain.explain(before + "##[group]Run b\nb\n##[endgroup]\nValueError: no\n" + END)
        self.assertEqual(found, ["ValueError: no"])

    def test_every_failed_test(self):
        tests = "".join(f"---- t{n} stdout ----\nthread 't{n}' panicked at a.rs:{n}:1:\nno\n\n" for n in range(40))
        found = explain.explain(log(f"failures:\n\n{tests}failures:\n    t0\n"))
        self.assertEqual(len(found), explain.ERRORS + 1)
        self.assertEqual(found[-1], "… and 15 more errors")

    def test_rustfmt(self):
        text = self.one("Diff in /work/a/src/lib.rs:49:\n pub mod b;\n-fn c( ) {}\n+fn c() {}\n")
        self.assertIn("lib.rs:49", text)
        self.assertIn("+fn c() {}", text)

    def test_cargo_deny(self):
        entry = ("error[vulnerability]: {0}\n   ┌─ /work/Cargo.lock:{1}:1\n   │\n{1} │ zbus 5.1.0\n"
                 "   │ ━━━ security vulnerability detected\n   │\n   ├ ID: RUSTSEC-2026-{1}\n"
                 "   ├ Advisory: https://rustsec.org\n   ├ Solution: Upgrade to >={1}\n\n")
        found = explain.explain(log(entry.format("One", 828) + entry.format("Two", 854)))
        self.assertEqual(found, [f"error[vulnerability]: {name}\n┌─ /work/Cargo.lock:{n}:1\nID: RUSTSEC-2026-{n}\n"
                                 f"Solution: Upgrade to >={n}" for name, n in (("One", 828), ("Two", 854))])

    def test_flutter(self):
        found = explain.explain(log(
            "✅ /work/test/a_test.dart: works\n##[group]❌ /work/test/a_test.dart: breaks (failed)\n"
            "══╡ EXCEPTION CAUGHT BY FLUTTER TEST FRAMEWORK ╞═══\nThe following TestFailure was thrown:\n"
            "Expected: one\n  Actual: none\n\nWhen the exception was thrown, this was the stack:\n#4 main\n"
            "##[endgroup]\n##[error]138 tests passed, 1 failed.\n"))
        self.assertEqual(found, ["/work/test/a_test.dart: breaks (failed)\nThe following TestFailure was thrown:\n"
                                 "Expected: one\n  Actual: none", "138 tests passed, 1 failed."])

    def test_python(self):
        text = self.one("=" * 70 + "\nFAIL: test_a (__main__.Files.test_a)\n" + "-" * 70 +
                        "\nTraceback (most recent call last):\nAssertionError: 1 != 2\n\n" + "-" * 70 +
                        "\nRan 9 tests in 0.1s\n")
        self.assertIn("AssertionError: 1 != 2", text)

    def test_anything_else_is_the_end_of_its_step(self):
        self.assertEqual(self.one("not listed: onig_sys\nRun scripts/licenses and commit the list.\n"),
                         "not listed: onig_sys\nRun scripts/licenses and commit the list.")

    def test_each_job_gets_an_annotation(self):
        jobs = [{"id": n, "name": n, "conclusion": "failure", "html_url": "L",
                 "steps": [{"name": "test", "conclusion": "failure"}]} for n in ("linux", "deny")]
        many = "".join(f"error: {n}\n\n" for n in range(12))
        out = io.StringIO()
        with mock.patch.object(explain, "gh", side_effect=lambda path, text=False: (
                log(many if "linux" in path else "error: old\n\n") if text else {"jobs": jobs, "total_count": 2})), \
                mock.patch("sys.argv", ["explain.py", "--run", "a/b", "1"]), contextlib.redirect_stdout(out):
            explain.main()
        notes = [line for line in out.getvalue().splitlines() if line.startswith("::error")]
        self.assertEqual(len(notes), 10)
        self.assertIn("::error title=deny::error: old", notes)

    def test_a_log_cannot_give_the_runner_commands(self):
        job = {"id": 1, "name": "linux", "conclusion": "failure", "html_url": "L",
               "steps": [{"name": "test", "conclusion": "failure"}]}
        out = io.StringIO()
        with mock.patch.object(explain, "gh", side_effect=lambda path, text=False: (
                log("error: a\n::stop-commands::x\n ::add-mask::y\n##vso ##[add-path]/z\n\n") if text
                else {"jobs": [job], "total_count": 1})), \
                mock.patch("sys.argv", ["explain.py", "--run", "a/b", "1"]), contextlib.redirect_stdout(out):
            explain.main()
        commands = [line for line in out.getvalue().splitlines() if line.lstrip().startswith("::") or "##[" in line]
        self.assertEqual(len(commands), 1, commands)
        self.assertTrue(commands[0].startswith("::error title=linux::error: a%0A"))


if __name__ == "__main__":
    unittest.main()
