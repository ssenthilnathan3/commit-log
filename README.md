# commit-log

`commit-log` is an interactive Python CLI that turns git history from one or more repositories into a developer time log.

It reports:

- when commits happened
- what was committed
- which files changed
- estimated active time derived from commit spacing

## Install

```bash
pip install -e .
```

For a normal local install:

```bash
pip install .
```

Install from the latest GitHub release wheel with `curl`:

```bash
curl -fsSL https://raw.githubusercontent.com/ssenthilnathan3/commit-log/main/scripts/install-release.sh | sh
```

Install from the latest GitHub release wheel with `wget`:

```bash
wget -qO- https://raw.githubusercontent.com/ssenthilnathan3/commit-log/main/scripts/install-release.sh | sh
```

Or use the helper script in this repo:

```bash
sh scripts/install-release.sh
```

## Release

Build distributable artifacts from the project root:

```bash
python -m build
```

That produces:

- `dist/commit_log-0.1.0.tar.gz`
- `dist/commit_log-0.1.0-py3-none-any.whl`

GitHub release automation is defined in:

- `.github/workflows/release.yml`

Push a tag like `v0.1.0` to trigger the workflow and publish both artifacts to a GitHub release.

## Usage

```bash
commit-log
```

The CLI prompts for:

- from date
- to date
- repository folders
- optional author filter
- whether to submit the derived sessions to Frappe

The only optional flag kept is:

- `--json`: output the final report as JSON

## Frappe Integration

The CLI can submit approved sessions to the existing backend endpoint:

- `task_management.api.time_log.log_time`
- It authenticates first through `/api/method/login`
- It discovers assigned tasks from `task_management.api.get_tasks`
- It lets the user pick the task interactively before posting logs

When the ERP base URL is entered, the CLI asks for confirmation before saving it locally for future runs at:

- `~/.codex/memories/commit-log/config.json`

On first use, the CLI always asks the user to type the ERP base URL manually. Reuse of a saved URL only happens on later runs.

Repository folder input is interpreted as repository directories.

- If you are in a parent directory, pass child repo names like `repo-a repo-b`
- If you are already inside one repo, you can still pass sibling repo names and they will resolve from the parent directory
- Absolute paths and `.` also work

Example:

Example interactive flow:

```text
$ commit-log
  ____                           _ _     _
 / ___|___  _ __ ___  _ __ ___  (_) |_  | |    ___   __ _
| |   / _ \| '_ ` _ \| '_ ` _ \ | | __| | |   / _ \ / _` |
| |__| (_) | | | | | | | | | | || | |_  | |__| (_) | (_| |
 \____\___/|_| |_| |_|_| |_| |_||_|\__| |_____\___/ \__, |
                                                    |___/

From date: 2026-04-13
To date: 2026-04-14
Repository folders (space or comma separated): repo-a repo-b
Author filter (optional):
Log the derived sessions to Frappe after showing the report? [y/N]: y
Use saved ERP base URL https://erp.example.com? [Y/n]: y
Frappe user id/email: developer@example.com
Frappe password:
Assigned tasks:
1. TASK-0001 | Build CLI | In-progress | Internal Tools
2. TASK-0007 | Fix API auth | Todo | ERP
Select task number: 1
```

Each derived work session is posted as one time log with:

- `start_time`: first commit in the session
- `end_time`: last commit in the session, or minimum duration for single-commit sessions
- `notes`: generated from the commits, repo names, and changed files in that session

The target API currently only accepts logs for yesterday, today, or tomorrow, so historical commit ranges outside that window will not submit successfully.

## Example Output

```text
Repositories: /path/to/repo-a, /path/to/repo-b
Range: 2026-04-01T00:00:00+00:00 to 2026-04-14T23:59:59.999999+00:00
Selected folders: repo-a, repo-b

Estimated active time: 7h 35m
Commit count: 12

2026-04-10 | 2h 10m | 3 commits
  09:10 - 09:55 | 45m
  14:20 - 15:45 | 1h 25m
  - [repo-a] a1b2c3d 09:10 Add CLI date validation
  - [repo-b] d4e5f6g 09:55 Fix parsing for ISO timestamps
  - [repo-a] h7i8j9k 15:45 Add test coverage for repo selection
```

## Time Estimation Model

This tool cannot know exact working time from git alone, so it uses a simple heuristic:

- commits are grouped into sessions when the gap between adjacent commits is less than or equal to 90 minutes
- a multi-commit session gets credited from first commit time to last commit time
- a single-commit session gets 15 minutes

That gives a practical activity log without pretending to be exact time tracking.
