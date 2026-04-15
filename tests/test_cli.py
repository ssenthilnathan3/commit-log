from __future__ import annotations

import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from commit_log.cli import (
    analyze_commits,
    build_session_notes,
    build_sessions,
    cap_sessions_by_day,
    format_frappe_datetime,
    format_duration,
    normalize_base_url,
    parse_folder_input,
    parse_git_log_output,
    parse_user_datetime,
    resolve_repo_paths,
    Session,
)


class ParseUserDatetimeTests(unittest.TestCase):
    def test_date_start_of_day_defaults_to_utc(self) -> None:
        parsed = parse_user_datetime("2026-04-10", end_of_day=False)
        self.assertEqual(parsed, datetime(2026, 4, 10, 0, 0, tzinfo=timezone.utc))

    def test_date_end_of_day_defaults_to_utc(self) -> None:
        parsed = parse_user_datetime("2026-04-10", end_of_day=True)
        self.assertEqual(parsed, datetime(2026, 4, 10, 23, 59, 59, 999999, tzinfo=timezone.utc))


class ParseGitLogOutputTests(unittest.TestCase):
    def test_parses_numstat_output(self) -> None:
        stdout = """--COMMIT-LOG-ENTRY--
abc123
Dev
2026-04-10T09:30:00+00:00
Add parser
4\t1\tsrc/app.py
2\t0\ttests/test_app.py
"""
        commits = parse_git_log_output(stdout, Path("/tmp/repo-a"))
        self.assertEqual(len(commits), 1)
        self.assertEqual(commits[0].insertions, 6)
        self.assertEqual(commits[0].deletions, 1)
        self.assertEqual(commits[0].files, ("src/app.py", "tests/test_app.py"))
        self.assertEqual(commits[0].repo_name, "repo-a")


class BuildSessionsTests(unittest.TestCase):
    def test_groups_commits_within_max_gap(self) -> None:
        base = datetime(2026, 4, 10, 9, 0, tzinfo=timezone.utc)
        commits = parse_git_log_output(
            f"""--COMMIT-LOG-ENTRY--
aaa111
Dev
{base.isoformat()}
First
1\t0\tsrc/one.py
--COMMIT-LOG-ENTRY--
bbb222
Dev
{(base + timedelta(minutes=30)).isoformat()}
Second
1\t0\tsrc/two.py
""",
            Path("/tmp/repo-a"),
        )
        sessions = build_sessions(
            commits,
            max_gap=timedelta(minutes=90),
            min_commit_duration=timedelta(minutes=15),
        )
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].duration, timedelta(minutes=30))

    def test_single_commit_session_uses_min_duration(self) -> None:
        base = datetime(2026, 4, 10, 9, 0, tzinfo=timezone.utc)
        commits = parse_git_log_output(
            f"""--COMMIT-LOG-ENTRY--
aaa111
Dev
{base.isoformat()}
Only
1\t0\tsrc/one.py
""",
            Path("/tmp/repo-a"),
        )
        sessions = build_sessions(
            commits,
            max_gap=timedelta(minutes=90),
            min_commit_duration=timedelta(minutes=15),
        )
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].duration, timedelta(minutes=15))

    def test_cap_sessions_by_day_limits_total_to_24_hours(self) -> None:
        base = datetime(2026, 4, 10, 0, 0, tzinfo=timezone.utc)
        sessions = [
            Session(start=base, end=base + timedelta(hours=20), commits=tuple()),
            Session(
                start=base + timedelta(hours=10),
                end=base + timedelta(hours=20),
                commits=tuple(),
            ),
        ]
        capped_sessions, capped_days = cap_sessions_by_day(sessions, daily_cap=timedelta(hours=24))
        total = sum((session.duration for session in capped_sessions), timedelta())
        self.assertEqual(total, timedelta(hours=24))
        self.assertEqual(capped_days, ["2026-04-10"])


class ResolveRepoPathsTests(unittest.TestCase):
    def init_repo(self, path: Path) -> None:
        subprocess.run(["git", "init", str(path)], check=True, capture_output=True, text=True)

    def test_resolves_from_parent_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            repo = base / "repo-a"
            repo.mkdir()
            self.init_repo(repo)
            resolved = resolve_repo_paths(["repo-a"], base)
            self.assertEqual(resolved, [repo.resolve()])

    def test_resolves_sibling_repo_when_called_inside_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            repo_a = base / "repo-a"
            repo_b = base / "repo-b"
            repo_a.mkdir()
            repo_b.mkdir()
            self.init_repo(repo_a)
            self.init_repo(repo_b)
            resolved = resolve_repo_paths(["repo-b"], repo_a)
            self.assertEqual(resolved, [repo_b.resolve()])


class InteractiveHelpersTests(unittest.TestCase):
    def test_build_session_notes_contains_commit_summary(self) -> None:
        base = datetime(2026, 4, 10, 9, 0, tzinfo=timezone.utc)
        commits = parse_git_log_output(
            f"""--COMMIT-LOG-ENTRY--
aaa111
Dev
{base.isoformat()}
Only
1\t0\tsrc/one.py
""",
            Path("/tmp/repo-a"),
        )
        session = build_sessions(
            commits,
            max_gap=timedelta(minutes=90),
            min_commit_duration=timedelta(minutes=15),
        )[0]
        notes = build_session_notes(session, ["src"])
        self.assertIn("Logged from git commits via commit-log.", notes)
        self.assertIn("aaa111", notes)
        self.assertIn("Only", notes)

    def test_parse_folder_input_handles_commas(self) -> None:
        self.assertEqual(parse_folder_input("repo-a, repo-b"), ["repo-a", "repo-b"])

    def test_parse_folder_input_handles_spaces(self) -> None:
        self.assertEqual(parse_folder_input("repo-a repo-b"), ["repo-a", "repo-b"])

    def test_normalize_base_url_adds_https_for_bare_host(self) -> None:
        self.assertEqual(normalize_base_url("erp.example.com"), "https://erp.example.com")

    def test_normalize_base_url_rejects_placeholders(self) -> None:
        with self.assertRaises(RuntimeError):
            normalize_base_url("<base_url>")

    def test_analyze_commits_filters_trivial_commits_and_warns(self) -> None:
        base = datetime(2026, 4, 10, 9, 0, tzinfo=timezone.utc)
        commits = parse_git_log_output(
            f"""--COMMIT-LOG-ENTRY--
aaa111
Dev
{base.isoformat()}
Tiny one
1\t0\tsrc/one.py
--COMMIT-LOG-ENTRY--
bbb222
Dev
{(base + timedelta(minutes=5)).isoformat()}
Tiny two
1\t0\tsrc/two.py
--COMMIT-LOG-ENTRY--
ccc333
Dev
{(base + timedelta(minutes=10)).isoformat()}
Tiny three
1\t0\tsrc/three.py
--COMMIT-LOG-ENTRY--
ddd444
Dev
{(base + timedelta(minutes=15)).isoformat()}
Tiny four
1\t0\tsrc/four.py
--COMMIT-LOG-ENTRY--
eee555
Dev
{(base + timedelta(minutes=20)).isoformat()}
Tiny five
1\t0\tsrc/five.py
--COMMIT-LOG-ENTRY--
fff666
Dev
{(base + timedelta(minutes=30)).isoformat()}
Real work
5\t2\tsrc/six.py
""",
            Path("/tmp/repo-a"),
        )
        analysis = analyze_commits(
            commits,
            max_gap=timedelta(minutes=90),
            min_commit_duration=timedelta(minutes=15),
        )
        self.assertEqual(len(analysis.kept_commits), 1)
        self.assertEqual(len(analysis.filtered_trivial_commits), 5)
        self.assertTrue(any("Ignored 5 trivial commits" in warning for warning in analysis.warnings))
        self.assertTrue(any("Suspicious pattern" in warning for warning in analysis.warnings))


class FormatDurationTests(unittest.TestCase):
    def test_formats_hours_and_minutes(self) -> None:
        self.assertEqual(format_duration(timedelta(minutes=125)), "2h 5m")

    def test_formats_frappe_datetime(self) -> None:
        value = datetime(2026, 4, 1, 10, 43, 9, tzinfo=timezone.utc)
        self.assertEqual(format_frappe_datetime(value), "2026-04-01 10:43:09")


if __name__ == "__main__":
    unittest.main()
