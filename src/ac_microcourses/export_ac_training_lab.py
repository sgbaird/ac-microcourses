"""Static archive exporter for a GitHub repository's conversation history.

Downloads all of the "non-committed" aspects of a repository (issues, pull
requests, and discussions, together with their comments and any embedded
images) and writes them out as static Markdown + JSON so the conversation
history is preserved even if the upstream repository disappears.

By default it targets ``AccelerationConsortium/ac-training-lab`` (see
sgbaird/ac-microcourses#1) but any ``owner/repo`` can be exported.

Every ``@mention`` in the exported text is neutralized so that re-hosting the
static copy never tags or notifies anyone.

Run it with a GitHub token that can read the repository::

    export GITHUB_TOKEN=ghp_...
    python -m ac_microcourses.export_ac_training_lab \\
        --repo AccelerationConsortium/ac-training-lab \\
        --output exports/ac-training-lab

The pure helpers in this module (mention neutralization, image discovery and
link rewriting, Markdown rendering) are import-safe and covered by unit tests;
the network calls only run from :func:`main`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
from typing import Dict, Iterable, List, Optional
from urllib.parse import urlparse

GITHUB_API = "https://api.github.com"
GITHUB_GRAPHQL = "https://api.github.com/graphql"

# A zero-width space. Inserting it right after the "@"/"#" breaks GitHub's
# mention/reference autolinking (so nobody is notified) while remaining
# effectively invisible to a human reader of the archive.
ZERO_WIDTH_SPACE = "\u200b"

# GitHub usernames/organizations: 1-39 chars, alphanumeric or single hyphens,
# not starting/ending with a hyphen. Teams are referenced as ``@org/team-name``.
_MENTION_RE = re.compile(
    r"(?<![\w/])@([A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:/[A-Za-z0-9._-]+)?)"
)

# Markdown images ``![alt](url)`` and bare/HTML image sources.
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)>?[^)]*\)")
_HTML_IMAGE_RE = re.compile(
    r"""<img[^>]*?\bsrc\s*=\s*["']([^"']+)["']""", re.IGNORECASE
)

# Image hosts/paths GitHub uses for attachments pasted into comments.
_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg")


def neutralize_mentions(text: Optional[str]) -> str:
    """Return ``text`` with every ``@mention`` defused so it tags no one.

    A zero-width space is inserted immediately after the ``@`` which prevents
    GitHub from turning it into a user/team notification while keeping the
    handle readable in the archived copy.
    """
    if not text:
        return text or ""
    return _MENTION_RE.sub(lambda m: "@" + ZERO_WIDTH_SPACE + m.group(1), text)


def find_image_urls(text: Optional[str]) -> List[str]:
    """Return the de-duplicated list of image URLs referenced in ``text``.

    Handles Markdown image syntax, HTML ``<img>`` tags, and bare links to
    known image hosts / file extensions.
    """
    if not text:
        return []
    urls: List[str] = []
    for match in _MD_IMAGE_RE.finditer(text):
        urls.append(match.group(1).strip())
    for match in _HTML_IMAGE_RE.finditer(text):
        urls.append(match.group(1).strip())
    for match in re.finditer(r"https?://[^\s)<>\"']+", text):
        url = match.group(0)
        lowered = url.lower()
        host = urlparse(lowered).hostname or ""
        is_gh_asset = (
            host == "githubusercontent.com" or host.endswith(".githubusercontent.com")
        ) and "/assets/" in urlparse(lowered).path
        if lowered.endswith(_IMAGE_EXTENSIONS) or is_gh_asset:
            urls.append(url)

    seen: set = set()
    deduped: List[str] = []
    for url in urls:
        if url and url not in seen:
            seen.add(url)
            deduped.append(url)
    return deduped


def local_media_name(url: str) -> str:
    """Return a stable, filesystem-safe filename for a downloaded ``url``."""
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]
    path = urlparse(url).path
    base = os.path.basename(path)
    ext = os.path.splitext(base)[1].lower()
    if ext not in _IMAGE_EXTENSIONS:
        ext = ""
    safe = re.sub(r"[^A-Za-z0-9._-]", "-", base) if base else "image"
    safe = safe[:60].strip("-") or "image"
    if ext and not safe.lower().endswith(ext):
        safe = safe + ext
    return f"{digest}-{safe}"


def rewrite_media_links(text: Optional[str], url_to_local: Dict[str, str]) -> str:
    """Replace remote image URLs in ``text`` with their local relative paths."""
    if not text:
        return text or ""
    result = text
    # Replace longer URLs first to avoid partial overlaps.
    for url in sorted(url_to_local, key=len, reverse=True):
        result = result.replace(url, url_to_local[url])
    return result


def slugify(text: str, max_length: int = 60) -> str:
    """Return a lowercase, hyphenated slug suitable for a filename."""
    text = (text or "").strip().lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    if len(text) > max_length:
        text = text[:max_length].rstrip("-")
    return text or "untitled"


def sanitize(text: Optional[str], media: Optional[Dict[str, str]] = None) -> str:
    """Neutralize mentions and (optionally) rewrite media links in ``text``."""
    cleaned = neutralize_mentions(text)
    if media:
        cleaned = rewrite_media_links(cleaned, media)
    return cleaned


def _format_comment(comment: dict, media: Dict[str, str]) -> str:
    author = (
        (comment.get("user") or {}).get("login") or comment.get("author") or "ghost"
    )
    created = comment.get("created_at") or comment.get("createdAt") or ""
    body = sanitize(comment.get("body"), media)
    header = f"**{ZERO_WIDTH_SPACE}{author}** commented"
    if created:
        header += f" on {created}"
    return f"{header}\n\n{body}".rstrip()


def render_thread_markdown(
    item: dict, comments: Iterable[dict], media: Dict[str, str]
) -> str:
    """Render an issue/PR/discussion and its comments to static Markdown."""
    number = item.get("number", "")
    title = sanitize(item.get("title"), media)
    author = (item.get("user") or {}).get("login") or item.get("author") or "ghost"
    created = item.get("created_at") or item.get("createdAt") or ""
    state = item.get("state") or ""
    url = item.get("html_url") or item.get("url") or ""
    labels = [
        (label.get("name") if isinstance(label, dict) else label)
        for label in (item.get("labels") or [])
    ]

    lines = [f"# #{number} {title}".rstrip(), ""]
    meta = []
    if author:
        meta.append(f"- **Author:** {ZERO_WIDTH_SPACE}{author}")
    if created:
        meta.append(f"- **Created:** {created}")
    if state:
        meta.append(f"- **State:** {state}")
    if labels:
        meta.append("- **Labels:** " + ", ".join(str(label) for label in labels))
    if url:
        meta.append(f"- **Original:** {url}")
    lines.extend(meta)
    lines.append("")
    lines.append(sanitize(item.get("body"), media) or "_No description provided._")

    comment_list = list(comments)
    if comment_list:
        lines.extend(["", "---", "", f"## Comments ({len(comment_list)})", ""])
        for comment in comment_list:
            lines.append(_format_comment(comment, media))
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------------------
# Network orchestration (only exercised from ``main``).
# ---------------------------------------------------------------------------


def _session(token: str):
    import requests  # imported lazily so the pure helpers stay dependency-free

    session = requests.Session()
    session.headers.update(
        {
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ac-microcourses-archiver",
        }
    )
    return session


def _paginate(session, url: str, params: Optional[dict] = None) -> Iterable[dict]:
    params = dict(params or {})
    params.setdefault("per_page", 100)
    while url:
        response = session.get(url, params=params)
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict) and "items" in data:
            data = data["items"]
        for item in data:
            yield item
        url = response.links.get("next", {}).get("url")
        params = None  # subsequent pages already encode query params in the URL


def _graphql(session, query: str, variables: dict) -> dict:
    response = session.post(
        GITHUB_GRAPHQL, json={"query": query, "variables": variables}
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("errors"):
        raise RuntimeError(f"GraphQL errors: {payload['errors']}")
    return payload["data"]


_DISCUSSIONS_QUERY = """
query($owner: String!, $repo: String!, $cursor: String) {
  repository(owner: $owner, name: $repo) {
    discussions(first: 25, after: $cursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title url createdAt
        author { login }
        body
        category { name }
        comments(first: 100) {
          nodes {
            author { login } createdAt body
            replies(first: 100) { nodes { author { login } createdAt body } }
          }
        }
      }
    }
  }
}
"""


def _download_media(session, urls: Iterable[str], media_dir: str) -> Dict[str, str]:
    """Download each URL into ``media_dir``; return ``url -> relative path``."""
    mapping: Dict[str, str] = {}
    os.makedirs(media_dir, exist_ok=True)
    for url in urls:
        if not url.lower().startswith(("http://", "https://")):
            continue
        name = local_media_name(url)
        dest = os.path.join(media_dir, name)
        rel = os.path.join("..", "media", name)
        if not os.path.exists(dest):
            try:
                resp = session.get(url, timeout=60)
                resp.raise_for_status()
                with open(dest, "wb") as handle:
                    handle.write(resp.content)
            except Exception as exc:  # keep archiving even if one asset fails
                print(f"  ! failed to download {url}: {exc}")
                continue
        mapping[url] = rel
    return mapping


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def export_repository(owner: str, repo: str, output: str, token: str) -> None:
    session = _session(token)
    media_dir = os.path.join(output, "media")
    raw_dir = os.path.join(output, "raw")

    print(f"Exporting {owner}/{repo} -> {output}")
    issues_dir = os.path.join(output, "issues")
    pulls_dir = os.path.join(output, "pull-requests")
    discussions_dir = os.path.join(output, "discussions")

    issue_index: List[str] = []
    pull_index: List[str] = []
    discussion_index: List[str] = []

    # Issues and pull requests share the /issues endpoint; PRs carry a
    # ``pull_request`` key.
    for item in _paginate(
        session,
        f"{GITHUB_API}/repos/{owner}/{repo}/issues",
        {"state": "all", "sort": "created", "direction": "asc"},
    ):
        is_pr = "pull_request" in item
        number = item["number"]
        comments = list(
            _paginate(session, item["comments_url"]) if item.get("comments") else []
        )
        media_urls = find_image_urls(item.get("body"))
        for comment in comments:
            media_urls.extend(find_image_urls(comment.get("body")))
        media = _download_media(session, media_urls, media_dir)

        markdown = render_thread_markdown(item, comments, media)
        slug = slugify(item.get("title", ""))
        kind = "pr" if is_pr else "issue"
        target_dir = pulls_dir if is_pr else issues_dir
        filename = f"{kind}-{number:04d}-{slug}.md"
        _write(os.path.join(target_dir, filename), markdown)
        _write(
            os.path.join(raw_dir, kind, f"{number:04d}.json"),
            json.dumps({"item": item, "comments": comments}, indent=2),
        )
        entry = f"- [#{number} {sanitize(item.get('title'))}]({filename})"
        (pull_index if is_pr else issue_index).append(entry)
        print(f"  {kind} #{number} ({len(comments)} comments, {len(media)} images)")

    # Discussions via GraphQL.
    cursor = None
    while True:
        try:
            data = _graphql(
                session,
                _DISCUSSIONS_QUERY,
                {"owner": owner, "repo": repo, "cursor": cursor},
            )
        except RuntimeError as exc:
            print(f"  ! discussions unavailable: {exc}")
            break
        block = data["repository"]["discussions"]
        for node in block["nodes"]:
            number = node["number"]
            comments = []
            for comment in node["comments"]["nodes"]:
                comments.append(comment)
                for reply in comment.get("replies", {}).get("nodes", []):
                    comments.append(reply)
            media_urls = find_image_urls(node.get("body"))
            for comment in comments:
                media_urls.extend(find_image_urls(comment.get("body")))
            media = _download_media(session, media_urls, media_dir)
            markdown = render_thread_markdown(node, comments, media)
            slug = slugify(node.get("title", ""))
            filename = f"discussion-{number:04d}-{slug}.md"
            _write(os.path.join(discussions_dir, filename), markdown)
            _write(
                os.path.join(raw_dir, "discussion", f"{number:04d}.json"),
                json.dumps(node, indent=2),
            )
            discussion_index.append(
                f"- [#{number} {sanitize(node.get('title'))}]({filename})"
            )
            print(f"  discussion #{number} ({len(comments)} comments)")
        if block["pageInfo"]["hasNextPage"]:
            cursor = block["pageInfo"]["endCursor"]
        else:
            break

    _write(
        os.path.join(output, "README.md"),
        _render_index(owner, repo, issue_index, pull_index, discussion_index),
    )
    print("Done.")


def _render_index(owner, repo, issues, pulls, discussions) -> str:
    generated = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
    lines = [
        f"# Static archive of {owner}/{repo}",
        "",
        (
            "Static export of the conversation history (issues, pull requests, and "
            "discussions) together with copies of embedded images. All `@mentions` "
            "have been neutralized so viewing this archive tags nobody."
        ),
        "",
        f"_Generated {generated}._",
        "",
        f"## Issues ({len(issues)})",
        "",
        *issues,
        "",
        f"## Pull requests ({len(pulls)})",
        "",
        *pulls,
        "",
        f"## Discussions ({len(discussions)})",
        "",
        *discussions,
        "",
    ]
    return "\n".join(lines).rstrip() + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo",
        default="AccelerationConsortium/ac-training-lab",
        help="owner/repo to export (default: %(default)s)",
    )
    parser.add_argument(
        "--output",
        default="exports/ac-training-lab",
        help="output directory (default: %(default)s)",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"),
        help="GitHub token (defaults to $GITHUB_TOKEN / $GH_TOKEN)",
    )
    args = parser.parse_args(argv)

    if not args.token:
        parser.error("a GitHub token is required (set $GITHUB_TOKEN or pass --token)")
    if "/" not in args.repo:
        parser.error("--repo must be in 'owner/repo' form")

    owner, repo = args.repo.split("/", 1)
    export_repository(owner, repo, args.output, args.token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
