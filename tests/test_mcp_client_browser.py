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
    with http_peer(Issuer) as peer, http_peer() as other, sync_playwright() as playwright:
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
        # Real users often open Sapphire before the MCP callback registers tools.
        # Prime the startup snapshot while this connection is still absent.
        page.evaluate("async () => { await (await import('/static/shared/init-data.js')).getInitData(); }")
        page.click("#mcp-add-remote")
        page.fill("#mcp-name", name)
        page.fill("#mcp-url", peer.url)
        page.select_option("#mcp-auth", "oauth")
        # Seed a pre-existing selection before either connection is available.
        toolsets = origin + "/api/toolsets"
        hidden = name + "_unavailable"
        original = ["double", hidden, name + "__double"]
        assert ctx.request.post(toolsets + "/custom", headers=headers, data={
            "name": name, "functions": original,
        }).json()["functions"] == original

        def saved(key=name):
            sets = ctx.request.get(toolsets).json()["toolsets"]
            return next((ts["functions"] for ts in sets if ts["name"] == key), None)

        try:
            with ctx.expect_page() as pending:
                page.click("#mcp-connect")
            popup = pending.value
            popup.get_by_text("Connected.", exact=False).wait_for()
            popup.close()
            page.bring_to_front()
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            # First visit after sign-in, without reloading the page. Use the same
            # view and API calls as the editor, without modifying a user's toolset.
            page.evaluate("""async name => {
                window._viewSelect = name;
                const view = (await import('/static/views/toolsets.js')).default;
                const pane = document.createElement('section');
                pane.id = 'toolsets-check';
                document.body.append(pane);
                view.init(pane);
                await view.show();
            }""", name)
            pane = page.locator('#toolsets-check')
            selector = f'[data-func="{name}__double"]'
            group = f'.ts-module:has([data-module="mcp:{name}"])'
            assert pane.locator(selector).count() == 1, "new MCP tool missing on first visit"
            assert pane.locator(group).locator(selector).count() == 1, "expected a group per MCP connection"
            # A second connection changes the already open editor via SSE.
            # Its unprefixed tool must remain separate from the OAuth tool.
            second = name + "other"
            servers = origin + path.rsplit("/", 1)[0]
            assert ctx.request.post(servers, headers=headers, data={
                "type": "http", "name": second, "url": other.url,
            }).json()["status"] == "connected"
            try:
                second_group = pane.locator(f'.ts-module:has([data-module="mcp:{second}"])')
                second_group.locator('[data-func="double"]').wait_for(state="attached", timeout=5000)
                assert pane.locator(group).locator(selector).count() == 1
                assert not second_group.locator(selector).count()
                assert second_group.locator('[data-func="double"]').is_checked()
                assert pane.locator(selector).is_checked()
                assert saved() == original
            finally:
                assert ctx.request.delete(servers + "/" + second, headers=headers).json()["status"] == "removed"
            second_group.wait_for(state="detached", timeout=5000)
            # A delayed edit from before removal must not revive the old tool.
            stale = ctx.request.post(toolsets + "/custom", headers=headers, data={
                "name": name, "functions": original, "expected_functions": original,
            })
            assert stale.status == 409
            original = [hidden, name + "__double"]
            assert saved() == original
            assert not pane.locator('[data-func="double"]').count()
            # A second editor may be adding a previously unchecked tool. Its
            # baseline still matches, but that tool has since been removed.
            stale = ctx.request.post(toolsets + "/custom", headers=headers, data={
                "name": name, "functions": original + ["double"], "expected_functions": original,
            })
            assert stale.status == 409
            assert saved() == original
            with page.expect_response(toolsets + "/custom") as save:
                pane.locator(group).locator('[data-action="toggle-module"]').evaluate("el => el.click()")
            assert save.value.ok and saved() == [hidden]
            with page.expect_response(toolsets + "/custom") as save:
                pane.locator(selector).evaluate("el => el.click()")
            assert save.value.ok and saved() == original
            wait_for(lambda: len(peer.exchanges) >= 2)
            assert peer.exchanges[1]["grant_type"] == "refresh_token"
            peer.lifetime = 3600
            result = ctx.request.post(origin + path + "/reconnect", headers=headers).json()
            assert result["status"] == "connected" and result["tool_count"] == 1
            assert peer.seen[-1][1] == "Bearer private-access-2"
            page.click(f'.mcp-logout[data-name="{name}"]')
            page.locator(f'.mcp-login[data-name="{name}"]').wait_for()
            offline = pane.locator(group).locator('.ts-func-item.offline')
            offline.wait_for(state="attached", timeout=5000)
            assert offline.locator(selector).is_checked() and offline.locator(selector).is_enabled()
            assert "Offline" in offline.inner_text()
            assert saved() == original
            # Read the last-known server inventory again, independent of the live registry.
            page.evaluate("async () => (await import('/static/views/toolsets.js')).default.show()")
            assert offline.locator(selector).is_checked()
            with page.expect_response(toolsets + "/custom") as save:
                offline.locator(selector).evaluate("el => el.click()")
            assert save.value.ok and saved() == [hidden]
            with page.expect_response(toolsets + "/custom") as save:
                offline.locator(selector).evaluate("el => el.click()")
            assert save.value.ok and saved() == original
            with page.expect_response(toolsets + "/custom") as save:
                pane.locator("#ts-uncheck-all").evaluate("el => el.click()")
            assert save.value.ok and saved() == []
            assert not offline.locator(selector).is_checked()
            # Re-authorize and connect a second account to the same service.
            # Uncheck All survives, including the name with no rendered row.
            original = [name + "__double"]
            page.click(f'.mcp-login[data-name="{name}"]')
            with ctx.expect_page() as again:
                page.click("#mcp-connect")
            again.value.get_by_text("Connected.", exact=False).wait_for()
            again.value.close()
            page.bring_to_front()
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            offline.wait_for(state="detached", timeout=5000)
            assert not pane.locator(selector).is_checked() and saved() == []
            account = name + "account"
            assert ctx.request.post(servers, headers=headers, data={
                "type": "http", "auth": "oauth", "name": account, "url": peer.url,
            }).ok
            try:
                consent = ctx.request.post(servers + "/" + account + "/oauth", headers=headers, data={})
                popup = ctx.new_page()
                popup.goto(consent.json()["authorization_url"])
                popup.get_by_text("Connected.", exact=False).wait_for()
                popup.close()
                account_group = pane.locator(f'.ts-module:has([data-module="mcp:{account}"])')
                account_tool = f'[data-func="{account}__double"]'
                account_group.locator(account_tool).wait_for(state="attached", timeout=5000)
                assert pane.locator(account_tool).count() == pane.locator(selector).count() == 1
                with page.expect_response(toolsets + "/custom") as save:
                    account_group.locator('[data-action="toggle-module"]').evaluate("el => el.click()")
                assert save.value.ok and saved() == [account + "__double"]
                assert not pane.locator(selector).is_checked()
            finally:
                assert ctx.request.delete(servers + "/" + account, headers=headers).json()["status"] == "removed"
            account_group.wait_for(state="detached", timeout=5000)
            assert saved() == []
            # Switch toolsets before either debounce timer expires.
            extra = name + "copy"
            assert ctx.request.post(toolsets + "/custom", headers=headers, data={
                "name": extra, "functions": [],
            }).ok
            try:
                page.evaluate("async () => (await import('/static/views/toolsets.js')).default.show()")
                pane.evaluate("""(el, [first, second, selector]) => {
                    for (const id of [first, second]) {
                        el.querySelector('[data-pl-id="' + id + '"]').click();
                        el.querySelector(selector).click();
                    }
                }""", [name, extra, selector])
                wait_for(lambda: saved(name) == original and saved(extra) == original)
                # Delete the selected set in the same tick as a new edit.
                page.once("dialog", lambda dialog: dialog.accept())
                with page.expect_response(toolsets + "/" + extra) as deletion:
                    pane.evaluate("""(el, selector) => {
                        el.querySelector(selector).click();
                        el.querySelector('[data-pl-action="delete"]').click();
                    }""", selector)
                assert deletion.value.ok
                page.wait_for_timeout(500)  # past the 300 ms debounce
                assert saved(extra) is None and saved() == original
            finally:
                if saved(extra) is not None:
                    assert ctx.request.delete(toolsets + "/" + extra, headers=headers).ok
        finally:
            assert ctx.request.delete(toolsets + "/" + name, headers=headers).ok
            assert ctx.request.delete(origin + path, headers=headers).json()["status"] == "removed"
            browser.close()
