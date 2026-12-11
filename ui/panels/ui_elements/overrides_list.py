from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from bpy.types import UILayout, bpy_prop_collection, PropertyGroup
    from ....props.bpy_property_groups import ParamslistItem

def draw_item(layout: UILayout, item: ParamslistItem):
    layout.prop(item, 'param_id', text="")

    from .props import draw_formatted_prop
    draw_formatted_prop(layout, item)

def draw_override_items(layout: UILayout, data: bpy_prop_collection, list_id: str, remove_operator: str):
    for idx, item in enumerate(data):
        row = layout.row(align=True)
        
        if remove_operator:
            from ..common import create_operator_row
            create_operator_row(row, remove_operator, list_id, idx, 'X')

        draw_item(row, item)

import bpy
from .... import TYPES_NAME

_pending_adds: set[tuple[str, str, str]] = set()

def _add_empty_item_cb(owner_type: str, owner_name: str, list_id: str):
    _pending_adds.discard((owner_type, owner_name, list_id))
    try:
        owner = (
            bpy.data.objects.get(owner_name)
            if owner_type == 'OBJECT'
            else bpy.data.collections.get(owner_name)
        )
        if owner is None:
            return None
        pg = getattr(owner, TYPES_NAME, None)
        if pg is None:
            return None
        data = getattr(pg, list_id)
        if not len(data) or data[-1].param_id != "":
            data.add()
    except Exception:
        pass
    return None

def ensure_empty_end_item(pg: PropertyGroup, list_id: str) -> None:
    data: bpy_prop_collection = getattr(pg, list_id)
    if not len(data) or data[-1].param_id != "":
        owner = pg.id_data
        owner_type = 'OBJECT' if isinstance(owner, bpy.types.Object) else 'COLLECTION'
        owner_name = getattr(owner, 'name', '')
        if not owner_name:
            return
        key = (owner_type, owner_name, list_id)
        if key not in _pending_adds:
            _pending_adds.add(key)
            bpy.app.timers.register(lambda: _add_empty_item_cb(owner_type, owner_name, list_id))

def draw_object_overrides_list(layout: UILayout, pg: PropertyGroup, list_id: str) -> None:
    ensure_empty_end_item(pg, list_id)
    box: UILayout = layout.box()
    data: bpy_prop_collection = getattr(pg, list_id)

    draw_override_items(box, data, list_id, 'object.slicer_remove_item')

def draw_overrides_list(layout: UILayout, pg: PropertyGroup, list_id: str, readonly_data: list[dict]) -> None:
    ensure_empty_end_item(pg, list_id)
    box: UILayout = layout.box()
    data: bpy_prop_collection = getattr(pg, list_id)

    draw_override_items(box, data, list_id, 'collection.slicer_remove_item')
    
    for item in readonly_data:
        row = box.row(align=True)
        row.label(icon='RNA')
        row.label(text=f"{item.get('param_id', '')}")
        row.label(text=str(item.get('param_value', '')))