from dataclasses import dataclass, asdict
from pathlib import Path
import struct
import os
from typing import Any, Callable
import zlib
import bpy
from bpy.types import Object
import numpy as np

from ..preferences.preferences import SlicerPreferences
from ..props.property_groups import SlicingPaths
from ..ui.gcode_preview import drawer
from ..utils.common import get_bed_size, get_print_stats
from ..infra.filesystem import file_copy
from ..infra import libslic3r_native
from ..infra.blender_bridge import coll_from_selection, get_inherited_slicing_props, show_progress, get_inherited_overrides, selected_top_level_objects, redraw
from ..infra.profile_cache import LocalCache, ConfigWriter
from ..infra.blender_mesh_capture import SlicingGroup
from .. import TYPES_NAME, PACKAGE


@dataclass
class GCodePreviewData:
    gcode_path: str
    transform: np.ndarray
    bed_center: np.ndarray
    bed_size: tuple[float, float, float]
    scene_scale: float
    model_height: float
    config: dict[str, str | list[str]]
    objs: list[str]


@dataclass
class Z_GCode:
    z: float
    type: int
    extruder: int
    color: str
    extra: str
    gcode: str

    @property
    def dict(self) -> dict:
        return asdict(self)


def rgb_to_html(rgb: tuple[float, float, float]) -> str:
    r: int = int(round(rgb[0] * 255))
    g: int = int(round(rgb[1] * 255))
    b: int = int(round(rgb[2] * 255))
    return "#{:02X}{:02X}{:02X}".format(r, g, b)


class SlicerService:
    def __init__(self, profiles_cache: LocalCache):
        self.profiles_cache: LocalCache = profiles_cache
        self.config_with_overrides: ConfigWriter | None = None
        self.z_gcodes: list[Z_GCode] = []

    def _load_config(self, cx, types_name: str, pg) -> ConfigWriter | None:
        cx_props: dict[str, Any] = get_inherited_slicing_props(cx, types_name)
        sliceable = (
            cx_props['printer_config_file'].get('prop')
            and cx_props['filament_config_file'].get('prop')
            and cx_props['print_config_file'].get('prop')
        )
        if not sliceable:
            show_progress(pg, 0, 'Error: missing configuration!')
            return None

        try:
            overrides: dict[str, dict[str, Any]] = get_inherited_overrides(cx, types_name)

            self.config_with_overrides = self.profiles_cache.generate_conf_writer(
                cx_props['printer_config_file'].get('prop'),
                [p['prop'] for k, p in cx_props.items() if k.startswith('filament')],
                cx_props['print_config_file'].get('prop'),
                overrides,
            )

            cfg = self.config_with_overrides.config_dict
            assert isinstance(cfg['num_extruders'], str)
            colors: list[str] = []
            suffixes = ['', '_2', '_3', '_4', '_5']
            for i in range(int(cfg['num_extruders'])):
                suffix = suffixes[i] if i < len(suffixes) else suffixes[-1]
                rgb = getattr(pg, f"filament{suffix}_color")
                colors += [rgb_to_html(rgb)]
            cfg['extruder_colour'] = ';'.join(colors)

        except Exception as e:
            pg.print_stdout = str(e)
            show_progress(pg, 0, 'Error: failed to load configuration')

    def _prepare_z_gcodes(self, p_list):
        assert self.config_with_overrides
        assert self.config_with_overrides.config_dict

        p_map: dict[str, int] = {
            'pause': 1,
            'color_change': 0,
            'custom_gcode': 4
        }

        self.z_gcodes = []
        for p in list(p_list):
            if p.param_type not in p_map:
                continue

            layer_heights: str | list[str] = self.config_with_overrides.config_dict.get('layer_height', 0.2)
            layer_height: float = float(layer_heights) if isinstance(layer_heights, (str, int, float)) else float(layer_heights[0])
            first_layer_heights = self.config_with_overrides.config_dict.get('first_layer_height', layer_height)
            flh_raw = first_layer_heights if isinstance(first_layer_heights, (str, int, float)) else first_layer_heights[0]
            if isinstance(flh_raw, str) and flh_raw.strip().endswith('%'):
                first_layer_height: float = layer_height * float(flh_raw.strip()[:-1]) / 100.0
            else:
                first_layer_height = float(flh_raw)

            if p.param_value_type == 'height':
                z_value = p.param_float
            else:
                layer_num = max(1, int(round(p.param_float)))
                z_value = first_layer_height + (layer_num - 1) * layer_height

            extra = ""
            gcode = ""
            color = ""

            if p.param_type == 'color_change':
                color = rgb_to_html(p.param_color)
                gcode = "M600"
            elif p.param_type == 'pause':
                extra = getattr(p, "param_cmd", "") or ""
                gcode = "M601"
            elif p.param_type == 'custom_gcode':
                cmd = getattr(p, "param_cmd", "") or ""
                extra = cmd
                gcode = cmd

            extruder = getattr(p, "extruder", 1)
            try:
                extruder = int(extruder)
            except (ValueError, TypeError):
                extruder = 1
            if extruder < 1:
                extruder = 1

            self.z_gcodes.append(Z_GCode(
                z=round(z_value, 5),
                type=p_map[p.param_type],
                extruder=extruder,
                color=color,
                extra=extra,
                gcode=gcode
            ))

        self.z_gcodes.sort(key=lambda x: x.z)

    def build_slicing_group_and_transform(self, pg) -> tuple[SlicingGroup, np.ndarray, np.ndarray, tuple[float, float]]:
        assert self.config_with_overrides

        objs: list[Object] = bpy.context.selected_objects
        slicing_objects: SlicingGroup = SlicingGroup(objs, pg=pg)

        bed_size = get_bed_size(str(self.config_with_overrides.get('bed_shape', '')))
        bed_center = np.array([bed_size[0] / 2, bed_size[1] / 2, 0], dtype=np.float64)
        transform = bed_center - slicing_objects.center_xy
        slicing_objects.offset(transform)
        return slicing_objects, transform, bed_center, bed_size

    def make_paths(self, conf: ConfigWriter, mountpoint: str | None, operator_props) -> None:
        assert self.config_with_overrides

        obj_names = [obj.name for obj in selected_top_level_objects()]
        target_dir = (
            Path(mountpoint)
            if mountpoint
            else Path(getattr(operator_props, 'filepath')).parent
        )
        self.paths = SlicingPaths(self.config_with_overrides, obj_names, target_dir)
        self._paths_checksum()

    def _paths_checksum(self):
        assert self.config_with_overrides
        checksum_fast = zlib.crc32(struct.pack(
            ">IIII",
            self.slicing_objects.checksum,
            self.config_with_overrides.checksum,
            self._z_gcodes_checksum,
            self._virtual_extruders_checksum,
        )) & 0xFFFFFFFF
        self.paths.checksum = str(checksum_fast)

    @property
    def _z_gcodes_checksum(self):
        import json, zlib
        data = json.dumps([z.dict for z in self.z_gcodes], sort_keys=True).encode("utf-8")
        return zlib.crc32(data) & 0xFFFFFFFF

    @property
    def _virtual_extruders_checksum(self) -> int:
        import json, zlib
        if not hasattr(self, 'pg') or not self.pg:
            return 0

        if hasattr(self, 'cx') and self.cx:
            from ..infra.blender_bridge import get_inherited_virtual_extruders
            effective_ve = get_inherited_virtual_extruders(self.cx, TYPES_NAME)
            ve_list = [ve['ratios'] for ve in effective_ve]
        else:
            ve_list = [list(v.ratios) for v in getattr(self.pg, 'virtual_extruders', [])]

        data = {
            'physical_colors': [
                list(self.pg.filament_color),
                list(self.pg.filament_2_color),
                list(self.pg.filament_3_color),
                list(self.pg.filament_4_color),
                list(self.pg.filament_5_color),
            ],
            'virtual_extruders': ve_list
        }
        encoded = json.dumps(data, sort_keys=True).encode("utf-8")
        return zlib.crc32(encoded) & 0xFFFFFFFF

    def export_3mf(self, paths: SlicingPaths, *, compress: bool = True):
        from ..infra._3mf import prepare_3mf
        prepare_3mf(
            paths.path_3mf_temp,
            self.slicing_objects,
            self.config_with_overrides,
            self.z_gcodes,
            pg=getattr(self, 'pg', None),
            cx=getattr(self, 'cx', None),
            compress=compress,
        )

    def run_slice(self) -> libslic3r_native.SliceJob:
        ver = libslic3r_native.get_version() or "libslic3r"
        show_progress(self.pg, 15, f"Slicing with libslic3r ({ver})...")
        job = libslic3r_native.SliceJob(
            input_3mf=Path(self.paths.path_3mf_temp),
            output_gcode=Path(self.paths.path_gcode_temp),
            dont_arrange=True,
        )
        job.start()
        return job

    def execute(self, context, operator_props, mode: str, mountpoint: str, target_key: str) -> set[str]:
        drawer.stop()

        cx = coll_from_selection()
        if not cx or not context.scene:
            return {'CANCELLED'}
        self.cx = cx
        self.pg = getattr(cx, TYPES_NAME)
        self.pg.running = True
        self.pg.print_stderr = self.pg.print_stdout = ""
        show_progress(self.pg, 0, "Preparing Configuration...")

        if not bpy.context.preferences:
            self.pg.running = False
            return {'FINISHED'}
        prefs: SlicerPreferences = bpy.context.preferences.addons[PACKAGE].preferences
        self.profiles_cache = prefs.profile_cache

        # Configuration
        self._load_config(cx, TYPES_NAME, self.pg)
        if self.config_with_overrides is None:
            self.pg.running = False
            return {'FINISHED'}

        # Z Gcodes
        self._prepare_z_gcodes(self.pg.pause_list)

        # Geometry
        so, transform, bed_center, bed_size = self.build_slicing_group_and_transform(self.pg)
        if not so.collections and not so.instances:
            self.pg.print_time = ""
            self.pg.print_weight = ""
            self.pg.print_stderr = "No sliceable objects in selection."
            self.pg['metadata'] = {}
            self.pg.running = False
            show_progress(self.pg, 0, "Slicing Failed")
            return {'FINISHED'}

        self.slicing_objects = so
        self.objects = bpy.context.selected_objects

        self.make_paths(self.config_with_overrides, mountpoint, operator_props)

        metadata: GCodePreviewData = GCodePreviewData(
            gcode_path=str(self.paths.path_gcode_temp),
            transform=-transform,
            bed_center=bed_center,
            bed_size=(bed_size[0], bed_size[1], 0),
            scene_scale=context.scene.unit_settings.scale_length,
            model_height=self.slicing_objects.height,
            config=self.config_with_overrides.config_dict,
            objs=[o.name for o in self.objects]
        )

        # Cache hit short-circuit
        if os.path.exists(self.paths.path_gcode_temp) and mode != "export_3mf":
            PostSliceTimer.finalize(self.pg, "", self.objects, mode, target_key, self.paths, metadata)
            return {'FINISHED'}

        # Export 3MF (skip DEFLATE compression for temporary slicing input)
        show_progress(self.pg, 10, progress_text="Exporting 3MF...")
        self.export_3mf(self.paths, compress=(mode == "export_3mf"))

        if mode == "export_3mf":
            target_file = (
                Path(getattr(operator_props, 'filepath'))
                if (operator_props and getattr(operator_props, 'filepath', '') and not mountpoint)
                else self.paths.gcode_dir / f"{self.paths.name}.3mf"
            )
            if not target_file.suffix:
                target_file = target_file.with_suffix(".3mf")
            file_copy(self.paths.path_3mf_temp, target_file)
            self.paths.path_3mf_temp.unlink(missing_ok=True)
            show_progress(self.pg, 100, f"3MF exported to {target_file}")
            self.pg.running = False
            return {'FINISHED'}

        if not libslic3r_native.is_available():
            self.paths.path_3mf_temp.unlink(missing_ok=True)
            self.pg.print_time = ""
            self.pg.print_weight = ""
            self.pg.print_stderr = (
                "Bundled libslic3r library not found. "
                "Build it with scripts/build_libslic3r.sh or set UNEXPECTEDSLICER_LIBSLIC3R_PATH."
            )
            self.pg['metadata'] = {}
            self.pg.running = False
            show_progress(self.pg, 0, "Slicing Failed")
            return {'FINISHED'}

        # Slice with bundled libslic3r and register timer to poll progress
        job = self.run_slice()
        bpy.app.timers.register(
            lambda: PostSliceTimer.poll_and_finish(
                self.pg,
                job,
                self.objects,
                mode,
                target_key,
                self.paths,
                metadata,
            ),
            first_interval=0.1,
        )
        return {'FINISHED'}


class PostSliceTimer:
    @staticmethod
    def poll_and_finish(
        pg,
        job: libslic3r_native.SliceJob,
        objects: list[bpy.types.Object],
        mode: str,
        target_key: str,
        paths: SlicingPaths,
        metadata: GCodePreviewData,
    ):
        progress_updates, stdout, stderr, done, error, cancelled = job.poll()
        updated = False
        if progress_updates:
            pct, msg = progress_updates[-1]
            # Map libslic3r's 0..100 into 15..98 so export/finalize feels continuous
            mapped_pct = max(15, min(98, 15 + int(pct * 0.83)))
            show_progress(pg, mapped_pct, msg or "Slicing with libslic3r...")
            updated = True
        if stdout:
            pg.print_stdout += stdout
            updated = True
        if stderr:
            pg.print_stderr += (("\n" if pg.print_stderr else "") + stderr.rstrip("\n"))
            updated = True
        if updated:
            redraw()
        if not done:
            return 0.1
        if error:
            pg.print_stderr = error if not pg.print_stderr else f"{pg.print_stderr}\n{error}"
        if cancelled:
            pg.print_time = ""
            pg.print_weight = ""
            pg['metadata'] = {}
            pg.running = False
            show_progress(pg, 0, "Slicing Cancelled")
            return None
        return PostSliceTimer.finalize(pg, pg.print_stderr, objects, mode, target_key, paths, metadata)

    @staticmethod
    def finalize(
        pg,
        stderr: str,
        objects: list[bpy.types.Object],
        mode: str,
        target_key: str,
        paths: SlicingPaths,
        metadata: GCodePreviewData,
    ):
        paths.path_3mf_temp.unlink(missing_ok=True)

        if not os.path.exists(paths.path_gcode_temp):
            pg.print_time = ""
            pg.print_weight = ""
            reason = f"No G-code output was produced ({paths.path_gcode_temp})."
            pg.print_stderr = f"{reason}\n{stderr}" if stderr else reason
            pg['metadata'] = {}
            pg.running = False
            show_progress(pg, 0, "Slicing Failed")
            return None

        # Copy gcode to final location and update UI/state
        file_copy(paths.path_gcode_temp, paths.path_gcode)
        time_str, weight = get_print_stats(paths.path_gcode_temp)
        pg.print_gcode = str(paths.path_gcode)
        pg.print_time = time_str
        pg.print_weight = weight
        pg.print_stderr = ""
        pg['metadata'] = metadata.__dict__
        show_progress(pg, 100, f"Slicing completed to {paths.path_gcode}")
        pg.running = False

        # Internal G-code preview
        if os.path.exists(paths.path_gcode_temp) and mode == "slice_and_preview":
            drawer.draw(metadata.__dict__, objects)

        # Optional: auto start print
        if mode == 'slice' and target_key:
            from ..services.physical_printers import printers_querier
            lf: Callable[[], None] = lambda: printers_querier._printers[target_key].backend.start_print(paths.path_gcode_temp, paths.path_gcode.name)
            printers_querier.run_command(target_key, lf)

        return None  # stop timer
