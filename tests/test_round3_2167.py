"""Round 3 of the 2.16.7 list (2026-12-10): small items with no file of their own."""
import importlib.util
import inspect
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _store_tools():
    path = ROOT / "core/plugins/sapphire-store/tools/store_tools.py"
    spec = importlib.util.spec_from_file_location("_r3_store_tools", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_her_store_tool_says_who_asks_as_the_store_page_does(monkeypatch):
    """List L170: her own store tool went out as "python-requests" while the
    Store page says Sapphire/<version>. One agent, one place (core/net.py)."""
    from core import net
    from core.routes import store as store_route
    agent = net.app_agent()
    assert re.fullmatch(r"Sapphire/[0-9][0-9A-Za-z.+-]*", agent["User-Agent"])
    assert store_route._user_agent() == agent
    st = _store_tools()
    seen = []

    class Reply:
        status_code = 404
        def json(self): return {}
        def raise_for_status(self): raise RuntimeError("stop here")

    monkeypatch.setattr(st.net, "get", lambda url, **kw: (seen.append(kw), Reply())[1])
    try:
        st._browse(search="some-plugin", plugin_settings={})
    except Exception:
        pass
    assert seen and all(kw.get("headers") == agent for kw in seen)
    src = inspect.getsource(st)
    assert src.count("net.get(") == 1                     # only inside _get: no call goes round it


def test_the_embedding_download_row_has_a_try_again(monkeypatch):
    """List 527c: Whisper's and Kokoro's failed-download rows had the button,
    the embedding model's did not. The button's name must be one the switch
    takes, for the provider this class is registered as."""
    from core import embeddings, provider_switch
    src = inspect.getsource(embeddings.LocalEmbedder)
    assert "retry='switch:EMBEDDING_PROVIDER=local'" in src
    assert "register_core('local', LocalEmbedder" in inspect.getsource(embeddings)
    started = []
    monkeypatch.setattr(provider_switch, 'start', lambda items, **kw: started.append((items, kw)))
    assert provider_switch._retry('EMBEDDING_PROVIDER=local') == "Trying again."
    assert started == [([('EMBEDDING_PROVIDER', 'local')], {'wake': True, 'keep': True})]
