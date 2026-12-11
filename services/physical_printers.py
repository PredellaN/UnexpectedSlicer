import bpy
from .printer_service import PrinterController

printers_querier = PrinterController(poll_interval=5)

from ..registry import register_timer
from ..infra.blender_bridge import redraw

@register_timer
def querier_timer() -> float:
    if not bpy.app.online_access: return 5.0
    try: printers_querier.poll()
    except Exception: pass
    redraw()
    return 1.0