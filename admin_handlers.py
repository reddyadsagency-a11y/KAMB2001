from admin_core import handle_admin_core_callback, handle_admin_core_state
from admin_tools import (
    boot_active_clones,
    handle_admin_tools_callback,
    handle_admin_tools_state,
)
from ui_helpers import answer

__all__ = [
    "boot_active_clones",
    "handle_admin_callback",
    "handle_admin_state",
]


async def handle_admin_callback(q, context, data):
    if await handle_admin_core_callback(q, context, data):
        return
    if await handle_admin_tools_callback(q, context, data):
        return
    await answer(q, "Unknown action", True)


async def handle_admin_state(update, context, state):
    if await handle_admin_core_state(update, context, state):
        return True
    if await handle_admin_tools_state(update, context, state):
        return True
    return False