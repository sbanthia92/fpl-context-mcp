"""
MCP resources: static reference material a client can attach to the conversation.

  fpl://glossary  — FPL status codes, FDR, positions and which tool answers what
"""

import mcp.types as types
from pydantic import AnyUrl

GLOSSARY_URI = "fpl://glossary"

GLOSSARY = """\
FPL glossary

Positions: GKP goalkeeper, DEF defender, MID midfielder, FWD forward.
Prices are in £m (the API stores tenths: 100 = £10.0m). They are current market prices:
a manager's selling price (after FPL's profit rule) can be lower. plan_transfers works it out from
the team's transfer history.

Availability status codes: a available, d doubtful, i injured, s suspended,
u unavailable (left the club / on loan), n not in squad.
chance_of_playing is FPL's estimate for the next gameweek; empty means no concern.

FDR (fixture difficulty rating): 1 easiest to 5 hardest, from the team's own point of
view and set by FPL. Blank gameweek: a team has no fixture. Double gameweek: two.

ep_next: FPL's own expected points for the next gameweek. xPts (get_xpts): this server's
baseline estimate, built from per-90 xG/xA/clean-sheet/save/bonus rates, expected minutes,
availability and FDR. Both are estimates.

Chips: one Wildcard, Free Hit, Bench Boost and Triple Captain for each half of the season.
Unused first-half chips are lost at the GW19 deadline. One chip per gameweek.

Price progress: FPL's own predictor. Over +100% a rise is expected at the next update (00:00
UK time), under -100% a fall. It is a guide, not a guarantee.

Which tool answers what:
  get_current_gameweek   deadline, what gameweek it is
  get_fixtures           the fixture list with FDR
  get_fixture_run        how hard a team's next N fixtures are; a ranked fixture ticker
  search_players         find and rank players by stat, team, position, price
  get_player_history     a player's matches this season (vs an opponent) + past totals
  get_gameweek_stats     every player's stats for one gameweek, ranked
  get_xpts               expected-points shortlist for a gameweek
  get_manager_squad      a manager's squad, chips used and chips left, from their team ID
  get_league_standings   a mini-league table, or the mini-leagues a team ID is in
  get_set_pieces         who takes penalties, free kicks and corners
  get_price_changes      price moves this gameweek and FPL's predicted rises and falls
  get_live_availability  current injuries and suspensions
  plan_transfers         who to sell and buy over the next 2-8 gameweeks, and if a hit pays
  plan_chips             the best gameweeks for the chips a manager has left
  analyse_rivals         a manager against their nearest mini-league rivals

Data limits: FPL serves match-by-match data for the current season only. Past seasons are
season totals, so "how did X do against Y in earlier seasons" cannot be answered.
"""

_RESOURCES: dict[str, tuple[types.Resource, str]] = {
    GLOSSARY_URI: (
        types.Resource(
            uri=AnyUrl(GLOSSARY_URI),
            name="glossary",
            title="FPL glossary and tool guide",
            description="Status codes, FDR, positions and which tool answers what.",
            mimeType="text/plain",
        ),
        GLOSSARY,
    ),
}


def list_resources() -> list[types.Resource]:
    return [resource for resource, _ in _RESOURCES.values()]


def read_resource(uri: str) -> str:
    """Return the text of a resource. Raises ValueError for an unknown URI."""
    entry = _RESOURCES.get(str(uri))
    if entry is None:
        raise ValueError(f"Unknown resource: {str(uri)!r}")
    return entry[1]
