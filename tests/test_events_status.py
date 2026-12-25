# -*- coding: utf-8 -*-
"""Regressão da aba Guerra sumida (v34.9.1).

`ClanWar.state` é o enum `coc.WarState` e `str()` dele devolve o nome in-game
("In War"), não o valor cru da API ("inWar"). As flags de
`/api/events_status` e o `war_data.status` do painel comparavam contra strings
cruas e nunca batiam — a aba Guerra ficava oculta mesmo com guerra em
andamento. Estes testes fixam o comportamento com o enum real da lib.
"""
from __future__ import annotations

import asyncio
import datetime
from types import SimpleNamespace

import pytest

import geniuslib as coc


def _bot_com_war(war=None, group=None, raid_log=None, exc=None):
    async def _get_current_war(tag, **kwargs):
        if exc:
            raise exc
        return war

    async def _get_league_group(tag, **kwargs):
        return group

    async def _get_raid_log(tag, limit=1, **kwargs):
        return raid_log

    return SimpleNamespace(
        db=None,
        clan_tag="#TESTCLAN",
        bot_version="test",
        get_cog=lambda name: None,
        get_clan_data_with_cache=lambda *a, **k: None,
        api_client=SimpleNamespace(
            get_current_war=_get_current_war,
            get_league_group=_get_league_group,
            get_raid_log=_get_raid_log,
        ),
    )


def _make_cog(monkeypatch, **kwargs):
    from cogs import web_api_cog as wac

    monkeypatch.setattr(wac, "cache", None)
    return wac.WebApiCog(_bot_com_war(**kwargs)), wac


def test_raw_state_extrai_valor_do_enum():
    from cogs.web_api_cog import _raw_state

    assert _raw_state(coc.WarState.in_war) == "inWar"
    assert _raw_state(coc.WarState.preparation) == "preparation"
    assert _raw_state("ongoing") == "ongoing"  # string crua passa direto
    assert _raw_state(None) == ""


@pytest.mark.parametrize("state", [coc.WarState.in_war, coc.WarState.preparation])
def test_events_status_war_ativa_com_enum(monkeypatch, state):
    cog, _ = _make_cog(monkeypatch, war=SimpleNamespace(state=state))
    status = asyncio.run(cog.fetch_events_status_for_web())
    assert status["war"] is True


@pytest.mark.parametrize("state", [coc.WarState.war_ended, coc.WarState.not_in_war])
def test_events_status_war_inativa_com_enum(monkeypatch, state):
    cog, _ = _make_cog(monkeypatch, war=SimpleNamespace(state=state))
    status = asyncio.run(cog.fetch_events_status_for_web())
    assert status["war"] is False


def test_events_status_war_aceita_estado_como_string(monkeypatch):
    cog, _ = _make_cog(monkeypatch, war=SimpleNamespace(state="inWar"))
    status = asyncio.run(cog.fetch_events_status_for_web())
    assert status["war"] is True


def test_events_status_sem_guerra(monkeypatch):
    cog, _ = _make_cog(monkeypatch, war=None)
    status = asyncio.run(cog.fetch_events_status_for_web())
    assert status["war"] is False


def test_events_status_isola_falha_da_api_de_guerra(monkeypatch):
    class Boom(Exception):
        pass

    cog, _ = _make_cog(
        monkeypatch,
        exc=Boom(),
        group=SimpleNamespace(state="inWar"),
        raid_log=[SimpleNamespace(state="ongoing")],
    )
    status = asyncio.run(cog.fetch_events_status_for_web())
    assert status["war"] is False
    assert status["cwl"] is True
    assert status["capital"] is True


def test_events_status_cwl_e_capital(monkeypatch):
    cog, _ = _make_cog(
        monkeypatch,
        war=SimpleNamespace(state=coc.WarState.not_in_war),
        group=SimpleNamespace(state="preparation"),
        raid_log=[SimpleNamespace(state="ongoing")],
    )
    status = asyncio.run(cog.fetch_events_status_for_web())
    assert status["war"] is False
    assert status["cwl"] is True
    assert status["capital"] is True


def _guerra_mock(state):
    agora = datetime.datetime(2026, 12, 24, 12, 0, 0)
    return SimpleNamespace(
        state=state,
        start_time=SimpleNamespace(time=agora),
        end_time=SimpleNamespace(time=agora + datetime.timedelta(hours=24)),
        clan=SimpleNamespace(
            tag="#TESTCLAN", name="Nos", stars=10, destruction=80.0,
            badge=None, attacks_used=5, members=[],
        ),
        opponent=SimpleNamespace(
            tag="#OPP", name="Eles", stars=9, destruction=70.0,
            badge=None, attacks_used=5, members=[],
        ),
        attacks=[],
        is_cwl=False,
        attacks_per_member=2,
        team_size=10,
        get_member=lambda tag: None,
    )


def test_war_data_status_emite_valor_cru(monkeypatch):
    cog, _ = _make_cog(monkeypatch, war=_guerra_mock(coc.WarState.in_war))
    data = asyncio.run(cog.fetch_current_war_details_for_web())
    assert "error" not in data
    assert data["war_data"]["status"] == "inWar"


def test_war_data_status_preparation(monkeypatch):
    cog, _ = _make_cog(monkeypatch, war=_guerra_mock(coc.WarState.preparation))
    data = asyncio.run(cog.fetch_current_war_details_for_web())
    assert "error" not in data
    assert data["war_data"]["status"] == "preparation"


def test_war_data_status_warended(monkeypatch):
    cog, _ = _make_cog(monkeypatch, war=_guerra_mock(coc.WarState.war_ended))
    data = asyncio.run(cog.fetch_current_war_details_for_web())
    assert "error" not in data
    assert data["war_data"]["status"] == "warEnded"
