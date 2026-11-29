# -*- coding: utf-8 -*-
"""Testes do CapitalCog (FIX-17b: /gerar_cwl com resposta honesta e sem NotFound)."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytz
import pytest
from PIL import Image

from cogs import capital_cog
from cogs.capital_cog import CapitalCog, cwl_background_slug


def _http_response():
    return SimpleNamespace(status=404, reason="Not Found")


def _make_bot():
    canal = SimpleNamespace(send=AsyncMock())
    return SimpleNamespace(
        db=None,
        clan_tag="#TAGCLAN",
        capital_report_channel_id=4242,
        maintenance_mode=True,
        timezone=pytz.utc,
        api_client=SimpleNamespace(
            get_clan=AsyncMock(return_value=None),
            get_raid_log=AsyncMock(return_value=None),
            get_league_group=AsyncMock(return_value=None),
        ),
        get_channel=lambda channel_id: canal,
        fetch_channel=AsyncMock(return_value=canal),
        wait_until_ready=AsyncMock(),
    )


def fake_interaction():
    return SimpleNamespace(
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def sent_messages(interaction):
    return [call.args[0] for call in interaction.followup.send.call_args_list if call.args]


@pytest.fixture
async def cog():
    instance = CapitalCog(_make_bot())
    yield instance
    await instance.cog_unload()


async def test_gerar_cwl_nao_propaga_not_found(cog):
    interaction = fake_interaction()
    interaction.followup.send = AsyncMock(side_effect=discord.NotFound(_http_response(), "Unknown Webhook"))
    cog._process_and_send_cwl = AsyncMock(return_value=None)

    await cog.cmd_gerar_cwl.callback(cog, interaction)

    assert interaction.followup.send.await_count == 1


async def test_gerar_cwl_erro_nao_envia_check(cog, monkeypatch):
    interaction = fake_interaction()
    monkeypatch.setattr(cog, "_ensure_font_exists", AsyncMock())
    cog.fetch_cwl_data = AsyncMock(return_value={"error": "Nenhum grupo CWL ativo."})

    await cog.cmd_gerar_cwl.callback(cog, interaction)

    mensagens = sent_messages(interaction)
    assert mensagens, "o comando precisa responder o usuário"
    assert all("✅" not in msg for msg in mensagens), "não pode reportar sucesso quando a geração falhou"
    assert any(msg.startswith("❌") for msg in mensagens)


async def test_process_cwl_reporta_falha_ao_chamador(cog, monkeypatch):
    monkeypatch.setattr(cog, "_ensure_font_exists", AsyncMock())
    cog.fetch_cwl_data = AsyncMock(return_value={"error": "Nenhum grupo CWL ativo."})

    resultado = await cog._process_and_send_cwl(automated=False)

    assert resultado, "a falha deve ser reportada ao chamador (e não silenciada)"


async def test_gerar_cwl_sucesso_envia_check(cog):
    interaction = fake_interaction()
    cog._process_and_send_cwl = AsyncMock(return_value=None)

    await cog.cmd_gerar_cwl.callback(cog, interaction)

    mensagens = sent_messages(interaction)
    assert any("✅" in msg for msg in mensagens)
    assert all(not msg.startswith("❌") for msg in mensagens)


# ========================================================
# Backgrounds de CWL locais (GeniusLib >= 5.7.0)
# ========================================================
@pytest.mark.parametrize(
    ("nome", "slug"),
    [
        ("Bronze I", "bronze"),
        ("Prata III", "silver"),
        ("Silver League", "silver"),
        ("Ouro II", "gold"),
        ("Cristal I", "crystal"),
        ("Mestre III", "master"),
        ("Master League", "master"),
        ("Campeao I", "champion"),
        ("Campeão II", "champion"),
        ("Tita III", "titan"),
        ("Titã I", "titan"),
        ("Lenda", "legend"),
        ("Legend League", "legend"),
        ("", None),
        (None, None),
        ("Desconhecida", None),
    ],
)
def test_cwl_background_slug(nome, slug):
    assert cwl_background_slug(nome) == slug


def test_load_cwl_background_prefere_arquivo_local(cog, tmp_path, monkeypatch):
    bg_dir = tmp_path / "leagues" / "cwl-backgrounds"
    bg_dir.mkdir(parents=True)
    Image.new("RGB", (32, 32), (255, 0, 0)).save(bg_dir / "gold.webp", "WEBP", lossless=True)
    monkeypatch.setattr(capital_cog.coc, "get_assets_dir", lambda: str(tmp_path))

    remoto = Image.new("RGBA", (64, 64), (0, 0, 255, 255))
    resultado = cog._load_cwl_background("Ouro I", {"cwl_bg": remoto}, (1100, 800))

    assert resultado.size == (1100, 800)
    assert resultado.convert("RGB").getpixel((0, 0)) == (255, 0, 0)


def test_load_cwl_background_usa_remoto_sem_arquivo(cog, tmp_path, monkeypatch):
    monkeypatch.setattr(capital_cog.coc, "get_assets_dir", lambda: str(tmp_path))

    remoto = Image.new("RGBA", (64, 64), (0, 0, 255, 255))
    resultado = cog._load_cwl_background("Lenda", {"cwl_bg": remoto}, (200, 100))

    assert resultado.size == (200, 100)
    assert resultado.convert("RGB").getpixel((5, 5)) == (0, 0, 255)


def test_load_cwl_background_sem_local_nem_remoto(cog, tmp_path, monkeypatch):
    monkeypatch.setattr(capital_cog.coc, "get_assets_dir", lambda: str(tmp_path))

    assert cog._load_cwl_background("Ouro", {}, (100, 100)) is None
