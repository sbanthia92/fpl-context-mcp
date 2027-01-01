"""
MCP tool: analyse_rivals

Compares a manager's squad with the managers closest to them in a classic mini-league:
captains, chips, and the players only one side has.
"""

import asyncio
import logging

from tools import fpl_client, manager

log = logging.getLogger(__name__)

MAX_RIVALS = 8  # one FPL request each, so keep it small
DEFAULT_RIVALS = 5
_PAGE_SIZE = 50
_LIST_CAP = 6

_COLUMNS = ["rank", "team", "manager", "team_id", "pts_vs_you", "captain", "chip"]


def _captain(picks: dict) -> int | None:
    return next((p["element"] for p in picks.get("picks", []) if p.get("is_captain")), None)


def _owned(picks: dict) -> set[int]:
    return {p["element"] for p in picks.get("picks", [])}


async def analyse_rivals(team_id: int, league_id: int, rivals: int | None = None) -> str:
    """
    A manager against their nearest rivals in a classic mini-league.

    Args:
        team_id:   The manager's FPL team ID.
        league_id: The league's ID (the number in its FPL URL).
        rivals:    How many rivals to compare, 1-8 (default 5).

    Returns:
        A plain-text comparison, or an error message.
    """
    args, err = manager.check_ints(
        team_id=(team_id, 1, None),
        league_id=(league_id, 1, None),
        rivals=(DEFAULT_RIVALS if rivals is None else rivals, 1, MAX_RIVALS),
    )
    if err:
        return err
    team_id, league_id, count = args["team_id"], args["league_id"], args["rivals"]

    try:
        (boot, stale_b), (entry, stale_e) = await asyncio.gather(
            fpl_client.bootstrap(),
            fpl_client.get(f"entry/{team_id}/", fpl_client.TTL_ENTRY),
        )
    except fpl_client.FPLNotFound:
        return manager.not_found(team_id)
    except Exception as exc:
        log.error("Could not fetch team %s: %s", team_id, exc, exc_info=True)
        return fpl_client.unreachable_error(exc)
    joined = (entry.get("leagues") or {}).get("classic", [])
    league = next((lg for lg in joined if lg["id"] == league_id), None)
    if league is None:
        return (
            f"Error: team {team_id} is not in classic league {league_id}. Call "
            "get_league_standings with only team_id to list the leagues it is in."
        )
    gw, my_rank = entry.get("current_event"), league.get("entry_rank")
    if not gw or not my_rank:
        return f"{league['name']} has no standings for team {team_id} yet."

    # The manager's own page, plus the neighbouring one when they sit near its edge.
    first, last = max(1, my_rank - count), my_rank + count
    pages = sorted({(first - 1) // _PAGE_SIZE + 1, (last - 1) // _PAGE_SIZE + 1})
    try:
        tables = await asyncio.gather(
            *(
                fpl_client.get(
                    f"leagues-classic/{league_id}/standings/?page_standings={page}",
                    fpl_client.TTL_LEAGUE,
                )
                for page in pages
            )
        )
        mine, stale_p = await fpl_client.get(
            f"entry/{team_id}/event/{gw}/picks/", fpl_client.TTL_ENTRY
        )
    except fpl_client.FPLNotFound:
        return f"Error: FPL has no GW{gw} squad or table for team {team_id} in this league."
    except Exception as exc:
        log.error("Could not fetch league %s: %s", league_id, exc, exc_info=True)
        return fpl_client.unreachable_error(exc)
    stale = stale_b or stale_e or stale_p or any(s for _, s in tables)
    table = [r for data, _ in tables for r in (data.get("standings") or {}).get("results", [])]
    at = next((i for i, r in enumerate(table) if r["entry"] == team_id), None)
    if at is None:
        return (
            f"Error: could not find team {team_id} in the {league['name']} table. Try again soon."
        )
    me = table[at]
    near = sorted((i for i in range(len(table)) if i != at), key=lambda i: (abs(i - at), i))
    chosen = [table[i] for i in sorted(near[:count])]
    if not chosen:
        return f"Team {team_id} is the only manager in {league['name']}, so there are no rivals."

    fetched = await asyncio.gather(
        *(
            fpl_client.get(f"entry/{r['entry']}/event/{gw}/picks/", fpl_client.TTL_ENTRY)
            for r in chosen
        ),
        return_exceptions=True,
    )
    teams = fpl_client.teams_by_id(boot)
    names = {p["id"]: manager.label(p, teams) for p in boot.get("elements", [])}

    def listed(ids: set[int]) -> str:
        known = sorted(names.get(i, "?") for i in ids)
        extra = f" and {len(known) - _LIST_CAP} more" if len(known) > _LIST_CAP else ""
        return (", ".join(known[:_LIST_CAP]) + extra) or "none"

    my_xi, my_squad, my_captain = manager.starters(mine), _owned(mine), _captain(mine)
    rows, details, missing = [], [], []
    compared, same_captain, owners, starts = 0, 0, {}, {}
    for r, result in zip(chosen, fetched, strict=True):
        if isinstance(result, BaseException):
            log.warning("No GW%s picks for team %s: %s", gw, r["entry"], result)
            missing.append(r["entry_name"])
            continue
        picks, stale_r = result
        stale = stale or stale_r
        compared += 1
        captain = _captain(picks)
        same = captain is not None and captain == my_captain
        same_captain += same
        xi, squad = manager.starters(picks), _owned(picks)
        for i in squad:
            owners[i] = owners.get(i, 0) + 1
        for i in xi:
            starts[i] = starts.get(i, 0) + 1
        chip = picks.get("active_chip")
        rows.append(
            {
                "rank": r["rank"],
                "team": r["entry_name"],
                "manager": r["player_name"],
                "team_id": r["entry"],
                "pts_vs_you": f"{r['total'] - me['total']:+d}",
                "captain": names.get(captain, "?") + (" (same as you)" if same else ""),
                "chip": manager.CHIP_NAMES.get(chip, chip) if chip else "-",
            }
        )
        details += [
            f"{r['entry_name']}:",
            f"  they start, you don't own: {listed(xi - my_squad)}",
            f"  you start, they don't own: {listed(my_xi - squad)}",
        ]
    if not rows:
        return f"Error: could not fetch any rival's GW{gw} squad. Try again soon."

    threats = {i for i, n in starts.items() if n > compared / 2 and i not in my_squad}
    unique = {i for i in my_xi if i not in owners}
    my_chip = mine.get("active_chip")
    lines = [
        f"{league['name']} (id {league_id}): {me['entry_name']} against the {compared} nearest "
        f"rival(s), GW{gw} squads",
        f"You: rank {me['rank']}, {me['total']} pts, captain {names.get(my_captain, '?')}, "
        f"chip {manager.CHIP_NAMES.get(my_chip, my_chip) if my_chip else 'none'}",
        "",
        fpl_client.format_table(_COLUMNS, rows),
        "",
        *details,
        "",
        f"Same captain as you: {same_captain} of {compared}.",
        f"Started by most of these rivals, not owned by you: {listed(threats)}.",
        f"Only you have (none of them own): {listed(unique)}.",
    ]
    if missing:
        lines.append(f"Squad not available: {', '.join(missing)}.")
    lines += [
        "",
        f"pts_vs_you: + means they are ahead of you. Squads are from GW{gw}; transfers made since "
        "are hidden until the next deadline, and a Free Hit squad is temporary. When you are "
        "ahead, sharing your rivals' picks protects the lead. When you are behind, players they "
        "don't own are how you catch up.",
    ]
    if stale:
        lines += ["", fpl_client.STALE_NOTE]
    return "\n".join(lines)
