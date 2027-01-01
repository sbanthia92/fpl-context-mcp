"""
MCP tool: get_league_standings

A classic mini-league's table by league ID, or the list of mini-leagues a manager is in
(so a league ID can be found from a team ID). Public endpoints only, one request per page.
"""

import logging

from tools import fpl_client

log = logging.getLogger(__name__)

_COLUMNS = ["rank", "move", "team", "manager", "team_id", "GW", "total", "behind"]
_LEAGUE_COLUMNS = ["league_id", "league", "rank", "last_rank"]


def _move(rank: int | None, last: int | None) -> str:
    """Places gained (+) or lost (-) since the last gameweek; FPL uses 0 for a new entry."""
    if not last or not rank:
        return "new"
    return f"{last - rank:+d}" if last != rank else "="


async def _manager_leagues(team_id: int) -> str:
    try:
        entry, stale = await fpl_client.get(f"entry/{team_id}/", fpl_client.TTL_ENTRY)
    except fpl_client.FPLNotFound:
        return f"Error: FPL has no data for team {team_id}. Check the ID."
    except Exception as exc:
        log.error("Could not fetch leagues of %s: %s", team_id, exc, exc_info=True)
        return fpl_client.unreachable_error(exc)
    # league_type "s" marks FPL's own leagues (Overall, country, club); the rest are joined.
    leagues = [
        lg for lg in (entry.get("leagues") or {}).get("classic", []) if lg.get("league_type") != "s"
    ]
    if not leagues:
        return f"Team {team_id} is in no classic mini-leagues (only FPL's own global ones)."
    rows = [
        {
            "league_id": lg["id"],
            "league": lg.get("name", "?"),
            "rank": lg.get("entry_rank") or "-",
            "last_rank": lg.get("entry_last_rank") or "-",
        }
        for lg in leagues
    ]
    out = f"Classic mini-leagues of {entry.get('name', 'team')} (id {team_id}):\n"
    out += fpl_client.format_table(_LEAGUE_COLUMNS, rows)
    out += "\n\nPass a league_id to see its table."
    if stale:
        out += f"\n\n{fpl_client.STALE_NOTE}"
    return out


async def get_league_standings(
    league_id: int | None = None, team_id: int | None = None, page: int | None = None
) -> str:
    """
    A classic mini-league table, or a manager's mini-leagues.

    Args:
        league_id: The league's ID (the number in its FPL URL).
        team_id:   A manager's FPL team ID. Alone, lists their mini-leagues; with
                   league_id, marks their row in the table.
        page:      Page of the table, 50 managers each (default 1).

    Returns:
        A plain-text table, or an error message.
    """
    if league_id is None and team_id is None:
        return "Error: give a league_id, or a team_id to list that manager's mini-leagues."
    values = {"league_id": league_id, "team_id": team_id, "page": 1 if page is None else page}
    for name, value in values.items():
        if value is None:
            continue
        number, err = fpl_client.to_int(value, name)
        if err:
            return err
        if number < 1:
            return f"Error: {name} must be a positive whole number."
        values[name] = number
    league_id, team_id, page = values["league_id"], values["team_id"], values["page"]
    if league_id is None:
        return await _manager_leagues(team_id)

    try:
        data, stale = await fpl_client.get(
            f"leagues-classic/{league_id}/standings/?page_standings={page}",
            fpl_client.TTL_LEAGUE,
        )
    except fpl_client.FPLNotFound:
        return (
            f"Error: FPL has no classic league {league_id}. Check the ID (the number in the "
            "league's URL); head-to-head leagues are not supported."
        )
    except Exception as exc:
        log.error("Could not fetch league %s: %s", league_id, exc, exc_info=True)
        return fpl_client.unreachable_error(exc)

    name = (data.get("league") or {}).get("name", "League")
    standings = data.get("standings") or {}
    results = standings.get("results", [])
    if not results:
        if page > 1:
            return f"{name} (id {league_id}) has no managers on page {page}."
        return f"{name} (id {league_id}) has no standings yet (tables start after a gameweek)."

    # The leader is only on page 1, so later pages can't show a gap.
    me = next((r for r in results if r.get("entry") == team_id), None) if team_id else None
    leader = results[0] if page == 1 else None
    rows = [
        {
            "rank": r.get("rank", "-"),
            "move": _move(r.get("rank"), r.get("last_rank")),
            "team": r.get("entry_name", "?") + (" (asked about)" if r is me else ""),
            "manager": r.get("player_name", "?"),
            "team_id": r.get("entry", "-"),
            "GW": r.get("event_total", "-"),
            "total": r.get("total", "-"),
            "behind": leader["total"] - r["total"] if leader else "-",
        }
        for r in results
    ]
    out = f"{name} (id {league_id}), page {page}:\n" + fpl_client.format_table(_COLUMNS, rows)
    if team_id and not me:
        out += f"\n\nTeam {team_id} is not on this page."
    if standings.get("has_next"):
        out += f"\n\nMore managers on page {page + 1}."
    out += (
        "\n\nmove is places gained or lost since last gameweek; GW is this gameweek's points; "
        "behind is points behind the leader. Totals can lag while matches are being played. "
        "Use a team_id with get_manager_squad to see that manager's squad and chips."
    )
    if stale:
        out += f"\n\n{fpl_client.STALE_NOTE}"
    return out
