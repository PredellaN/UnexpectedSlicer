from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..preferences.preferences import SlicerPreferences
    from pathlib import Path
    from bpy.stub_internal.rna_enums import OperatorReturnItems


import bpy
from bpy_extras.io_utils import ImportHelper, ExportHelper

from ..registry import register_class

from ..infra.json import dict_from_json, dump_dict_to_json
from .. import PACKAGE

def select_confs_from_json(path: Path):
    prefs: SlicerPreferences = bpy.context.preferences.addons[PACKAGE].preferences # type: ignore

    imported_prefs = dict_from_json(path)

    if 'configs' in imported_prefs and imported_prefs['configs'] is not None:
        prefs.update_config_bundle_manifest()
        prefs.import_configs(imported_prefs['configs'])

    if 'printers' in imported_prefs and imported_prefs['printers'] is not None:
        prefs.import_physical_printers(imported_prefs['printers'])

    if 'filament_vendors' in imported_prefs and imported_prefs['filament_vendors'] is not None:
        prefs.import_filament_vendors(imported_prefs['filament_vendors'])

@register_class
class ImportConfigOperator(bpy.types.Operator, ImportHelper): # type: ignore
    bl_idname = f"preferences.import_slicer_configs"
    bl_label = "Import Configuration"

    filename_ext = ".json"

    def execute(self, context)-> set['OperatorReturnItems']:
        
        path = getattr(self.properties, "filepath")
        
        try:
            select_confs_from_json(path)
        except Exception as e:
            self.report({'ERROR'}, f"Failed to load configurations: {str(e)}")
            return {'CANCELLED'}
            
        return {'FINISHED'}

@register_class
class ExportConfigOperator(bpy.types.Operator, ExportHelper): # type: ignore
    bl_idname = f"preferences.export_slicer_configs"
    bl_label = "Export Configuration"

    filename_ext = ".json"

    def execute(self, context)-> set['OperatorReturnItems']:
        prefs: SlicerPreferences = bpy.context.preferences.addons[PACKAGE].preferences # type: ignore
        prefs = {
            'configs': [p.conf_id for p in prefs.prusaslicer_bundle_list if (p.conf_cat == 'printer') and p.conf_enabled],
            'printers': [{
                    'name': p.name,
                    'prefix': p.prefix,
                    'host_type': p.host_type,
                    'ip': p.ip,
                    'port': p.port,
                    'username': p.username,
                    'password': p.password,
                } for p in prefs.physical_printers],
            'filament_vendors': [f for f in prefs.enabled_vendors]
        }
        
        dump_dict_to_json(prefs, getattr(self.properties,"filepath"))
        return {'FINISHED'}