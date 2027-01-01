"""
MCP tool: plan_transfers

Plans a manager's transfers over the next few gameweeks: who to sell and buy, in which
gameweek, when to save the transfer, and whether a points hit is worth it. The maths is a
transparent heuristic done in code, so the same data always gives the same plan.
"""

import logging

from tools import fpl_client, manager

log = logging.getLogger(__name__)

MIN_GAMEWEEKS, MAX_GAMEWEEKS, DEFAULT_GAMEWEEKS = 2, 8, 5
MAX_FREE_TRANSFERS = 5  # most free transfers FPL lets a manager bank
_HIT_COST = 4
# Projections are noisy, so a hit is planned only when it beats its cost by this margin.
_HIT_MARGIN = 2.0
_MIN_MOVE_GAIN = 2.0  # a move must project at least this much over the horizon
_MOVE_POOL = 5  # the timing search is exhaustive, so keep this small
_MAX_PER_CLUB = 3
_BENCH_WEIGHT = 0.3  # outfield subs come on now and then; a bench keeper almost never
_KEEP_FORM = 8.0  # never sell a fit player in this kind of form
_MIN_MINUTES_SHARE = 0.4  # targets must have played this share of possible minutes
_OTHER_OPTIONS = 8

_FLAGS = {"d": " doubtful", "i": " injured", "s": " suspended", "u": " unavailable"}

_COLUMNS = ["GW", "free_transfers", "action", "gain", "hit"]
_OPTION_COLUMNS = ["out", "in", "pos", "sell", "buy", "gain"]

_METHOD = (
    "How it works: each player's gameweek is (points per game + form) / 2 x fixture ease (FDR 3 = "
    "1, doubles count twice, blanks 0) x availability. gain is the extra points projected from "
    "that gameweek to the end of the plan. Injured and suspended players count as out throughout, "
    f"bench players count at {_BENCH_WEIGHT:.0%} and a bench keeper at 0. Fit players on form "
    f"{_KEEP_FORM:.0f}+ are never sold. A -4 is planned only if it gains at least "
    f"{_HIT_COST + _HIT_MARGIN:.0f} points. Moves are like-for-like by position. It is a rough "
    "guide, not a forecast, and it puts no value on keeping transfers for later news. Selling "
    "prices are worked out from the team's public transfer history and can be £0.1m out, so "
    "check the budget in the FPL app. Transfers already made for the next deadline are not "
    "public, so they are not included. Check injuries with get_live_availability before acting."
)


def _project(player: dict, horizon: list[int], by_gw: dict) -> list[float]:
    base = (manager.number(player.get("points_per_game")) + manager.number(player.get("form"))) / 2
    return [
        base
        * manager.fixture_ease(by_gw.get(gw, {}).get(player["team"], []))
        * manager.availability(player, i == 0)
        for i, gw in enumerate(horizon)
    ]


def _fits(moves: list[dict], bank: int, clubs: dict[int, int]) -> bool:
    """Within budget and at most three per club with every one of ``moves`` made."""
    counts = dict(clubs)
    for m in moves:
        bank += m["sell"] - m["in"]["now_cost"]
        counts[m["out"]["team"]] -= 1
        counts[m["in"]["team"]] = counts.get(m["in"]["team"], 0) + 1
    # A club already over the limit (after a real-life transfer) must not block other moves.
    return bank >= 0 and all(
        n <= max(_MAX_PER_CLUB, clubs.get(club, 0)) for club, n in counts.items()
    )


def _candidate_moves(
    boot: dict, squad: manager.Squad, horizon: list[int], by_gw: dict
) -> list[dict]:
    """Every affordable like-for-like swap, best projected gain first."""
    owned = {pick.player["id"] for pick in squad.picks}
    finished = sum(1 for e in boot.get("events", []) if e.get("finished"))
    min_minutes = finished * 90 * _MIN_MINUTES_SHARE
    targets = [
        (p, _project(p, horizon, by_gw))
        for p in boot.get("elements", [])
        if p["id"] not in owned and p.get("status") == "a" and p.get("minutes", 0) >= min_minutes
    ]
    moves = []
    for pick in squad.picks:
        out = pick.player
        weight = 1.0 if pick.starter else 0.0 if out["element_type"] == 1 else _BENCH_WEIGHT
        in_form = out.get("status") == "a" and manager.number(out.get("form")) >= _KEEP_FORM
        if in_form or not weight:
            continue
        keep = _project(out, horizon, by_gw)
        for target, projected in targets:
            if (
                target["element_type"] != out["element_type"]
                or target["now_cost"] > pick.sell + squad.bank
            ):
                continue
            gains = [weight * (a - b) for a, b in zip(projected, keep, strict=True)]
            if sum(gains) >= _MIN_MOVE_GAIN:
                moves.append({"out": out, "in": target, "sell": pick.sell, "gains": gains})
    moves.sort(key=lambda m: (-sum(m["gains"]), m["in"]["id"]))
    return moves


def _pick_pool(moves: list[dict], bank: int, clubs: dict[int, int]) -> list[dict]:
    """The best moves that can all be made together (no player used twice)."""
    pool: list[dict] = []
    for m in moves:
        if len(pool) == _MOVE_POOL:
            break
        clash = any(m["out"] is p["out"] or m["in"] is p["in"] for p in pool)
        if not clash and _fits([*pool, m], bank, clubs):
            pool.append(m)
    return pool


def _next_free(free: int, made: int) -> int:
    return min(MAX_FREE_TRANSFERS, max(0, free - made) + 1)


def _best_schedule(
    pool: list[dict], weeks: int, free: int, bank: int, clubs: dict[int, int]
) -> list[list[dict]]:
    """
    The moves to make before each deadline. Tries every subset of the pool (at most 2^5) in
    every gameweek, keeping the best plan per (moves done, free transfers banked).
    """
    subsets = range(1 << len(pool))
    members = [[m for i, m in enumerate(pool) if mask >> i & 1] for mask in subsets]
    legal = [_fits(moves, bank, clubs) for moves in members]
    states: dict[tuple[int, int], tuple[float, list[int]]] = {(0, free): (0.0, [])}
    for week in range(weeks):
        after: dict[tuple[int, int], tuple[float, list[int]]] = {}
        for (done, ft), (score, plan) in states.items():
            for new in subsets:
                if new & done or not legal[done | new]:
                    continue
                made = len(members[new])
                value = score + sum(sum(m["gains"][week:]) for m in members[new])
                value -= max(0, made - ft) * (_HIT_COST + _HIT_MARGIN)
                key = (done | new, _next_free(ft, made))
                if key not in after or value > after[key][0]:
                    after[key] = (value, [*plan, new])
        states = after
    _, best = max(states.values(), key=lambda s: s[0])
    return [members[mask] for mask in best]


def _money(tenths: int) -> str:
    return f"£{tenths / 10:.1f}m"


async def plan_transfers(
    team_id: int, free_transfers: int | None = None, gameweeks: int | None = None
) -> str:
    """
    A transfer plan for a manager's squad.

    Args:
        team_id:        The manager's FPL team ID.
        free_transfers: Free transfers they have for the next deadline (0-5). FPL does not
                        publish it, so it must come from the manager.
        gameweeks:      Gameweeks to plan, 2-8 (default 5).

    Returns:
        A plain-text plan per gameweek plus other good swaps, or an error message.
    """
    args, err = manager.check_ints(
        team_id=(team_id, 1, None),
        gameweeks=(
            DEFAULT_GAMEWEEKS if gameweeks is None else gameweeks,
            MIN_GAMEWEEKS,
            MAX_GAMEWEEKS,
        ),
    )
    if err:
        return err
    if free_transfers is None:
        return (
            "Error: free_transfers is needed. FPL does not publish it, so ask the manager how "
            f"many free transfers they have (0-{MAX_FREE_TRANSFERS}, shown on the Transfers page "
            "of the FPL app) and call again. Do not guess."
        )
    free_arg, err = manager.check_ints(free_transfers=(free_transfers, 0, MAX_FREE_TRANSFERS))
    if err:
        return err
    team_id, free = args["team_id"], free_arg["free_transfers"]

    try:
        boot, stale_b = await fpl_client.bootstrap()
        next_gw = manager.next_gameweek(boot)
        if next_gw is None:
            return "No gameweeks left this season, so there are no transfers to plan."
        squad = await manager.load_squad(boot, team_id, next_gw)
        fixtures, stale_f = await fpl_client.fixtures()
    except fpl_client.FPLNotFound:
        return manager.not_found(team_id)
    except Exception as exc:
        log.error("Could not plan transfers for %s: %s", team_id, exc, exc_info=True)
        return fpl_client.unreachable_error(exc)
    if squad is None or not squad.picks:
        return f"Team {team_id} has not played a gameweek yet, so there is no squad to plan from."

    teams = fpl_client.teams_by_id(boot)
    horizon = [e["id"] for e in boot["events"] if next_gw <= e["id"] < next_gw + args["gameweeks"]]
    by_gw = manager.difficulties(fixtures)
    clubs: dict[int, int] = {}
    for pick in squad.picks:
        clubs[pick.player["team"]] = clubs.get(pick.player["team"], 0) + 1

    moves = _candidate_moves(boot, squad, horizon, by_gw)
    pool = _pick_pool(moves, squad.bank, clubs)
    schedule = _best_schedule(pool, len(horizon), free, squad.bank, clubs)

    def swap(m: dict) -> str:
        flag = _FLAGS.get(m["out"].get("status"), "")
        return (
            f"{manager.label(m['out'], teams)}{flag} -> {manager.label(m['in'], teams)} "
            f"[{fpl_client.POSITIONS[m['out']['element_type']]}, sell {_money(m['sell'])}, "
            f"buy {_money(m['in']['now_cost'])}]"
        )

    rows, total, hits = [], 0.0, 0
    for week, (gw, made) in enumerate(zip(horizon, schedule, strict=True)):
        gain = sum(sum(m["gains"][week:]) for m in made)
        cost = max(0, len(made) - free) * _HIT_COST
        rows.append(
            {
                "GW": gw,
                "free_transfers": free,
                "action": "; ".join(swap(m) for m in made) or "save the transfer",
                "gain": f"+{gain:.1f}" if made else "-",
                "hit": f"-{cost}" if cost else "0",
            }
        )
        total, hits, free = total + gain, hits + cost, _next_free(free, len(made))

    title = f"Transfer plan for {squad.name} (id {team_id}), GW{horizon[0]}-{horizon[-1]}"
    lines = [f"{title}, bank {_money(squad.bank)}:", *squad.notes, ""]
    lines += [fpl_client.format_table(_COLUMNS, rows), ""]
    if not any(schedule):
        lines.append("No swap is projected to gain enough, so save the transfers.")
    else:
        lines.append(f"Projected gain {total:.1f}, hits -{hits}, net {total - hits:+.1f} points.")
    lines.append(
        f"Hits: -{hits} in total is worth it on these numbers."
        if hits
        else "Hits: no -4 is worth taking on these numbers."
    )

    chosen = [id(m) for made in schedule for m in made]
    others = [m for m in moves if id(m) not in chosen][:_OTHER_OPTIONS]
    if others:
        option_rows = [
            {
                "out": manager.label(m["out"], teams),
                "in": manager.label(m["in"], teams),
                "pos": fpl_client.POSITIONS[m["out"]["element_type"]],
                "sell": _money(m["sell"]),
                "buy": _money(m["in"]["now_cost"]),
                "gain": f"+{sum(m['gains']):.1f}",
            }
            for m in others
        ]
        lines += [
            "",
            f"Other good swaps, each on its own, if made before GW{horizon[0]}:",
            fpl_client.format_table(_OPTION_COLUMNS, option_rows),
        ]

    odd = []
    for gw in horizon:
        games = by_gw.get(gw)
        if not games:  # nothing scheduled yet, which is not the same as everyone blanking
            continue
        doubles = sorted(teams[t]["short_name"] for t, g in games.items() if len(g) > 1)
        blanks = sorted(t["short_name"] for i, t in teams.items() if i not in games)
        if doubles:
            odd.append(f"GW{gw} doubles: {', '.join(doubles)}.")
        if blanks:
            odd.append(f"GW{gw} blanks: {', '.join(blanks)}.")
    if odd:
        lines += ["", *odd]
    lines += ["", _METHOD]
    if stale_b or stale_f or squad.stale:
        lines += ["", fpl_client.STALE_NOTE]
    return "\n".join(lines)
