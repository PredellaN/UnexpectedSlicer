from typing import Callable

import bpy, os

### Constants
ADDON_FOLDER = os.path.dirname(os.path.abspath(__file__))
PG_NAME = "UnexpectedSlicer"
TYPES_NAME = "blendertoprusaslicer"
PACKAGE: str = __package__ or "unexpectedslicer"

### Blender Addon Initialization
bl_info: dict[str, str | tuple[int, int, int]] = {
    "name" : "UnexpectedSlicer",
    "author" : "Nicolas Predella",
    "description" : "PrusaSlicer integration into Blender",
    "blender" : (4, 2, 0),
    "version" : (1, 0, 0),  
    "location" : "",
    "warning" : "",
}

### Initialization
from .preferences import physical_printers
from .preferences import config_selection
from .preferences import preferences

from .props import bpy_property_groups

from .ui.operators import list_ops
from .ui.operators import slicer
from .ui.operators import usb

from .ui.panels import object_panel
from .ui.panels import slicer_panel
from .ui.panels import overrides_panel
from .ui.panels import pauses_panel
from .ui.panels import virtual_extruders_panel
from .ui.panels import wipe_tower_panel
from .ui.panels import gcode_preview_panel
from .ui.panels import stdout_panel
from .ui.panels import physical_printers_panel

from .services import physical_printers

### Load collected modules
from . import registry
modules = registry.get()
timers: list[Callable[str, int | None]] = registry.get_timers() 

def register():

    registry.blender_register_classes()
    registry.blender_register_timers()
    registry.blender_register_icons()

    bpy.types.WorkSpace.blendertoprusaslicer = bpy.props.PointerProperty(type=bpy_property_groups.SlicerWorkspacePropertyGroup, name="blendertoprusaslicer", options={'SKIP_SAVE'}) #type: ignore
    bpy.types.Collection.blendertoprusaslicer = bpy.props.PointerProperty(type=bpy_property_groups.SlicerPropertyGroup, name="blendertoprusaslicer") #type: ignore
    bpy.types.Object.blendertoprusaslicer = bpy.props.PointerProperty(type=bpy_property_groups.SlicerObjectPropertyGroup, name="blendertoprusaslicer") #type: ignore

    if bpy.context.preferences and PACKAGE in bpy.context.preferences.addons:
        prefs = bpy.context.preferences.addons[PACKAGE].preferences
        prefs.update_config_bundle_manifest()

    from .services import bundler

    from .preferences.physical_printers import update_querier
    update_querier()

def unregister():   
    from .ui.panels.gcode_preview_panel import drawer
    drawer.stop()

    from .services.physical_printers import printers_querier
    printers_querier.shutdown()

    registry.blender_unregister_classes()
    registry.blender_unregister_timers()
    registry.blender_unregister_icons() 

    del bpy.types.WorkSpace.blendertoprusaslicer #type: ignore
    del bpy.types.Collection.blendertoprusaslicer #type: ignore
    del bpy.types.Object.blendertoprusaslicer #type: ignore

if __name__ == "__main__":
    register()
