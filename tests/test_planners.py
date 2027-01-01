"""Tests for plan_transfers, plan_chips and analyse_rivals (FPL mocked)."""

import copy
from unittest.mock import patch

import pytest

from tools import fpl_client, manager
from tools.analyse_rivals import analyse_rivals
from tools.plan_chips import plan_chips
from tools.plan_transfers import plan_transfers


def _el(pid, name, team, pos=3, cost=60, score=5.0, form=None, status="a", chance=None):
    return {
        "id": pid,
        "web_name": name,
        "team": team,
        "element_type": pos,
        "now_cost": cost,
        "cost_change_start": 0,
        "points_per_game": str(score),
        "form": str(score if form is None else form),
        "status": status,
        "chance_of_playing_next_round": chance,
        "minutes": 900,
    }


def _hurt(pid, name, team, **kw):
    return _el(pid, name, team, status="i", chance=0, **kw)


def _picks(ids, bank=0, captain=None, chip=None, subs=()):
    return {
        "active_chip": chip,
        "automatic_subs": [{"element_in": i, "element_out": o} for i, o in subs],
        "entry_history": {"bank": bank},
        "picks": [
            {"element": e, "position": pos, "is_captain": e == captain}
            for pos, e in (ids.items() if isinstance(ids, dict) else enumerate(ids, 1))
        ],
    }


def _fixtures(gws, teams=(1, 2, 3, 4)):
    return [
        {"event": gw, "team_h": h, "team_a": a, "team_h_difficulty": 3, "team_a_difficulty": 3}
        for gw in gws
        for h, a in zip(teams[::2], teams[1::2], strict=True)
    ]


def _chip(pid, name, start, stop):
    return {"id": pid, "name": name, "number": 1, "start_event": start, "stop_event": stop}


@pytest.fixture
def fpl():
    """Routes for a manager (id 9) between GW10 and GW11; tests change what they need."""
    fpl_client.clear_cache()
    routes = {
        "bootstrap-static/": {
            "events": [
                {"id": gw, "finished": gw <= 10, "is_next": gw == 11, "is_current": gw == 10}
                for gw in range(1, 39)
            ],
            "teams": [{"id": i, "name": f"Team{i}", "short_name": f"T{i}"} for i in range(1, 5)],
            "elements": [],
            "chips": [],
        },
        "fixtures/": _fixtures(range(11, 20)),
        "entry/9/": {"name": "My XI", "current_event": 10, "started_event": 1},
        "entry/9/event/10/picks/": _picks([]),
        "entry/9/history/": {"chips": []},
        "entry/9/transfers/": [],
    }

    def fetch(path):
        if path not in routes:
            raise fpl_client.FPLNotFound(path)
        if isinstance(routes[path], Exception):
            raise routes[path]
        return copy.deepcopy(routes[path])

    with patch.object(fpl_client, "_fetch", side_effect=fetch):
        yield routes
    fpl_client.clear_cache()


def _squad(routes, elements, ids, **kw):
    routes["bootstrap-static/"]["elements"] = elements
    routes["entry/9/event/10/picks/"] = _picks(ids, **kw)


def _week(out, gw):
    return next(line for line in out.splitlines() if line.startswith(f"{gw} | "))


# --- plan_transfers ---------------------------------------------------------------------


async def test_replaces_injured_starter_then_saves(fpl):
    _squad(fpl, [_hurt(1, "Hurt", 1), _el(2, "Keep", 2), _el(10, "New", 3, score=6)], [1, 2])
    out = await plan_transfers(9, 1)
    assert "Hurt (T1) injured -> New (T3) [MID, sell £6.0m, buy £6.0m]" in _week(out, 11)
    assert _week(out, 11).endswith("| +30.0 | 0")
    assert _week(out, 12) == "12 | 1 | save the transfer | - | 0"
    assert _week(out, 13).startswith("13 | 2 |")
    assert "GW11-15" in out and "no -4 is worth taking" in out


async def test_hit_only_when_it_clears_the_margin(fpl):
    els = [_hurt(1, "A", 1), _hurt(2, "B", 2), _el(10, "C", 3, score=7), _el(11, "D", 4, score=7)]
    _squad(fpl, els, [1, 2])
    out = await plan_transfers(9, 1)
    assert _week(out, 11).endswith("| -4")
    assert "hits -4, net +66.0" in out

    fpl_client.clear_cache()
    _squad(fpl, [_el(3, "Meh", 1), _el(12, "Better", 3, score=5.6)], [3])
    out = await plan_transfers(9, 0)
    assert "save" in _week(out, 11) and "Better" in _week(out, 12)


@pytest.mark.parametrize(("bank", "bought"), [(5, "Cheap"), (40, "Pricey")])
async def test_budget_and_position(fpl, bank, bought):
    els = [
        _hurt(1, "Hurt", 1, cost=50),
        _el(10, "Pricey", 3, cost=90, score=9),
        _el(11, "Striker", 3, pos=4, cost=50, score=9),
        _el(12, "Cheap", 3, cost=55),
    ]
    _squad(fpl, els, [1], bank=bank)
    out = await plan_transfers(9, 1)
    assert f"-> {bought} (T3)" in _week(out, 11)
    assert "Striker" not in out


async def test_three_per_club(fpl):
    own = [_el(20 + i, f"Own{i}", 3, form=9) for i in range(3)]
    els = [_hurt(1, "Hurt", 1), *own, _el(10, "Star", 3, score=9), _el(11, "Other", 4, score=6)]
    _squad(fpl, els, [1, 20, 21, 22])
    assert "-> Other (T4)" in _week(await plan_transfers(9, 1), 11)


async def test_selling_price_ignores_free_hit_buys(fpl):
    fpl["entry/9/history/"]["chips"] = [{"name": "freehit", "event": 5}]
    fpl["entry/9/transfers/"] = [
        {"element_in": 1, "element_in_cost": 50, "event": 3, "time": "2026-09-01"},
        {"element_in": 1, "element_in_cost": 57, "event": 5, "time": "2026-09-20"},
    ]
    _squad(fpl, [_hurt(1, "Hurt", 1, cost=57), _el(10, "New", 3, cost=53)], [1])
    assert "sell £5.3m" in _week(await plan_transfers(9, 1), 11)


def test_selling_price_rule():
    assert [manager.selling_price(50, now) for now in (53, 51, 50, 48)] == [51, 50, 50, 48]


async def test_free_hit_plans_from_the_squad_that_returns(fpl):
    _squad(fpl, [_hurt(1, "Hurt", 1), _el(2, "Temp", 2), _el(10, "New", 3)], [2], chip="freehit")
    fpl["entry/9/event/9/picks/"] = _picks([1])
    out = await plan_transfers(9, 1)
    assert "uses the squad from GW9" in out and "Hurt (T1)" in _week(out, 11)


def test_automatic_subs_are_undone():
    picks = _picks([*range(1, 11), 12, 11], subs=[(12, 11)])
    assert manager.starters(picks) == set(range(1, 12))


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ((9, None), "ask the manager"),
        ((9, 6), "free_transfers must be between 0 and 5"),
        ((9, 1, 9), "gameweeks must be between 2 and 8"),
        ((0, 1), "team_id must be at least 1"),
        ((8, 1), "no data for team 8"),
    ],
)
async def test_plan_transfers_bad_input(fpl, args, message):
    assert message in await plan_transfers(*args)


# --- plan_chips -------------------------------------------------------------------------


async def test_chips_ranked_inside_their_window(fpl):
    fpl["bootstrap-static/"]["chips"] = [
        _chip(1, "bboost", 1, 11),
        _chip(2, "3xc", 1, 19),
        _chip(3, "freehit", 1, 19),
        _chip(4, "wildcard", 2, 11),
        _chip(5, "bboost", 20, 38),
    ]
    fpl["entry/9/history/"]["chips"] = [{"name": "freehit", "event": 4}]
    # Team 1 doubles in GW13; teams 3 and 4 blank in GW14.
    fpl["fixtures/"] = [
        *_fixtures([11, 12, 13]),
        *_fixtures([13], teams=(1, 2)),
        *_fixtures([14], teams=(1, 2)),
        {**_fixtures([1])[0], "event": None},
    ]
    els = [_el(1, "Star", 1, score=8), _el(2, "Mid", 3), _el(3, "Sub", 2, score=3)]
    _squad(fpl, els, {1: 1, 2: 2, 12: 3})
    out = await plan_chips(9)
    assert "Bench Boost (GW1-11): GW11 (3.0). Last chance" in out
    assert "Triple Captain (GW1-19): GW13 on Star (T1) (16.0)" in out
    assert "Free Hit" not in out.split("How it scores")[0]  # already played in this window
    assert "Bench Boost (GW20-38): no gameweek left" in out
    assert "2 chips to use by GW11 but only 1 gameweek" in out
    assert "14 | 3.0 | Star (T1) 8.0 | 1 | 0" in out


async def test_free_hit_blanks_and_no_back_to_back(fpl):
    fpl["bootstrap-static/"]["chips"] = [_chip(3, "freehit", 11, 19)]
    fpl["entry/9/history/"]["chips"] = [{"name": "freehit", "event": 10}]
    fpl["fixtures/"] = [*_fixtures([11, 12], teams=(1, 2)), *_fixtures([13])]
    _squad(fpl, [_el(1, "Blank", 3)], [1])
    assert "Free Hit (GW11-19): GW12 (1 starters blank)" in await plan_chips(9)


async def test_no_chips_left(fpl):
    fpl["bootstrap-static/"]["chips"] = [_chip(1, "wildcard", 2, 19)]
    _squad(fpl, [_el(1, "A", 1)], [1])
    assert "No Triple Captain, Bench Boost or Free Hit left" in await plan_chips(9)


# --- analyse_rivals ---------------------------------------------------------------------


def _league(routes, ranks, my_rank):
    routes["entry/9/"]["leagues"] = {
        "classic": [{"id": 5, "name": "Office", "entry_rank": my_rank}]
    }
    for page in {(r - 1) // 50 + 1 for r in ranks}:
        routes[f"leagues-classic/5/standings/?page_standings={page}"] = {
            "standings": {
                "results": [
                    {
                        "entry": 9 if r == my_rank else 1000 + r,
                        "entry_name": f"Team{r}",
                        "player_name": f"Boss{r}",
                        "rank": r,
                        "total": 900 - r,
                    }
                    for r in ranks
                    if (r - 1) // 50 + 1 == page
                ]
            }
        }


async def test_rivals_compared_and_failures_listed(fpl):
    _league(fpl, range(1, 5), 2)
    _squad(fpl, [_el(i, f"P{i}", 1) for i in range(1, 6)], [1, 2], captain=1)
    fpl["entry/1001/event/10/picks/"] = _picks([1, 3], captain=1, chip="3xc")
    fpl["entry/1003/event/10/picks/"] = _picks([3, 4], captain=3)
    out = await analyse_rivals(9, 5)  # 1004 has no picks
    assert "1 | Team1 | Boss1 | 1001 | +1 | P1 (T1) (same as you) | Triple Captain" in out
    assert "3 | Team3 | Boss3 | 1003 | -1 | P3 (T1) | -" in out
    assert "Same captain as you: 1 of 2." in out
    assert "not owned by you: P3 (T1)." in out
    assert "Only you have (none of them own): P2 (T1)." in out
    assert "Squad not available: Team4." in out


async def test_rivals_across_a_page_edge(fpl):
    _league(fpl, range(1, 101), 51)
    _squad(fpl, [_el(1, "P1", 1)], [1], captain=1)
    for rank in (50, 52):
        fpl[f"entry/{1000 + rank}/event/10/picks/"] = _picks([1], captain=1)
    out = await analyse_rivals(9, 5, 2)
    assert "50 | Team50" in out and "52 | Team52" in out


async def test_rivals_errors(fpl):
    assert "not in classic league 7" in await analyse_rivals(9, 7)
    assert "rivals must be between 1 and 8" in await analyse_rivals(9, 7, 9)
    fpl["entry/9/"] = RuntimeError("down")
    fpl_client.clear_cache()
    assert "could not reach the FPL API" in await analyse_rivals(9, 7)
