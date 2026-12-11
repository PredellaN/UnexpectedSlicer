
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bpy.stub_internal.rna_enums import OperatorReturnItems
from bpy.types import Context, bpy_struct, Operator
from bpy.props import StringProperty, IntProperty

class BaseOperator(Operator):
    bl_idname = f"none.generic_operator"
    bl_label = ""

    def execute(self, context: Context)-> set['OperatorReturnItems']:
        return {'FINISHED'}

    def get_pg(self, context: Context) -> bpy_struct | None:
        pass

    def trigger(self, context: Context) -> None:
        pass

class ParamAddOperator(BaseOperator):
    bl_idname = f"none.generic_add_operator"
    bl_label = "Add Parameter"

    list_id: StringProperty()

    def execute(self, context: Context)-> set['OperatorReturnItems']:
        prop_group = self.get_pg(context)
        if not prop_group:
            return {'CANCELLED'}

        items = getattr(prop_group, f'{self.list_id}')
        items.add()
        self.trigger(context)
        return {'FINISHED'}
class ParamRemoveOperator(BaseOperator):
    bl_idname = f"none.generic_remove_operator"
    bl_label = "Remove Parameter"

    item_idx: IntProperty()
    list_id: StringProperty()

    def execute(self, context: Context) -> set['OperatorReturnItems']: 
        prop_group = self.get_pg(context)
        if not prop_group:
            return {'CANCELLED'}

        items = getattr(prop_group, f'{self.list_id}')
        if not (0 <= self.item_idx < len(items)):
            return {'CANCELLED'}
        items.remove(self.item_idx)
        if len(items) > 0 and hasattr(items[-1], 'param_id') and items[-1].param_id != "":
            items.add()
        self.trigger(context)
        return {'FINISHED'}

class ParamTransferOperator(BaseOperator):
    bl_idname = f"none.generic_transfer_operator"
    bl_label = ""

    target_key: StringProperty()
    target_list: StringProperty()
    tooltip: StringProperty()

    @classmethod
    def description(cls, context, properties):
        return properties.tooltip or "Transfer Parameter"

    def execute(self, context: Context) -> set['OperatorReturnItems']:
        prop_group = self.get_pg(context)
        if not prop_group:
            return {'CANCELLED'}

        target_list = getattr(prop_group, f'{self.target_list}')
        item = target_list.add()
        item.param_id = self.target_key
        self.trigger(context)
        return {'FINISHED'}

class ResetSearchTerm():
    def trigger(self, context: Context):
        pg = getattr(self, 'get_pg')(context)
        if pg and hasattr(pg, 'search_term'):
            pg.search_term = ""