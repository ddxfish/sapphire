"""core/ssh_target.py - one check on where an ssh or scp call is about to go.

A server's user and host are typed by a person, saved, and later put on an
`ssh` command line as `user@host`. Nothing looked at them: a user of
`-oProxyCommand=...` or `-E/some/file` is read by ssh as an OPTION, not as a
place to connect to (found by the rung 4 recon, 2026-12-05). ssh itself only
began refusing odd names in 9.6, and it parses options before it gets there.

Every caller also puts `--` before the destination, which ends option
parsing whatever the name is. This check is the reason said in words, and
the refusal at save.
"""


def problem(user, host, port=22):
    """Why this user, host or port may not go on an ssh command line, or None."""
    for what, value in (('user', user), ('host', host)):
        if not isinstance(value, str) or not value.strip():
            return f"The SSH {what} is missing."
        if value.startswith('-'):
            return f"The SSH {what} may not begin with '-'."
        if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
            return f"The SSH {what} may not hold spaces or control characters."
    try:
        number = int(str(port).strip())
    except (TypeError, ValueError):
        return "The SSH port must be a number."
    if not 1 <= number <= 65535:
        return "The SSH port must be between 1 and 65535."
    return None
