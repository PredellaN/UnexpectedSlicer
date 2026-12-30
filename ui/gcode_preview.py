from __future__ import annotations

from typing import TYPE_CHECKING, Any

import bpy
import numpy as np
import gpu
import blf
from gpu.types import GPUVertFormat, GPUVertBuf, GPUIndexBuf, GPUBatch
from gpu_extras.batch import batch_for_shader

from ..infra.blender_bridge import get_all_children
from ..infra.gcode import labels
from .. import TYPES_NAME

if TYPE_CHECKING:
    from gpu.types import GPUShader, GPUBatch
    from bpy.types import Object
    from numpy.typing import NDArray


# -----------------------------------------------------------------------------
# Constants
# -----------------------------------------------------------------------------

color_map = np.array(
    [
        [1.000, 0.902, 0.302, 1.000],  # Perimeter
        [1.000, 0.490, 0.220, 1.000],  # External perimeter
        [0.122, 0.122, 1.000, 1.000],  # Overhang perimeter
        [0.690, 0.188, 0.161, 1.000],  # Internal infill
        [0.588, 0.329, 0.800, 1.000],  # Solid infill
        [0.941, 0.251, 0.251, 1.000],  # Top solid infill
        [0.302, 0.502, 0.729, 1.000],  # Bridge infill
        [0.000, 0.529, 0.431, 1.000],  # Skirt/Brim
        [0.369, 0.820, 0.580, 1.000],  # Custom
        [0.000, 1.000, 0.000, 1.000],  # Support material
        [0.000, 0.500, 0.000, 1.000],  # Support material interface
        [1.000, 1.000, 1.000, 1.000],  # Gap fill
        [1.000, 0.549, 0.384, 1.000],  # Ironing
    ],
    dtype=np.float32,
)

prop_to_id = {
    "gcode_perimeter": "Perimeter",
    "gcode_external_perimeter": "External perimeter",
    "gcode_overhang_perimeter": "Overhang perimeter",
    "gcode_internal_infill": "Internal infill",
    "gcode_solid_infill": "Solid infill",
    "gcode_top_solid_infill": "Top solid infill",
    "gcode_bridge_infill": "Bridge infill",
    "gcode_skirt_brim": "Skirt/Brim",
    "gcode_custom": "Custom",
    "gcode_support_material": "Support material",
    "gcode_support_material_interface": "Support material interface",
    "gcode_gap_fill": "Gap fill",
    "gcode_ironing": "Ironing",
}

PROP_TO_FT_IDX = {prop: labels.index(name) for prop, name in prop_to_id.items()}

range_colors = np.vstack(
    (
        np.array((0.04, 0.17, 0.48, 1.0), dtype=np.float32),
        np.array((0.07, 0.35, 0.52, 1.0), dtype=np.float32),
        np.array((0.11, 0.53, 0.57, 1.0), dtype=np.float32),
        np.array((0.02, 0.84, 0.06, 1.0), dtype=np.float32),
        np.array((0.67, 0.95, 0.00, 1.0), dtype=np.float32),
        np.array((0.99, 0.98, 0.01, 1.0), dtype=np.float32),
        np.array((0.96, 0.81, 0.04, 1.0), dtype=np.float32),
        np.array((0.89, 0.53, 0.13, 1.0), dtype=np.float32),
        np.array((0.82, 0.41, 0.19, 1.0), dtype=np.float32),
        np.array((0.76, 0.32, 0.24, 1.0), dtype=np.float32),
        np.array((0.58, 0.15, 0.09, 1.0), dtype=np.float32),
    )
).astype(np.float32, copy=False)

legend_title_mapping = {
    "feature_type": "Feature Type",
    "extruder": "Extruder",
    "height": "Height (mm)",
    "width": "Width (mm)",
    "speed": "Speed (mm/s)",
    "volumetric_flow": "Volumetric flow (mm³/s)",
    "layer_time": "Layer time (s)",
    "fan_speed": "Fan speed (%)",
    "temperature": "Temperature (C)",
}

DEFAULT_EXTRUDER_COLORS = np.array(
    [
        [1.000, 0.502, 0.000, 1.000],  # E1 orange
        [0.102, 0.800, 0.859, 1.000],  # E2 cyan
        [0.988, 1.000, 0.133, 1.000],  # E3 yellow
        [1.000, 1.000, 1.000, 1.000],  # E4 white
        [0.216, 0.984, 0.129, 1.000],  # E5 green
        [0.859, 0.318, 0.510, 1.000],  # E6 pink
        [0.588, 0.329, 0.800, 1.000],  # E7 purple
        [1.000, 0.310, 0.310, 1.000],  # E8 red
    ],
    dtype=np.float32,
)


def _hex_to_rgba(hex_color: str) -> tuple[float, float, float, float] | None:
    s = hex_color.strip().lstrip("#")
    if len(s) != 6:
        return None
    try:
        r = int(s[0:2], 16) / 255.0
        g = int(s[2:4], 16) / 255.0
        b = int(s[4:6], 16) / 255.0
        return (r, g, b, 1.0)
    except ValueError:
        return None


# -----------------------------------------------------------------------------
# Workspace settings (cached identifiers)
# -----------------------------------------------------------------------------

_WS_PROP_IDS: list[str] | None = None


def workspace_settings() -> dict[str, Any]:
    global _WS_PROP_IDS
    workspace = bpy.context.workspace
    ws_pg = getattr(workspace, TYPES_NAME)

    if _WS_PROP_IDS is None:
        _WS_PROP_IDS = [
            p.identifier
            for p in ws_pg.bl_rna.properties
            if p.identifier not in ("rna_type", "name")
        ]

    return {p: getattr(ws_pg, p) for p in _WS_PROP_IDS}


# -----------------------------------------------------------------------------
# Segment cache: precompute everything possible
# -----------------------------------------------------------------------------

class SegmentTrisCache:
    _transform: NDArray[np.float32]
    _scale: float

    _tris_points: NDArray[np.float32]        # (S*8, 3)
    _tris_by_seg: NDArray[np.int32]          # (S, 8, 3)
    _brightness: NDArray[np.float32]         # (S*8, 4)

    _colors_by_view: dict[str, NDArray[np.float32]]  # view -> (S*8,4)
    _legend_by_view: dict[str, dict]                   # view -> legend dict

    _ext_indices: NDArray[np.intp]
    _extrusion_mask: NDArray[np.bool]       # (S,)
    _feature_masks: list[NDArray[np.bool]]  # per feature type index, (S,)
    _ft: NDArray[np.int32]                    # (S,)
    _width: NDArray[np.float32]               # (S,)
    _height: NDArray[np.float32]              # (S,)
    _speed: NDArray[np.float32]               # (S,)
    _volumetric_flow: NDArray[np.float32]     # (S,)
    _temperature: NDArray[np.float32]         # (S,)
    _fan_speed: NDArray[np.float32]           # (S,)
    _z: NDArray[np.float32]                  # sorted ascending z array (len = S)
    _unique_z: NDArray[np.float32]           # sorted unique layer Z heights
    _seg_start_pos: NDArray[np.float32]      # (S, 3) world-space segment start points
    _seg_end_pos: NDArray[np.float32]        # (S, 3) world-space segment end points
    _seg_line_idx: NDArray[np.int32]         # (S,) 0-based line index into _gcode_lines
    _gcode_lines: list[str]

    _seam_pos: NDArray[np.float32]           # (M, 3) world-space seam positions, sorted by (z, line_idx)
    _seam_z: NDArray[np.float32]             # (M,)
    _seam_line_idx: NDArray[np.int32]        # (M,)
    _retraction_pos: NDArray[np.float32]     # (R, 3) world-space retraction positions, sorted by (z, line_idx)
    _retraction_z: NDArray[np.float32]       # (R,)
    _retraction_line_idx: NDArray[np.int32]  # (R,)

    S: int

    def __init__(self, path: str, transform: NDArray[np.float32], scale: float = 0.001):
        self.path = path
        self._transform = transform.astype(np.float32, copy=False)
        self._scale = float(scale)

        self._parse_gcode()
        raw_s = int(self._mesh_data.seg_count)

        # Keep only extruded segments, sorted by Z so layer slicing uses GPU draw_range().
        ext_indices = np.flatnonzero(self._mesh_data.extrusion[:raw_s] > 0)
        ext_z = self._mesh_data.pos[ext_indices, 2].astype(np.float32, copy=False)
        order = np.argsort(ext_z, kind="stable")
        self._ext_indices = ext_indices[order]
        self.S = int(len(self._ext_indices))

        # immutable per-seg fields cached (extruded segments only, Z-sorted)
        self._ft = self._mesh_data.feature_type[self._ext_indices].astype(np.int32, copy=False)
        self._extrusion_mask = np.ones((self.S,), dtype=bool)
        self._z = ext_z[order]
        self._unique_z = np.unique(self._z)
        self._seg_line_idx = self._mesh_data.line_no[self._ext_indices]
        self._gcode_lines = self._mesh_data.gcode_lines

        # precompute feature masks (size based on max ft present)
        max_ft = int(np.max(self._ft)) if self.S else 0
        self._feature_masks = [(self._ft == i) for i in range(max_ft + 1)]

        # geometry once
        self._tris_points = self.__tris_points

        # per-segment triangle indices once
        base_tris: NDArray[np.int32] = np.array(
            [
                [0, 4, 1],
                [1, 4, 5],
                [1, 5, 2],
                [3, 7, 0],
                [2, 5, 6],
                [2, 6, 3],
                [3, 6, 7],
                [7, 4, 0],
            ],
            dtype=np.int32,
        )  # (8,3)
        seg_offsets: NDArray[np.int32] = (np.arange(self.S, dtype=np.int32) * 8)[:, None, None]  # (S,1,1)
        self._tris_by_seg = base_tris[None, :, :] + seg_offsets  # (S,8,3)

        # brightness mask once (S*8,4)
        self._brightness = self.__color_brightness_mask.astype(np.float32, copy=False)

        # colors & legends for all views once
        self._precompute_colors()

        # seam & retraction markers (world-space, sorted by (z, line_no))
        self._precompute_markers(raw_s)

    def _sort_markers(
        self,
        raw_pos: NDArray[np.float32],
        raw_line: NDArray[np.int32],
    ) -> tuple[NDArray[np.float32], NDArray[np.float32], NDArray[np.int32]]:
        if len(raw_pos) == 0:
            return (
                np.zeros((0, 3), dtype=np.float32),
                np.zeros((0,), dtype=np.float32),
                np.zeros((0,), dtype=np.int32),
            )
        z = raw_pos[:, 2].astype(np.float32, copy=False)
        order = np.lexsort((raw_line, z))
        pos_world = ((raw_pos[order] + self._transform) * self._scale).astype(np.float32, copy=False)
        return (
            pos_world,
            z[order].astype(np.float32, copy=False),
            raw_line[order].astype(np.int32, copy=False),
        )

    def _precompute_markers(self, raw_s: int) -> None:
        # Seams: start of each continuous external perimeter extrusion move sequence,
        # ignoring non-XY commands like `G1 F2800`, retractions, unretractions, and Z-only moves.
        if raw_s > 0:
            ext_perim_idx = labels.index("External perimeter")
            raw_ext = self._mesh_data.extrusion[:raw_s] > 1e-6
            start_ids_all = self._mesh_data.pt_id_of_seg[:raw_s, 0]
            end_ids_all = self._mesh_data.pt_id_of_seg[:raw_s, 1]
            p_start_all = self._mesh_data.pos[start_ids_all]
            p_end_all = self._mesh_data.pos[end_ids_all]
            dxy_sq = (
                (p_end_all[:, 0] - p_start_all[:, 0]) ** 2
                + (p_end_all[:, 1] - p_start_all[:, 1]) ** 2
            )
            ext_move_indices = np.flatnonzero(raw_ext & (dxy_sq > 1e-8))

            if len(ext_move_indices) > 0:
                m_start = p_start_all[ext_move_indices]
                m_end = p_end_all[ext_move_indices]
                m_ft = self._mesh_data.feature_type[ext_move_indices]
                is_ext_perim = m_ft == ext_perim_idx

                is_seam = is_ext_perim.copy()
                if len(ext_move_indices) > 1:
                    prev_ext_perim = is_ext_perim[:-1]
                    z_changed = np.abs(m_end[1:, 2] - m_end[:-1, 2]) > 1e-4
                    jump_sq = (
                        (m_start[1:, 0] - m_end[:-1, 0]) ** 2
                        + (m_start[1:, 1] - m_end[:-1, 1]) ** 2
                    )
                    discontinuous = z_changed | (jump_sq > (0.05 ** 2))
                    is_seam[1:] &= (~prev_ext_perim) | discontinuous

                seam_seg_indices = ext_move_indices[is_seam]
                seam_raw_pos = p_start_all[seam_seg_indices].astype(np.float32, copy=False)
                seam_raw_line = self._mesh_data.line_no[seam_seg_indices].astype(np.int32, copy=False)
            else:
                seam_raw_pos = np.zeros((0, 3), dtype=np.float32)
                seam_raw_line = np.zeros((0,), dtype=np.int32)
        else:
            seam_raw_pos = np.zeros((0, 3), dtype=np.float32)
            seam_raw_line = np.zeros((0,), dtype=np.int32)

        self._seam_pos, self._seam_z, self._seam_line_idx = self._sort_markers(
            seam_raw_pos, seam_raw_line
        )
        self._retraction_pos, self._retraction_z, self._retraction_line_idx = self._sort_markers(
            self._mesh_data.retraction_pos.astype(np.float32, copy=False),
            self._mesh_data.retraction_line_no.astype(np.int32, copy=False),
        )

    def _parse_gcode(self) -> None:
        from ..infra.gcode import parse_gcode
        self._mesh_data = parse_gcode(self.path)

    # -----------------------------
    # Public data used by renderer
    # -----------------------------

    @property
    def points_pos(self) -> NDArray[np.float32]:
        return self._tris_points

    @property
    def layer_count(self) -> int:
        return int(len(self._unique_z))

    def layer_z(self, layer_num: int) -> float:
        if len(self._unique_z) == 0:
            return 0.0
        idx = max(0, min(len(self._unique_z) - 1, int(layer_num) - 1))
        return float(self._unique_z[idx])

    def colors_for_view(self, view: str) -> NDArray[np.float32]:
        return self._colors_by_view.get(view, self._brightness)

    def legend_for_view(self, view: str) -> dict:
        return self._legend_by_view.get(view, {})

    def tris_idx_for_seg_mask(self, seg_mask: "NDArray[np.bool_]") -> NDArray[np.int32]:
        if self.S == 0:
            return np.zeros((0, 3), dtype=np.int32)
        return self._tris_by_seg[seg_mask].reshape(-1, 3).astype(np.int32, copy=False)

    # -----------------------------
    # Masks computed cheaply per update
    # -----------------------------

    def display_mask_from_settings(self, settings: dict[str, Any]) -> "NDArray[np.bool_]":
        if self.S == 0:
            return np.zeros((0,), dtype=bool)
        mask = np.zeros((self.S,), dtype=bool)
        # OR together selected feature masks
        for prop, ft_idx in PROP_TO_FT_IDX.items():
            if settings.get(prop, False):
                if 0 <= ft_idx < len(self._feature_masks):
                    mask |= self._feature_masks[ft_idx]
                else:
                    # if ft_idx beyond current max_ft, it's never present anyway
                    pass
        return mask

    def height_mask_from_settings(self, settings: dict[str, Any]) -> NDArray[np.bool]:
        min_z: float = float(settings.get("gcode_preview_min_z", 0.))
        max_z: float = float(settings.get("gcode_preview_max_z", 1000.))
        z = self._z
        return (z > min_z) & (z < max_z)

    # -----------------------------
    # Precomputed internals
    # -----------------------------

    @property
    def __color_brightness_mask(self) -> NDArray[np.float32]:
        # per-segment 8-vertex brightness pattern
        arr1: NDArray[np.float32] = np.array([1.00, 0.75, 0.50, 0.75, 1.00, 0.75, 0.50, 0.75], dtype=np.float32)
        rgba: NDArray[np.float32] = np.array([1, 1, 1, 0], dtype=np.float32)
        result: NDArray[np.float32] = arr1[:, None] * rgba
        result[:, 3] = 1.0
        return np.tile(result, (int(self.S), 1))

    @staticmethod
    def interp(attr: NDArray[np.float32], colors: NDArray[np.float32]) -> NDArray[np.float32]:
        a: NDArray[np.float32] = np.clip(attr, 0.0, 1.0)
        x: NDArray[np.float32] = a * (len(colors) - 1)
        idx: NDArray[np.int32] = np.floor(x).astype(np.int32)
        idx = np.minimum(idx, len(colors) - 2)
        frac: NDArray[np.float32] = (x - idx)[..., None].astype(np.float32, copy=False)
        c0: NDArray[np.float32] = colors[idx]
        c1: NDArray[np.float32] = colors[idx + 1]
        return ((1.0 - frac) * c0 + frac * c1).astype(np.float32, copy=False)

    @staticmethod
    def generate_legend(colors: NDArray[np.float32], lo: float | None = None, hi: float | None = None) -> dict:
        n = len(colors)
        if n == 0:
            return {}
        if n == 1:
            key = lo if lo is not None else 0.0
            return {key: colors[0]}

        if lo is None or hi is None:
            keys = [i / (n - 1) for i in range(n)]
        else:
            step = (hi - lo) / (n - 1)
            keys = [lo + step * i for i in range(n)]

        # preserve ordering but avoid duplicate keys
        out: dict = {}
        for k, c in zip(keys, colors):
            if k not in out:
                out[k] = c
        return out

    def _expand_seg_rgba_to_verts(self, seg_rgba: NDArray[np.float32]) -> NDArray[np.float32]:
        # seg_rgba: (S,4) -> (S*8,4), multiplied by brightness
        out = np.empty((self.S * 8, 4), dtype=np.float32)
        out.reshape(self.S, 8, 4)[:] = seg_rgba[:, None, :].astype(np.float32, copy=False)
        np.multiply(out, self._brightness, out=out)
        return out

    def _precompute_colors(self) -> None:
        self._colors_by_view = {}
        self._legend_by_view = {}

        all_views = (
            "feature_type",
            "extruder",
            "height",
            "width",
            "speed",
            "volumetric_flow",
            "layer_time",
            "temperature",
            "fan_speed",
        )
        if self.S == 0:
            for v in all_views:
                self._colors_by_view[v] = np.zeros((0, 4), dtype=np.float32)
                self._legend_by_view[v] = {}
            empty_f32 = np.zeros((0,), dtype=np.float32)
            self._width = empty_f32
            self._height = empty_f32
            self._speed = empty_f32
            self._volumetric_flow = empty_f32
            self._temperature = empty_f32
            self._fan_speed = empty_f32
            return

        ft = self._ft

        # feature_type
        seg_rgba = color_map[ft].astype(np.float32, copy=False)
        self._colors_by_view["feature_type"] = self._expand_seg_rgba_to_verts(seg_rgba)
        self._legend_by_view["feature_type"] = {
            l: color_map[::-1][i] for i, l in enumerate(labels[::-1])
        }

        # extruder color
        ext_ids = self._mesh_data.extruder[self._ext_indices].astype(np.int32, copy=False)
        max_ext = max(int(np.max(ext_ids)), len(self._mesh_data.extruder_colors) - 1, 0)
        palette = np.empty((max_ext + 1, 4), dtype=np.float32)
        for idx in range(max_ext + 1):
            parsed = (
                _hex_to_rgba(self._mesh_data.extruder_colors[idx])
                if idx < len(self._mesh_data.extruder_colors)
                else None
            )
            if parsed is not None:
                palette[idx] = parsed
            else:
                palette[idx] = DEFAULT_EXTRUDER_COLORS[idx % len(DEFAULT_EXTRUDER_COLORS)]
        ext_rgba = palette[ext_ids].astype(np.float32, copy=False)
        self._colors_by_view["extruder"] = self._expand_seg_rgba_to_verts(ext_rgba)
        present_ext = np.unique(ext_ids)
        self._legend_by_view["extruder"] = {
            f"Extruder {int(eid) + 1}": palette[int(eid)]
            for eid in present_ext[::-1]
        }

        # derived numeric attributes
        speed = self._mesh_data.speed[self._ext_indices].astype(np.float32, copy=False)
        width = self._mesh_data.width[self._ext_indices].astype(np.float32, copy=False)
        height = self._mesh_data.height[self._ext_indices].astype(np.float32, copy=False)
        volumetric_flow = (width * height * speed).astype(np.float32, copy=False)
        temperature = self._mesh_data.temperature[self._ext_indices].astype(np.float32, copy=False)
        fan_speed = self._mesh_data.fan_speed[self._ext_indices].astype(np.float32, copy=False)

        self._width = width
        self._height = height
        self._speed = speed
        self._volumetric_flow = volumetric_flow
        self._temperature = temperature
        self._fan_speed = fan_speed

        pt_ids = self._mesh_data.pt_id_of_seg[self._ext_indices]
        seg_len = np.linalg.norm(
            self._mesh_data.pos[pt_ids[:, 1]] - self._mesh_data.pos[pt_ids[:, 0]],
            axis=1,
        ).astype(np.float32, copy=False)
        seg_time = np.zeros_like(seg_len, dtype=np.float32)
        moving = speed > 1e-6
        seg_time[moving] = seg_len[moving] / speed[moving]
        layer_ids = np.searchsorted(self._unique_z, self._z, side="left")
        time_per_layer = np.bincount(layer_ids, weights=seg_time, minlength=len(self._unique_z)).astype(np.float32)
        layer_time = time_per_layer[layer_ids]

        numeric_attrs: dict[str, NDArray[np.float32]] = {
            "height": height,
            "width": width,
            "speed": speed,
            "volumetric_flow": volumetric_flow,
            "layer_time": layer_time,
            "temperature": temperature,
            "fan_speed": fan_speed,
        }

        # numeric views (extruded segments only, Z-sorted)
        valid = (ft != 11)  # exclude gap fill from min/max
        for view, attr in numeric_attrs.items():
            max_attr = float(np.max(attr[valid])) if np.any(valid) else float(np.max(attr))
            if view == "fan_speed":
                min_attr = 0.0
            else:
                min_attr = float(np.min(attr[valid])) if np.any(valid) else float(np.min(attr))

            rng = max_attr - min_attr
            if rng == 0.0:
                mapped = np.zeros_like(attr, dtype=np.float32)
            else:
                mapped = ((attr - min_attr) / rng).astype(np.float32, copy=False)

            seg_rgba = self.interp(mapped, range_colors).astype(np.float32, copy=False)
            self._colors_by_view[view] = self._expand_seg_rgba_to_verts(seg_rgba)
            self._legend_by_view[view] = self.generate_legend(range_colors, min_attr, max_attr)

    @property
    def __tris_points(self) -> NDArray[np.float32]:
        pt_ids = self._mesh_data.pt_id_of_seg[self._ext_indices]
        if len(pt_ids) == 0:
            self._seg_start_pos = np.zeros((0, 3), dtype=np.float32)
            self._seg_end_pos = np.zeros((0, 3), dtype=np.float32)
            return np.zeros((0, 3), dtype=np.float32)

        # Compute the segment vectors and directions
        p1 = self._mesh_data.pos[pt_ids[:, 0]].astype(np.float32, copy=False) + self._transform
        p2 = self._mesh_data.pos[pt_ids[:, 1]].astype(np.float32, copy=False) + self._transform
        self._seg_start_pos = (p1 * self._scale).astype(np.float32, copy=False)
        self._seg_end_pos = (p2 * self._scale).astype(np.float32, copy=False)
        width = self._mesh_data.width[pt_ids[:, 0]].astype(np.float32, copy=False)
        height = self._mesh_data.height[pt_ids[:, 0]].astype(np.float32, copy=False)

        directions = (p2 - p1).astype(np.float32, copy=False)
        direction_lengths = np.linalg.norm(directions, axis=1).astype(np.float32, copy=False)

        # Avoid NaNs for zero-length segments
        safe = direction_lengths > 1e-12
        direction_unit = np.zeros_like(directions, dtype=np.float32)
        direction_unit[safe] = directions[safe] / direction_lengths[safe, None]

        perpendicular: NDArray[np.float32] = np.column_stack(
            [-direction_unit[:, 1], direction_unit[:, 0], np.zeros(len(direction_unit), dtype=np.float32)]
        ).astype(np.float32, copy=False)

        z_vec: NDArray[np.float32] = np.array([0, 0, 1], dtype=np.float32)

        off1 = z_vec * (height[:, None] * 0.5)
        off2 = -perpendicular * (width[:, None] * 0.5)
        off3 = -z_vec * (height[:, None] * 0.5)
        off4 = perpendicular * (width[:, None] * 0.5)

        p1_block = np.stack((p1 + off1, p1 + off2, p1 + off3, p1 + off4), axis=1) * self._scale
        p2_block = np.stack((p2 + off1, p2 + off2, p2 + off3, p2 + off4), axis=1) * self._scale

        points = np.concatenate((p1_block, p2_block), axis=1).reshape(-1, 3)
        return points.astype(np.float32, copy=False)

class GcodeDraw:
    if not bpy.app.background: shader: GPUShader = gpu.shader.from_builtin("SMOOTH_COLOR")

    # batches: [gcode_batch, plate_batch]
    batch: list[GPUBatch | None] = []
    enabled: bool = False

    hidden_objects: list[Object] = []
    _prev_display_types: dict[Object, str] = {}

    _draw_handler = None
    _legend_draw_handler = None

    gcode: SegmentTrisCache | None = None
    _preview_data: dict | None = None

    # cached state to avoid rebuilding when unchanged
    _last_key: tuple | None = None
    _last_toggles: tuple | None = None
    _last_view: str | None = None
    _last_seg_mask: NDArray[np.bool] | None = None

    # persistent GPU buffers for gcode geometry
    _pos_vbo: GPUVertBuf | None = None
    _color_vbos: dict[str, GPUVertBuf] = {}
    _gcode_ibo: GPUIndexBuf | None = None
    _gcode_batch: GPUBatch | None = None
    _active_z: NDArray[np.float32] | None = None
    _active_start_pos: NDArray[np.float32] | None = None
    _active_end_pos: NDArray[np.float32] | None = None
    _active_line_idx: NDArray[np.int32] | None = None
    _active_seg_idx: NDArray[np.intp] | None = None
    _current_line_idx: int | None = None
    _current_seg_idx: int | None = None
    _gcode_elem_start: int = 0
    _gcode_elem_count: int = 0

    # cached marker batches (low-poly spheres)
    _seam_batch: GPUBatch | None = None
    _retraction_batch: GPUBatch | None = None
    _seam_elem_count: int = 0
    _retraction_elem_count: int = 0
    _show_seam: bool = False
    _show_retraction: bool = False
    _marker_verts_per_sphere: int = 60

    # cached nozzle overlay
    _nozzle_batch: GPUBatch | None = None
    _nozzle_scale: float | None = None
    _nozzle_pos: tuple[float, float, float] | None = None

    # cached plate batch and its key
    _plate_batch: GPUBatch | None = None
    _plate_key: tuple | None = None

    @staticmethod
    def _make_icosahedron_template(radius: float) -> tuple[NDArray[np.float32], NDArray[np.float32]]:
        t = (1.0 + np.sqrt(5.0)) * 0.5
        verts = np.array(
            [
                [-1, t, 0], [1, t, 0], [-1, -t, 0], [1, -t, 0],
                [0, -1, t], [0, 1, t], [0, -1, -t], [0, 1, -t],
                [t, 0, -1], [t, 0, 1], [-t, 0, -1], [-t, 0, 1],
            ],
            dtype=np.float32,
        )
        verts /= np.linalg.norm(verts[0])
        verts *= radius
        faces = np.array(
            [
                [0, 11, 5], [0, 5, 1], [0, 1, 7], [0, 7, 10], [0, 10, 11],
                [1, 5, 9], [5, 11, 4], [11, 10, 2], [10, 7, 6], [7, 1, 8],
                [3, 9, 4], [3, 4, 2], [3, 2, 6], [3, 6, 8], [3, 8, 9],
                [4, 9, 5], [2, 4, 11], [6, 2, 10], [8, 6, 7], [9, 8, 1],
            ],
            dtype=np.int32,
        )
        tri_verts = verts[faces]
        normals = np.cross(tri_verts[:, 1] - tri_verts[:, 0], tri_verts[:, 2] - tri_verts[:, 0])
        centers = tri_verts.mean(axis=1)
        flip = np.sum(normals * centers, axis=1) < 0
        if np.any(flip):
            faces[flip] = faces[flip][:, [0, 2, 1]]
            tri_verts = verts[faces]
            normals = np.cross(tri_verts[:, 1] - tri_verts[:, 0], tri_verts[:, 2] - tri_verts[:, 0])
        normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-8)
        light_dir = np.array([0.4, -0.5, 0.76], dtype=np.float32)
        light_dir /= np.linalg.norm(light_dir)
        shade = np.clip(0.55 + 0.45 * np.dot(normals, light_dir), 0.35, 1.0)
        flat_pos = tri_verts.reshape(-1, 3).astype(np.float32, copy=False)
        flat_shade = np.repeat(shade, 3).astype(np.float32, copy=False)
        return flat_pos, flat_shade

    def _build_marker_batch(
        self,
        positions: NDArray[np.float32],
        base_rgba: tuple[float, float, float, float],
        radius: float,
    ) -> GPUBatch | None:
        n = len(positions)
        if n == 0:
            return None
        flat_pos, flat_shade = self._make_icosahedron_template(radius)
        v_per_sphere = len(flat_pos)
        self._marker_verts_per_sphere = v_per_sphere

        pos = (positions[:, None, :] + flat_pos[None, :, :]).reshape(-1, 3).astype(np.float32, copy=False)
        col = np.empty((n, v_per_sphere, 4), dtype=np.float32)
        col[:, :, 0] = base_rgba[0] * flat_shade[None, :]
        col[:, :, 1] = base_rgba[1] * flat_shade[None, :]
        col[:, :, 2] = base_rgba[2] * flat_shade[None, :]
        col[:, :, 3] = base_rgba[3]
        col = col.reshape(-1, 4)

        pos_vbo = self._make_pos_vbo(pos)
        fmt = GPUVertFormat()
        fmt.attr_add(id="color", comp_type="F32", len=4, fetch_mode="FLOAT")
        col_vbo = GPUVertBuf(fmt, len(col))
        col_vbo.attr_fill(id="color", data=np.ascontiguousarray(col, dtype=np.float32))
        batch = GPUBatch(type="TRIS", buf=pos_vbo)
        batch.vertbuf_add(col_vbo)
        return batch

    @staticmethod
    def _marker_visible_count(
        marker_z: NDArray[np.float32],
        marker_line_idx: NDArray[np.int32],
        target_z: float,
        progress: float,
        current_line_idx: int | None,
    ) -> int:
        if len(marker_z) == 0:
            return 0
        hi = int(np.searchsorted(marker_z, target_z, side="right"))
        if hi == 0 or progress >= 1.0 or current_line_idx is None:
            return hi
        lo = int(np.searchsorted(marker_z, target_z, side="left"))
        if hi <= lo:
            return hi
        return lo + int(np.searchsorted(marker_line_idx[lo:hi], current_line_idx, side="right"))

    def _ensure_nozzle_batch(self, scale: float) -> None:
        if self._nozzle_batch is not None and self._nozzle_scale == scale:
            return

        # White conical nozzle with tip at (0, 0, 0) flaring upward to a hex collar.
        sides = 6
        angles = np.linspace(0.0, 2.0 * np.pi, sides, endpoint=False)
        cos_a = np.cos(angles)
        sin_a = np.sin(angles)

        r_tip = 0.35 * scale
        r_body = 3.2 * scale
        z_tip = 0.0
        z_cone = 4.5 * scale
        z_top = 8.5 * scale

        pos_list: list[tuple[float, float, float]] = []
        col_list: list[tuple[float, float, float, float]] = []
        tris_list: list[tuple[int, int, int]] = []

        # Subtle per-face shading so the white facets remain readable from any angle.
        shades = [1.0, 0.90, 0.80, 0.76, 0.84, 0.94]

        def add_quad(a, b, c, d, shade: float):
            base = len(pos_list)
            pos_list.extend([a, b, c, d])
            col = (shade, shade, shade, 1.0)
            col_list.extend([col, col, col, col])
            tris_list.append((base, base + 1, base + 2))
            tris_list.append((base, base + 2, base + 3))

        for i in range(sides):
            j = (i + 1) % sides
            shade = shades[i]

            t0 = (float(r_tip * cos_a[i]), float(r_tip * sin_a[i]), z_tip)
            t1 = (float(r_tip * cos_a[j]), float(r_tip * sin_a[j]), z_tip)
            c0 = (float(r_body * cos_a[i]), float(r_body * sin_a[i]), z_cone)
            c1 = (float(r_body * cos_a[j]), float(r_body * sin_a[j]), z_cone)
            u0 = (float(r_body * cos_a[i]), float(r_body * sin_a[i]), z_top)
            u1 = (float(r_body * cos_a[j]), float(r_body * sin_a[j]), z_top)

            # Tapered nozzle cone
            add_quad(t0, t1, c1, c0, shade)
            # Hex body collar
            add_quad(c0, c1, u1, u0, min(1.0, shade * 1.03))

        # Top cap
        top_center_idx = len(pos_list)
        pos_list.append((0.0, 0.0, z_top))
        col_list.append((1.0, 1.0, 1.0, 1.0))
        for i in range(sides):
            j = (i + 1) % sides
            base = len(pos_list)
            pos_list.append((float(r_body * cos_a[i]), float(r_body * sin_a[i]), z_top))
            pos_list.append((float(r_body * cos_a[j]), float(r_body * sin_a[j]), z_top))
            col_list.extend([(0.98, 0.98, 0.98, 1.0), (0.98, 0.98, 0.98, 1.0)])
            tris_list.append((top_center_idx, base, base + 1))

        self._nozzle_batch = self._tris_batch(
            self.shader,
            np.asarray(pos_list, dtype=np.float32),
            np.asarray(col_list, dtype=np.float32),
            np.asarray(tris_list, dtype=np.int32),
        )
        self._nozzle_scale = scale

    @staticmethod
    def _make_pos_vbo(pos: NDArray[np.float32]) -> GPUVertBuf:
        fmt = GPUVertFormat()
        fmt.attr_add(id="pos", comp_type="F32", len=3, fetch_mode="FLOAT")
        vbo = GPUVertBuf(fmt, len(pos))
        vbo.attr_fill(id="pos", data=np.ascontiguousarray(pos, dtype=np.float32))
        return vbo

    def _get_color_vbo(self, view: str) -> GPUVertBuf:
        cached = self._color_vbos.get(view)
        if cached is not None:
            return cached
        assert self.gcode is not None
        colors = np.ascontiguousarray(self.gcode.colors_for_view(view), dtype=np.float32)
        fmt = GPUVertFormat()
        fmt.attr_add(id="color", comp_type="F32", len=4, fetch_mode="FLOAT")
        vbo = GPUVertBuf(fmt, len(colors))
        vbo.attr_fill(id="color", data=colors)
        self._color_vbos[view] = vbo
        return vbo

    def _ensure_draw_handlers(self) -> None:
        if self._draw_handler is None:
            self._draw_handler = bpy.types.SpaceView3D.draw_handler_add(self._gpu_draw, (None, None), "WINDOW", "POST_VIEW")
        if self._legend_draw_handler is None:
            self._legend_draw_handler = bpy.types.SpaceView3D.draw_handler_add(self._legend_draw, (None, None), "WINDOW", "POST_PIXEL")

    def _tris_batch(self, shader: GPUShader, pos: NDArray[np.float32], color: NDArray[np.float32], tris_idx: NDArray[np.int32]) -> GPUBatch | None:
        if len(tris_idx) == 0 or len(pos) == 0:
            return None
        return batch_for_shader(
            shader,
            type="TRIS",
            content={
                "pos": pos,
                "color": color,
            }, #type: ignore
            indices=tris_idx,
        )

    def _preview_plate_data(self, scale: float = 0.001) -> dict[str, Any]:
        pd = self._preview_data
        assert pd

        bed = (
            np.array(
                [
                    (-1, -1, 0),
                    (1, -1, 0),
                    (-1, 1, 0),
                    (1, 1, 0),
                ],
                dtype=np.float32,
            )
            * 0.5
            * pd["bed_size"]
            + pd["transform"]
            + pd["bed_center"]
        )

        bed_color = np.vstack([(0.05, 0.05, 0.05, 1.0)] * 4).astype(np.float32, copy=False)
        bed_tris = np.array(((0, 2, 1), (1, 2, 3)), dtype=np.int32)

        return {
            "pos": (bed * scale).astype(np.float32, copy=False),
            "color": bed_color,
            "tris_idx": bed_tris,
        }

    def _plate_settings_key(self) -> tuple:
        pd = self._preview_data
        assert pd

        return (
            tuple(np.asarray(pd["bed_size"]).tolist()),
            tuple(np.asarray(pd["transform"]).tolist()),
            tuple(np.asarray(pd["bed_center"]).tolist()),
            float(pd["scene_scale"]),
        )

    def _ensure_plate_batch(self) -> None:
        pd = self._preview_data
        assert pd

        key = self._plate_settings_key()
        if self._plate_key == key and self._plate_batch is not None:
            return

        scale = 0.001 / float(pd["scene_scale"])
        plate = self._preview_plate_data(scale=scale)
        self._plate_batch = self._tris_batch(self.shader, plate["pos"], plate["color"], plate["tris_idx"])
        self._plate_key = key

    def _tag_redraw(self) -> None:
        if not bpy.context.screen:
            return
        for area in bpy.context.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()

    def _gpu_draw(self, _0, _1) -> None:
        gpu.state.depth_test_set("LESS_EQUAL")
        gpu.state.front_facing_set(True)
        gpu.state.face_culling_set("BACK")

        if self._gcode_batch is not None and self._gcode_elem_count > 0:
            self._gcode_batch.draw_range(
                self.shader,
                elem_start=self._gcode_elem_start,
                elem_count=self._gcode_elem_count,
            )
        if self._plate_batch is not None:
            self._plate_batch.draw(self.shader)

        if self._show_seam and self._seam_batch is not None and self._seam_elem_count > 0:
            gpu.state.face_culling_set("NONE")
            self._seam_batch.draw_range(
                self.shader,
                elem_start=0,
                elem_count=self._seam_elem_count,
            )

        if self._show_retraction and self._retraction_batch is not None and self._retraction_elem_count > 0:
            gpu.state.face_culling_set("NONE")
            self._retraction_batch.draw_range(
                self.shader,
                elem_start=0,
                elem_count=self._retraction_elem_count,
            )

        if self._nozzle_batch is not None and self._nozzle_pos is not None:
            gpu.state.face_culling_set("NONE")
            gpu.matrix.push()
            gpu.matrix.translate(self._nozzle_pos)
            self._nozzle_batch.draw(self.shader)
            gpu.matrix.pop()

        gpu.state.face_culling_set("NONE")
        gpu.state.depth_test_set("NONE")
        gpu.state.front_facing_set(False)

    @staticmethod
    def _add_text(text: str = "placeholder", x: int = 0, y: int = 0, rgba=(1, 1, 1, 1), size: float = 25.0) -> None:
        blf.position(0, x, y, 0)
        blf.size(0, size)
        r, g, b, a = rgba
        blf.color(0, float(r), float(g), float(b), float(a))
        blf.draw(0, text)

    def _legend_draw(self, _0, _1) -> None:
        if not self.gcode:
            return

        settings = workspace_settings()
        view = str(settings.get("gcode_preview_view", "feature_type"))

        legend = self.gcode.legend_for_view(view)
        title_id = view

        i = 0
        for i, (k, v) in enumerate(legend.items()):
            self._add_text("■", 15, 15 + i * 40, v)
            kk = k
            if isinstance(kk, float):
                text = str(round(kk, 2))
            else:
                text = str(kk)
            self._add_text(text, 45, 15 + i * 40)

        i += 1
        self._add_text(legend_title_mapping.get(title_id, title_id), 15, 15 + i * 40)

        self._draw_gcode_lines()

    def _draw_gcode_lines(self) -> None:
        if not self.gcode or self._current_line_idx is None:
            return
        lines = self.gcode._gcode_lines
        if not lines:
            return
        region = bpy.context.region
        if not region:
            return

        cur = max(0, min(len(lines) - 1, int(self._current_line_idx)))
        start = max(0, cur - 6)
        end = min(len(lines), cur + 7)

        font_size = 25.0
        line_step = 40
        right_pad = 15
        bottom_pad = 15
        max_chars = 64

        info_lines: list[str] = []
        if self._current_seg_idx is not None and 0 <= self._current_seg_idx < self.gcode.S:
            si = self._current_seg_idx
            ft_idx = int(self.gcode._ft[si])
            ft_name = labels[ft_idx] if 0 <= ft_idx < len(labels) else "Unknown"
            width = float(self.gcode._width[si])
            height = float(self.gcode._height[si])
            speed = float(self.gcode._speed[si])
            vol_flow = float(self.gcode._volumetric_flow[si])
            fan_speed = float(self.gcode._fan_speed[si])
            temp = float(self.gcode._temperature[si])
            info_lines = [
                f"Feature: {ft_name}",
                f"Width: {width:.2f} mm",
                f"Height: {height:.2f} mm",
                f"Speed: {speed:.1f} mm/s",
                f"Volumetric flow: {vol_flow:.2f} mm³/s",
                f"Fan speed: {fan_speed:.0f}%",
                f"Temperature: {temp:.0f} C",
            ]

        blf.size(0, font_size)
        rendered: list[tuple[str, bool]] = []
        max_w = 0.0
        for idx in range(start, end):
            text = lines[idx]
            if len(text) > max_chars:
                text = text[: max_chars - 1] + "…"
            rendered.append((text, idx == cur))
            w, _ = blf.dimensions(0, text)
            if w > max_w:
                max_w = w
        for text in info_lines:
            w, _ = blf.dimensions(0, text)
            if w > max_w:
                max_w = w

        x = max(15, int(region.width - right_pad - max_w))
        total = len(rendered)
        for offset, (text, is_current) in enumerate(rendered):
            y = bottom_pad + (total - 1 - offset) * line_step
            rgba = (1.0, 1.0, 1.0, 1.0) if is_current else (0.65, 0.65, 0.65, 0.85)
            self._add_text(text, x, y, rgba=rgba, size=font_size)

        if info_lines:
            info_base_row = total + 1  # one empty row separating from gcode lines
            info_total = len(info_lines)
            for offset, text in enumerate(info_lines):
                y = bottom_pad + (info_base_row + info_total - 1 - offset) * line_step
                self._add_text(text, x, y, rgba=(1.0, 1.0, 1.0, 1.0), size=font_size)

    def _gpu_undraw(self) -> None:
        if self._draw_handler:
            bpy.types.SpaceView3D.draw_handler_remove(self._draw_handler, "WINDOW")
            self._draw_handler = None
            self._tag_redraw()
        if self._legend_draw_handler:
            bpy.types.SpaceView3D.draw_handler_remove(self._legend_draw_handler, "WINDOW")
            self._legend_draw_handler = None
            self._tag_redraw()

    def _show_objects(self) -> None:
        for obj, prev_display_type in self._prev_display_types.items():
            try:
                obj.display_type = prev_display_type
            except Exception as e:
                print(f"Could not restore display type for object {obj!r}: {e}")
        self._prev_display_types.clear()

    def _hide_objects(self) -> None:
        all_objs: list[Object] = []
        for obj in self.hidden_objects:
            all_objs.append(obj)
            all_objs.extend(get_all_children(obj))
        for obj in set(all_objs):
            try:
                if obj not in self._prev_display_types:
                    self._prev_display_types[obj] = obj.display_type
                obj.display_type = "WIRE"
            except Exception as e:
                print(f"Could not set wireframe display for object {obj!r}: {e}")

    def draw(self, metadata: dict, objects: list["Object"] | None = None) -> None:
        self._show_objects()
        self.enabled = True
        self.hidden_objects = objects or []
        self._preview_data = metadata

        self.gcode = SegmentTrisCache(
            self._preview_data["gcode_path"],
            self._preview_data["transform"],
            0.001 / float(self._preview_data["scene_scale"]),
        )

        # reset caches and upload persistent position buffer once
        self._pos_vbo = self._make_pos_vbo(self.gcode.points_pos) if self.gcode.S > 0 else None
        self._color_vbos = {}
        self._gcode_ibo = None
        self._gcode_batch = None
        self._active_z = None
        self._active_start_pos = None
        self._active_end_pos = None
        self._active_line_idx = None
        self._active_seg_idx = None
        self._current_line_idx = None
        self._current_seg_idx = None
        self._gcode_elem_start = 0
        self._gcode_elem_count = 0
        marker_radius = 0.45 * self.gcode._scale
        self._seam_batch = self._build_marker_batch(
            self.gcode._seam_pos,
            (1.0, 1.0, 1.0, 1.0),
            marker_radius,
        )
        self._retraction_batch = self._build_marker_batch(
            self.gcode._retraction_pos,
            (0.70, 0.20, 0.95, 1.0),
            marker_radius,
        )
        self._seam_elem_count = 0
        self._retraction_elem_count = 0
        self._nozzle_pos = None
        self._last_key = None
        self._last_toggles = None
        self._last_view = None
        self._last_seg_mask = None

        from ..props.bpy_property_groups import set_gcode_preview_layer_max
        set_gcode_preview_layer_max(self.gcode.layer_count)

        self._ensure_draw_handlers()
        self._hide_objects()
        self.update()

    def _settings_key(self, settings: dict[str, Any]) -> tuple:
        view = str(settings.get("gcode_preview_view", "feature_type"))
        layer = int(settings.get("gcode_preview_layer", 1))
        progress = float(settings.get("gcode_preview_progress", 1.0))
        show_seam = bool(settings.get("gcode_show_seam", False))
        show_retraction = bool(settings.get("gcode_show_retraction", False))
        toggles = tuple(bool(settings.get(p, False)) for p in prop_to_id.keys())
        return (view, layer, progress, show_seam, show_retraction, toggles)

    def update(self) -> None:
        if not (self.gcode and self.enabled):
            return

        settings = workspace_settings()
        key = self._settings_key(settings)

        # If absolutely nothing changed, avoid rebuild
        if self._last_key == key:
            return

        view, layer, progress, show_seam, show_retraction, toggles = key
        self._show_seam = show_seam
        self._show_retraction = show_retraction

        # Ensure plate & nozzle batches are up-to-date (cheap key check)
        self._ensure_plate_batch()
        self._ensure_nozzle_batch(self.gcode._scale)

        # Rebuild index buffer only when feature toggles change.
        toggles_changed = (self._last_toggles != toggles)
        if toggles_changed:
            if self._pos_vbo is not None:
                display = self.gcode.display_mask_from_settings(settings)
                self._active_z = self.gcode._z[display]
                self._active_start_pos = self.gcode._seg_start_pos[display]
                self._active_end_pos = self.gcode._seg_end_pos[display]
                self._active_line_idx = self.gcode._seg_line_idx[display]
                self._active_seg_idx = np.flatnonzero(display)
                tris_idx = np.ascontiguousarray(self.gcode.tris_idx_for_seg_mask(display), dtype=np.int32)
                self._gcode_ibo = GPUIndexBuf(type="TRIS", seq=tris_idx) if len(tris_idx) > 0 else None
            else:
                self._active_z = None
                self._active_start_pos = None
                self._active_end_pos = None
                self._active_line_idx = None
                self._active_seg_idx = None
                self._gcode_ibo = None
            self._last_toggles = toggles

        # Rebuild batch only when index buffer or color view changes.
        if toggles_changed or self._last_view != view:
            if self._pos_vbo is not None and self._gcode_ibo is not None:
                color_vbo = self._get_color_vbo(view)
                gcode_batch = GPUBatch(type="TRIS", buf=self._pos_vbo, elem=self._gcode_ibo)
                gcode_batch.vertbuf_add(color_vbo)
                self._gcode_batch = gcode_batch
            else:
                self._gcode_batch = None
            self._last_view = view

        # Layer + top-layer progress filtering is O(log N) with zero GPU uploads via draw_range().
        self._nozzle_pos = None
        self._current_line_idx = None
        self._current_seg_idx = None
        total_layers = self.gcode.layer_count
        if self._active_z is not None and len(self._active_z) > 0 and total_layers > 0:
            clamped_layer = max(1, min(total_layers, layer))
            target_z = self.gcode._unique_z[clamped_layer - 1]
            hi = int(np.searchsorted(self._active_z, target_z, side="right"))
            effective_hi = hi

            if hi > 0 and progress < 1.0:
                layer_lo = int(np.searchsorted(self._active_z, target_z, side="left"))
                if hi > layer_lo:
                    layer_count = hi - layer_lo
                    clamped_p = max(0.0, min(1.0, progress))
                    visible_in_layer = int(round(layer_count * clamped_p))
                    effective_hi = layer_lo + visible_in_layer

                    if self._active_end_pos is not None and self._active_start_pos is not None:
                        if visible_in_layer > 0:
                            tip = self._active_end_pos[effective_hi - 1]
                        else:
                            tip = self._active_start_pos[layer_lo]
                        self._nozzle_pos = (float(tip[0]), float(tip[1]), float(tip[2]))

                    if self._active_line_idx is not None:
                        cur_seg = effective_hi - 1 if visible_in_layer > 0 else layer_lo
                        self._current_line_idx = int(self._active_line_idx[cur_seg])
                        if self._active_seg_idx is not None:
                            self._current_seg_idx = int(self._active_seg_idx[cur_seg])
            elif hi > 0 and self._active_line_idx is not None:
                self._current_line_idx = int(self._active_line_idx[hi - 1])
                if self._active_seg_idx is not None:
                    self._current_seg_idx = int(self._active_seg_idx[hi - 1])

            self._gcode_elem_start = 0
            self._gcode_elem_count = max(0, effective_hi * 24)
        else:
            self._gcode_elem_start = 0
            self._gcode_elem_count = 0

        if total_layers > 0:
            clamped_layer = max(1, min(total_layers, layer))
            target_z = float(self.gcode._unique_z[clamped_layer - 1])
            self._seam_elem_count = (
                self._marker_visible_count(
                    self.gcode._seam_z,
                    self.gcode._seam_line_idx,
                    target_z,
                    progress,
                    self._current_line_idx,
                )
                * self._marker_verts_per_sphere
            )
            self._retraction_elem_count = (
                self._marker_visible_count(
                    self.gcode._retraction_z,
                    self.gcode._retraction_line_idx,
                    target_z,
                    progress,
                    self._current_line_idx,
                )
                * self._marker_verts_per_sphere
            )
        else:
            self._seam_elem_count = 0
            self._retraction_elem_count = 0

        self.batch = [self._gcode_batch, self._plate_batch]
        self._ensure_draw_handlers()
        self._tag_redraw()

        self._last_key = key

    def stop(self) -> None:
        self.enabled = False
        self._gpu_undraw()
        self._show_objects()
        self.hidden_objects = []

        self.gcode = None
        self._preview_data = None
        self.batch = []

        self._pos_vbo = None
        self._color_vbos = {}
        self._gcode_ibo = None
        self._gcode_batch = None
        self._active_z = None
        self._active_start_pos = None
        self._active_end_pos = None
        self._active_line_idx = None
        self._active_seg_idx = None
        self._current_line_idx = None
        self._current_seg_idx = None
        self._gcode_elem_start = 0
        self._gcode_elem_count = 0
        self._seam_batch = None
        self._retraction_batch = None
        self._seam_elem_count = 0
        self._retraction_elem_count = 0
        self._show_seam = False
        self._show_retraction = False
        self._nozzle_batch = None
        self._nozzle_scale = None
        self._nozzle_pos = None

        self._last_key = None
        self._last_toggles = None
        self._last_view = None
        self._last_seg_mask = None

        self._plate_batch = None
        self._plate_key = None

drawer: GcodeDraw = GcodeDraw()
