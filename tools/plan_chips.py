"""
MCP tool: plan_chips

Ranks the gameweeks left for each Triple Captain, Bench Boost and Free Hit a manager still
has, from their current squad's fixtures. A transparent ranking, not a forecast.
"""

import logging

from tools import fpl_client, manager

log = logging.getLogger(__name__)

_TOP = 3
_COLUMNS = ["GW", "bench_boost", "triple_captain", "starters_blank", "players_doubling"]

_METHOD = (
    "How it scores: points per game x fixture ease (FDR 3 = 1, doubles count twice, blanks 0) x "
    "availability. bench_boost adds up the four bench players, triple_captain is the best single "
    "player, and Free Hit goes by how many starters have no fixture. It is a ranking, not a "
    "points forecast. It uses today's squad, so transfers change it, and counts injured or "
    "suspended players as out throughout. Postponed matches with no new date are missing, so "
    "doubles and blanks can still appear. Wildcard timing is not covered. Only one chip can be "
    "played per gameweek."
)


def _score_gameweek(squad: manager.Squad, gw: int, fdrs: dict[int, list], teams: dict) -> dict:
    rows = []
    for pick in squad.picks:
        p = pick.player
        games = fdrs.get(p["team"], [])
        score = (
            manager.number(p.get("points_per_game"))
            * manager.fixture_ease(games)
            * manager.availability(p, gw == squad.next_gw)
        )
        rows.append((score, pick, len(games)))
    best = max(rows, key=lambda r: r[0])
    return {
        "GW": gw,
        "bboost": sum(score for score, pick, _ in rows if not pick.starter),
        "3xc": best[0],
        "3xc_pick": manager.label(best[1].player, teams),
        "freehit": sum(1 for _, pick, games in rows if pick.starter and not games),
        "doubling": sum(1 for _, _, games in rows if games > 1),
    }


def _chip_line(window: dict, weeks: list[dict], squad: manager.Squad) -> str:
    chip, stop = window["name"], window["stop_event"]
    weeks = [w for w in weeks if window["start_event"] <= w["GW"] <= stop]
    if chip == "freehit" and any(
        c["name"] == "freehit" and c["event"] == squad.next_gw - 1 for c in squad.chips_used
    ):
        # FPL does not allow Free Hit two gameweeks in a row.
        weeks = [w for w in weeks if w["GW"] != squad.next_gw]
    name = f"{manager.CHIP_NAMES[chip]} (GW{window['start_event']}-{stop})"
    if not weeks:
        return f"{name}: no gameweek left that it can be played in."
    ranked = sorted(weeks, key=lambda w: w[chip], reverse=True)[:_TOP]
    if chip == "freehit":
        ranked = [w for w in ranked if w["freehit"]]
        if not ranked:
            line = f"{name}: none of your starters has a blank gameweek scheduled."
        else:
            line = f"{name}: " + ", ".join(
                f"GW{w['GW']} ({w['freehit']} starters blank)" for w in ranked
            )
    elif chip == "3xc":
        line = f"{name}: " + ", ".join(
            f"GW{w['GW']} on {w['3xc_pick']} ({w['3xc']:.1f})" for w in ranked
        )
    else:
        line = f"{name}: " + ", ".join(f"GW{w['GW']} ({w['bboost']:.1f})" for w in ranked)
    if stop == squad.next_gw:
        line += f". Last chance: it is lost after the GW{stop} deadline."
    return line


async def plan_chips(team_id: int) -> str:
    """
    Best gameweeks for a manager's remaining Triple Captain, Bench Boost and Free Hit.

    Args:
        team_id: The manager's FPL team ID.

    Returns:
        A plain-text ranking per chip and a gameweek table, or an error message.
    """
    args, err = manager.check_ints(team_id=(team_id, 1, None))
    if err:
        return err
    team_id = args["team_id"]
    try:
        boot, stale_b = await fpl_client.bootstrap()
        next_gw = manager.next_gameweek(boot)
        if next_gw is None:
            return "No gameweeks left this season, so there are no chips to plan."
        squad = await manager.load_squad(boot, team_id, next_gw)
        fixtures, stale_f = await fpl_client.fixtures()
    except fpl_client.FPLNotFound:
        return manager.not_found(team_id)
    except Exception as exc:
        log.error("Could not plan chips for %s: %s", team_id, exc, exc_info=True)
        return fpl_client.unreachable_error(exc)
    if squad is None or not squad.picks:
        return f"Team {team_id} has not played a gameweek yet, so there is no squad to plan from."
    if not boot.get("chips"):
        return "Error: FPL is not listing this season's chips, so they can't be planned."

    left = manager.chips_available(boot, squad.chips_used, next_gw)
    windows = [w for w in left if w["name"] in ("bboost", "3xc", "freehit")]
    title = f"Chip plan for {squad.name} (id {team_id}), from GW{next_gw}"
    if not windows:
        return f"{title}:\nNo Triple Captain, Bench Boost or Free Hit left this season."

    teams = fpl_client.teams_by_id(boot)
    by_gw = manager.difficulties(fixtures)
    weeks = [
        _score_gameweek(squad, gw, by_gw[gw], teams)
        for gw in sorted(by_gw)
        if gw >= next_gw and any(w["start_event"] <= gw <= w["stop_event"] for w in windows)
    ]
    lines = [f"{title}:", *squad.notes, "", "Best gameweeks per chip (score), best first:"]
    lines += [f"- {_chip_line(w, weeks, squad)}" for w in windows]
    for stop in sorted({w["stop_event"] for w in left}):
        chips = [w for w in left if w["stop_event"] == stop]
        gws = stop - max(next_gw, min(w["start_event"] for w in chips)) + 1
        if len(chips) > gws:
            lines.append(
                f"- You have {len(chips)} chips to use by GW{stop} but only {gws} gameweek(s), "
                "so not all can be played."
            )
    rows = [
        {
            "GW": w["GW"],
            "bench_boost": f"{w['bboost']:.1f}",
            "triple_captain": f"{w['3xc_pick']} {w['3xc']:.1f}",
            "starters_blank": w["freehit"],
            "players_doubling": w["doubling"],
        }
        for w in weeks
    ]
    lines += ["", fpl_client.format_table(_COLUMNS, rows), "", _METHOD]
    if stale_b or stale_f or squad.stale:
        lines += ["", fpl_client.STALE_NOTE]
    return "\n".join(lines)
