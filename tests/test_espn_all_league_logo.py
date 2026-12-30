"""Tests for the league logo of soccer/all sensors (issue #394).

The all-leagues scoreboard and the team schedule have no league logos, so the
sensor showed the default error image. The teams API returns the logo of the
team's own league (defaultLeague), which is used when the matched game is in
that league. These replay the CF Montreal @ Seattle Sounders MLS game with
captured ESPN payloads.
"""
import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace

from freezegun import freeze_time
import pytest

from custom_components.teamtracker.const import DEFAULT_LOGO, DOMAIN
from custom_components.teamtracker.parse_espn_all import EspnAllParser
from custom_components.teamtracker.provide_espn_all import EspnAllLeaguesProvider

CAPTURES = Path(__file__).parent / "tt" / "captures"
MTL_ID = "761885"
MLS_LOGO = "https://a.espncdn.com/i/leaguelogos/soccer/500/19.png"

TEAM = json.loads(
    (CAPTURES / "espn-soccer-all-team-9726-sounders-20261018.json").read_text(
        encoding="utf-8"
    )
)
SCHED = json.loads(
    (CAPTURES / "espn-soccer-all-schedule-9726-sounders-20261018.json").read_text(
        encoding="utf-8"
    )
)

MTL_FINAL = next(e for e in SCHED["events"] if e["id"] == MTL_ID)


def _pre(event):
    event = copy.deepcopy(event)
    competition = event["competitions"][0]
    competition["status"] = {
        "type": {
            "state": "pre",
            "completed": False,
            "detail": "10/17 - 10:30 PM EDT",
            "shortDetail": "10/17 - 10:30 PM EDT",
            "name": "STATUS_SCHEDULED",
            "description": "Scheduled",
        },
    }
    for competitor in competition["competitors"]:
        competitor.pop("score", None)
    return event


class FakeEspn:
    """Stand-in for ESPN: the team and schedule calls, no scoreboard."""

    def __init__(self, next_event):
        self.team = copy.deepcopy(TEAM)
        self.team["team"]["nextEvent"] = [next_event]
        self.schedule = copy.deepcopy(SCHED)
        self.schedule["events"] = [e for e in SCHED["events"] if e["id"] != MTL_ID]

    async def __call__(
        self, hass, base_url, params, sensor_name, team_id, file_override=False
    ):
        if base_url.endswith("/schedule"):
            data = copy.deepcopy(self.schedule)
        elif "/teams/" in base_url:
            data = copy.deepcopy(self.team)
        else:
            data = None  # the all-leagues scoreboard rejects date ranges
        return {
            "data": data,
            "url": base_url,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }


def make_sensor():
    hass = SimpleNamespace(data={DOMAIN: {}}, config=SimpleNamespace(language="en"))
    coordinator = SimpleNamespace(
        name="sounders",
        sport_path="soccer",
        league_path="all",
        conference_id="",
        team_id="9726",
        team_number=None,
        hass=hass,
        update_interval=timedelta(minutes=10),
        get_lang=lambda: "en",
    )
    provider = EspnAllLeaguesProvider(coordinator)
    parser = EspnAllParser(coordinator)
    parser.setup("sounders", "soccer", "all", "XXX", "9726")
    coordinator.provider = provider
    return provider, parser


async def update(provider, parser, now):
    with freeze_time(now):
        response = await provider.async_update_sport_data()
        return parser.parse_response(response, "en")


async def test_game_in_the_teams_league_shows_that_league_logo(monkeypatch):
    monkeypatch.setattr(
        EspnAllLeaguesProvider, "async_call_espn_api", FakeEspn(_pre(MTL_FINAL))
    )
    provider, parser = make_sensor()

    values = await update(provider, parser, "2026-10-18 01:00:00")
    assert (values.state, values.opponent_name) == ("PRE", "CF Montréal")
    assert values.league_logo == MLS_LOGO

    # Later update served from the cached team schedule
    values = await update(provider, parser, "2026-10-18 01:20:00")
    assert values.state == "PRE"
    assert values.league_logo == MLS_LOGO


async def test_game_in_another_competition_keeps_the_default_logo(monkeypatch):
    cup_game = _pre(MTL_FINAL)
    cup_game["league"] = dict(cup_game["league"], id="9999", name="Some Cup")
    monkeypatch.setattr(
        EspnAllLeaguesProvider, "async_call_espn_api", FakeEspn(cup_game)
    )
    provider, parser = make_sensor()

    values = await update(provider, parser, "2026-10-18 01:00:00")
    assert values.state == "PRE"
    assert values.league_logo == DEFAULT_LOGO


@pytest.mark.parametrize(
    ("uid", "expected"),
    [
        ("s:600~l:770~e:761885", MLS_LOGO),
        ("s:600~l:775~e:761885", None),
        ("", None),
    ],
)
def test_scoreboard_event_league_is_read_from_the_uid(uid, expected):
    """Scoreboard events have no league object, only the id in the uid."""
    _, parser = make_sensor()
    parser._values.event_id = MTL_ID
    event = {"id": MTL_ID, "uid": uid}
    response = {
        "data": {"events": [event]},
        "lookups": {"default_league": {"id": "770", "logo": MLS_LOGO}},
    }

    assert parser._default_league_logo(response) == expected


def test_default_league_needs_an_id_and_a_logo():
    team = copy.deepcopy(TEAM)
    assert EspnAllLeaguesProvider._default_league(team) == {
        "id": "770",
        "logo": MLS_LOGO,
    }

    team["team"]["defaultLeague"]["logos"] = []
    assert EspnAllLeaguesProvider._default_league(team) is None
    assert EspnAllLeaguesProvider._default_league({"team": {}}) is None
    assert EspnAllLeaguesProvider._default_league(None) is None
