"""Tests for following a soccer/all game through kickoff.

ESPN drops a game from team.nextEvent right after kickoff, /schedule only lists
it once it is final, and the all-leagues scoreboard rejects date ranges. These
replay the CF Montreal @ Seattle Sounders game (2026-10-18T02:30Z) against the
provider and parser with captured ESPN payloads.
"""
import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace

from freezegun import freeze_time
import pytest

from custom_components.teamtracker.const import DOMAIN
from custom_components.teamtracker.parse_espn_all import EspnAllParser
from custom_components.teamtracker.provide_espn_all import EspnAllLeaguesProvider

CAPTURES = Path(__file__).parent / "tt" / "captures"
MTL_ID = "761885"
KICKOFF = "2026-10-18T02:30Z"

TEAM = json.loads((CAPTURES / "espn-soccer-all-team-9726-sounders-20261018.json").read_text())
SCHED = json.loads((CAPTURES / "espn-soccer-all-schedule-9726-sounders-20261018.json").read_text())
SCOREBOARD = json.loads(
    (CAPTURES / "espn-soccer-usa1-scoreboard-20261017-mtl-sea.json").read_text()
)


def _with_status(event, state, completed, detail, score=None):
    event = copy.deepcopy(event)
    competition = event["competitions"][0]
    competition["status"] = {
        "clock": 900.0,
        "displayClock": "15'",
        "period": 1,
        "type": {
            "state": state,
            "completed": completed,
            "detail": detail,
            "shortDetail": detail,
            "name": "X",
            "description": detail,
        },
    }
    for competitor in competition["competitors"]:
        if score is None:
            competitor.pop("score", None)
        else:
            competitor["score"] = {"value": float(score), "displayValue": str(score)}
    return event


MTL_FINAL = next(e for e in SCHED["events"] if e["id"] == MTL_ID)
MTL_PRE = _with_status(MTL_FINAL, "pre", False, "10/17 - 10:30 PM EDT")
MTL_LIVE = _with_status(MTL_FINAL, "in", False, "15'", score=0)

SCHED_BEFORE = copy.deepcopy(SCHED)
SCHED_BEFORE["events"] = [e for e in SCHED["events"] if e["id"] != MTL_ID]

TEAM_BEFORE = copy.deepcopy(TEAM)
TEAM_BEFORE["team"]["nextEvent"] = [MTL_PRE]
TEAM_AFTER = TEAM  # ESPN dropped Montreal, only San Diego (2026-10-25) is left


class FakeEspn:
    """Stand-in for ESPN: team, schedule and the per-league scoreboard."""

    def __init__(self):
        self.team = TEAM_BEFORE
        self.schedule = SCHED_BEFORE
        self.live_events = None  # None -> scoreboard call fails
        self.urls = []

    async def __call__(self, hass, base_url, params, sensor_name, team_id, file_override=False):
        self.urls.append((base_url, dict(params or {})))
        if base_url.endswith("/scoreboard"):
            if base_url.endswith("/soccer/usa.1/scoreboard") and self.live_events is not None:
                data = dict(SCOREBOARD, events=copy.deepcopy(self.live_events))
            else:
                data = None  # ESPN answers 400
        elif base_url.endswith("/schedule"):
            data = copy.deepcopy(self.schedule)
        elif "/teams/" in base_url:
            data = copy.deepcopy(self.team)
        else:
            data = None
        return {"data": data, "url": base_url, "timestamp": datetime.now(timezone.utc).isoformat()}


@pytest.fixture
def espn(monkeypatch):
    fake = FakeEspn()
    monkeypatch.setattr(EspnAllLeaguesProvider, "async_call_espn_api", fake)
    return fake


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


async def run_to_kickoff(provider, parser, espn):
    """Pre-kickoff update, then ESPN drops the game from nextEvent."""
    values = await update(provider, parser, "2026-10-18 02:22:53")
    assert (values.state, values.opponent_name) == ("PRE", "CF Montréal")
    espn.team = TEAM_AFTER


async def test_live_scoreboard_keeps_game_in_after_nextevent_drops_it(espn):
    provider, parser = make_sensor()
    await run_to_kickoff(provider, parser, espn)
    espn.live_events = [MTL_LIVE]

    values = await update(provider, parser, "2026-10-18 02:32:53")

    assert (values.state, values.opponent_name) == ("IN", "CF Montréal")
    assert (values.team_score, values.opponent_score) == ("0", "0")
    # Live data comes from the game's own league for a single Eastern date
    live_calls = [
        (url, params) for url, params in espn.urls if url.endswith("/soccer/usa.1/scoreboard")
    ]
    assert live_calls
    assert all("-" not in params["dates"] for _, params in live_calls)
    assert live_calls[-1][1]["dates"] == "20261017"


async def test_never_jumps_to_next_game_when_live_fetch_fails(espn):
    provider, parser = make_sensor()
    await run_to_kickoff(provider, parser, espn)

    for now in ("2026-10-18 02:32:53", "2026-10-18 02:42:53", "2026-10-18 03:30:00"):
        values = await update(provider, parser, now)
        assert values.opponent_name == "CF Montréal", now
        assert values.date == KICKOFF


async def test_game_goes_to_post_without_a_restart(espn):
    provider, parser = make_sensor()
    await run_to_kickoff(provider, parser, espn)
    espn.live_events = [MTL_LIVE]
    await update(provider, parser, "2026-10-18 02:32:53")

    espn.schedule = SCHED  # final, now listed in /schedule
    espn.live_events = None
    values = await update(provider, parser, "2026-10-18 04:50:00")

    assert (values.state, values.opponent_name) == ("POST", "CF Montréal")
    assert (values.team_score, values.opponent_score) == ("1", "1")


async def test_post_persists_past_utc_midnight_then_next_game_takes_over(espn):
    provider, parser = make_sensor()
    await run_to_kickoff(provider, parser, espn)
    espn.schedule = SCHED
    await update(provider, parser, "2026-10-18 04:50:00")

    # Recent results are kept for yesterday and today (UTC)
    for now in ("2026-10-18 23:59:00", "2026-10-19 00:10:00", "2026-10-19 20:00:00"):
        values = await update(provider, parser, now)
        assert (values.state, values.opponent_name) == ("POST", "CF Montréal"), now

    values = await update(provider, parser, "2026-10-20 12:00:00")
    assert (values.state, values.opponent_name) == ("PRE", "San Diego")


async def test_restart_after_final_shows_post(espn):
    espn.team = TEAM_AFTER
    espn.schedule = SCHED
    provider, parser = make_sensor()

    values = await update(provider, parser, "2026-10-18 20:59:40")

    assert (values.state, values.opponent_name) == ("POST", "CF Montréal")
    assert (values.team_score, values.opponent_score) == ("1", "1")


async def test_completed_schedule_game_is_not_the_next_game(espn):
    """Schedule events only carry status under competitions[0]."""
    espn.team = TEAM_AFTER
    espn.schedule = SCHED
    provider, _ = make_sensor()

    with freeze_time("2026-10-18 20:59:40"):
        info = await provider._async_get_team_schedule()

    assert info["next_game_date"] == datetime(2026, 10, 25).date()
    assert info["expires"] == datetime(2026, 10, 25).date()


async def test_inflight_game_over_utc_midnight_keeps_cache_refreshing(espn):
    """A 23:30Z kickoff is still live after the UTC date rolls over."""
    late_pre = copy.deepcopy(MTL_PRE)
    late_pre["date"] = "2026-10-18T23:30Z"
    espn.team = copy.deepcopy(TEAM_BEFORE)
    espn.team["team"]["nextEvent"] = [late_pre]
    provider, _ = make_sensor()

    with freeze_time("2026-10-18 23:20:00"):
        await provider._async_get_team_schedule()
    espn.team = TEAM_AFTER
    with freeze_time("2026-10-19 00:10:00"):
        info = await provider._async_get_team_schedule()

    assert [r["event"]["id"] for r in info["inflight"]] == [MTL_ID]
    assert info["expires"] == datetime(2026, 10, 19).date()


async def test_postponed_game_is_not_followed_forever(espn):
    provider, parser = make_sensor()
    await run_to_kickoff(provider, parser, espn)
    await update(provider, parser, "2026-10-18 02:32:53")
    assert provider.instance_cache["upcoming-events"]

    with freeze_time("2026-10-18 07:00:00"):
        info = await provider._async_get_team_schedule()

    assert info["inflight"] == []
    assert MTL_ID not in provider.instance_cache["upcoming-events"]


async def test_game_dropped_before_kickoff_is_not_followed(espn):
    """A postponed game vanishes from nextEvent hours before its start."""
    provider, _ = make_sensor()
    with freeze_time("2026-10-17 20:00:00"):
        await provider._async_get_team_schedule()  # last seen hours before kickoff
    espn.team = TEAM_AFTER  # postponed: gone from nextEvent
    with freeze_time("2026-10-18 02:40:00"):
        info = await provider._async_get_team_schedule()

    assert info["inflight"] == []


async def test_failed_team_call_keeps_previous_inflight_state(espn):
    provider, parser = make_sensor()
    await run_to_kickoff(provider, parser, espn)
    with freeze_time("2026-10-18 02:33:00"):
        before = await provider._async_get_team_schedule()
    assert [r["event"]["id"] for r in before["inflight"]] == [MTL_ID]

    espn.team = None  # ESPN error: no data
    with freeze_time("2026-10-18 02:44:00"):
        info = await provider._async_get_team_schedule()

    assert [r["event"]["id"] for r in info["inflight"]] == [MTL_ID]
