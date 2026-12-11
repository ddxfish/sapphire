"""One number, one thing: the palace's counter.

Every row she is shown a number for and can type back draws that number from
ONE counter, so a number names exactly one thing in her palace. Before this a
memory, a library document and a ledger entry could all be "12": the tools
take plain integers, and `delete_memory(12)` after a save answered `[doc 12]`
deleted memory 12 for good (2026-12-06).

The counter is the memory table's own: `sqlite_sequence` for `chunks` in the
store's mind.db. A memory, goal, self note or day summary takes its number by
being inserted, as it always has (AUTOINCREMENT: never reused, and nothing
here touches those inserts). Anything else that needs a number RESERVES it by
raising that counter, so the next memory lands above it.

    n = ids.reserve(cursor)             # one number, on the caller's cursor
    first = ids.reserve(cursor, n=40)   # forty in a row: first .. first + 39

Always on the CALLER's mind.db cursor, inside its transaction: the store's
open lock is not reentrant, and code that runs under it (palace_tools.
_ensure_db, its migrations, the ledger rows they write) must never open a
connection of its own. A number taken and not used is a gap; gaps are free.

Who marks what: a document and a ledger row carry `numbered = 1` when their
id came from here and `was` = the number they had before. A row with
numbered NULL was made before this, or by an older version after a rollback,
and is renumbered when its store opens (library._renumber, palace_tools).

Standard library only.
"""


def reserve(cursor, n=1, above=0) -> int:
    """Take `n` consecutive numbers off the counter; returns the first.

    `above`: a number the result must exceed whatever the counter says: the
    highest id of the other tables that share it. A counter that started over
    (mind.db made new, or restored without its library) then still lands
    above every document and ledger row that kept its number.

    One UPDATE decides the number, so two connections cannot be given the
    same one: the statement takes the write lock and the reading back happens
    under it."""
    n, above = max(1, int(n)), max(0, int(above or 0))
    done = cursor.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) + ? WHERE name = 'chunks'", (above, n))
    if done.rowcount == 0:
        # no memory was ever saved here: the counter has no row yet
        cursor.execute("INSERT INTO sqlite_sequence (name, seq) "
                       "SELECT 'chunks', MAX(COALESCE((SELECT MAX(id) FROM chunks), 0), ?) + ?", (above, n))
    top = cursor.execute("SELECT seq FROM sqlite_sequence WHERE name = 'chunks'").fetchall()[0][0]
    return top - n + 1


def seed(cursor, above) -> int:
    """Raise the counter to at least `above`; it is never lowered. Returns the
    counter. For a store as it opens: the highest number in use anywhere a
    number of hers is kept (the trash, the ledger, the library beside it, a
    folder a document left behind), so a counter that started over or came
    back older from a backup never hands out a number something still has."""
    above = max(0, int(above or 0))
    done = cursor.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'chunks'", (above,))
    if done.rowcount == 0 and above:
        cursor.execute("INSERT INTO sqlite_sequence (name, seq) "
                       "SELECT 'chunks', MAX(COALESCE((SELECT MAX(id) FROM chunks), 0), ?)", (above,))
    return counter(cursor)


def counter(cursor) -> int:
    """The highest number handed out so far (0 on a palace nothing was saved in)."""
    row = cursor.execute("SELECT seq FROM sqlite_sequence WHERE name = 'chunks'").fetchall()
    if row:
        return int(row[0][0])
    return int(cursor.execute("SELECT COALESCE(MAX(id), 0) FROM chunks").fetchall()[0][0])
