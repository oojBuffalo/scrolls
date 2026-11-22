"""The shared adapter tail must stamp exactly what each adapter stamped by hand."""

import hashlib
import urllib.error

import pytest

from scrolls.items import ScrollItem
from scrolls.sources import FetchError
from scrolls.sources.common import clean, dedupe, fetched, request


def _item() -> ScrollItem:
    return ScrollItem(
        id="i1", source="web", url="https://example.com/a", saved_at="2026-01-01T00:00:00+00:00"
    )


def test_fetched_hashes_stamps_and_leaves_the_input_alone():
    item = _item()
    out = fetched(
        item, adapter="web", method="m", hashed="héllo", extra={"resource_type": ""}, title="T"
    )
    assert out.content_hash == "sha256:" + hashlib.sha256("héllo".encode("utf-8")).hexdigest()
    assert list(out.provenance) == ["adapter", "fetched_at", "extraction_method", "resource_type"]
    assert out.provenance["adapter"] == "web" and out.provenance["extraction_method"] == "m"
    assert out.provenance["fetched_at"].endswith("+00:00")
    assert (out.stage, out.title) == ("fetched", "T")
    assert (item.stage, item.title, item.content_hash) == ("detected", None, None)
    assert fetched(item, adapter="pdf", method="m", hashed=b"\x00").content_hash == (
        "sha256:" + hashlib.sha256(b"\x00").hexdigest()
    )


def test_request_keeps_the_cause_and_passes_other_errors_through():
    gone = urllib.error.HTTPError("u", 404, "Not Found", None, None)

    def fail(url, *, max_bytes=None):
        raise gone

    with pytest.raises(FetchError, match=r"^x API request failed: HTTP Error 404") as info:
        request(fail, "x API request", "u", max_bytes=1)
    assert info.value.__cause__ is gone
    assert request(lambda url: {"u": url}, "x", "u") == {"u": "u"}
    with pytest.raises(KeyError):
        request(lambda: {}["k"], "x")


def test_clean_and_dedupe():
    assert [clean(v) for v in (" a ", "", "  ", None, 3)] == ["a", None, None, None, None]
    assert dedupe(v for v in [" b", "a", "b", "", None, 7, "a "]) == ("b", "a")
