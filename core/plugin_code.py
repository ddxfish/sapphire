# core/plugin_code.py — where a plugin's source becomes code.
#
# Four places turn a plugin's file into running code, and each read and
# compiled it its own way: the loader's exec (hooks, commands, routes,
# providers), the tool loader, the schedule runner, and the daemon loader,
# which goes through Python's import machinery. This is the one seam under
# all of them (v3 rung 2, step E). What it gives today:
#
#   - ONE read and ONE compile, the same everywhere: UTF-8 with or without a
#     byte-order mark (a tool file with one used to fail while the same file
#     loaded as a hook), and no `__future__` flag leaking in from whichever
#     module happened to call compile().
#   - For the USER band, ordinary imports compile from the source every time
#     and never touch a bytecode cache. A cached .pyc is trusted on a matching
#     size and timestamp, so a planted or left-over one ran INSTEAD of the
#     source a person, or the signature check, had just read.
#
# And what it is for: when the data folder is laid out by person, old plugins
# that build `user/...` paths by hand are rewritten here, on their way to
# becoming code (core/legacy_paths.py). The rewrite is DARK: on under the
# test suite and where SAPPHIRE_LEGACY_PATHS is set (the dev box, the lab),
# off for everyone else. Today its helpers change nothing, so switching it on
# proves exactly that on real plugins before the day it has to move a path.
# User band only: what ships was converted by hand (a test holds it there).
#
# Standard library only.
import importlib.machinery
import importlib.util
import logging
import os
import sys

__all__ = ['plugin_code', 'watch_user_band', 'rewritten']

logger = logging.getLogger(__name__)

# Not SAPPHIRE_DEV: plugin authors are told to set that one, and they are not
# the ones to find out first whether a rewrite of their source is harmless.
_REWRITE = bool(os.environ.get('SAPPHIRE_LEGACY_PATHS')) or 'pytest' in sys.modules
rewritten = {}              # file -> [(line, kind)]: the user-band files with hand-built paths, as last compiled


def plugin_code(path, text=None):
    """The code object for a plugin's source file, ready for exec().

    `text` is the source when the caller already holds it. The file name on
    the code object is `path` as given, so a traceback and a SyntaxError name
    the plugin's own file and line."""
    path = str(path)
    if text is None:
        with open(path, 'r', encoding='utf-8-sig') as f:
            text = f.read()
    if _REWRITE and _bands is not None and _in_user_band(path):
        from core import legacy_paths
        code, hits = legacy_paths.code(text, path)
        if hits:
            if path not in rewritten:
                # the folder and the file, not the whole path: a log is pasted into bug reports
                logger.info(f"[PLUGINS] {os.path.basename(os.path.dirname(path))}/{os.path.basename(path)} builds {len(hits)} user/ path(s) by hand, at line(s) "
                            f"{', '.join(str(n) for n in sorted({n for n, _k in hits}))}: compiled through "
                            f"the legacy-path rewrite (it changes nothing on this layout)")
            rewritten[path] = hits
        else:
            rewritten.pop(path, None)
        return code
    # dont_inherit: compile() otherwise takes on the __future__ flags of the
    # module that calls it. Nothing here has one today; the day this file
    # gained `from __future__ import annotations`, every plugin would have had
    # its annotations postponed without asking.
    return compile(text, path, 'exec', dont_inherit=True)


# ── ordinary imports of user-band files ──
# A plugin's daemon, its sibling modules (`from . import x`, `from
# plugins.name import y`), a bare import after its own sys.path insert, a
# private spec_from_file_location: all of them end in SourceFileLoader.get_code.
# Wrapped there, keyed by the FILE's path (never by module name: a user copy
# that shadows a shipped plugin has the shipped plugin's name).

_bands = None               # a callable giving the user-band folders, asked on every import
_plain_get_code = None


def _in_user_band(path) -> bool:
    """By the path as given OR by where it really is. As given: a plugin
    folder that is a symlink to somewhere else is still that plugin. Where it
    really is: a plugin that puts its own resolved folder on sys.path imports
    its siblings by the real path, and they are the same files."""
    try:
        seen = {os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.realpath(path))}
        for band in _bands():
            for folder in {os.path.normcase(os.path.abspath(str(band))), os.path.normcase(os.path.realpath(str(band)))}:
                if any(here.startswith(folder + os.sep) for here in seen):
                    return True
    except Exception:
        pass                                    # cannot tell: the ordinary way
    return False


def _get_code(self, fullname):
    path = self.get_filename(fullname)
    if not _in_user_band(path):
        return _plain_get_code(self, fullname)
    # the source as the import system reads it (a coding line is honoured, as
    # it always was on this path), then the one compile
    try:
        text = importlib.util.decode_source(self.get_data(path))
    except SyntaxError as e:                    # bytes that are not text: decode_source names no file
        raise SyntaxError(f"{e} ({path})") from None
    return plugin_code(path, text)


def watch_user_band(bands):
    """From now on, a source file under one of `bands()` is compiled from its
    source on every import: no .pyc is read and none is written. Everything
    else imports exactly as before. Called once, by the plugin loader; calling
    it again only changes who is asked for the folders."""
    global _bands, _plain_get_code
    _bands = bands
    if _plain_get_code is None:
        _plain_get_code = importlib.machinery.SourceFileLoader.get_code
        importlib.machinery.SourceFileLoader.get_code = _get_code
