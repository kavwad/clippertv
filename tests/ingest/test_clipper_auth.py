"""Tests for Clipper credential validation and card discovery."""

from unittest.mock import patch

import pytest

from clippertv.ingest.clipper import (
    AccountCard,
    ClipperAuthError,
    ClipperUnavailable,
    validate_and_discover,
)

_SAMPLE_CSV = (
    "ACCOUNT NUMBER,START DATE/TIME,END DATE/TIME,"
    "START LOCATION,END LOCATION,FARE,OPERATOR,PASS,TRIP ID\n"
    "100000000002,02/28/2026 21:16:16,02/28/2026 22:00:43,"
    "Fruitvale,16th Street / Mission,$5.35,BART,Cash Value,11047705\n"
    "100000000003,02/28/2026 21:16:16,02/28/2026 22:00:43,"
    "Powell,Embarcadero,$2.50,Muni,Cash Value,11047706\n"
)


@patch("clippertv.ingest.clipper.download_csv")
@patch("clippertv.ingest.clipper.login")
def test_validate_success_with_cards(mock_login, mock_download):
    """Successful validation returns sorted account numbers."""
    mock_download.return_value = _SAMPLE_CSV

    result = validate_and_discover("user@example.com", "password")

    assert result == [AccountCard("100000000002"), AccountCard("100000000003")]
    mock_login.assert_called_once()


@patch("clippertv.ingest.clipper.login")
def test_validate_login_failure(mock_login):
    """Failed Clipper login returns None."""
    mock_login.side_effect = ClipperAuthError("bad creds")

    result = validate_and_discover("user@example.com", "wrong")
    assert result is None


@patch("clippertv.ingest.clipper.download_csv")
@patch("clippertv.ingest.clipper.login")
def test_validate_empty_csv(mock_login, mock_download):
    """Login succeeds but no transactions in either window returns empty list."""
    mock_download.return_value = ""

    result = validate_and_discover("user@example.com", "password")
    assert result == []
    # Should have tried both 7-day and 30-day windows
    assert mock_download.call_count == 2


@patch("clippertv.ingest.clipper.download_csv")
@patch("clippertv.ingest.clipper.login")
def test_validate_csv_download_failure(mock_login, mock_download):
    """Login succeeds but CSV download fails returns empty list (not None)."""
    mock_download.side_effect = ClipperAuthError("CSV download failed: 403")

    result = validate_and_discover("user@example.com", "password")
    assert result == []


@patch("clippertv.ingest.clipper.download_csv")
@patch("clippertv.ingest.clipper.login")
def test_validate_deduplicates_accounts(mock_login, mock_download):
    """Multiple transactions for same account return one entry."""
    csv = (
        "ACCOUNT NUMBER,START DATE/TIME,END DATE/TIME,"
        "START LOCATION,END LOCATION,FARE,OPERATOR,PASS,TRIP ID\n"
        "1234,02/28/2026 21:16:16,02/28/2026 22:00:43,"
        "Fruitvale,16th Street / Mission,$5.35,BART,Cash Value,11047705\n"
        "1234,02/27/2026 08:00:00,02/27/2026 08:30:00,"
        "Powell,Embarcadero,$2.50,BART,Cash Value,11047706\n"
    )
    mock_download.return_value = csv

    result = validate_and_discover("user@example.com", "password")
    assert result == [AccountCard("1234")]


@patch("clippertv.ingest.clipper.download_csv")
@patch("clippertv.ingest.clipper.login")
def test_validate_clipper_unavailable_propagates(mock_login, mock_download):
    """Clipper refusing (on login or download) is neither "bad credentials"
    (None) nor "no cards" ([]): it propagates so the routes can say so."""
    mock_login.side_effect = ClipperUnavailable("Could not get login page: 403")
    with pytest.raises(ClipperUnavailable):
        validate_and_discover("user@example.com", "password")

    mock_login.side_effect = None
    mock_download.side_effect = ClipperUnavailable("CSV download failed: 503")
    with pytest.raises(ClipperUnavailable):
        validate_and_discover("user@example.com", "password")


@patch("clippertv.ingest.clipper.login")
def test_validate_network_failure_is_unavailable(mock_login):
    """Not reaching Clipper at all says nothing about the password."""
    import requests

    mock_login.side_effect = requests.ConnectionError("proxy refused")
    with pytest.raises(ClipperUnavailable):
        validate_and_discover("user@example.com", "password")


@patch("clippertv.ingest.clipper.login")
def test_validate_bug_is_not_a_bad_password(mock_login):
    """An unexpected error (a bug, a changed page) must not read as "Clipper
    didn't accept that password": it propagates."""
    mock_login.side_effect = KeyError("username")
    with pytest.raises(KeyError):
        validate_and_discover("user@example.com", "password")


@patch("clippertv.ingest.clipper.download_csv")
@patch("clippertv.ingest.clipper.login")
def test_validate_download_network_failure_is_unavailable(mock_login, mock_download):
    """Losing the connection mid-download says nothing about the account."""
    import requests

    for error in (
        requests.Timeout("read timed out"),
        requests.exceptions.ChunkedEncodingError("connection broken"),
    ):
        mock_download.side_effect = error
        with pytest.raises(ClipperUnavailable):
            validate_and_discover("user@example.com", "password")


@patch("clippertv.ingest.clipper.download_csv")
@patch("clippertv.ingest.clipper.login")
def test_checking_only_the_login_downloads_nothing(mock_login, mock_download):
    assert validate_and_discover("user@example.com", "password", False) == []
    mock_download.assert_not_called()
    mock_login.side_effect = ClipperAuthError("bad creds")
    assert validate_and_discover("user@example.com", "wrong", False) is None
