import sys
from datetime import date
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api import entsoe_api

NS = "urn:iec62325.351:tc57wg16:451-3:publicationdocument:7:3"


def series(start, price):
    return (
        f"<TimeSeries><Period><timeInterval><start>{start}</start></timeInterval>"
        "<resolution>PT60M</resolution><Point><position>1</position>"
        f"<price.amount>{price}</price.amount></Point></Period></TimeSeries>"
    )


# Prvo je drugi dan, da se provjeri izbor po datumu
XML = (
    f'<Publication_MarketDocument xmlns="{NS}">'
    + series("2026-12-30T23:00Z", 99) + series("2026-12-29T23:00Z", 50)
    + "</Publication_MarketDocument>"
)


class Response:
    def __init__(self, status, text=""):
        self.status_code, self.text = status, text


@pytest.fixture
def server(monkeypatch, tmp_path):
    replies, calls = [], []

    def get(self, url, **kwargs):
        calls.append(kwargs)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(requests.Session, "get", get)
    monkeypatch.setattr(entsoe_api.time, "sleep", lambda s: None)
    monkeypatch.setattr(entsoe_api, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(entsoe_api, "API_KEY", "tajni-kljuc")
    return replies, calls


def test_ponavlja_nakon_503_i_sprema_dan(server):
    replies, calls = server
    replies += [Response(503), Response(200, XML)]
    first = entsoe_api.get_prices(date(2026, 12, 30))
    second = entsoe_api.get_prices(date(2026, 12, 30))
    assert first["prices"] == [50.0] * 24
    assert second == first
    assert len(calls) == 2


def test_greska_ne_ispisuje_kljuc(server, capsys):
    replies, _ = server
    replies += [requests.ConnectionError("url?securityToken=tajni-kljuc")] * 3
    assert entsoe_api.get_prices(date(2026, 12, 30))["prices"] == []
    assert "tajni-kljuc" not in capsys.readouterr().out
