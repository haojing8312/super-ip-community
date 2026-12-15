"""A fixed page selector must not become a general shell launcher."""

from unittest.mock import patch

import pytest

from superip.desktop import DesktopBridge


@pytest.mark.parametrize(
    "target,path",
    [
        ("portrait", "templates?shape=portrait&lang=zh"),
        ("landscape", "templates?shape=landscape&lang=zh"),
        ("all", "templates?lang=zh"),
        ("guide", "ai?lang=zh"),
        ("clients", "clients?lang=zh"),
    ],
)
def test_official_destination(target, path):
    with patch("superip.desktop.os.startfile") as start:
        assert DesktopBridge().open_motiongit(target)
        start.assert_called_once_with("https://motiongit.com/" + path)


def test_reject_arbitrary_urls_and_offer_fallback_on_os_error():
    with patch("superip.desktop.os.startfile", side_effect=OSError) as start:
        for value in (None, {}, "file:///example", "https://other.invalid", "portrait&next=elsewhere", ""):
            assert not DesktopBridge().open_motiongit(value)
        start.assert_not_called()
        assert not DesktopBridge().open_motiongit("guide")
        start.assert_called_once()
