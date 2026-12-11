from __future__ import annotations
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from typing import Any
    from bpy.types import Collection, PropertyGroup, UILayout
    from ...preferences.preferences import SlicerPreferences
    from ..panels.gcode_preview_panel import StopPreviewGcodeOperator

import bpy

from ...ui.operators.slicer import RunSlicerOperator

from ...registry import register_class
from ..panels.base import BasePanel
from ..gcode_preview import drawer

from ... import TYPES_NAME, PACKAGE

def draw_conf_dropdown(pg: PropertyGroup, layout: UILayout, key: str, prop: dict[str, Any]) -> UILayout:
    from ...registry import get_icon
    row: UILayout = layout.row()
    
    # Draw type label
    icon_dict = {}
    if prop['type'] == 'filament': icon_dict['icon_value'] = get_icon('prusaslicer.png')

    icon: str = 'OUTPUT' if prop['type'] == 'print' else ('RENDER_ANIMATION' if prop['type'] == 'filament' else 'STATUSBAR')
    row.label(text="", icon=icon)

    # Determine Sizes
    inherited_size = 0
    color_size = 0
    base_size = 2
    if prop['type'] == 'filament':
        base_size -= .1
        color_size = .1
    if prop.get('inherited', False):
        inherited_size = base_size - .1
        base_size = .1

    # Draw property search field
    prop_row = row.row()
    prop_row.prop(pg, key, text='')
    prop_row.scale_x = base_size

    # If inherited, display inherited details
    if prop.get('inherited', False):
        prop_row = row.row()
        inherited_val = prop.get('prop', '').split(':', 1)[-1]
        inherited_text = f"Inherited: {inherited_val}"
        prop_row.label(text=inherited_text)
        prop_row.scale_x = inherited_size

    # Filament color
    if prop['type'] == 'filament':
        prop_row = row.row()
        prop_row.prop(pg, f"filament{['','_2','_3','_4','_5'][prop['extruder']]}_color", text='')
        prop_row.scale_x = color_size

    return row

def draw_debug_box(layout: UILayout, pg: PropertyGroup):
    errs = getattr(pg, 'print_stderr')
    if not errs:
        return
    box: UILayout = layout.box()
    for err in errs.split("\n"):
        if err:
            row = box.row()
            row.label(text=err)

@register_class
class SlicerPanel(BasePanel):
    bl_label = "UnexpectedSlicer"
    bl_idname = f"COLLECTION_PT_{TYPES_NAME}"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "collection"

    def draw(self, context):
        from ...infra.blender_bridge import coll_from_selection, get_inherited_slicing_props
        from ...registry import get_icon

        collection: Collection | None = coll_from_selection()
        layout = self.layout
        if not layout: return

        if not collection:
            layout.row().label(text="Select a collection")
            return

        pg = getattr(collection, TYPES_NAME)
        layout.row().label(text=f"Slicing settings for Collection '{collection.name}'")

        # Draw slicing property dropdowns
        cx_props: dict[str, dict[str, Any]] = get_inherited_slicing_props(collection, TYPES_NAME)
        for key, prop in cx_props.items():
            row = draw_conf_dropdown(pg, layout, key, prop)

        # Slice buttons row
        row = layout.row()

        sliceable = all(prop.get('prop') for prop in cx_props.values())

        blendfile_dir = str(Path(bpy.data.filepath).parent) if bpy.data.filepath else ""

        def slice_row():
            sr = row.row(align=True)
            workspace = bpy.context.workspace
            ws_pg = getattr(workspace, TYPES_NAME)

            if drawer.enabled:
                op_cancel: StopPreviewGcodeOperator = sr.operator("collection.stop_preview_gcode", text="", icon="X")
                op_cancel.action = 'stop'
            else:
                if ws_pg.gcode_preview_internal: sr.prop(ws_pg, 'gcode_preview_internal', icon_only=True, toggle=True, icon='BLENDER')
                else: sr.prop(ws_pg, 'gcode_preview_internal', icon_only=True, toggle=True, icon_value=get_icon('prusaslicer.png'))
            
            op: RunSlicerOperator = sr.operator(
                "collection.slice",
                text="Slice and Preview",
                icon_value=get_icon("slice_and_preview.png")
            )
            op.mode = "slice_and_preview_internal" if ws_pg.gcode_preview_internal else "slice_and_preview"
            op.mountpoint = blendfile_dir

            op_2: RunSlicerOperator = sr.operator('collection.slice', text='', icon_value=get_icon("slice.png"))
            op_2.mode = "slice"
            op_2.mountpoint = blendfile_dir

            op_3: RunSlicerOperator = sr.operator('collection.slice', text='', icon='FILEBROWSER')
            op_3.mode = "slice"
            op_3.mountpoint = ""

        def open_prusaslicer_row():
            opr = row.row(align=True)
            op: RunSlicerOperator = opr.operator(
                "collection.slice",
                text="Open with PrusaSlicer",
                icon_value=get_icon("prusaslicer.png")
            )
            op.mode = "open"
            op.mountpoint = blendfile_dir

            op_export: RunSlicerOperator = opr.operator(
                "collection.slice",
                text="",
                icon='FILEBROWSER'
            )
            op_export.mode = "export_3mf"
            op_export.mountpoint = ""

        slice_row()
        open_prusaslicer_row()

        # Progress slider
        progress_row = layout.row()
        progress_row.prop(pg, "progress", text=pg.progress_text, slider=True)
        progress_row.enabled = False

        draw_debug_box(layout, pg)

        # Display print time and weight if available
        if pg.print_time:
            layout.row().label(text=f"Printing time: {pg.print_time}")
        if pg.print_weight:
            layout.row().label(text=f"Print weight: {pg.print_weight}g")

        row = layout.row()

        # USB devices detection and controls
        from .ui_elements.usb import draw_usb_devices
        draw_usb_devices(layout, pg, sliceable)