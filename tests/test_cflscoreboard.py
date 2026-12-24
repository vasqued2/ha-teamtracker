""" Test TeamTracker Sensor """
import asyncio
from collections.abc import Generator  # <-- New import
import json
import logging
import threading
from typing import Any
from unittest.mock import AsyncMock, patch

import aiofiles
from freezegun import freeze_time
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from yarl import URL

from custom_components.teamtracker.const import DOMAIN
from custom_components.teamtracker.provide_hockeytech import HOCKEYTECH_BASE_URL
from custom_components.teamtracker.sensor import async_setup_platform
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN

from tests.const import CONFIG_DATA, PLATFORM_TEST_DATA

CFLSCOREBOARD_DATA = [
    {
        "league_id": "XXX",
        "team_id": "SSK",
        "name": "test_pre",
        "sport_path": "cflscoreboard",
        "league_path": "cfl",
        "timeout": 120,
        "conference_id": "9999",
    },
    {
        "league_id": "XXX",
        "team_id": "EDM",
        "name": "test_in",
        "sport_path": "cflscoreboard",
        "league_path": "cfl",
        "timeout": 120,
        "conference_id": "9999",
    },
    {
        "league_id": "XXX",
        "team_id": "OTT",
        "name": "test_post",
        "sport_path": "cflscoreboard",
        "league_path": "cfl",
        "timeout": 120,
        "conference_id": "9999",
    },
    {
        "league_id": "XXX",
        "team_id": "TOR",
        "name": "api_error_invalid_league",  # Invalid league will result in a bad URL and generate an API Error
        "sport_path": "cflscoreboard",
        "league_path": "INVALID_LEAGUE_PATH",
        "timeout": 120,
        "conference_id": "9999",
    },
    {
        "league_id": "XXX",
        "team_id": "INVALID_TEAM_ID",
        "name": "test_invalid_team",   # Invalid team will use correct league API but won't find team
        "sport_path": "cflscoreboard",
        "league_path": "cfl",
        "timeout": 120,
        "conference_id": "9999",
    },

]



@freeze_time("2026-05-23 20:00:00")
@pytest.mark.parametrize("ht", CFLSCOREBOARD_DATA, ids=lambda x: x["name"])
async def test_cflscoreboard(hass, snapshot, mock_call_cflscoreboard_api, mocker, ht):
    """  
        This regression tests attributes for all the hockeytech API
            It runs a test for state PRE, IN, and POST
            To set a new snapshot baseline: pytest --snapshot-update
    """

    SAMPLE_DATA = ht

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Sample",
        data=SAMPLE_DATA,
    )

    mocker.patch("locale.getlocale", return_value=("en", 0))

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert "teamtracker" in hass.config.components

    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 1
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1

#
# Validate sensor state and attributes based on CONFIG_DATA3
#

    sensor_state = hass.states.get(f"sensor.{ht['name']}")
    assert sensor_state is not None

    attributes = dict(sensor_state.attributes)

    attributes.pop("kickoff_in", None)
    attributes.pop("last_update", None)

    assert attributes == snapshot


@freeze_time("2026-12-01 20:00:00")
@pytest.mark.parametrize(
    "team_id, expected_state",
    [
        ("MTL", "POST"),       # Team in the final round (last round is used)
        ("SSK", "NOT_FOUND"),  # Team not in the final round
    ],
    ids=["offseason_team_in_last_round", "offseason_team_not_in_last_round"],
)
async def test_cflscoreboard_offseason(
    hass, mock_call_cflscoreboard_api, mocker, team_id, expected_state
):
    """
    Regression test for the off-season: every round is 'complete' and the last
    round ended more than 24 hours ago.  _get_current_schedule() must fall back
    to the last round instead of raising KeyError: -1.
    """

    with open("tests/tt/cflscoreboard-rounds.json", "r", encoding="utf-8") as f:
        rounds = json.load(f)

    for rnd in rounds:
        rnd["status"] = "complete"
        for tournament in rnd["tournaments"]:
            tournament["status"] = "complete"

    # The last round (Grey Cup) has been played between two known teams
    grey_cup = rounds[-1]["tournaments"][0]
    grey_cup["homeSquad"] = {
        "id": 86680,
        "name": "Montreal Alouettes",
        "shortName": "MTL",
        "score": 31,
    }
    grey_cup["awaySquad"] = {
        "id": 88019,
        "name": "Ottawa RedBlacks",
        "shortName": "OTT",
        "score": 24,
    }
    grey_cup["winner"] = 86680

    original_side_effect = mock_call_cflscoreboard_api.side_effect

    async def _offseason_api_data(hass, base_url, params, sensor_name, *args, **kwargs):
        response = await original_side_effect(
            hass, base_url, params, sensor_name, *args, **kwargs
        )
        if "rounds" in base_url:
            response["data"] = rounds
        return response

    mock_call_cflscoreboard_api.side_effect = _offseason_api_data

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Sample",
        data={
            "league_id": "XXX",
            "team_id": team_id,
            "name": "test_offseason",
            "sport_path": "cflscoreboard",
            "league_path": "cfl",
            "timeout": 120,
            "conference_id": "9999",
        },
    )

    mocker.patch("locale.getlocale", return_value=("en", 0))

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    sensor_state = hass.states.get("sensor.test_offseason")
    assert sensor_state is not None
    assert sensor_state.state == expected_state

    if expected_state == "POST":
        assert sensor_state.attributes["team_abbr"] == team_id
        assert sensor_state.attributes["opponent_abbr"] == "OTT"
        assert sensor_state.attributes["team_score"] == 31
        assert sensor_state.attributes["opponent_score"] == 24
        assert sensor_state.attributes["team_winner"] is True
