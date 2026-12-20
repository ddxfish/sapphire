# core/paths.py — where everything lives, defined once.
#
# Imports nothing, so anything in-process (core, routes, plugins, tests, tools)
# can import it before anything else, the runner included.
#
# CODE: PROJECT_ROOT and the shipped plugin band. Plugins: import your root from
# here, never count `.parent`s — a chain one level short lands on a REAL folder
# (core/) and quietly builds core/user/..., so the mistake is silent.
#
# DATA: everything under user/ is asked for here, by its path under user/:
#     user('prompts', 'prompt_vault.enc')
# Nothing else in the tree joins the word "user" onto a root (a tree-wide test
# holds that line). So where the data folder is, and one day how it is laid
# out, is decided in this file and nowhere else.
#
# .absolute(), never .resolve(): a symlinked plugin dir has to stay inside the
# tree it is linked into, or every "is this under the project?" check lies.
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).absolute().parent.parent
SYSTEM_PLUGINS_DIR = PROJECT_ROOT / "core" / "plugins"

# The folder that holds user/ and the folders beside it: the project root.
# ONE exception, the test suite's: its root conftest names a temp folder in
# SAPPHIRE_TEST_BASE before the first import, so a run lives on a temp install
# and cannot reach the real one. It is an environment variable, not a call, so
# that a child process a test starts lands on the same temp install as its
# parent (set by a call, the child saw the REAL data with the temp config dir:
# bug hunt 2026-12-02). Read once, here; nothing can move the base afterwards.
TEST_BASE_ENV = 'SAPPHIRE_TEST_BASE'
_base = Path(os.environ.get(TEST_BASE_ENV) or PROJECT_ROOT).absolute()

# The folders beside user/ that hold its backups and a restore's staging.
BESIDE = ('user_backups', 'user_restore', 'user.old', 'user.old.prev', 'user.new')


def _live(base):
    """The base to build on: the live one for None or the project root."""
    if base is not None:
        base = Path(base)
        if base != PROJECT_ROOT and base.resolve() != PROJECT_ROOT.resolve():
            return base
    return _base


def user(*parts, base=None) -> Path:
    """The path of user/<parts>. With no parts, the data folder itself.

    `base` is for an object that carries its own root: the folder that HOLDS
    the tree's user/. The project root means the live install, wherever its
    data is; any other folder is a tree of its own (a test's temp folder, a
    restore's staged copy, a tool pointed at a backup)."""
    return Path(_live(base), 'user', *(str(p) for p in parts))


def beside(name, base=None) -> Path:
    """A folder that sits beside user/: one of BESIDE."""
    if name not in BESIDE:
        raise ValueError(f"{name!r} is not a folder kept beside user/")
    return Path(_live(base), name)


def data_base() -> Path:
    """The folder that holds user/ and the folders beside it."""
    return _base


def in_container() -> bool:
    """A Docker or hosted image: the three signs the runner reads (main.py _in_container)."""
    return bool(os.environ.get('SAPPHIRE_DOCKER') or os.environ.get('SAPPHIRE_MANAGED')) or os.path.exists('/.dockerenv')


def _on_windows() -> bool:
    return os.name == 'nt'


def unwritable(folder=None) -> str:
    """Why this Sapphire cannot make a file in its data folder, in words for
    the person; '' when it can, or when the folder is not there (a first start
    makes it).

    A real attempt, not a reading of permission bits: those lie on network
    mounts and under ACLs, and a wrong "no" would refuse a start that works.
    So it is asked only AFTER a start has already failed on the folder
    (sapphire.py at the logging import; the runner, for the page it serves in
    a container), never before one. The file it makes has no name and is gone
    when the call returns."""
    folder = Path(folder) if folder is not None else user()
    if not folder.is_dir():
        return ''
    try:
        import tempfile
        with tempfile.TemporaryFile(dir=folder):
            return ''
    except OSError as e:
        why = e.strerror or type(e).__name__
    lines = [f"Sapphire cannot make files in its data folder ({folder}): {why}."]
    me = owner = None
    try:
        me, owner = os.getuid(), folder.stat().st_uid
    except (AttributeError, OSError):
        pass                                # Windows has no user ids; a folder that cannot be asked
    if me is not None and me != owner:
        lines.append(f"It runs as user id {me}, and the folder belongs to user id {owner}.")
    if in_container():
        own = me if me is not None else 1000
        lines.append("In Docker, the three folders beside docker-compose.yml must belong to the id it runs as "
                     "(Docker makes them as root when they were not there). On the host, in that folder:\n"
                     f"    sudo chown -R {own}:{own} sapphire-data sapphire-backups sapphire-config\n"
                     "    docker compose restart")
    elif _on_windows():
        lines.append("On Windows this is usually Controlled Folder Access (Windows Security > Ransomware "
                     "protection) guarding Documents, an install under Program Files, or a OneDrive folder that is "
                     "offline or read-only. Allow Sapphire there or move the install, or free space on a full "
                     "disk. Then start Sapphire again.")
    else:
        lines.append("Give the folder back to the account that starts Sapphire (it may have been started once as "
                     "root or administrator), or free space on a full disk. Then start Sapphire again.")
    lines.append("Nothing was changed.")
    return '\n'.join(lines)


# Fixed at import like every other module's constants, and kept under these
# names: 37 files import them.
USER_PLUGINS_DIR = Path(_base, 'user', 'plugins')
PLUGIN_STATE_DIR = Path(_base, 'user', 'plugin_state')


# ── The table: where each entry of user/ lives once the folder is laid out by
# person (v3; tmp/v3/STORES.md is its history). Nothing reads it to build a
# path yet: user() answers today's layout and this version refuses to start on
# a moved folder (core/layout.py). It is here so that every path core asks for
# is a row (a test checks the calls against it), and so the move, the plugin
# shim and the tests share ONE copy.
PERSON, SHARED, SYSTEM, TOP, LEGACY = 'person', 'global', 'system', 'top', 'legacy'

HOMES = {
    # a person's own
    'history': PERSON, 'documents': PERSON, 'memory': PERSON,
    'memory.db': PERSON, 'knowledge.db': PERSON, 'goals.db': PERSON,
    'prompts': PERSON, 'toolsets': PERSON, 'spice_sets': PERSON, 'personas': PERSON,
    'settings': PERSON, 'backgrounds': PERSON, 'continuity': PERSON, 'backups': PERSON,
    'idle.json': PERSON, 'tool_images': PERSON, 'notepad': PERSON,
    'person-id.json': PERSON,                                    # whose folder this is (core/person.py)
    'sapphire-workspace': PERSON, 'browser': PERSON, 'story_saves': PERSON,
    'webui/dashboard.json': PERSON, 'webui/apps_pins.json': PERSON, 'comfyui/outputs': PERSON,
    # shared by everyone
    'avatar': SHARED, 'story_presets': SHARED, 'story_art': SHARED, 'mind_palace': SHARED,
    'comfyui': SHARED,
    # the install's
    'plugins': SYSTEM, 'plugin_prev': SYSTEM, 'plugin_state': SYSTEM, 'webui': SYSTEM,
    'models': SYSTEM, 'cache': SYSTEM, 'cdn_cache': SYSTEM, 'fonts': SYSTEM, 'health': SYSTEM,
    'ssl': SYSTEM, 'metrics': SYSTEM, 'public': SYSTEM, 'wakeword': SYSTEM, 'worker_door': SYSTEM,
    'firmware_cache': SYSTEM, 'ir': SYSTEM, 'piper-voices': SYSTEM, 'game-room': SYSTEM,
    'logs': SYSTEM, 'notifications.json': SYSTEM, 'notifications-once.json': SYSTEM,
    'decisions': SYSTEM,                                        # the decision log, off by default (core/decisions/guard.py)
    'update_choice.json': SYSTEM,                               # the release the person skipped (core/updater.py)
    'plugin_signing_key.pem': SYSTEM, 'authorized_plugin_keys.json': SYSTEM,
    'device_signed.json': SYSTEM, 'sapphire-health.token': SYSTEM,
    'mcp-persona.token': SYSTEM, 'mcp-persona.tools.json': SYSTEM,
    # pinned at the top of user/ in both layouts: files a runner, an older
    # version or the OS reads at a fixed place
    'settings.json': TOP, 'settings.example.json': TOP,
    'settings.json.tmp': TOP, 'settings.json.corrupt': TOP,     # the settings writer's own (with_suffix, never a literal)
    'pending_update.json': TOP, 'last_update_result.json': TOP,
    'pending_gpu_install.json': TOP, 'last_gpu_install.json': TOP,
    '.instance.lock': TOP, '.layout.json': TOP, '.config': TOP,
    '.stamp.json': TOP,                                         # the version and data generation that last ran here (core/datastamp.py)
    # the move's own files (names and formats in tmp/v3/ROLLBACK.md)
    '.rollback': TOP, '.restore': TOP, '.move-journal.json': TOP, '.swap-journal.json': TOP,
    '.status.json': TOP, '.move-refused.json': TOP,
    # retired: kept, moved aside, never loaded from the new layout
    'functions': LEGACY, '.socks_config': LEGACY,
}


def home(*parts) -> str:
    """Which home a path under user/ belongs to: the longest row that matches,
    LEGACY for anything the table does not know (a plugin's own loose folder,
    a person's stray file)."""
    parts = tuple(str(p) for p in Path(*(str(p) for p in parts)).parts) if parts else ()
    for n in range(len(parts), 0, -1):
        row = HOMES.get('/'.join(parts[:n]))
        if row:
            return row
    return LEGACY if parts else TOP


def moved(*parts, person) -> tuple:
    """The same path's pieces under user/ in the v3 layout, for one person's
    folder name. Pure: it builds no path and touches nothing."""
    parts = tuple(str(p) for p in Path(*(str(p) for p in parts)).parts) if parts else ()
    where = home(*parts)
    if where == TOP:
        return parts
    if where == PERSON:
        return (person,) + parts
    if where == SHARED:
        return (SHARED,) + parts
    if where == SYSTEM:
        return (SYSTEM,) + parts
    return (SYSTEM, LEGACY) + parts
