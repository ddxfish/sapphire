"""Old plugins build `user/...` paths by hand. This is how they keep landing.

A plugin written before the data folder is laid out by person joins the word
`user` onto a root it found for itself:

    PROJECT_ROOT / 'user' / 'plugin_state' / 'x.json'
    os.path.join(root, 'user', 'webui', 'plugins')
    open('user/settings.json')

After the move those places are somewhere else, and core cannot ask the author
of every plugin to change. So on its way to becoming code (core/plugin_code.py)
a plugin's source is REWRITTEN: each place that builds such a path becomes a
call to a helper in this module, handed everything the plugin's own line had:

    div(PROJECT_ROOT, 'user') / 'plugin_state' / 'x.json'
    call('join', os.path.join, root, 'user', 'webui', 'plugins')
    call('open', open, 'user/settings.json')

TODAY THE HELPERS ARE THE IDENTITY. `div` divides, `call` calls the plugin's
own function with the plugin's own arguments, `text` returns its value. Same
value, same type, same exception, evaluated once and in the same order. The
file on disk is never touched, the signature check hashes the file, and a
traceback, `__file__` and `inspect.getsource` show the plugin's own lines.
A file with no such place is not rewritten at all.

What the helpers will do after the move (send the path to its new home, by
core.paths) is not in this file yet. Passing the plugin's own callable is what
makes that safe: the helper sees at RUN time whether `join` was os.path.join
or a string's, and whether the root really is the data folder, instead of
guessing from the spelling.

NOT WIRED IN (v3 part 2, step T1): nothing calls code() yet.

What the rewrite cannot see, by design: the word held in a variable and joined
later, `p /= 'user'`, a bare 'user/x.json' string that is not handed to
open() or a path class (it is as often a URL or prose), and anything a plugin
runs in a child process or through its own exec().

Standard library only.
"""
import ast
import logging
import os
import re

__all__ = ['transform', 'code', 'div', 'call', 'text']

HERE = 'core.legacy_paths'
logger = logging.getLogger(__name__)


# ── the helpers a rewritten plugin calls ──

def div(left, right):
    """`left / right`, where right is 'user' or starts with 'user/'."""
    return left / right


def call(kind, fn, /, *args, **kwargs):
    """The plugin's own call `fn(*args, **kwargs)`. kind: 'join' (pieces
    joined by a function named join), 'path' (a path class or joinpath given
    pieces), 'open' (open() or a path class given one 'user/...' string)."""
    return fn(*args, **kwargs)


def text(value):
    """A string the plugin put together with `user` in it: a concatenation or
    an f-string."""
    return value


# ── the rewrite ──

_MAYBE = re.compile(r"""['"/\\]user['"/\\]""")     # the word as a string of its own or a path segment
_REL = re.compile(r"user/[\w.\-]")
_SEG = re.compile(r"[\\/]user(?:[\\/]|$)")
_PATH_MAKERS = ('joinpath', 'Path', 'PurePath', 'PurePosixPath', 'PureWindowsPath', 'PosixPath', 'WindowsPath')


def _is_user(n):
    return isinstance(n, ast.Constant) and n.value == 'user'


def _is_rel(n):
    return isinstance(n, ast.Constant) and isinstance(n.value, str) and bool(_REL.match(n.value))


def _pieces(args):
    """Call arguments with one level of *[...] and [...] opened up."""
    for a in args:
        inner = a.value if isinstance(a, ast.Starred) else a
        if isinstance(inner, (ast.List, ast.Tuple)):
            yield from inner.elts
        else:
            yield a


def _helper(name, at):
    """`__import__('core.legacy_paths').legacy_paths.<name>`: reached through
    the import system, so it needs no name in the plugin's own namespace and a
    plugin's own variable called `core` cannot get in the way.
    Every node of it sits on the FIRST line of the place it stands in for
    (`at`). Left to fix_missing_locations it took that place's whole span,
    and Python reports a call through an attribute on the line where the
    attribute ENDS: an error in a path written over three lines was reported
    on the third."""
    top = ast.Call(func=ast.Name(id='__import__', ctx=ast.Load()), args=[ast.Constant(HERE)], keywords=[])
    helper = ast.Attribute(value=ast.Attribute(value=top, attr=HERE.rpartition('.')[2], ctx=ast.Load()),
                           attr=name, ctx=ast.Load())
    for n in ast.walk(helper):
        if isinstance(n, (ast.expr, ast.stmt)):
            n.lineno = n.end_lineno = at.lineno
            n.col_offset = n.end_col_offset = at.col_offset
    return helper


class _Rewrite(ast.NodeTransformer):
    def __init__(self):
        self.hits = []              # (line, kind)

    def _wrap(self, kind, node, name, args, keywords=()):
        self.hits.append((node.lineno, kind))
        return ast.copy_location(ast.Call(func=_helper(name, node), args=list(args), keywords=list(keywords)), node)

    def visit_FormattedValue(self, node):
        # the format spec of {x:...} is itself an f-string node and must stay one
        node.value = self.visit(node.value)
        return node

    def visit_BinOp(self, node):
        self.generic_visit(node)
        right = node.right
        if isinstance(node.op, ast.Div):
            if _is_user(right) or _is_rel(right) or (
                    isinstance(right, ast.JoinedStr) and [getattr(v, 'value', None) for v in right.values] == ['user']):
                return self._wrap('div', node, 'div', [node.left, right])
        elif isinstance(node.op, ast.Add) and isinstance(right, ast.Constant) and isinstance(right.value, str):
            if _SEG.match(right.value) or (right.value == 'user' and 'sep' in ast.unparse(node.left)):
                return self._wrap('text', node, 'text', [node])
        return node

    def visit_JoinedStr(self, node):
        self.generic_visit(node)
        for i, v in enumerate(node.values):
            s = v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else None
            if s is not None and ((i == 0 and re.match(r"user[\\/]", s)) or (i > 0 and _SEG.match(s))):
                return self._wrap('text', node, 'text', [node])
        return node

    def visit_Call(self, node):
        self.generic_visit(node)
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else getattr(f, 'id', '')
        kind = None
        if name == 'join':
            # os.path.join (under any name) takes the pieces one by one; a
            # string's join takes ONE iterable and is a path only on a separator
            by_piece = len(node.args) >= 2
            on_sep = isinstance(f, ast.Attribute) and ast.unparse(f.value).endswith('sep')
            if (by_piece or on_sep) and any(_is_user(a) for a in _pieces(node.args)):
                kind = 'join'
        elif name in _PATH_MAKERS and any(_is_user(a) for a in _pieces(node.args)):
            kind = 'path'
        elif name in _PATH_MAKERS + ('open',) and node.args and _is_rel(node.args[0]):
            kind = 'open'
        if kind is None:
            return node
        return self._wrap(kind, node, 'call', [ast.Constant(kind), f] + node.args, node.keywords)


def transform(source: str, path: str = '<plugin>'):
    """(tree, hits) for a source text with hand-built `user` paths: the tree
    is ready for compile(), hits is [(line, kind)]. (None, []) when there is
    nothing to rewrite: compile the text itself."""
    if not _MAYBE.search(source):
        return None, []             # most files: no parse at all
    rewrite = _Rewrite()
    tree = rewrite.visit(ast.parse(source, path))
    if not rewrite.hits:
        return None, []
    ast.fix_missing_locations(tree)
    return tree, sorted(rewrite.hits)


def code(source: str, path: str):
    """(code object, hits) for a plugin's source, rewritten where it builds
    `user` paths by hand. Anything that goes wrong in the rewrite (a tree too
    deep to walk, a shape this module never met) falls back to the plain
    compile of the text: a plugin that loaded before must load now. An error
    in the plugin's own source is the plugin's, and is raised as always."""
    path = str(path)
    try:
        tree, hits = transform(source, path)
    except SyntaxError:
        tree, hits = None, []       # the plain compile below raises it, naming the file and line
    except Exception as e:
        tree, hits = None, []
        _gave_up(path, e)
    if tree is not None:
        try:
            return compile(tree, path, 'exec', dont_inherit=True), hits
        except Exception as e:
            _gave_up(path, e)
    return compile(source, path, 'exec', dont_inherit=True), []


def _gave_up(path, why):
    """Said aloud: today the plain compile is the same program. The day the
    helpers send a path to its new home, a file compiled as written keeps
    writing to the old one, and nothing else would tell."""
    logger.warning(f"[PLUGINS] {os.path.basename(os.path.dirname(path))}/{os.path.basename(path)}: its hand-built "
                   f"user/ paths could not be rewritten ({why!r}); compiled as written")
