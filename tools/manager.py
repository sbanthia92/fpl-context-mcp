"""
Shared logic for the planning tools: a manager's squad, selling prices, chips left and
simple per-gameweek projections. Everything comes from FPL's public endpoints through
``fpl_client``.
"""

import asyncio
from dataclasses import dataclass, field

from tools import fpl_client

CHIP_NAMES = {
    "wildcard": "Wildcard",
    "freehit": "Free Hit",
    "bboost": "Bench Boost",
    "3xc": "Triple Captain",
    "manager": "Assistant Manager",
}


@dataclass
class Pick:
    player: dict  # the bootstrap element
    starter: bool
    sell: int  # selling price in tenths of £1m


@dataclass
class Squad:
    """A manager's squad as it stands for the next deadline."""

    team_id: int
    name: str
    gameweek: int  # the gameweek the picks were read from
    next_gw: int
    picks: list[Pick]
    bank: int  # tenths of £1m
    chips_used: list[dict]
    notes: list[str] = field(default_factory=list)
    stale: bool = False


def check_ints(**values) -> tuple[dict[str, int], str | None]:
    """Validate ``name=(value, low, high)`` arguments; ``high`` may be None (no limit)."""
    out: dict[str, int] = {}
    for name, (value, low, high) in values.items():
        number, err = fpl_client.to_int(value, name)
        if err:
            return {}, err
        if number < low or (high is not None and number > high):
            wanted = f"between {low} and {high}" if high is not None else f"at least {low}"
            return {}, f"Error: {name} must be {wanted}."
        out[name] = number
    return out, None


def next_gameweek(boot: dict) -> int | None:
    """The gameweek with the next deadline, or None when the season is over."""
    return next((e["id"] for e in boot.get("events", []) if e.get("is_next")), None)


def chips_available(boot: dict, used: list[dict], upcoming: int) -> list[dict]:
    """
    Chip windows (``name``, ``start_event``, ``stop_event``) that are still unspent and not
    expired. FPL lists each chip's valid gameweeks, so the two sets a season come from the data.
    """
    left = []
    for w in sorted(boot.get("chips") or [], key=lambda w: (w["start_event"], w["id"])):
        start, stop = w["start_event"], w["stop_event"]
        spent = sum(1 for c in used if c["name"] == w["name"] and start <= c["event"] <= stop)
        if stop >= upcoming and spent < w.get("number", 1):
            left.append(w)
    return left


def starters(picks: dict) -> set[int]:
    """The XI the manager picked, with FPL's automatic substitutions undone."""
    xi = {p["element"] for p in picks.get("picks", []) if p["position"] <= 11}
    for sub in picks.get("automatic_subs") or []:
        xi.discard(sub["element_in"])
        xi.add(sub["element_out"])
    return xi


def selling_price(bought: int, now: int) -> int:
    """FPL's rule: you keep half of any rise (rounded down) and take all of a fall."""
    return bought + (now - bought) // 2 if now > bought else now


def _bought_at(transfers: list[dict], chips_used: list[dict]) -> dict[int, int]:
    """What the manager last paid per player. Free Hit squads are temporary, so skip them."""
    free_hits = {c["event"] for c in chips_used if c["name"] == "freehit"}
    paid = {}
    for t in sorted(transfers, key=lambda t: t["time"]):
        if t["event"] not in free_hits:
            paid[t["element_in"]] = t["element_in_cost"]
    return paid


async def load_squad(boot: dict, team_id: int, next_gw: int) -> Squad | None:
    """
    The squad a manager takes into the next deadline, or None if they have not played yet.
    After a Free Hit that is the squad from the gameweek before it. Raises what
    ``fpl_client.get`` raises.
    """
    entry, stale = await fpl_client.get(f"entry/{team_id}/", fpl_client.TTL_ENTRY)
    gw = entry.get("current_event")
    if not gw:
        return None
    (picks, s1), (history, s2), (transfers, s3) = await asyncio.gather(
        fpl_client.get(f"entry/{team_id}/event/{gw}/picks/", fpl_client.TTL_ENTRY),
        fpl_client.get(f"entry/{team_id}/history/", fpl_client.TTL_ENTRY),
        fpl_client.get(f"entry/{team_id}/transfers/", fpl_client.TTL_ENTRY),
    )
    stale = stale or s1 or s2 or s3
    notes = []
    if picks.get("active_chip") == "freehit" and gw > 1:
        notes.append(f"Free Hit was played in GW{gw}, so this uses the squad from GW{gw - 1}.")
        gw -= 1
        picks, s4 = await fpl_client.get(f"entry/{team_id}/event/{gw}/picks/", fpl_client.TTL_ENTRY)
        stale = stale or s4

    chips_used = history.get("chips", [])
    paid = _bought_at(transfers, chips_used)
    from_start = entry.get("started_event", 1) == 1
    if not from_start:
        notes.append(
            "This team joined after GW1, so players it has owned from the start are valued at "
            "today's price, which can be too high."
        )
    players = {p["id"]: p for p in boot.get("elements", [])}
    xi = starters(picks)
    squad = []
    for pick in picks.get("picks", []):
        p = players.get(pick["element"])
        if p is None:
            continue
        now = p["now_cost"]
        opening = now - p.get("cost_change_start", 0) if from_start else now
        squad.append(
            Pick(p, p["id"] in xi, selling_price(paid.get(p["id"], opening), now)),
        )
    return Squad(
        team_id=team_id,
        name=entry.get("name", "Team"),
        gameweek=gw,
        next_gw=next_gw,
        picks=squad,
        bank=(picks.get("entry_history") or {}).get("bank", 0),
        chips_used=chips_used,
        notes=notes,
        stale=stale,
    )


def difficulties(fixtures: list[dict]) -> dict[int, dict[int, list[int | None]]]:
    """gameweek -> team id -> FDR of each fixture. Fixtures without a gameweek are left out."""
    out: dict[int, dict[int, list]] = {}
    for f in fixtures:
        if f.get("event") is None:
            continue
        by_team = out.setdefault(f["event"], {})
        by_team.setdefault(f["team_h"], []).append(f.get("team_h_difficulty"))
        by_team.setdefault(f["team_a"], []).append(f.get("team_a_difficulty"))
    return out


def fixture_ease(fdrs: list[int | None]) -> float:
    """Sum over a gameweek's fixtures: FDR 3 counts 1, easier more, harder less, blank 0."""
    return sum((6 - d) / 3 if d else 1.0 for d in fdrs)


def availability(player: dict, is_next_gw: bool) -> float:
    """FPL's own chance for the next gameweek; after that a player is either fit or out."""
    chance = player.get("chance_of_playing_next_round")
    if is_next_gw and chance is not None:
        return chance / 100
    return 1.0 if player.get("status") in ("a", "d") else 0.0


def number(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def label(player: dict, teams: dict[int, dict]) -> str:
    return f"{player['web_name']} ({teams.get(player['team'], {}).get('short_name', '?')})"


def not_found(team_id: int) -> str:
    return (
        f"Error: FPL has no data for team {team_id}. Check the ID (it is the number in the URL "
        "of the FPL 'Points' page)."
    )
