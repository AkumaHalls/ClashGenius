# -*- coding: utf-8 -*-
"""
Configuração e inicialização do servidor web.
Ponto central que monta o app aiohttp com todas as rotas e middleware.
"""
import asyncio
import base64
import logging
import os
import sys

from aiohttp import web
from aiohttp_session import setup as setup_session
from aiohttp_session.cookie_storage import EncryptedCookieStorage

from web.admin_routes import register_admin_routes
from web.auth_routes import register_auth_routes
from web.middleware import (
    admin_auth_middleware,
    admin_csrf_middleware,
    ensure_csrf_token,
    public_csrf_middleware,
    rate_limit_middleware,
    security_headers_middleware,
    set_bot_instance,
)
from web.routes import register_public_routes

logger = logging.getLogger("web.server")

# Bundle de assets ~435 MB (v5.7.0): 120s era apertado para redes lentas no boot.
ASSET_DOWNLOAD_TIMEOUT = 300

# painel.html é lido uma vez e servido com o token CSRF injetado.
_painel_html_cache: str | None = None


def _load_painel_html(static_dir: str) -> str:
    global _painel_html_cache
    if _painel_html_cache is None:
        with open(os.path.join(static_dir, "painel.html"), encoding="utf-8") as fh:
            _painel_html_cache = fh.read()
    return _painel_html_cache


async def _static_file_response(static_dir: str, rel_path: str):
    """Serve arquivos de static/ com proteção contra path traversal."""
    safe_root = os.path.realpath(static_dir)
    target = os.path.realpath(os.path.join(safe_root, rel_path))
    if target != safe_root and not target.startswith(safe_root + os.sep):
        raise web.HTTPNotFound()
    if not os.path.isfile(target):
        raise web.HTTPNotFound()
    return web.FileResponse(target)


def _assets_need_download(assets_dir):
    """Checa o marcador de versao do bundle; sem o modulo, cai para diretorio vazio."""
    try:
        from scripts.download_assets import needs_download
        return needs_download(assets_dir)
    except Exception:
        vazio = not (os.path.isdir(assets_dir) and os.listdir(assets_dir))
        return vazio, "sem checagem de versao" if vazio else "atualizado"


async def download_assets_if_needed(assets_dir, script_path):
    """Roda o script de download de assets sem bloquear o event loop.

    A decisao usa o marcador de versao do bundle (``needs_download``): assets de uma
    versao anterior sao rebaixados/mesclados em vez de ficarem congelados.
    Retorna True quando o processo termina com sucesso (ou nada a fazer), False em falha/timeout.
    """
    precisa, motivo = _assets_need_download(assets_dir)
    if not precisa:
        return True
    logger.info(f"Assets da GeniusLib precisam de atualizacao ({motivo}). Baixando do GitHub Releases...")
    try:
        processo = await asyncio.create_subprocess_exec(
            sys.executable,
            script_path,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(processo.communicate(), timeout=ASSET_DOWNLOAD_TIMEOUT)
    except asyncio.TimeoutError:
        processo.kill()
        try:
            await processo.wait()
        except Exception:
            pass
        logger.warning(f"Download de assets excedeu o tempo limite de {ASSET_DOWNLOAD_TIMEOUT}s.")
        return False
    except Exception as dl_err:
        logger.warning(f"Falha ao baixar assets: {dl_err}")
        return False
    if processo.returncode != 0:
        logger.warning(f"Download de assets terminou com exit code {processo.returncode}.")
        return False
    return True


async def start_early_health_check(bot_instance):
    """Inicia um servidor mínimo de health check imediatamente no setup_hook,
    antes do carregamento dos cogs. Render precisa ver a porta aberta rápido."""
    early_app = web.Application()

    async def health(r):
        return web.json_response({"status": "starting", "version": bot_instance.bot_version})

    async def root(r):
        return web.json_response({"status": "starting", "version": bot_instance.bot_version})

    early_app.router.add_get("/health", health)
    early_app.router.add_get("/", root)

    runner = web.AppRunner(early_app)
    await runner.setup()
    try:
        port = int(os.environ.get("PORT", 10000))
    except (ValueError, TypeError):
        port = 10000
    site = web.TCPSite(runner, '0.0.0.0', port)
    try:
        await site.start()
        bot_instance._early_web_runner = runner
        logger.info(f">>> Health check antecipado iniciado em :{port} <<<")
    except Exception as e:
        logger.warning(f"Health check antecipado não pôde iniciar (porta pode já estar em uso): {e}")
        bot_instance._early_web_runner = None


async def stop_early_health_check(bot_instance):
    """Para o health check antecipado quando o servidor web completo inicia."""
    runner = getattr(bot_instance, '_early_web_runner', None)
    if runner:
        try:
            await runner.cleanup()
            logger.info("Health check antecipado encerrado.")
        except Exception:
            pass
        bot_instance._early_web_runner = None


async def setup_web_server(bot_instance):
    """Configura e inicia o servidor web aiohttp."""
    logger.info("setup_web_server: Aguardando fim do setup_hook...")
    await bot_instance._setup_hook_done.wait()
    logger.info("setup_web_server: setup_hook terminado. Iniciando configuração do servidor web...")

    app = web.Application(client_max_size=1024 * 1024)

    # Verificar cogs essenciais
    required_cog_names = ["Web API", "Banco de Dados", "Perfis de Membros", "CWLPlanner",
                          "Manutenção do Sistema", "Conselheiro de Guerra IA",
                          "Painel de Administração Avançado", "Lista de Observação", "Monitoramento da Capital"]
    missing = [name for name in required_cog_names if bot_instance.get_cog(name) is None]
    if missing:
        logger.critical(f"Cogs disponíveis no bot: {list(bot_instance.cogs.keys())}")
        logger.critical(f"### ERRO FATAL: Cogs web essenciais não carregados: {', '.join(missing)}. Servidor web NÃO PODE iniciar. ###")
        return
    logger.info("Todas Cogs web encontradas.")

    static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")

    # Servir assets da GeniusLib
    try:
        from geniuslib.utils import get_assets_dir as _get_assets_dir
        geniuslib_assets_dir = _get_assets_dir()
        script = os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts", "download_assets.py")
        await download_assets_if_needed(geniuslib_assets_dir, script)
        if os.path.isdir(geniuslib_assets_dir) and os.listdir(geniuslib_assets_dir):
            app.router.add_static('/assets/', path=geniuslib_assets_dir, name='assets')
            logger.info(f"Assets da GeniusLib servidos de: {geniuslib_assets_dir}")
        else:
            raise FileNotFoundError(f"Assets dir not found: {geniuslib_assets_dir}")
    except Exception as e:
        logger.warning(f"Assets da GeniusLib NÃO encontrados: {e}")

    # Security headers (inclui CSP) + rate limiting + CSRF das rotas públicas
    set_bot_instance(bot_instance)
    app.middlewares.append(security_headers_middleware)
    app.middlewares.append(rate_limit_middleware)
    app.middlewares.append(public_csrf_middleware)

    # Registrar rotas públicas
    register_public_routes(app, bot_instance)

    # Health check
    async def health_check(r):
        return web.json_response({"status": "ok", "version": bot_instance.bot_version})
    app.router.add_get("/health", health_check)

    # Rotas de páginas. HTMLs não são servidos por /static/: passam pelos
    # handlers que injetam CSRF e aplicam checagens de sessão.
    async def static_handler(r):
        rel_path = r.match_info.get('path', '')
        if rel_path.lower().endswith(('.html', '.htm')):
            raise web.HTTPNotFound()
        return await _static_file_response(static_dir, rel_path)

    app.router.add_get('/static/{path:.*}', static_handler)
    app.router.add_get("/", lambda r: web.json_response({"status": "ok", "version": bot_instance.bot_version}))

    # PWA: manifest com MIME correto + service worker com escopo raiz
    async def manifest_handler(r):
        return web.FileResponse(
            os.path.join(static_dir, "site.webmanifest"),
            headers={"Content-Type": "application/manifest+json", "Cache-Control": "public, max-age=3600"}
        )

    async def sw_handler(r):
        return web.FileResponse(
            os.path.join(static_dir, "sw.js"),
            headers={
                "Content-Type": "application/javascript; charset=utf-8",
                "Service-Worker-Allowed": "/",
                "Cache-Control": "no-cache"
            }
        )

    async def offline_handler(r):
        return web.FileResponse(os.path.join(static_dir, "offline.html"))

    app.router.add_get("/site.webmanifest", manifest_handler)
    app.router.add_get("/sw.js", sw_handler)
    app.router.add_get("/offline", offline_handler)
    app.router.add_get("/offline.html", offline_handler)

    async def painel_handler(r):
        from aiohttp_session import get_session
        api_cog = bot_instance.get_cog("Painel de Administração Avançado")
        status_data = {"status": "ok"}
        if api_cog:
            try:
                status_data = await api_cog.get_api_status()
            except Exception:
                pass
        session = await get_session(r)
        is_admin = session.get('admin', False) or bool(session.get('role'))
        if (bot_instance.maintenance_mode or status_data.get("status") in ["maintenance", "error"]) and not is_admin:
            return web.HTTPFound('/maintenance')
        # Token CSRF injetado na página: o front o envia em toda mutação.
        csrf_token = ensure_csrf_token(session)
        html = _load_painel_html(static_dir).replace(
            '</head>', f'<meta name="csrf-token" content="{csrf_token}"></head>', 1
        )
        return web.Response(text=html, content_type='text/html', charset='utf-8')

    async def maintenance_page_handler(r):
        return web.FileResponse(os.path.join(static_dir, "maintenance.html"))

    app.router.add_get("/painel", painel_handler)
    app.router.add_get("/maintenance", maintenance_page_handler)

    # Admin sub-app com auth + CSRF
    admin_api_app = web.Application(middlewares=[admin_auth_middleware, admin_csrf_middleware])
    register_auth_routes(admin_api_app, bot_instance)
    register_admin_routes(admin_api_app, app, bot_instance, static_dir)
    app.add_subapp("/api/admin/", admin_api_app)

    # Sessions (Fernet encrypted cookies)
    from config import BASE_URL, FERNET_KEY
    if not FERNET_KEY:
        logger.critical("### ERRO FATAL: FERNET_KEY não definido nas variáveis de ambiente. "
                        "Sessões criptografadas não podem funcionar sem uma chave. ###")
        return
    try:
        secret_key_bytes = FERNET_KEY.encode()
        secret_key_decoded = base64.urlsafe_b64decode(secret_key_bytes)
    except (AttributeError, ValueError, TypeError):
        logger.critical("### ERRO FATAL: FERNET_KEY inválida (não é base64 válido). ###")
        return
    is_secure = os.environ.get("RENDER", "") == "true" or (BASE_URL and BASE_URL.startswith("https"))
    setup_session(app, EncryptedCookieStorage(
        secret_key_decoded,
        max_age=86400,
        secure=is_secure,
        httponly=True,
        samesite='Lax'
    ))

    # Parar health check antecipado antes de iniciar o servidor completo
    await stop_early_health_check(bot_instance)

    # Iniciar
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        port = int(os.environ.get("PORT", 10000))
    except (ValueError, TypeError):
        port = 10000
    site = web.TCPSite(runner, '0.0.0.0', port)
    try:
        await site.start()
        bot_instance._web_runner = runner
        logger.info(f">>> SERVIDOR WEB INICIADO EM :{port} <<<")
    except Exception as e:
        logger.critical(f"### ERRO FATAL WEB SERVER ###: {e}", exc_info=True)
