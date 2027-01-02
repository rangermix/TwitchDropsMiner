"""Add merged pull request contributors to the managed README section."""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse


# Keep the table's established history; replay merges since just after the last
# successful pre-policy run to fill in credits missed during the transition.
CREDIT_SINCE = datetime.fromisoformat("2026-11-30T00:00:00Z")


@dataclass(frozen=True)
class PullRequestContribution:
    """Validated metadata for one merged pull request contribution."""

    login: str
    profile_url: str
    pull_request_number: int
    pull_request_url: str

    _LOGIN_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")

    def __post_init__(self) -> None:
        if not self._LOGIN_PATTERN.fullmatch(self.login):
            raise ValueError(f"Invalid GitHub login: {self.login!r}")
        if self.pull_request_number < 1:
            raise ValueError("Pull request number must be positive")
        self._validate_url(self.profile_url, "profile")
        self._validate_url(self.pull_request_url, "pull request")

    @staticmethod
    def _validate_url(value: str, label: str) -> None:
        parsed = urlparse(value)
        if (
            parsed.scheme != "https"
            or not parsed.netloc
            or not parsed.path
            or any(character in value for character in ("\n", "\r", ")"))
        ):
            raise ValueError(f"Invalid {label} URL: {value!r}")

    @property
    def pull_request_link(self) -> str:
        return f"[#{self.pull_request_number}]({self.pull_request_url})"

    @property
    def readme_entry(self) -> str:
        return f"| [@{self.login}]({self.profile_url}) | {self.pull_request_link} |"


class ContributorReadmeUpdater:
    """Update contributor entries between explicit README markers."""

    START_MARKER = "<!-- contributors:start -->"
    END_MARKER = "<!-- contributors:end -->"
    TABLE_HEADER = "| Contributor | Merged pull requests |"
    TABLE_SEPARATOR = "| --- | --- |"
    ENTRY_PATTERN = re.compile(
        r"^\| \[@(?P<login>[A-Za-z0-9-]+)\]\(https://[^)]+\) \| .+ \|$"
    )

    def update_file(self, readme_path: Path, *contributions: PullRequestContribution) -> bool:
        with readme_path.open(encoding="utf-8", newline="") as readme:
            original = readme.read()
        updated = original
        for contribution in contributions:
            updated = self.update_text(updated, contribution)
        if updated == original:
            return False

        with readme_path.open("w", encoding="utf-8", newline="") as readme:
            readme.write(updated)
        return True

    def update_text(self, text: str, contribution: PullRequestContribution) -> str:
        lines = text.splitlines()
        start_index, end_index = self._marker_indexes(lines)
        managed_lines = lines[start_index + 1 : end_index]

        if any(contribution.pull_request_link in line for line in managed_lines):
            return text

        contributor_rows: list[tuple[int, re.Match[str]]] = []
        for relative_index, line in enumerate(managed_lines):
            match = self.ENTRY_PATTERN.fullmatch(line)
            if match is None:
                continue

            contributor_rows.append((relative_index, match))
            if match.group("login").casefold() == contribution.login.casefold():
                absolute_index = start_index + 1 + relative_index
                lines[absolute_index] = (
                    f"{line[:-2]} · {contribution.pull_request_link} |"
                )
                return self._join_lines(lines, text)

        insert_index = end_index
        for relative_index, match in contributor_rows:
            if contribution.login.casefold() < match.group("login").casefold():
                insert_index = start_index + 1 + relative_index
                break

        lines.insert(insert_index, contribution.readme_entry)
        return self._join_lines(lines, text)

    def _marker_indexes(self, lines: list[str]) -> tuple[int, int]:
        if lines.count(self.START_MARKER) != 1 or lines.count(self.END_MARKER) != 1:
            raise ValueError("README must contain exactly one contributor marker pair")

        start_index = lines.index(self.START_MARKER)
        end_index = lines.index(self.END_MARKER)
        if start_index >= end_index:
            raise ValueError("README contributor markers are out of order")
        if lines[start_index + 1 : start_index + 3] != [
            self.TABLE_HEADER,
            self.TABLE_SEPARATOR,
        ]:
            raise ValueError("README contributor table header is missing or invalid")
        return start_index, end_index

    @staticmethod
    def _join_lines(lines: list[str], original: str) -> str:
        newline = "\r\n" if "\r\n" in original else "\n"
        updated = newline.join(lines)
        if original.endswith(("\n", "\r")):
            updated += newline
        return updated


def merged_contributions(pages: list[list[dict]], repository: str) -> list[PullRequestContribution]:
    """Read paginated GitHub REST data, never commit subjects or PR body text."""
    contributions: list[tuple[datetime, int, PullRequestContribution]] = []
    for page in pages:
        for pr in page:
            merged_at = pr["merged_at"]
            author = pr["user"]
            if merged_at is None or author is None or author["type"] != "User":
                continue
            base = pr["base"]
            if base["ref"] != "main" or base["repo"]["full_name"].casefold() != repository.casefold():
                continue
            merged = datetime.fromisoformat(merged_at)
            if merged < CREDIT_SINCE:
                continue

            number = pr["number"]
            login = author["login"]
            contribution = PullRequestContribution(
                login=login,
                profile_url=f"https://github.com/{login}",
                pull_request_number=number,
                pull_request_url=f"https://github.com/{repository}/pull/{number}",
            )
            contributions.append((merged, number, contribution))
    contributions.sort(key=lambda item: item[:2])
    return [contribution for _, _, contribution in contributions]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Add a merged pull request contributor to README.md"
    )
    parser.add_argument("--readme", type=Path, required=True)
    parser.add_argument("--merged-prs", type=Path, help="JSON pages from the GitHub pull requests API")
    parser.add_argument("--repository", help="owner/repo for --merged-prs")
    parser.add_argument("--login")
    parser.add_argument("--profile-url")
    parser.add_argument("--pr-number", type=int)
    parser.add_argument("--pr-url")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    single_pr = (args.login, args.profile_url, args.pr_number, args.pr_url)
    if args.merged_prs is not None:
        if not args.repository or any(value is not None for value in single_pr):
            parser.error("--merged-prs requires --repository and no individual contributor fields")
        pages = json.loads(args.merged_prs.read_text(encoding="utf-8"))
        contributions = merged_contributions(pages, args.repository)
    else:
        if args.repository or any(value is None for value in single_pr):
            parser.error("supply --merged-prs with --repository, or all four individual contributor fields")
        contributions = [PullRequestContribution(*single_pr)]
    changed = ContributorReadmeUpdater().update_file(args.readme, *contributions)
    print("Contributor credits updated." if changed else "No new contributor credits.")


if __name__ == "__main__":
    main()
