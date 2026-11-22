"""The pieces the code-forge adapters share (ADR 0007, 0055, 0056, 0057, 0084-0087).

GitHub, GitLab, Gitea/Forgejo, and Bitbucket each map a repository and its
issue/PR threads onto a scroll the same way: threads lead their title with the
cross-reference, carry kind-and-state tags and curated labels, summarise a bare
thread by its comment count, and treat the README and the conversation as
optional enrichment that degrades to metadata-only. Those shapes live here
once; each adapter keeps only what is particular to its host's API.
"""

from __future__ import annotations

from typing import Any, Callable


def labels(raw: Any) -> tuple[str, ...]:
    """Issue/PR/MR labels → `concepts`, the curated topical facet (the topics rule).

    Hosts return either label objects (`{name, color, …}`) or bare strings
    (GitLab's default), so both shapes are read. Blank names are dropped and
    duplicates collapse while preserving order.

    Args:
        raw: The payload's `labels` value (a list, or empty).

    Returns:
        The distinct label names in first-appearance order.
    """
    names: list[str] = []
    for label in raw or ():
        name = label.get("name") if isinstance(label, dict) else label
        if isinstance(name, str) and name.strip() and name not in names:
            names.append(name)
    return tuple(names)


def thread_title(ref: str, thread: dict[str, Any]) -> str:
    """`<cross-reference>: <title>` — the reference leads, as the host writes it.

    A thread title is often terse ("Fix the bug"), and the cross-reference
    (`owner/repo#<n>`) is the work's canonical notation, so leading with it
    keeps a search hit or library listing self-identifying — the RFC
    number-leads-title rule (ADR 0066). A titleless thread degrades to the bare
    reference.

    Args:
        ref: The cross-reference, e.g. `owner/repo#7` or `group/project!42`.
        thread: The host's thread payload.

    Returns:
        The title.
    """
    title = (thread.get("title") or "").strip()
    return f"{ref}: {title}" if title else ref


def thread_summary(
    body: str, thread: dict[str, Any], *, count_field: str, label: str
) -> str | None:
    """The thread's lead paragraph, else its engagement (the Lobsters rule).

    A thread with a body leads with it; a bare thread (opened with no
    description) gets the honest status the host shows — the comment count —
    rather than an invented summary (ADR 0031/0046). Neither present leaves it
    empty.

    Args:
        body: The thread's normalised Markdown body.
        thread: The host's thread payload.
        count_field: The payload key holding the comment count.
        label: The source name used in the engagement line, e.g. `"GitHub"`.

    Returns:
        The summary, or None.
    """
    if body:
        return body.split("\n\n", 1)[0].strip()
    count = thread.get(count_field)
    if count is None:
        return None
    return f"{label} discussion: {count} {'comment' if count == 1 else 'comments'}."


def issue_tags(issue: dict[str, Any]) -> tuple[str, ...]:
    """The kind and lifecycle state — the facet slot, like Crossref's type+venue.

    A PR carries a `pull_request` object whose `merged_at` distinguishes a
    merged PR from a closed-unmerged one without an extra `/pulls/<n>` GET. An
    issue is just open or closed. The vocabulary (`open`/`closed`/`merged`) is
    shared across hosts, so a `--tag merged` query spans them.

    Args:
        issue: A GitHub-shaped issue payload (GitHub and Gitea/Forgejo, which
            serve issues and PRs from one endpoint).

    Returns:
        `(kind, state)`.
    """
    pull = issue.get("pull_request")
    if isinstance(pull, dict):
        state = "merged" if pull.get("merged_at") else (issue.get("state") or "closed")
        return ("pull request", state)
    return ("issue", issue.get("state") or "open")


def split_ref(source_id: str) -> tuple[str, str, str]:
    """Split a thread id into `(repo, marker, number)`; marker is `#` or `!`.

    A project/repo slug is ASCII and never contains `#`/`!`, so the first
    marker present unambiguously separates the repo from the number (GitLab's
    cross-reference notation, ADR 0085, which Bitbucket adopts).

    Args:
        source_id: The adapter's source id.

    Returns:
        `(repo, marker, number)`; `(source_id, "", "")` when no marker is present.
    """
    for marker in ("#", "!"):
        if marker in (source_id or ""):
            repo, _, number = source_id.partition(marker)
            return repo, marker, number
    return source_id or "", "", ""


def optional_dicts(get_json: Callable[[str], Any], url: str) -> list[dict[str, Any]]:
    """The dict entries of an optional JSON list, or [] on any failure.

    The conversation is enrichment: a thread whose comments cannot be fetched
    degrades to body-only (the HN/Discourse economy, ADR 0031/0054) rather
    than failing.

    Args:
        get_json: The JSON getter.
        url: The comments endpoint.

    Returns:
        The entries that are objects.
    """
    try:
        return [c for c in get_json(url) if isinstance(c, dict)]
    except Exception:
        return []


def optional_text(fetch: Callable[[], str]) -> str | None:
    """A fetched text body, or None on any miss.

    A 404, transport error, or blank body all degrade to metadata-only (the
    README-less-repo posture). The fetch is a zero-argument callable so the
    URL is built inside the guard: a malformed ref degrades like any miss.

    Args:
        fetch: Fetches the file, e.g. `lambda: get_text(url)`.

    Returns:
        The body, or None when absent or blank.
    """
    try:
        text = fetch()
    except Exception:
        return None
    return text if text.strip() else None
