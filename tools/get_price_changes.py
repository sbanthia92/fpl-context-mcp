"""
MCP tool: get_price_changes

Players whose price moved this gameweek, and FPL's own Price Change Predictor: progress
towards the next rise or fall as a percentage (over 100% = expected to change at the next
update, 00:00 UK time). Everything comes from bootstrap-static; no extra API calls.
"""

import logging

from tools import fpl_client

log = logging.getLogger(__name__)

DIRECTIONS = ("both", "rise", "fall")

_DEFAULT_LIMIT = 10
_MAX_LIMIT = 50

_COLUMNS = [
    "player",
    "team",
    "pos",
    "price",
    "GW change",
    "season change",
    "net transfers",
    "progress",
    "predicted",
    "outlook",
]


def _pct(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _predicted(p: dict) -> float | None:
    """FPL's predicted progress at the next price update (None while it is calibrating)."""
    projections = p.get("price_change_projections") or []
    nearest = min(projections, key=lambda x: x.get("offset", 0), default={})
    return _pct(nearest.get("projected_percent"))


def _score(p: dict) -> float:
    """Signed progress used for ranking: predicted if FPL gives it, else current."""
    predicted = _predicted(p)
    return predicted if predicted is not None else _pct(p.get("price_change_percent")) or 0.0


def _outlook(p: dict) -> str:
    if p.get("price_change_locked_until"):
        return f"locked until {p['price_change_locked_until']}"
    score = _score(p)
    if score > 100:
        return "rise expected"
    if score < -100:
        return "fall expected"
    return "-"


def _money(tenths: int | None) -> str:
    return f"{(tenths or 0) / 10:+.1f}" if tenths else "0.0"


def _show_pct(value: float | None) -> str:
    return "-" if value is None else f"{value:+.1f}%"


def _matching(elements: list[dict], needles: list[str]) -> list[dict]:
    """Players matching any name; an exact name ('saka') beats a substring ('Wan-Bissaka')."""
    found: dict[int, dict] = {}
    for needle in needles:
        hits = [p for p in elements if fpl_client.player_matches(p, [needle])]
        exact = [
            p
            for p in hits
            if needle in (p["web_name"].lower(), f"{p['first_name']} {p['second_name']}".lower())
        ]
        found.update((p["id"], p) for p in exact or hits)
    return list(found.values())


def _row(p: dict, teams: dict[int, dict]) -> dict:
    net = (p.get("transfers_in_event") or 0) - (p.get("transfers_out_event") or 0)
    return {
        "player": p["web_name"],
        "team": teams.get(p.get("team"), {}).get("short_name", "?"),
        "pos": fpl_client.POSITIONS.get(p.get("element_type"), "?"),
        "price": f"£{p['now_cost'] / 10:.1f}m",
        "GW change": _money(p.get("cost_change_event")),
        "season change": _money(p.get("cost_change_start")),
        "net transfers": f"{net:+d}",
        "progress": _show_pct(_pct(p.get("price_change_percent"))),
        "predicted": _show_pct(_predicted(p)),
        "outlook": _outlook(p),
    }


async def get_price_changes(
    direction: str = "both",
    players: list[str] | None = None,
    team: str | None = None,
    position: str | None = None,
    limit: int | None = None,
) -> str:
    """
    Price moves so far this gameweek and the players closest to the next one.

    Args:
        direction: 'rise', 'fall' or 'both' (default).
        players:   Names to look up. They are all shown, whichever way they are heading.
        team:      Team name or short name.
        position:  GKP, DEF, MID or FWD.
        limit:     Rows per table (default 10, max 50).

    Returns:
        Plain-text tables, or an error / empty-result message.
    """
    if direction not in DIRECTIONS:
        return f"Error: direction must be one of {', '.join(DIRECTIONS)}."
    pos_id = None
    if position:
        pos_id = fpl_client.POSITION_IDS.get(position.strip().upper())
        if pos_id is None:
            return "Error: position must be one of GKP, DEF, MID, FWD."
    cap = _DEFAULT_LIMIT
    if limit is not None:
        cap, err = fpl_client.to_int(limit, "limit")
        if err:
            return err
        cap = max(1, min(cap, _MAX_LIMIT))
    if isinstance(players, str):
        players = [players]
    needles = [n.strip().lower() for n in players or [] if n.strip()]

    try:
        boot, stale = await fpl_client.bootstrap()
    except Exception as exc:
        log.error("Could not fetch price changes: %s", exc, exc_info=True)
        return fpl_client.unreachable_error(exc)

    team_id = None
    if team:
        chosen, err = fpl_client.resolve_team(boot, team)
        if err:
            return err
        team_id = chosen["id"]

    pool = [
        p
        for p in (_matching(boot["elements"], needles) if needles else boot.get("elements", []))
        if (team_id is None or p.get("team") == team_id)
        and (pos_id is None or p.get("element_type") == pos_id)
    ]
    if not pool:
        return "No players match those filters."

    teams = fpl_client.teams_by_id(boot)
    has_predictor = any(_pct(p.get("price_change_percent")) is not None for p in pool)
    sections: list[tuple[str, list[dict]]] = []
    if needles:
        # An explicit lookup: show everyone asked for, biggest movers first.
        pool.sort(key=lambda p: abs(_score(p)), reverse=True)
        sections.append(("Players asked for", pool[:_MAX_LIMIT]))
        if len(pool) > _MAX_LIMIT:
            sections[-1] = (f"First {_MAX_LIMIT} of {len(pool)} matches", pool[:_MAX_LIMIT])
    else:
        for name, sign in (("rise", 1), ("fall", -1)):
            if direction not in ("both", name):
                continue
            moved = [p for p in pool if sign * (p.get("cost_change_event") or 0) > 0]
            moved.sort(
                key=lambda p: (sign * p["cost_change_event"], sign * _score(p)), reverse=True
            )
            title = f"Already {'risen' if sign > 0 else 'fallen'} this gameweek"
            sections.append((f"{title} ({len(moved)})", moved[:cap]))
            if has_predictor:
                near = [p for p in pool if sign * _score(p) > 0]
                near.sort(key=lambda p: sign * _score(p), reverse=True)
                sections.append((f"Closest to the next {name}", near[:cap]))

    blocks = []
    for title, rows in sections:
        table = (
            fpl_client.format_table(_COLUMNS, [_row(p, teams) for p in rows]) if rows else "none"
        )
        blocks.append(f"{title}:\n{table}")

    updated = (boot.get("game_config") or {}).get("status", {}).get("price_change_last_updated")
    if has_predictor:
        blocks.append(
            "progress is FPL's own Price Change Predictor: how far the player is towards a rise "
            "(+) or fall (-) now. predicted is where FPL expects that to be at the next update "
            "(00:00 UK time). Over 100% means a change is expected, not guaranteed: late "
            "transfers can still undo it. A price moves at most £0.3m in a gameweek."
            + (f" FPL last updated this at {updated}." if updated else "")
        )
    else:
        blocks.append("FPL is not publishing price predictions right now, so only past moves show.")
    if stale:
        blocks.append(fpl_client.STALE_NOTE)
    return "\n\n".join(blocks)
