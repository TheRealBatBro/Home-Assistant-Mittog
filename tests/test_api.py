"""Parsing real mittog.dk snapshots."""

from __future__ import annotations

from datetime import datetime

from custom_components.mittog import stations
from custom_components.mittog.api import TZ, board_url, parse_board, parse_time, upcoming, web_url

from .conftest import load

NOW = datetime(2026, 9, 29, 18, 46, 10, tzinfo=TZ)


def test_parse_time() -> None:
    assert parse_time("29-09-2026 18:46:00") == datetime(2026, 9, 29, 18, 46, tzinfo=TZ)
    assert parse_time("01-01-0001 00:00:00") is None
    assert parse_time(None) is None
    assert parse_time("garbage") is None


def test_urls() -> None:
    assert board_url("stog", "VNG") == "wss://api.mittog.dk/api/ws/stog/departure/VNG/"
    assert board_url("tog", "KH") == "wss://api.mittog.dk/api/ws/departure/KH/dinstation/"
    assert board_url("stog", "ØL") == "wss://api.mittog.dk/api/ws/stog/departure/%C3%98L/"
    assert web_url("stog", "VNG") == "https://mittog.dk/da/departures/VNG/stog/"


def test_stog_board() -> None:
    board = parse_board(load("stog_vng.json"), "VNG")
    assert board.created is not None
    assert len(board.departures) == 6
    first = board.departures[0]
    assert first.line == "C"
    assert first.color == "#F58A1F"
    assert first.destination == "Klampenborg"
    assert first.track == "1"
    assert first.direction == "UP"
    assert first.delay_minutes == 0
    assert "KH" in first.stops and "VNG" not in first.stops
    assert first.calls_at({"KH"})
    towards_fs = [d for d in board.departures if d.calls_at({"FS"})]
    assert len(towards_fs) == 3
    assert all(d.direction == "DOWN" for d in towards_fs)


def test_tog_board() -> None:
    board = parse_board(load("tog_kh.json"), "KH")
    by_number = {d.number: d for d in board.departures}
    ic = by_number["50850"]
    assert ic.line == "IC"
    assert ic.destinations == ["KK"]  # HGL is the feed's alias for Østerport
    assert ic.destination == "Østerport"
    assert ic.delay_minutes == 15
    oresund = by_number["1116"]
    assert oresund.line == "Øresundståg"
    assert oresund.destination == "Hässleholm / Kristianstad / Karlskrona"
    assert not oresund.track_changed  # original and current track are both 6
    assert by_number["52550"].track_changed
    assert by_number["70071"].destination == "Aarhus H / Aalborg"
    assert len(board.notices) == 2 and board.notices[0].urgent

    live = upcoming(board.departures, NOW, 30)
    numbers = {d.number for d in live}
    assert "54250" not in numbers  # already departed
    assert "50173" not in numbers  # 18:45:00, past the grace period
    assert live == sorted(live, key=lambda d: d.expected)


def test_terminating_and_freight_trains_are_hidden() -> None:
    message = load("stog_vng.json")
    trains = message["data"]["Trains"]
    trains[0]["Routes"][0]["DestinationStationId"] = "VNG"
    trains[1]["Product"] = "GD"
    board = parse_board(message, "VNG")
    assert len(board.departures) == 4


def test_catalogue() -> None:
    assert stations.name("VNG") == "Vinge"
    assert stations.get("KH").services == ("stog", "tog")
    assert stations.name("%HM") == "Hässleholm"
    assert stations.name("NOPE") == "NOPE"
    assert all("stog" in s.services for s in stations.for_service("stog"))


def test_stop_times() -> None:
    board = parse_board(load("stog_vng.json"), "VNG")
    first = board.departures[0]
    stops = first.details()["stops"]
    assert stops[0] == {"station": "Ølstykke", "station_code": "ØL", "time": "2026-09-29T18:49:36+02:00"}
    assert stops[-1]["station"] == "Klampenborg"
    assert all(s["station_code"] != "VNG" for s in stops)


def test_stog_composition_and_platform_position() -> None:
    board = parse_board(load("stog_vng.json"), "VNG")
    towards_kh = board.departures[0].as_dict()
    # One SA unit = 4 of 8 sections, at the far end of track 1 (as on mittog.dk).
    assert towards_kh["units"] == ["SA"]
    assert towards_kh["length"] == 4 and towards_kh["max_length"] == 8
    assert towards_kh["platform_sections"] == [5, 6, 7, 8]
    assert towards_kh["wheelchair"] == [5]
    assert towards_kh["bike"] == [5, 6, 8]
    composition = board.departures[0].details()["composition"]
    assert composition[0] == {"unit": "SA", "platform_section": 5, "wheelchair": True, "bike": True}
    assert composition[2] == {"unit": "SA", "platform_section": 7}

    # Two units make a full-length train: every platform section is used.
    message = load("stog_vng.json")
    train = message["data"]["Trains"][0]
    train["Routes"].append(dict(train["Routes"][0]))
    full = parse_board(message, "VNG").departures[0].as_dict()
    assert full["length"] == 8
    assert full["platform_sections"] == list(range(1, 9))
    assert full["wheelchair"] == [1]
    assert full["bike"] == [1, 2, 4, 5, 6, 8]


def test_regional_composition() -> None:
    message = load("tog_kh.json")
    train = next(t for t in message["data"]["Trains"] if t["PublicTrainId"] == "1116")  # Øresundståg
    for route in train["Routes"]:
        route["UnitType"] = "ETS"
        route["Doors"] = [
            {"Number": "11", "Services": ["FirstClass", "QuietZone"]},
            {"Number": "12", "Services": ["PlacesForHandicapped", "BicycleCoaches"]},
        ]
    dep = next(d for d in parse_board(message, "KH").departures if d.number == "1116")
    summary = dep.as_dict()
    assert summary["units"] == ["ETS", "ETS", "ETS"]
    assert summary["length_m"] == 236.7
    assert summary["wheelchair"] == ["12", "12", "12"]
    assert summary["bike"] == ["12", "12", "12"]
    assert "length" not in summary and "platform_sections" not in summary
    assert dep.details()["composition"][0] == {"unit": "ETS", "door": "11", "first_class": True, "quiet": True}
