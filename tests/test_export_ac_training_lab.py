"""Tests for the static archive exporter's pure helpers."""

from ac_microcourses.export_ac_training_lab import (
    ZERO_WIDTH_SPACE,
    find_image_urls,
    local_media_name,
    neutralize_mentions,
    render_thread_markdown,
    rewrite_media_links,
    sanitize,
    slugify,
)


def test_neutralize_mentions_defuses_user_and_team():
    text = "cc @sgbaird and @AccelerationConsortium/core please review"
    out = neutralize_mentions(text)
    # No raw "@name" sequence survives (a zero-width space is inserted).
    assert "@sgbaird" not in out
    assert "@AccelerationConsortium/core" not in out
    assert ZERO_WIDTH_SPACE + "sgbaird" in out
    assert ZERO_WIDTH_SPACE + "AccelerationConsortium/core" in out


def test_neutralize_mentions_ignores_emails_and_paths():
    text = "email user@example.com and path a/@b are safe"
    assert neutralize_mentions(text) == text


def test_neutralize_mentions_handles_none():
    assert neutralize_mentions(None) == ""


def test_find_image_urls_markdown_html_and_bare():
    text = (
        "![shot](https://user-images.githubusercontent.com/1/assets/a.png)\n"
        '<img src="https://example.com/b.jpg" width="200">\n'
        "bare https://example.com/c.gif end"
    )
    urls = find_image_urls(text)
    assert "https://user-images.githubusercontent.com/1/assets/a.png" in urls
    assert "https://example.com/b.jpg" in urls
    assert "https://example.com/c.gif" in urls


def test_find_image_urls_deduplicates():
    text = "![a](https://x/y.png) ![b](https://x/y.png)"
    assert find_image_urls(text) == ["https://x/y.png"]


def test_find_image_urls_rejects_spoofed_asset_host():
    # A lookalike host must not be treated as a GitHub asset URL.
    text = "link https://githubusercontent.com.evil.test/assets/a end"
    assert find_image_urls(text) == []
    # The genuine host suffix is accepted.
    good = "https://foo.githubusercontent.com/assets/a"
    assert find_image_urls(good) == [good]


def test_rewrite_media_links_replaces_remote_with_local():
    mapping = {"https://x/y.png": "../media/abc-y.png"}
    text = "see ![a](https://x/y.png)"
    assert rewrite_media_links(text, mapping) == "see ![a](../media/abc-y.png)"


def test_local_media_name_is_stable_and_safe():
    url = "https://example.com/path/My Image.PNG?raw=1"
    name = local_media_name(url)
    assert name == local_media_name(url)  # deterministic
    assert " " not in name
    assert name.lower().endswith(".png")


def test_slugify():
    assert slugify("Winter 2026: OT2 Liquid  Demo!") == "winter-2026-ot2-liquid-demo"
    assert slugify("") == "untitled"


def test_render_thread_markdown_neutralizes_and_rewrites():
    item = {
        "number": 7,
        "title": "Ping @sgbaird",
        "user": {"login": "octocat"},
        "created_at": "2024-01-01T00:00:00Z",
        "state": "open",
        "labels": [{"name": "bug"}],
        "html_url": "https://github.com/o/r/issues/7",
        "body": "See ![img](https://x/y.png) and cc @teammate",
    }
    comments = [
        {
            "user": {"login": "hubber"},
            "created_at": "2024-01-02",
            "body": "thanks @octocat",
        }
    ]
    media = {"https://x/y.png": "../media/hash-y.png"}
    out = render_thread_markdown(item, comments, media)

    assert "# #7 Ping" in out
    assert "**State:** open" in out
    assert "**Labels:** bug" in out
    assert "../media/hash-y.png" in out
    assert "https://x/y.png" not in out
    assert "@sgbaird" not in out
    assert "@teammate" not in out
    assert "@octocat" not in out
    assert "## Comments (1)" in out


def test_sanitize_combines_mentions_and_media():
    out = sanitize("hi @bob ![a](https://x/y.png)", {"https://x/y.png": "local.png"})
    assert "@bob" not in out
    assert "local.png" in out
