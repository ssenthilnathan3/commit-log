from __future__ import annotations

import argparse
import getpass
import http.cookiejar
import json
import os
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib import error, parse, request

from cryptography.fernet import Fernet, InvalidToken

APP_DIR = Path.home() / ".commit-log"
CONFIG_PATH = APP_DIR / "config.json"
KEY_PATH = APP_DIR / "credentials.key"
USE_COLOR = sys.stdout.isatty()
LOG_TIME_ENDPOINTS = [
    "task_management.time_log.log_time",
]
TRIVIAL_CHANGE_THRESHOLD = 2
SUSPICIOUS_TINY_CHANGE_THRESHOLD = 5
SUSPICIOUS_TINY_COMMITS_PER_DAY = 5
DAILY_ACTIVE_TIME_CAP = timedelta(hours=24)
ASCII_ART = r"""
  ____                           _ _     _
 / ___|___  _ __ ___  _ __ ___  (_) |_  | |    ___   __ _
| |   / _ \| '_ ` _ \| '_ ` _ \ | | __| | |   / _ \ / _` |
| |__| (_) | | | | | | | | | | || | |_  | |__| (_) | (_| |
 \____\___/|_| |_| |_|_| |_| |_||_|\__| |_____\___/ \__, |
                                                    |___/
"""


@dataclass(frozen=True)
class Commit:
    repo_path: str
    repo_name: str
    sha: str
    author: str
    committed_at: datetime
    subject: str
    files: tuple[str, ...]
    insertions: int
    deletions: int


@dataclass(frozen=True)
class Session:
    start: datetime
    end: datetime
    commits: tuple[Commit, ...]

    @property
    def duration(self) -> timedelta:
        return self.end - self.start


@dataclass(frozen=True)
class FrappeLogResult:
    session: Session
    response: dict[str, Any]


@dataclass(frozen=True)
class InteractiveConfig:
    from_dt: datetime
    to_dt: datetime
    folder_inputs: list[str]
    author: str | None
    approve_log: bool
    frappe_base_url: str | None
    frappe_user: str | None
    frappe_password: str | None
    task_id: str | None


@dataclass(frozen=True)
class AnalysisSummary:
    kept_commits: list[Commit]
    filtered_trivial_commits: list[Commit]
    sessions: list[Session]
    warnings: list[str]
    capped_days: list[str]


def colorize(text: str, color: str) -> str:
    if not USE_COLOR:
        return text
    codes = {
        "red": "31",
        "green": "32",
        "yellow": "33",
        "blue": "34",
        "magenta": "35",
        "cyan": "36",
        "bold": "1",
    }
    code = codes.get(color)
    if not code:
        return text
    return f"\033[{code}m{text}\033[0m"


def print_banner() -> None:
    print(colorize(ASCII_ART.rstrip("\n"), "cyan"))
    print(colorize("Interactive git time log + Frappe submission", "bold"))
    print()


def print_status(message: str, *, color: str = "cyan") -> None:
    print(colorize(message, color))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="commit-log",
        description="Interactive CLI for generating developer time logs from git commits.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output the final report as JSON.",
    )
    return parser.parse_args(argv)


def parse_user_datetime(raw: str, *, end_of_day: bool) -> datetime:
    if "T" not in raw and " " not in raw:
        parsed_date = date.fromisoformat(raw)
        parsed_time = time.max if end_of_day else time.min
        parsed = datetime.combine(parsed_date, parsed_time)
    else:
        parsed = datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def normalize_base_url(raw: str) -> str:
    value = raw.strip()
    if not value:
        raise RuntimeError("ERP base URL is required")
    if "<" in value or ">" in value:
        raise RuntimeError("ERP base URL must be a real URL, not a placeholder")
    if "://" not in value:
        value = f"https://{value}"

    parsed_url = parse.urlparse(value)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise RuntimeError("ERP base URL must start with http:// or https:// and include a host")
    return value.rstrip("/")


def is_git_repo(path: Path) -> bool:
    result = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0 and result.stdout.strip() == "true"


def run_git_log(
    repo: Path,
    from_dt: datetime,
    to_dt: datetime,
    author: str | None,
) -> list[Commit]:
    pretty_prefix = "--COMMIT-LOG-ENTRY--"
    format_string = f"{pretty_prefix}%n%H%n%an%n%aI%n%s"
    cmd = [
        "git",
        "-C",
        str(repo),
        "log",
        "--reverse",
        "--date=iso-strict",
        f"--since={from_dt.isoformat()}",
        f"--until={to_dt.isoformat()}",
        f"--pretty=format:{format_string}",
        "-w",
        "--numstat",
    ]
    if author:
        cmd.insert(5, f"--author={author}")

    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        message = result.stderr.strip() or "git log failed"
        raise RuntimeError(message)
    return parse_git_log_output(result.stdout, repo)


def parse_git_log_output(stdout: str, repo: Path) -> list[Commit]:
    entries = [chunk.strip() for chunk in stdout.split("--COMMIT-LOG-ENTRY--") if chunk.strip()]
    commits: list[Commit] = []
    for entry in entries:
        lines = entry.splitlines()
        if len(lines) < 4:
            continue
        sha, author, committed_at_raw, subject, *rest = lines
        files: list[str] = []
        insertions = 0
        deletions = 0
        for line in rest:
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            added_raw, deleted_raw, file_path = parts
            if added_raw.isdigit():
                insertions += int(added_raw)
            if deleted_raw.isdigit():
                deletions += int(deleted_raw)
            files.append(file_path)
        commits.append(
            Commit(
                repo_path=str(repo.resolve()),
                repo_name=repo.resolve().name,
                sha=sha,
                author=author,
                committed_at=datetime.fromisoformat(committed_at_raw).astimezone(timezone.utc),
                subject=subject,
                files=tuple(files),
                insertions=insertions,
                deletions=deletions,
            )
        )
    return commits


def resolve_repo_paths(folder_args: list[str], cwd: Path) -> list[Path]:
    search_roots = [cwd]
    if is_git_repo(cwd):
        parent = cwd.parent
        if parent not in search_roots:
            search_roots.append(parent)

    resolved: list[Path] = []
    seen: set[Path] = set()
    missing: list[str] = []
    invalid: list[str] = []

    for raw in folder_args:
        raw_path = Path(raw).expanduser()
        candidates = [raw_path] if raw_path.is_absolute() else [root / raw_path for root in search_roots]
        chosen: Path | None = None
        for candidate in candidates:
            if candidate.exists():
                chosen = candidate.resolve()
                break
        if chosen is None:
            missing.append(raw)
            continue
        if not is_git_repo(chosen):
            invalid.append(raw)
            continue
        if chosen not in seen:
            seen.add(chosen)
            resolved.append(chosen)

    if missing:
        raise RuntimeError(f"Repository folders not found: {', '.join(missing)}")
    if invalid:
        raise RuntimeError(f"Not git repositories: {', '.join(invalid)}")
    if not resolved:
        raise RuntimeError("No repository folders resolved")
    return resolved


def collect_commits(
    repo_paths: list[Path],
    from_dt: datetime,
    to_dt: datetime,
    author: str | None,
) -> list[Commit]:
    commits: list[Commit] = []
    for repo in repo_paths:
        commits.extend(run_git_log(repo, from_dt, to_dt, author))
    commits.sort(key=lambda commit: commit.committed_at)
    return commits


def is_trivial_commit(commit: Commit) -> bool:
    return (commit.insertions + commit.deletions) < TRIVIAL_CHANGE_THRESHOLD


def filter_trivial_commits(commits: list[Commit]) -> tuple[list[Commit], list[Commit]]:
    kept: list[Commit] = []
    filtered: list[Commit] = []
    for commit in commits:
        if is_trivial_commit(commit):
            filtered.append(commit)
        else:
            kept.append(commit)
    return kept, filtered


def build_sessions(
    commits: list[Commit],
    *,
    max_gap: timedelta,
    min_commit_duration: timedelta,
) -> list[Session]:
    if not commits:
        return []

    sessions: list[Session] = []
    current_commits: list[Commit] = [commits[0]]
    current_start = commits[0].committed_at
    current_end = commits[0].committed_at + min_commit_duration

    for commit in commits[1:]:
        previous = current_commits[-1]
        gap = commit.committed_at - previous.committed_at
        if gap <= max_gap:
            current_commits.append(commit)
            current_end = commit.committed_at
            continue
        sessions.append(Session(start=current_start, end=current_end, commits=tuple(current_commits)))
        current_commits = [commit]
        current_start = commit.committed_at
        current_end = commit.committed_at + min_commit_duration

    sessions.append(Session(start=current_start, end=current_end, commits=tuple(current_commits)))
    return sessions


def split_session_by_day(session: Session) -> list[Session]:
    pieces: list[Session] = []
    current_start = session.start
    while current_start.date() < session.end.date():
        day_end = datetime.combine(
            current_start.date(),
            time.max,
            tzinfo=current_start.tzinfo,
        )
        pieces.append(Session(start=current_start, end=day_end, commits=session.commits))
        current_start = day_end + timedelta(microseconds=1)
    pieces.append(Session(start=current_start, end=session.end, commits=session.commits))
    return pieces


def cap_sessions_by_day(
    sessions: list[Session],
    *,
    daily_cap: timedelta,
) -> tuple[list[Session], list[str]]:
    capped_sessions: list[Session] = []
    capped_days: set[str] = set()
    used_by_day: dict[str, timedelta] = defaultdict(timedelta)

    for session in sessions:
        for piece in split_session_by_day(session):
            day_key = piece.start.date().isoformat()
            remaining = daily_cap - used_by_day[day_key]
            if remaining <= timedelta():
                capped_days.add(day_key)
                continue
            duration = piece.duration
            if duration > remaining:
                capped_sessions.append(
                    Session(
                        start=piece.start,
                        end=piece.start + remaining,
                        commits=piece.commits,
                    )
                )
                used_by_day[day_key] += remaining
                capped_days.add(day_key)
            else:
                capped_sessions.append(piece)
                used_by_day[day_key] += duration

    return capped_sessions, sorted(capped_days)


def collect_warnings(
    raw_commits: list[Commit],
    filtered_trivial_commits: list[Commit],
    sessions: list[Session],
    capped_days: list[str],
) -> list[str]:
    warnings: list[str] = []
    if filtered_trivial_commits:
        warnings.append(
            f"Ignored {len(filtered_trivial_commits)} trivial commits below {TRIVIAL_CHANGE_THRESHOLD} total line changes."
        )

    tiny_by_day: dict[str, int] = defaultdict(int)
    for commit in raw_commits:
        if (commit.insertions + commit.deletions) <= SUSPICIOUS_TINY_CHANGE_THRESHOLD:
            tiny_by_day[commit.committed_at.date().isoformat()] += 1
    suspicious_days = sorted(
        day for day, count in tiny_by_day.items() if count >= SUSPICIOUS_TINY_COMMITS_PER_DAY
    )
    if suspicious_days:
        warnings.append(
            "Suspicious pattern: high volume of tiny commits on "
            + ", ".join(suspicious_days)
            + "."
        )

    single_commit_sessions = sum(1 for session in sessions if len(session.commits) == 1)
    if single_commit_sessions >= 5:
        warnings.append(
            f"Suspicious pattern: {single_commit_sessions} single-commit sessions received minimum-time credit."
        )

    if capped_days:
        warnings.append(
            "Daily cap applied on " + ", ".join(capped_days) + " to keep estimated time at or below 24h."
        )
    return warnings


def analyze_commits(
    commits: list[Commit],
    *,
    max_gap: timedelta,
    min_commit_duration: timedelta,
) -> AnalysisSummary:
    kept_commits, filtered_trivial_commits = filter_trivial_commits(commits)
    sessions = build_sessions(
        kept_commits,
        max_gap=max_gap,
        min_commit_duration=min_commit_duration,
    )
    capped_sessions, capped_days = cap_sessions_by_day(sessions, daily_cap=DAILY_ACTIVE_TIME_CAP)
    warnings = collect_warnings(commits, filtered_trivial_commits, capped_sessions, capped_days)
    return AnalysisSummary(
        kept_commits=kept_commits,
        filtered_trivial_commits=filtered_trivial_commits,
        sessions=capped_sessions,
        warnings=warnings,
        capped_days=capped_days,
    )


def format_duration(delta: timedelta) -> str:
    total_minutes = max(int(delta.total_seconds() // 60), 0)
    hours, minutes = divmod(total_minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def build_text_report(
    repo_paths: list[Path],
    from_dt: datetime,
    to_dt: datetime,
    folders: list[str],
    commits: list[Commit],
    sessions: list[Session],
    warnings: list[str] | None = None,
    filtered_trivial_count: int = 0,
) -> str:
    total_duration = sum((session.duration for session in sessions), timedelta())
    by_day: dict[str, dict[str, object]] = defaultdict(lambda: {"sessions": [], "commits": []})
    for session in sessions:
        by_day[session.start.date().isoformat()]["sessions"].append(session)
    for commit in commits:
        by_day[commit.committed_at.date().isoformat()]["commits"].append(commit)

    lines = [
        f"Repositories: {', '.join(str(repo) for repo in repo_paths)}",
        f"Range: {from_dt.isoformat()} to {to_dt.isoformat()}",
        f"Selected folders: {', '.join(folders)}",
        "",
        f"Estimated active time: {format_duration(total_duration)}",
        f"Commit count: {len(commits)}",
        f"Trivial commits ignored: {filtered_trivial_count}",
    ]

    if not commits:
        lines.append("")
        lines.append("No matching commits found.")
        return "\n".join(lines)

    if warnings:
        lines.extend(["", "Warnings:"])
        lines.extend([f"  - {warning}" for warning in warnings])

    for day in sorted(by_day):
        day_sessions = by_day[day]["sessions"]
        day_commits = by_day[day]["commits"]
        day_duration = sum((session.duration for session in day_sessions), timedelta())
        lines.extend(
            [
                "",
                f"{day} | {format_duration(day_duration)} | {len(day_commits)} commits",
            ]
        )
        for session in day_sessions:
            start = session.start.strftime("%H:%M")
            end = session.end.strftime("%H:%M")
            lines.append(f"  {start} - {end} | {format_duration(session.duration)}")
        for commit in day_commits:
            changed = f" (+{commit.insertions}/-{commit.deletions})"
            lines.append(
                f"  - [{commit.repo_name}] {commit.sha[:7]} {commit.committed_at.strftime('%H:%M')} {commit.subject}{changed}"
            )
    return "\n".join(lines)


def build_json_report(
    repo_paths: list[Path],
    from_dt: datetime,
    to_dt: datetime,
    folders: list[str],
    commits: list[Commit],
    sessions: list[Session],
    warnings: list[str] | None = None,
    filtered_trivial_count: int = 0,
    logged_results: list[FrappeLogResult] | None = None,
) -> str:
    total_duration = sum((session.duration for session in sessions), timedelta())
    payload = {
        "repositories": [str(repo.resolve()) for repo in repo_paths],
        "from_date": from_dt.isoformat(),
        "to_date": to_dt.isoformat(),
        "selected_folders": folders,
        "estimated_active_minutes": int(total_duration.total_seconds() // 60),
        "commit_count": len(commits),
        "trivial_commits_ignored": filtered_trivial_count,
        "warnings": warnings or [],
        "sessions": [
            {
                "start": session.start.isoformat(),
                "end": session.end.isoformat(),
                "duration_minutes": int(session.duration.total_seconds() // 60),
                "commits": [
                    {
                        "repo": commit.repo_name,
                        "sha": commit.sha,
                    }
                    for commit in session.commits
                ],
            }
            for session in sessions
        ],
        "commits": [
            {
                "repo_path": commit.repo_path,
                "repo_name": commit.repo_name,
                "sha": commit.sha,
                "author": commit.author,
                "committed_at": commit.committed_at.isoformat(),
                "subject": commit.subject,
                "insertions": commit.insertions,
                "deletions": commit.deletions,
            }
            for commit in commits
        ],
        "frappe_log_results": [
            {
                "session_start": result.session.start.isoformat(),
                "session_end": result.session.end.isoformat(),
                "response": result.response,
            }
            for result in (logged_results or [])
        ],
    }
    return json.dumps(payload, indent=2)


def build_session_notes(session: Session, folders: list[str]) -> str:
    lines = [
        "Logged from git commits via commit-log.",
        f"Selected folders: {', '.join(folders)}",
        "Commits:",
    ]
    for commit in session.commits:
        timestamp = commit.committed_at.strftime("%Y-%m-%d %H:%M UTC")
        lines.append(f"- [{commit.repo_name}] {timestamp} {commit.sha[:7]} {commit.subject}")
    return "\n".join(lines)


def format_frappe_datetime(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def build_frappe_opener(base_url: str, user: str, password: str) -> request.OpenerDirector:
    base_url = normalize_base_url(base_url)
    cookie_jar = http.cookiejar.CookieJar()
    opener = request.build_opener(request.HTTPCookieProcessor(cookie_jar))
    query = parse.urlencode({"usr": user, "pwd": password})
    login_url = f"{base_url.rstrip('/')}/api/method/login?{query}"
    req = request.Request(login_url, method="GET", headers={"Accept": "application/json"})
    try:
        with opener.open(req) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Failed to login to Frappe: HTTP {exc.code} {body}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"Failed to connect to Frappe: {exc.reason}") from exc

    if payload.get("message") != "Logged In":
        raise RuntimeError(f"Unexpected login response from Frappe: {payload}")
    return opener


def fetch_frappe_csrf_token(base_url: str, opener: request.OpenerDirector) -> str:
    csrf_url = f"{base_url.rstrip('/')}/api/method/core.api.csrf.token"
    req = request.Request(csrf_url, method="GET", headers={"Accept": "application/json"})
    try:
        with opener.open(req) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Failed to fetch CSRF token: HTTP {exc.code} {body}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"Failed to connect to Frappe: {exc.reason}") from exc

    token = payload.get("message", {}).get("csrf_token")
    if not token:
        raise RuntimeError("Frappe CSRF token response did not include csrf_token")
    return token


def fetch_assigned_tasks(base_url: str, opener: request.OpenerDirector) -> list[dict[str, Any]]:
    query = parse.urlencode({"not_completed": 1, "page_size": 100})
    url = f"{base_url.rstrip('/')}/api/method/task_management.api.get_tasks?{query}"
    req = request.Request(url, method="GET", headers={"Accept": "application/json"})
    try:
        with opener.open(req) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Failed to fetch tasks: HTTP {exc.code} {body}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"Failed to connect to Frappe: {exc.reason}") from exc

    message = payload.get("message", {})
    records = message.get("records", {})
    tasks: list[dict[str, Any]] = []
    for status_tasks in records.values():
        tasks.extend(status_tasks)

    deduped: dict[str, dict[str, Any]] = {}
    for task in tasks:
        name = task.get("name")
        if name:
            deduped[name] = task
    return sorted(
        deduped.values(),
        key=lambda task: (
            task.get("status") or "",
            task.get("project_name") or "",
            task.get("task_name") or "",
            task.get("name") or "",
        ),
    )


def post_session_to_frappe(
    *,
    base_url: str,
    opener: request.OpenerDirector,
    csrf_token: str,
    task_id: str,
    session: Session,
    folders: list[str],
) -> dict[str, Any]:
    payload = {
        "task_id": task_id,
        "start_time": format_frappe_datetime(session.start),
        "end_time": format_frappe_datetime(session.end),
        "notes": build_session_notes(session, folders),
        "document": "",
    }
    body = json.dumps(payload).encode("utf-8")
    last_error: RuntimeError | None = None
    for endpoint in LOG_TIME_ENDPOINTS:
        api_url = f"{base_url.rstrip('/')}/api/method/{endpoint}"
        req = request.Request(
            api_url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-Frappe-CSRF-Token": csrf_token,
            },
        )
        try:
            with opener.open(req) as response:
                data = json.loads(response.read().decode("utf-8"))
            return data.get("message", data)
        except error.HTTPError as exc:
            body_text = exc.read().decode("utf-8", errors="replace")
            if (
                exc.code == 417
                and "Failed to get method for command" in body_text
                and endpoint != LOG_TIME_ENDPOINTS[-1]
            ):
                last_error = RuntimeError(
                    f"Endpoint {endpoint} not available on the ERP site"
                )
                continue
            raise RuntimeError(
                f"Failed to log time for session starting {session.start.isoformat()}: "
                f"HTTP {exc.code} {body_text}"
            ) from exc
        except error.URLError as exc:
            raise RuntimeError(f"Failed to connect to Frappe: {exc.reason}") from exc

    raise RuntimeError(
        "ERP site does not expose a supported log-time API. "
        "Tried: " + ", ".join(LOG_TIME_ENDPOINTS)
    ) from last_error


def maybe_log_sessions_to_frappe(
    *,
    approve_log: bool,
    base_url: str | None,
    user: str | None,
    password: str | None,
    task_id: str | None,
    sessions: list[Session],
    folders: list[str],
) -> list[FrappeLogResult]:
    if not approve_log or not sessions:
        return []
    if not all([base_url, user, password, task_id]):
        raise RuntimeError("Missing Frappe login details or task id for submission")

    print_status("Authenticating with Frappe and warming up the time-log API...", color="magenta")
    opener = build_frappe_opener(base_url, user, password)
    csrf_token = fetch_frappe_csrf_token(base_url, opener)
    results: list[FrappeLogResult] = []
    print_status(f"Sending {len(sessions)} session(s) to Frappe...", color="green")
    for session in sessions:
        response = post_session_to_frappe(
            base_url=base_url,
            opener=opener,
            csrf_token=csrf_token,
            task_id=task_id,
            session=session,
            folders=folders,
        )
        results.append(FrappeLogResult(session=session, response=response))
    return results


def append_logged_results(report: str, logged_results: list[FrappeLogResult]) -> str:
    if not logged_results:
        return report
    lines = [report, "", "Submitted to Frappe:"]
    for result in logged_results:
        start = result.session.start.strftime("%Y-%m-%d %H:%M")
        status = result.response.get("status", "unknown")
        message = result.response.get("message") or result.response.get("data", {}).get("name", "")
        lines.append(f"  - {start} | {status} {message}".rstrip())
    return "\n".join(lines)


def load_saved_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        return {}
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def ensure_app_dir() -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(APP_DIR, 0o700)
    except OSError:
        pass


def load_cipher() -> Fernet:
    ensure_app_dir()
    if KEY_PATH.exists():
        key = KEY_PATH.read_bytes()
    else:
        key = Fernet.generate_key()
        KEY_PATH.write_bytes(key)
        try:
            os.chmod(KEY_PATH, 0o600)
        except OSError:
            pass
    return Fernet(key)


def encrypt_secret(value: str) -> str:
    return load_cipher().encrypt(value.encode("utf-8")).decode("utf-8")


def decrypt_secret(value: str) -> str:
    try:
        return load_cipher().decrypt(value.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise RuntimeError("Saved credentials could not be decrypted") from exc


def save_config(data: dict[str, Any]) -> None:
    ensure_app_dir()
    CONFIG_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass


def save_base_url(base_url: str) -> None:
    config = load_saved_config()
    config["frappe_base_url"] = base_url
    save_config(config)


def save_credentials(user: str, password: str) -> None:
    config = load_saved_config()
    config["frappe_user"] = user
    config["frappe_password_encrypted"] = encrypt_secret(password)
    save_config(config)


def clear_saved_credentials() -> None:
    config = load_saved_config()
    config.pop("frappe_user", None)
    config.pop("frappe_password_encrypted", None)
    save_config(config)


def prompt_non_empty(prompt: str) -> str:
    while True:
        value = input(colorize(prompt, "blue")).strip()
        if value:
            return value
        print(colorize("Value required.", "yellow"))


def prompt_yes_no(prompt: str, default: bool = False) -> bool:
    suffix = " [Y/n]: " if default else " [y/N]: "
    while True:
        raw = input(colorize(f"{prompt}{suffix}", "blue")).strip().lower()
        if not raw:
            return default
        if raw in {"y", "yes"}:
            return True
        if raw in {"n", "no"}:
            return False
        print(colorize("Enter yes or no.", "yellow"))


def parse_folder_input(raw: str) -> list[str]:
    if "," in raw:
        values = [part.strip() for part in raw.split(",")]
    else:
        values = raw.split()
    return [value for value in values if value]


def prompt_date(label: str, *, end_of_day: bool) -> datetime:
    while True:
        raw = input(colorize(f"{label}: ", "blue")).strip()
        try:
            return parse_user_datetime(raw, end_of_day=end_of_day)
        except ValueError:
            print(colorize("Use YYYY-MM-DD or full ISO datetime.", "yellow"))


def choose_task_interactively(tasks: list[dict[str, Any]]) -> str:
    if not tasks:
        raise RuntimeError("No assigned tasks available for the logged-in user")

    print()
    print(colorize("Assigned tasks:", "magenta"))
    for index, task in enumerate(tasks, start=1):
        label = task.get("task_name") or "(no task name)"
        status = task.get("status") or "Unknown"
        project = task.get("project_name") or task.get("project_id") or "No project"
        print(f"{index}. {task.get('name')} | {label} | {status} | {project}")

    while True:
        raw = input(colorize("Select task number: ", "blue")).strip()
        if raw.isdigit():
            selected = int(raw)
            if 1 <= selected <= len(tasks):
                return str(tasks[selected - 1]["name"])
        print(colorize("Enter a valid task number.", "yellow"))


def prompt_frappe_details() -> tuple[str, str, str]:
    saved_config = load_saved_config()
    saved_base_url = saved_config.get("frappe_base_url")
    saved_user = saved_config.get("frappe_user")
    saved_password_encrypted = saved_config.get("frappe_password_encrypted")
    base_url: str | None = None

    while base_url is None:
        try:
            if saved_base_url:
                use_saved = prompt_yes_no(f"Use saved ERP base URL {saved_base_url}?", default=True)
                if use_saved:
                    base_url = normalize_base_url(saved_base_url)
                else:
                    base_url = normalize_base_url(prompt_non_empty("ERP base URL: "))
            else:
                base_url = normalize_base_url(prompt_non_empty("ERP base URL: "))
        except RuntimeError as exc:
            print(colorize(str(exc), "yellow"))
            if saved_base_url:
                saved_base_url = None

    if saved_base_url is None:
        should_save = prompt_yes_no(
            f"Save ERP base URL locally for future runs at {CONFIG_PATH}?",
            default=False,
        )
    else:
        should_save = base_url != saved_base_url and prompt_yes_no(
            f"Save this ERP base URL locally for future runs at {CONFIG_PATH}?",
            default=False,
        )
    if should_save:
        save_base_url(base_url)

    user = saved_user or ""
    password = ""

    if saved_user and saved_password_encrypted:
        use_saved_credentials = prompt_yes_no(
            f"Use saved credentials for {saved_user}?",
            default=True,
        )
        if use_saved_credentials:
            try:
                user = saved_user
                password = decrypt_secret(saved_password_encrypted)
            except RuntimeError as exc:
                print(colorize(str(exc), "yellow"))
                clear_saved_credentials()
                user = ""
                password = ""

    if not user:
        user = prompt_non_empty("Frappe user id/email: ")

    if not password:
        password = getpass.getpass(colorize("Frappe password: ", "blue")).strip()
        if not password:
            raise RuntimeError("Frappe password is required")

        if prompt_yes_no(
            f"Save encrypted Frappe credentials locally at {CONFIG_PATH} for future runs?",
            default=False,
        ):
            save_credentials(user, password)

    return base_url, user, password


def gather_interactive_config() -> InteractiveConfig:
    print_banner()
    from_dt = prompt_date("From date", end_of_day=False)
    to_dt = prompt_date("To date", end_of_day=True)
    if from_dt > to_dt:
        raise RuntimeError("From date must be earlier than or equal to to date")

    folder_inputs = parse_folder_input(prompt_non_empty("Repository folders (space or comma separated): "))
    author_raw = input("Author filter (optional): ").strip()
    author = author_raw or None
    approve_log = prompt_yes_no("Log the derived sessions to Frappe after showing the report?", default=False)

    frappe_base_url = None
    frappe_user = None
    frappe_password = None
    task_id = None

    if approve_log:
        print_status("Connecting to ERP and pulling your assigned tasks...", color="magenta")
        frappe_base_url, frappe_user, frappe_password = prompt_frappe_details()
        opener = build_frappe_opener(frappe_base_url, frappe_user, frappe_password)
        tasks = fetch_assigned_tasks(frappe_base_url, opener)
        task_id = choose_task_interactively(tasks)

    return InteractiveConfig(
        from_dt=from_dt,
        to_dt=to_dt,
        folder_inputs=folder_inputs,
        author=author,
        approve_log=approve_log,
        frappe_base_url=frappe_base_url,
        frappe_user=frappe_user,
        frappe_password=frappe_password,
        task_id=task_id,
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    cwd = Path.cwd().resolve()
    try:
        config = gather_interactive_config()
        repo_paths = resolve_repo_paths(config.folder_inputs, cwd)
        print_status("Loading commit history from the selected repositories...", color="cyan")
        raw_commits = collect_commits(repo_paths, config.from_dt, config.to_dt, config.author)
        print_status("Parsing commits, ignoring noise, and shaping work sessions...", color="cyan")
        analysis = analyze_commits(
            raw_commits,
            max_gap=timedelta(minutes=90),
            min_commit_duration=timedelta(minutes=15),
        )
        commits = analysis.kept_commits
        sessions = analysis.sessions
        report = (
            build_json_report(
                repo_paths,
                config.from_dt,
                config.to_dt,
                config.folder_inputs,
                commits,
                sessions,
                analysis.warnings,
                len(analysis.filtered_trivial_commits),
            )
            if args.json
            else build_text_report(
                repo_paths,
                config.from_dt,
                config.to_dt,
                config.folder_inputs,
                commits,
                sessions,
                analysis.warnings,
                len(analysis.filtered_trivial_commits),
            )
        )
        print()
        print(report)

        logged_results = maybe_log_sessions_to_frappe(
            approve_log=config.approve_log and bool(commits),
            base_url=config.frappe_base_url,
            user=config.frappe_user,
            password=config.frappe_password,
            task_id=config.task_id,
            sessions=sessions,
            folders=config.folder_inputs,
        )
        if logged_results:
            print_status("Frappe accepted the submitted sessions.", color="green")
            final_report = append_logged_results("", logged_results).lstrip()
            print()
            print(final_report)
    except RuntimeError as exc:
        print(colorize(f"Error: {exc}", "red"), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(colorize("\nCancelled.", "yellow"), file=sys.stderr)
        return 130

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
