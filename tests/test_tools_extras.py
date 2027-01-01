"""Tests for chips left, mini-league standings, set pieces and price changes (FPL mocked)."""

import copy
from unittest.mock import patch

import pytest

from tools import fpl_client
from tools.get_league_standings import get_league_standings
from tools.get_manager_squad import _chips_left
from tools.get_price_changes import get_price_changes
from tools.get_set_pieces import get_set_pieces


def _player(pid, name, team=1, **extra):
    return {
        "id": pid,
        "web_name": name,
        "first_name": "X",
        "second_name": name,
        "team": team,
        "element_type": 3,
        "now_cost": 80,
        "status": "a",
        **extra,
    }


def _price(event, percent, predicted, **extra):
    return {
        "cost_change_event": event,
        "cost_change_start": event,
        "transfers_in_event": 10,
        "transfers_out_event": 4,
        "price_change_percent": percent,
        "price_change_projections": [
            {"offset": 1, "projected_percent": "500"},
            {"offset": 0, "projected_percent": predicted},
        ],
        **extra,
    }


BOOT = {
    "teams": [
        {"id": 1, "name": "Arsenal", "short_name": "ARS"},
        {"id": 2, "name": "Aston Villa", "short_name": "AVL"},
    ],
    "elements": [
        _player(1, "Saka", penalties_order=1, status="i", **_price(0, "99.0", "104.0")),
        _player(2, "Rice", penalties_order=3, direct_freekicks_order=1, **_price(1, "5", "6")),
        _player(3, "Eze", penalties_order=2, **_price(-1, "-90", "-101")),
        _player(
            4,
            "Wan-Bissaka",
            team=2,
            **_price(0, "-99", "-120", price_change_locked_until="2027-01-02T00:00:00Z"),
        ),
    ],
}
LEAGUE = {
    "league": {"id": 5, "name": "Office"},
    "standings": {
        "has_next": True,
        "results": [
            {
                "entry": 70,
                "entry_name": "Top FC",
                "player_name": "Ann",
                "rank": 1,
                "last_rank": 3,
                "total": 900,
                "event_total": 60,
            },
            {
                "entry": 7,
                "entry_name": "Test XI",
                "player_name": "Pat",
                "rank": 2,
                "last_rank": 0,
                "total": 880,
                "event_total": 40,
            },
        ],
    },
}
ENTRY = {
    "name": "Test XI",
    "leagues": {
        "classic": [
            {"id": 314, "name": "Overall", "league_type": "s", "entry_rank": 9},
            {"id": 5, "name": "Office", "league_type": "x", "entry_rank": 2, "entry_last_rank": 1},
        ]
    },
}
ROUTES = {
    "bootstrap-static/": BOOT,
    "leagues-classic/5/standings/?page_standings=1": LEAGUE,
    "leagues-classic/5/standings/?page_standings=9": {
        "league": {"name": "Office"},
        "standings": {"results": []},
    },
    "entry/7/": ENTRY,
}


def fake_fetch(path):
    if path not in ROUTES:
        raise fpl_client.FPLNotFound(path)
    return ROUTES[path]


@pytest.fixture(autouse=True)
def mocked_fpl():
    fpl_client.clear_cache()
    with patch.object(fpl_client, "_fetch", side_effect=fake_fetch) as fetch:
        yield fetch
    fpl_client.clear_cache()


# --- chips left --------------------------------------------------------------


def _chip_boot(next_gw):
    chips = [
        {"id": i, "name": name, "number": 1, "start_event": start, "stop_event": stop}
        for i, (name, start, stop) in enumerate(
            [("wildcard", 2, 19), ("wildcard", 20, 38), ("freehit", 2, 19), ("freehit", 20, 38)]
        )
    ]
    return {"chips": chips, "events": [{"id": g, "is_next": g == next_gw} for g in range(1, 39)]}


def test_chips_left_in_the_first_half():
    out = "\n".join(_chips_left(_chip_boot(11), [{"name": "wildcard", "event": 5}]))
    assert "Chips left for GW11: Free Hit (use by the GW19 deadline)" in out
    assert "GW20-38: Wildcard, Free Hit" in out


def test_second_set_is_unaffected_by_first_half_chips_and_first_set_lapses():
    used = [{"name": "wildcard", "event": 5}]
    out = "\n".join(_chips_left(_chip_boot(20), used))
    assert "GW20: Wildcard (use by the GW38 deadline), Free Hit (use by the GW38" in out
    assert "GW19" not in out and "unlock later" not in out
    used.append({"name": "wildcard", "event": 21})
    assert "GW22: Free Hit (use" in "\n".join(_chips_left(_chip_boot(22), used))


def test_free_hit_cannot_be_played_twice_in_a_row():
    used = [{"name": "freehit", "event": 19}]
    assert "can't be used in GW20" in "\n".join(_chips_left(_chip_boot(20), used))
    assert "can't be used" not in "\n".join(_chips_left(_chip_boot(21), used))


def test_chips_left_without_data_or_gameweeks():
    assert "unknown" in _chips_left({"events": []}, [])[0]
    assert "no gameweeks left" in _chips_left(_chip_boot(None), [])[0]


# --- get_league_standings ----------------------------------------------------


async def test_league_table():
    out = await get_league_standings(league_id=5, team_id=7)
    assert "Office (id 5), page 1" in out
    assert "1 | +2 | Top FC | Ann | 70 | 60 | 900 | 0" in out
    assert "2 | new | Test XI (asked about) | Pat | 7 | 40 | 880 | 20" in out
    assert "More managers on page 2" in out


async def test_league_team_not_on_page_and_empty_page():
    assert "Team 8 is not on this page" in await get_league_standings(league_id=5, team_id=8)
    assert "no managers on page 9" in await get_league_standings(league_id=5, page=9)


async def test_team_id_alone_lists_mini_leagues():
    out = await get_league_standings(team_id=7)
    assert "5 | Office | 2 | 1" in out
    assert "Overall" not in out


async def test_league_errors():
    assert (await get_league_standings()).startswith("Error: give a league_id")
    assert (await get_league_standings(league_id="x")).startswith("Error: league_id")
    assert (await get_league_standings(league_id=5, page=0)).startswith("Error: page")
    assert "no classic league 6" in await get_league_standings(league_id=6)
    assert "no data for team 8" in await get_league_standings(team_id=8)


# --- get_set_pieces ----------------------------------------------------------


async def test_set_pieces_one_team_full_order():
    out = await get_set_pieces("Arsenal")
    assert "penalties: 1. Saka [i], 2. Eze, 3. Rice" in out
    assert "corners / indirect free kicks: -" in out


async def test_set_pieces_all_teams():
    out = await get_set_pieces()
    assert "ARS | 1. Saka [i], 2. Eze | 1. Rice | -" in out
    assert "AVL | - | - | -" in out
    assert "no team matches" in await get_set_pieces("Nope")


# --- get_price_changes -------------------------------------------------------


def _section(out, title):
    return next(b for b in out.split("\n\n") if b.startswith(title))


async def test_price_changes_sections_and_ranking():
    out = await get_price_changes()
    assert "Rice" in _section(out, "Already risen this gameweek (1)")
    assert "Eze" in _section(out, "Already fallen this gameweek (1)")
    rises = _section(out, "Closest to the next rise").splitlines()[3:]
    assert [r.split(" | ")[0] for r in rises] == ["Saka", "Rice"]
    assert "+99.0% | +104.0% | rise expected" in rises[0]
    falls = _section(out, "Closest to the next fall")
    assert "locked until 2027-01-02" in falls and "-101.0% | fall expected" in falls


async def test_price_changes_direction_and_lookup():
    assert "fallen" not in await get_price_changes(direction="rise")
    out = await get_price_changes(players=["saka"])
    assert "Saka" in out and "Wan-Bissaka" not in out  # an exact name beats a substring
    assert "No players match" in await get_price_changes(players=["nobody"])


async def test_price_changes_without_predictor_fields():
    boot = copy.deepcopy(BOOT)
    for p in boot["elements"]:
        del p["price_change_percent"], p["price_change_projections"]
    with patch.object(fpl_client, "_fetch", return_value=boot):
        out = await get_price_changes()
    assert "not publishing price predictions" in out and "Closest" not in out
    assert "Rice" in out


async def test_price_changes_validation():
    assert (await get_price_changes(direction="up")).startswith("Error: direction")
    assert (await get_price_changes(position="x")).startswith("Error: position")


async def test_server_dispatches_new_tools():
    import server

    names = {t.name for t in await server.list_tools()}
    assert {"get_league_standings", "get_set_pieces", "get_price_changes"} <= names
    result = await server.call_tool("get_league_standings", {"team_id": 7})
    assert "Office" in result[0].text
    assert "Saka" in (await server.call_tool("get_set_pieces", {}))[0].text
    assert "Rice" in (await server.call_tool("get_price_changes", {}))[0].text
