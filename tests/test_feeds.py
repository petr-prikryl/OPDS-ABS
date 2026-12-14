"""Tests for feed generation fixes (pagination, authors, series, links)."""
import pytest
from lxml import etree

from opds_abs.core.feed_generator import BaseFeedGenerator
from opds_abs.feeds.author_feed import AuthorFeedGenerator
from opds_abs.feeds.series_feed import SeriesFeedGenerator
from opds_abs.utils.cache_utils import get_cached_author_details


def test_pagination_links_do_not_carry_the_abs_token():
    """Feed links must never contain the ABS token (issue #49)."""
    generator = BaseFeedGenerator()

    feed = generator.create_base_feed(
        "reader", "lib-1", "reader/libraries/lib-1/items?sort=addedAt", token="SECRET-TOKEN"
    )
    generator.add_pagination_links(
        feed, "reader/libraries/lib-1/items?sort=addedAt", 1, 25, 100, token="SECRET-TOKEN"
    )

    xml = etree.tostring(feed, encoding="unicode")

    assert "SECRET-TOKEN" not in xml
    assert "token=" not in xml
    assert "start_index=26" in xml


def test_series_sort_key_handles_unnumbered_and_odd_sequences():
    """Unnumbered or non-numeric sequence values must not raise."""
    def item(sequence):
        return {"media": {"metadata": {"series": {"sequence": sequence}}}}

    items = [item("2"), item(None), item("1.5"), item("1-2"), item(1), item("")]

    sorted_items = sorted(items, key=SeriesFeedGenerator._sequence_sort_key)
    sequences = [
        entry["media"]["metadata"]["series"]["sequence"] for entry in sorted_items
    ]

    # Numbered books first, in numeric order; unnumbered/non-numeric last.
    assert sequences[:3] == [1, "1.5", "2"]
    assert set(map(str, sequences[3:])) == {"None", "1-2", ""}


@pytest.mark.asyncio
async def test_co_authored_books_are_listed_under_each_real_author():
    """A combined authorName ("Ann & Bob") must not become a fake author."""
    items = {
        "results": [
            {
                "id": "book-1",
                "media": {
                    "ebookFormat": "epub",
                    "metadata": {
                        "authorName": "Ann & Bob",
                        "authors": [
                            {"id": "author-ann", "name": "Ann"},
                            {"id": "author-bob", "name": "Bob"},
                        ],
                    },
                },
            },
            {
                "id": "book-2",
                "media": {
                    "ebookFormat": "epub",
                    "metadata": {
                        "authorName": "Ann",
                        "authors": [{"id": "author-ann", "name": "Ann"}],
                    },
                },
            },
        ]
    }
    authors = {
        "authors": [
            {"id": "author-ann", "name": "Ann", "imagePath": "ann.jpg"},
            {"id": "author-bob", "name": "Bob", "imagePath": "bob.jpg"},
        ]
    }

    async def fake_fetch(endpoint, params=None, username=None, token=None):
        if endpoint.endswith("/authors"):
            return authors
        return items

    result = await get_cached_author_details(
        fake_fetch,
        lambda data: data.get("results", []),
        "reader",
        "library-coauthored",
        token="token-coauthored",
        bypass_cache=True,
    )

    by_name = {author["name"]: author for author in result}

    assert set(by_name) == {"Ann", "Bob"}
    assert by_name["Ann"]["ebook_count"] == 2
    assert by_name["Bob"]["ebook_count"] == 1
    assert by_name["Ann"]["id"] == "author-ann"


def test_author_filter_matches_co_authored_items():
    """Filtering by author also finds books with a combined authorName."""
    item = {
        "media": {
            "metadata": {
                "authorName": "Ann & Bob",
                "authors": [
                    {"id": "author-ann", "name": "Ann"},
                    {"id": "author-bob", "name": "Bob"},
                ],
            }
        }
    }

    assert AuthorFeedGenerator._item_matches_author(item, "author-bob", "Bob")
    assert AuthorFeedGenerator._item_matches_author(item, "author-ann", "Ann")
    assert not AuthorFeedGenerator._item_matches_author(item, "author-cy", "Cy")


ATOM = "{http://www.w3.org/2005/Atom}"
ACQUISITION = "http://opds-spec.org/acquisition"

MULTI_FORMAT_BOOK = {
    "id": "item-1",
    "addedAt": 1700000000000,
    "media": {
        "ebookFormat": "epub",
        "ebookFile": {"ino": "11", "ebookFormat": "epub"},
        "metadata": {"title": "Book", "authorName": "Ann", "genres": []},
    },
}


def render_entries(book, ebook_inos):
    """Add one book to an empty feed and return the resulting entries."""
    generator = BaseFeedGenerator()
    feed = generator.create_base_feed()
    generator.add_book_to_feed(feed, book, ebook_inos, "", token="t")
    return feed.findall("entry") + feed.findall(f"{ATOM}entry")


def acquisition_links(entry):
    """Return the acquisition links of an entry."""
    return [link for link in entry.iter() if link.get("rel") == ACQUISITION]


def test_multi_format_item_yields_one_entry_with_one_link_per_file():
    """An epub + mobi + pdf item is one entry, three typed links, primary first."""
    ebook_inos = [
        {"ino": "12", "filename": "book.mobi", "ext": ".mobi", "is_supplementary": True},
        {"ino": "13", "filename": "book.pdf", "ext": ".pdf", "is_supplementary": True},
        {"ino": "11", "filename": "book.epub", "ext": ".epub", "is_primary": True},
    ]

    entries = render_entries(MULTI_FORMAT_BOOK, ebook_inos)

    assert len(entries) == 1
    links = acquisition_links(entries[0])
    assert [link.get("type") for link in links] == [
        "application/epub+zip",
        "application/x-mobipocket-ebook",
        "application/pdf",
    ]
    assert [link.get("href") for link in links] == [
        "/opds/proxy/download/item-1/file/11",
        "/opds/proxy/download/item-1/file/12",
        "/opds/proxy/download/item-1/file/13",
    ]
    assert [link.get("title") for link in links] == ["book.epub", "book.mobi", "book.pdf"]
    covers = [link for link in entries[0].iter() if link.get("rel") == "http://opds-spec.org/image"]
    assert len(covers) == 1


def test_link_type_comes_from_the_file_not_the_item_format():
    """A .mobi in an epub item is not advertised as epub; unknown is octet-stream."""
    ebook_inos = [
        {"ino": "21", "filename": "other.mobi"},  # no ext: fall back to filename
        {"ino": "22", "filename": "notes.xyz", "ext": ".xyz"},
    ]

    links = acquisition_links(render_entries(MULTI_FORMAT_BOOK, ebook_inos)[0])

    assert [link.get("type") for link in links] == [
        "application/x-mobipocket-ebook",
        "application/octet-stream",
    ]


def test_primary_file_is_found_from_the_item_when_not_flagged():
    """Without is_primary, media.ebookFile.ino still puts the primary file first."""
    ebook_inos = [
        {"ino": "12", "filename": "book.pdf", "ext": ".pdf"},
        {"ino": "11", "filename": "book.epub", "ext": ".epub"},
    ]

    links = acquisition_links(render_entries(MULTI_FORMAT_BOOK, ebook_inos)[0])

    assert links[0].get("href").endswith("/file/11")


def test_item_without_ebook_files_adds_no_entry():
    """Items with no ebook file stay out of the feed, as before."""
    assert render_entries(MULTI_FORMAT_BOOK, []) == []


@pytest.mark.asyncio
async def test_download_info_keeps_extension_and_supplementary_flag():
    """get_download_urls_from_item exposes ext, isSupplementary and the primary file."""
    from opds_abs.api.client import get_download_urls_from_item

    files = await get_download_urls_from_item("book-1", username="reader", token="user-token")

    by_name = {f["filename"]: f for f in files}
    assert set(by_name) == {"book.epub", "book.mobi", "book.pdf"}  # cover.jpg is not an ebook
    assert by_name["book.mobi"]["ext"] == ".mobi"
    assert by_name["book.mobi"]["is_supplementary"] is True
    assert by_name["book.epub"]["is_supplementary"] is False
    assert by_name["book.epub"]["is_primary"] is True
    assert by_name["book.pdf"]["is_primary"] is False
