"""
MCP tool: get_set_pieces

Who takes penalties, direct free kicks and corners for each team, in FPL's own pecking
order (the ``*_order`` fields in bootstrap-static). No extra API calls.
"""

import logging

from tools import fpl_client

log = logging.getLogger(__name__)

# column -> bootstrap field holding the taker's rank (1 = first choice, null = not a taker)
_DUTIES = {
    "penalties": "penalties_order",
    "direct free kicks": "direct_freekicks_order",
    "corners / indirect free kicks": "corners_and_indirect_freekicks_order",
}
# Takers shown per duty when listing every team; one team shows its full order.
_ALL_TEAMS_DEPTH = 2


def _takers(players: list[dict], field: str, depth: int | None) -> str:
    ranked = sorted((p for p in players if p.get(field)), key=lambda p: p[field])[:depth]
    names = []
    for p in ranked:
        status = p.get("status", "a")
        flag = "" if status == "a" else f" [{status}]"
        names.append(f"{p[field]}. {p['web_name']}{flag}")
    return ", ".join(names) or "-"


async def get_set_pieces(team: str | None = None) -> str:
    """
    Set-piece takers, for one team or all of them.

    Args:
        team: Team name or short name. Omit for the first choices of every team.

    Returns:
        A plain-text summary, or an error message.
    """
    try:
        boot, stale = await fpl_client.bootstrap()
    except Exception as exc:
        log.error("Could not fetch set pieces: %s", exc, exc_info=True)
        return fpl_client.unreachable_error(exc)

    squads: dict[int, list[dict]] = {}
    for p in boot.get("elements", []):
        squads.setdefault(p["team"], []).append(p)

    if team:
        chosen, err = fpl_client.resolve_team(boot, team)
        if err:
            return err
        squad = squads.get(chosen["id"], [])
        lines = [f"{chosen['name']} set-piece takers, first choice first:"]
        lines += [f"{duty}: {_takers(squad, field, None)}" for duty, field in _DUTIES.items()]
        out = "\n".join(lines)
    else:
        rows = [
            {
                "team": t["short_name"],
                **{
                    duty: _takers(squads.get(t["id"], []), field, _ALL_TEAMS_DEPTH)
                    for duty, field in _DUTIES.items()
                },
            }
            for t in sorted(boot.get("teams", []), key=lambda t: t["name"])
        ]
        out = fpl_client.format_table(["team", *_DUTIES], rows)
        out += f"\n\nTop {_ALL_TEAMS_DEPTH} per duty; pass a team for its full order."

    out += (
        "\n\nThis is FPL's listed order, not a guarantee: it can lag a change, and who takes one "
        "depends on who is on the pitch. '-' means FPL lists nobody. [d] doubtful, [i] injured, "
        "[s] suspended, [u] unavailable, [n] not in squad."
    )
    if stale:
        out += f"\n\n{fpl_client.STALE_NOTE}"
    return out
