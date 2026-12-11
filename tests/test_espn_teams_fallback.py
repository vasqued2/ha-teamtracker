"""Regression tests for ESPN teams API fallback data."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from freezegun import freeze_time

from custom_components.teamtracker.parse_espn import EspnParser
from custom_components.teamtracker.provide_espn import EspnProvider


@freeze_time("2026-12-11T00:00:00Z")
async def test_rugby_teams_fallback_repairs_mismatched_competitor_team(hass):
    """Use the Leicester Tigers ESPN response where Sale is labeled as Leicester."""
    fixture_path = (
        Path(__file__).parent
        / "tt/captures/espn-rugby-267979-teams-25903-mismatched-competitor.json"
    )
    with fixture_path.open(encoding="utf-8") as fixture_file:
        teams_response = json.load(fixture_file)

    coordinator = SimpleNamespace(
        hass=hass,
        team_id="LEI",
        team_number="25903",
        sport_path="rugby",
        league_path="267979",
        conference_id="",
        name="Leicester Tigers",
        get_lang=lambda: "en",
    )
    provider = EspnProvider(coordinator)
    provider.async_get_scoreboard_data = AsyncMock(
        return_value={
            "data": {
                "events": [],
                "leagues": [{"id": "267979", "name": "Premiership Rugby"}],
            },
            "url": "scoreboard",
            "timestamp": None,
        }
    )
    provider.async_get_teams_teamnumber_data = AsyncMock(
        return_value={
            "data": teams_response,
            "url": "teams/25903",
            "timestamp": None,
        }
    )

    async def get_team_data(
        _hass, url, _params, _sensor_name, _team_id, _file_override=False
    ):
        assert url.endswith("/teams/25908")
        return {
            "data": {
                "team": {
                    "id": "25908",
                    "abbreviation": "SAL",
                    "displayName": "Sale Sharks",
                    "shortDisplayName": "Sale Sharks",
                    "color": "0000FF",
                    "alternateColor": "ffffff",
                    "logos": [
                        {"href": "https://example.invalid/rugby/teams/25908.png"}
                    ],
                }
            },
            "url": url,
            "timestamp": None,
        }

    provider.async_call_espn_api = AsyncMock(side_effect=get_team_data)

    response = await provider.async_update_sport_data()
    parser = EspnParser(None)
    parser.setup("Leicester Tigers", "rugby", "267979", "267979", "LEI")
    values = parser.parse_response(response, "en")

    assert values.team_name == "Leicester Tigers"
    assert values.team_id == "25903"
    assert values.team_abbr == "LEI"
    assert values.team_homeaway == "home"
    assert values.team_colors == ["#006633", "#006633"]
    assert values.opponent_name == "Sale Sharks"
    assert values.opponent_id == "25908"
    assert values.opponent_abbr == "SAL"
    assert values.opponent_homeaway == "away"
    assert values.opponent_colors == ["#0000FF", "#ffffff"]
    assert provider.async_call_espn_api.await_count == 1
