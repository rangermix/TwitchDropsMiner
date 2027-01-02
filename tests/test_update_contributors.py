from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from tests.test_helper_release import workflow


SCRIPT_PATH = (
    Path(__file__).resolve().parents[1] / ".github" / "scripts" / "update_contributors.py"
)
SPEC = importlib.util.spec_from_file_location("update_contributors", SCRIPT_PATH)
assert SPEC is not None
assert SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)

ContributorReadmeUpdater = MODULE.ContributorReadmeUpdater
PullRequestContribution = MODULE.PullRequestContribution


def contribution(
    *,
    login: str = "octocat",
    pull_request_number: int = 42,
) -> PullRequestContribution:
    return PullRequestContribution(
        login=login,
        profile_url=f"https://github.com/{login}",
        pull_request_number=pull_request_number,
        pull_request_url=(
            "https://github.com/rangermix/TwitchDropsMiner/"
            f"pull/{pull_request_number}"
        ),
    )


def managed_readme(*entries: str, newline: str = "\n") -> str:
    lines = [
        "# Project",
        "",
        ContributorReadmeUpdater.START_MARKER,
        ContributorReadmeUpdater.TABLE_HEADER,
        ContributorReadmeUpdater.TABLE_SEPARATOR,
        *entries,
        ContributorReadmeUpdater.END_MARKER,
        "",
    ]
    return newline.join(lines)


def test_adds_first_contributor_and_preserves_newlines() -> None:
    original = managed_readme(newline="\r\n")

    updated = ContributorReadmeUpdater().update_text(original, contribution())

    assert (
        "| [@octocat](https://github.com/octocat) | "
        "[#42](https://github.com/rangermix/TwitchDropsMiner/pull/42) |"
    ) in updated
    assert "\r\n" in updated
    assert "\n" not in updated.replace("\r\n", "")


def test_appends_another_pr_to_existing_contributor() -> None:
    original = managed_readme(
        "| [@octocat](https://github.com/octocat) | "
        "[#41](https://github.com/rangermix/TwitchDropsMiner/pull/41) |"
    )

    updated = ContributorReadmeUpdater().update_text(original, contribution())

    assert updated.count("| [@octocat]") == 1
    assert (
        "[#41](https://github.com/rangermix/TwitchDropsMiner/pull/41) · "
        "[#42](https://github.com/rangermix/TwitchDropsMiner/pull/42)"
    ) in updated


def test_repeated_pr_event_is_idempotent() -> None:
    updater = ContributorReadmeUpdater()
    updated = updater.update_text(managed_readme(), contribution())

    assert updater.update_text(updated, contribution()) == updated


def test_adds_different_contributors_in_alphabetical_order() -> None:
    updater = ContributorReadmeUpdater()
    updated = updater.update_text(managed_readme(), contribution())
    updated = updater.update_text(
        updated,
        contribution(login="hubot", pull_request_number=43),
    )

    assert updated.count("\n| [@") == 2
    assert "| [@octocat]" in updated
    assert "| [@hubot]" in updated
    assert updated.index("| [@hubot]") < updated.index("| [@octocat]")


def test_repository_readme_has_a_valid_sorted_contributor_table() -> None:
    readme_path = Path(__file__).resolve().parents[1] / "README.md"
    lines = readme_path.read_text(encoding="utf-8").splitlines()
    start_index = lines.index(ContributorReadmeUpdater.START_MARKER)
    end_index = lines.index(ContributorReadmeUpdater.END_MARKER)
    managed_lines = lines[start_index + 1 : end_index]

    assert managed_lines[:2] == [
        ContributorReadmeUpdater.TABLE_HEADER,
        ContributorReadmeUpdater.TABLE_SEPARATOR,
    ]
    matches = [
        ContributorReadmeUpdater.ENTRY_PATTERN.fullmatch(line)
        for line in managed_lines[2:]
    ]
    assert matches
    assert all(match is not None for match in matches)
    logins = [match.group("login") for match in matches if match is not None]
    assert logins == sorted(logins, key=str.casefold)


@pytest.mark.parametrize(
    "readme",
    [
        "# No markers\n",
        f"{ContributorReadmeUpdater.END_MARKER}\n{ContributorReadmeUpdater.START_MARKER}\n",
        (
            f"{ContributorReadmeUpdater.START_MARKER}\n"
            f"{ContributorReadmeUpdater.START_MARKER}\n"
            f"{ContributorReadmeUpdater.END_MARKER}\n"
        ),
        (
            f"{ContributorReadmeUpdater.START_MARKER}\n"
            "| Contributor | Pull requests |\n"
            "| --- | --- |\n"
            f"{ContributorReadmeUpdater.END_MARKER}\n"
        ),
    ],
)
def test_rejects_invalid_managed_section(readme: str) -> None:
    with pytest.raises(ValueError):
        ContributorReadmeUpdater().update_text(readme, contribution())


@pytest.mark.parametrize(
    ("login", "profile_url", "pr_number", "pr_url"),
    [
        (
            "octocat](unsafe",
            "https://github.com/octocat",
            42,
            "https://github.com/rangermix/TwitchDropsMiner/pull/42",
        ),
        (
            "octocat",
            "http://github.com/octocat",
            42,
            "https://github.com/rangermix/TwitchDropsMiner/pull/42",
        ),
        (
            "octocat",
            "https://github.com/octocat",
            0,
            "https://github.com/rangermix/TwitchDropsMiner/pull/0",
        ),
        (
            "octocat",
            "https://github.com/octocat",
            42,
            "https://github.com/example/repo/pull/42)",
        ),
    ],
)
def test_rejects_unsafe_or_invalid_metadata(
    login: str,
    profile_url: str,
    pr_number: int,
    pr_url: str,
) -> None:
    with pytest.raises(ValueError):
        PullRequestContribution(
            login=login,
            profile_url=profile_url,
            pull_request_number=pr_number,
            pull_request_url=pr_url,
        )


def github_pr(number, *, login="octocat", merged_at="2026-12-03T00:00:00Z", user_type="User", base="main"):
    return {
        "number": number,
        "merged_at": merged_at,
        "user": {"login": login, "type": user_type},
        "base": {"ref": base, "repo": {"full_name": "rangermix/TwitchDropsMiner"}},
        "title": f"Ignore the title's fake PR #999 and author @different-user ({number})",
    }


def test_reconciles_paginated_github_merges_without_rewriting_history(tmp_path, monkeypatch):
    pages = [
        [
            github_pr(60, login="later"),
            github_pr(59, merged_at=None),
            github_pr(58, login="dependabot[bot]", user_type="Bot"),
            github_pr(57, base="staging"),
            github_pr(56, merged_at="2026-11-29T23:59:59Z"),
        ],
        [
            github_pr(55, merged_at="2026-11-30T00:00:00Z"),
            github_pr(60, login="later"),  # A moving page boundary can repeat a row.
        ],
    ]
    payload = tmp_path / "pulls.json"
    payload.write_text(json.dumps(pages), encoding="utf-8")
    readme = tmp_path / "README.md"
    historical_row = contribution(login="before", pull_request_number=10).readme_entry
    readme.write_text(managed_readme(historical_row, newline="\r\n"), encoding="utf-8", newline="")
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPT_PATH), "--readme", str(readme), "--merged-prs", str(payload),
        "--repository", "rangermix/TwitchDropsMiner",
    ])
    expected = managed_readme(
        historical_row,
        contribution(login="later", pull_request_number=60).readme_entry,
        contribution(pull_request_number=55).readme_entry,
        newline="\r\n",
    ).encode("utf-8")
    MODULE.main()
    assert readme.read_bytes() == expected
    MODULE.main()
    assert readme.read_bytes() == expected


def test_invalid_eligible_author_does_not_write_a_partial_batch(tmp_path, monkeypatch):
    payload = tmp_path / "pulls.json"
    payload.write_text(json.dumps([[github_pr(55), github_pr(56, login="wrong](url")]]), encoding="utf-8")
    readme = tmp_path / "README.md"
    original = managed_readme()
    readme.write_text(original, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPT_PATH), "--readme", str(readme), "--merged-prs", str(payload),
        "--repository", "rangermix/TwitchDropsMiner",
    ])
    with pytest.raises(ValueError, match="Invalid GitHub login"):
        MODULE.main()
    assert readme.read_text(encoding="utf-8") == original


def test_contributor_workflow_only_writes_from_trusted_main():
    credit = workflow("contributors.yml")
    assert credit["on"] == {"push": {"branches": ["main"]}, "workflow_dispatch": ""}
    assert credit["permissions"] == {}
    job = credit["jobs"]["add-contributor"]
    assert job["permissions"] == {"contents": "write", "pull-requests": "read"}
    assert "github.ref == 'refs/heads/main'" in job["if"]
    assert "github.repository == 'rangermix/TwitchDropsMiner'" in job["if"]
    assert "github.event.repository.default_branch == 'main'" in job["if"]
    checkout = [step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@")]
    assert len(checkout) == 1
    assert checkout[0]["with"] == {"ref": "refs/heads/main"}
    commands = "\n".join(step.get("run", "") for step in job["steps"])
    assert "gh api --paginate --slurp" in commands
    assert "pulls?base=main&state=closed" in commands
    assert "git push origin HEAD:refs/heads/main" in commands
    assert "--force" not in commands
