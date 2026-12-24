# core/routes/commands.py - the composer's door to slash commands (core/commands.py)

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request

from core import commands
from core.api_fastapi import get_system, json_object
from core.auth import require_login, token_caller
from core.routes.chat import _edit_target

router = APIRouter()


@router.get("/api/commands")
async def list_commands(_=Depends(require_login)):
    """What the composer's menu offers."""
    return {"commands": commands.all_commands()}


@router.post("/api/commands/run")
async def run_command(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Run one typed command on the viewed chat (`?chat=`, else the active one)."""
    line = (await json_object(request)).get('line', '')
    # A plugin's command runs that plugin's own code, whatever the plugin's routes would ask of a
    # caller: a key with the chats tick ran a store plugin's commands. Core's commands are chat edits.
    if token_caller(request) and commands.plugin_of(line):
        raise HTTPException(status_code=403, detail="That command is a plugin's: it needs a signed-in browser, not an API token.")
    target = _edit_target(request, system)
    return await asyncio.to_thread(commands.run, str(line), target, 'user')
