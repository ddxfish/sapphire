"""Opt-in smoke test. Run on the same host as a disposable Sapphire instance."""
import os
import secrets
from urllib.parse import urlsplit

import pytest

from test_mcp_client_oauth import Issuer, setup_peer
from test_mcp_client_transports import http_peer, wait_for


@pytest.mark.skipif(not os.getenv("MCP_TEST_ORIGIN"), reason="requires a running development instance")
def test_browser_login_idle_renewal_reconnect_and_signout():
    from playwright.sync_api import sync_playwright

    origin = os.environ["MCP_TEST_ORIGIN"].rstrip("/")
    assert urlsplit(origin).scheme == "https"
    name = "oauthsmoke" + secrets.token_hex(6)
    path = "/api/plugin/mcp_client/servers/" + name
    with http_peer(Issuer) as peer, sync_playwright() as playwright:
        setup_peer(peer)
        peer.lifetime = 8
        browser = playwright.chromium.launch(executable_path=os.getenv("MCP_TEST_CHROMIUM"))
        ctx = browser.new_context(ignore_https_errors=os.getenv("MCP_TEST_SELF_SIGNED") == "1")
        page = ctx.new_page()
        page.goto(origin + "/login")
        page.fill("#password", os.environ["MCP_TEST_PASSWORD"])
        page.press("#password", "Enter")
        page.wait_for_url(origin + "/")
        page.wait_for_selector('meta[name="csrf-token"]', state="attached")
        csrf = page.locator('meta[name="csrf-token"]').get_attribute("content")
        headers = {"X-CSRF-Token": csrf}
        assert ctx.request.get(origin + path.rsplit("/", 1)[0]).ok
        # Mount the real settings tab without depending on navigation layout.
        page.evaluate("""async () => {
            const {getTab} = await import('/static/shared/plugin-registry.js');
            if (!getTab('mcp_client')) await import('/plugin-web/mcp_client/index.js');
            const section = document.createElement('section');
            section.style = 'position:fixed;z-index:999999;inset:0;overflow:auto;padding:1rem';
            document.body.append(section);
            getTab('mcp_client').render(section, {});
        }""")
        page.click("#mcp-add-remote")
        page.fill("#mcp-name", name)
        page.fill("#mcp-url", peer.url)
        page.select_option("#mcp-auth", "oauth")
        try:
            with ctx.expect_page() as pending:
                page.click("#mcp-connect")
            popup = pending.value
            popup.get_by_text("Connected.", exact=False).wait_for()
            popup.close()
            page.bring_to_front()
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            wait_for(lambda: len(peer.exchanges) >= 2)
            assert peer.exchanges[1]["grant_type"] == "refresh_token"
            peer.lifetime = 3600
            result = ctx.request.post(origin + path + "/reconnect", headers=headers).json()
            assert result["status"] == "connected" and result["tool_count"] == 1
            assert peer.seen[-1][1] == "Bearer private-access-2"
            page.click(f'.mcp-logout[data-name="{name}"]')
            page.locator(f'.mcp-login[data-name="{name}"]').wait_for()
        finally:
            assert ctx.request.delete(origin + path, headers=headers).json()["status"] == "removed"
            browser.close()
