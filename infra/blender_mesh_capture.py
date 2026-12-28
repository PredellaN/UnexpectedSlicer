from __future__ import annotations
from bpy.types import Object, Mesh
import bpy
import json
import math
import zlib
import struct
from functools import cached_property

import numpy as np
from numpy import float32, float64
from numpy.typing import NDArray

from typing import Any

from ..core.geometry import crc32_array
from ..infra.blender_bridge import get_all_children

from .. import TYPES_NAME


class MeshCaptureException(Exception):
    pass


def _bounds_from_verts(verts: NDArray[float32]) -> tuple[float, float, float, float, float]:
    mins = verts.min(axis=0)
    maxs = verts.max(axis=0)
    return (float(mins[0]), float(maxs[0]), float(mins[1]), float(maxs[1]), float(maxs[2]))


def _corners_from_bounds(bounds: tuple[float, float, float, float, float], min_z: float = 0.0) -> NDArray[float64]:
    min_x, max_x, min_y, max_y, max_z = bounds
    return np.array(
        [
            [min_x, min_y, min_z],
            [max_x, min_y, min_z],
            [min_x, max_y, min_z],
            [max_x, max_y, min_z],
            [min_x, min_y, max_z],
            [max_x, min_y, max_z],
            [min_x, max_y, max_z],
            [max_x, max_y, max_z],
        ],
        dtype=np.float64,
    )


def _extract_mesh_data(
    obj: Object,
    depsgraph: Any,
    scale: float,
) -> tuple[NDArray[float32], NDArray[np.int32], NDArray[np.int32], NDArray[np.int32], NDArray[np.int32]]:
    empty_v = np.empty((0, 3), dtype=np.float32)
    empty_i = np.empty((0, 3), dtype=np.int32)
    empty_a = np.empty(0, dtype=np.int32)

    try:
        mesh: Mesh = obj.to_mesh(depsgraph=depsgraph, preserve_all_data_layers=True)
    except Exception:
        return empty_v, empty_i, empty_a, empty_a, empty_a

    try:
        mesh.calc_loop_triangles()
        n_tris = len(mesh.loop_triangles)
        n_verts = len(mesh.vertices)
        if n_tris == 0 or n_verts == 0:
            return empty_v, empty_i, empty_a, empty_a, empty_a

        verts_flat = np.empty(n_verts * 3, dtype=np.float32)
        mesh.vertices.foreach_get("co", verts_flat)
        verts_local = verts_flat.reshape((n_verts, 3))

        tris_flat = np.empty(n_tris * 3, dtype=np.int32)
        mesh.loop_triangles.foreach_get("vertices", tris_flat)
        tris_idx = tris_flat.reshape((n_tris, 3))

        # Transform in float64 for accuracy, store as float32 (native Blender precision).
        mat_t = np.array(obj.matrix_world.transposed(), dtype=np.float64)
        rot_scale = mat_t[:3, :3] * scale
        trans = mat_t[3, :3] * scale
        verts = (verts_local @ rot_scale + trans).astype(np.float32, copy=False)

        attrs = mesh.attributes
        ext_attr = attrs.get("extruder_id")
        if ext_attr and (ext_attr.domain != "FACE" or not ext_attr.data_type.startswith(("INT", "FLOAT"))):
            ext_attr = None
        sup_enf_attr = attrs.get("support_enforce")
        if sup_enf_attr and sup_enf_attr.domain != "FACE":
            sup_enf_attr = None
        sup_blk_attr = attrs.get("support_block")
        if sup_blk_attr and sup_blk_attr.domain != "FACE":
            sup_blk_attr = None
        fuz_attr = attrs.get("fuzzy_skin")
        if fuz_attr and fuz_attr.domain != "FACE":
            fuz_attr = None

        if not (ext_attr or sup_enf_attr or sup_blk_attr or fuz_attr):
            extruder_ids = np.zeros(n_tris, dtype=np.int32)
            support_states = np.zeros(n_tris, dtype=np.int32)
            fuzzy_states = np.zeros(n_tris, dtype=np.int32)
        else:
            tri_poly_idx = np.empty(n_tris, dtype=np.int32)
            mesh.loop_triangles.foreach_get("polygon_index", tri_poly_idx)
            n_polys = len(mesh.polygons)

            if ext_attr:
                if ext_attr.data_type.startswith("INT"):
                    raw_ext = np.empty(len(ext_attr.data), dtype=np.int32)
                    ext_attr.data.foreach_get("value", raw_ext)
                else:
                    raw_ext_f = np.empty(len(ext_attr.data), dtype=np.float32)
                    ext_attr.data.foreach_get("value", raw_ext_f)
                    raw_ext = np.round(raw_ext_f).astype(np.int32)
                extruder_ids = raw_ext[tri_poly_idx]
            else:
                extruder_ids = np.zeros(n_tris, dtype=np.int32)

            if sup_enf_attr or sup_blk_attr:
                sup_states = np.zeros(n_polys, dtype=np.int32)
                if sup_enf_attr:
                    data = np.empty(len(sup_enf_attr.data), dtype=bool)
                    sup_enf_attr.data.foreach_get("value", data)
                    sup_states[data] = 1
                if sup_blk_attr:
                    data = np.empty(len(sup_blk_attr.data), dtype=bool)
                    sup_blk_attr.data.foreach_get("value", data)
                    sup_states[data] = 2
                support_states = sup_states[tri_poly_idx]
            else:
                support_states = np.zeros(n_tris, dtype=np.int32)

            if fuz_attr:
                fuz_states = np.zeros(n_polys, dtype=np.int32)
                data = np.empty(len(fuz_attr.data), dtype=bool)
                fuz_attr.data.foreach_get("value", data)
                fuz_states[data] = 1
                fuzzy_states = fuz_states[tri_poly_idx]
            else:
                fuzzy_states = np.zeros(n_tris, dtype=np.int32)

        return verts, tris_idx, extruder_ids, support_states, fuzzy_states
    finally:
        obj.to_mesh_clear()


class SlicingObject:
    name: str
    parent: str
    object_type: str
    extruder: str
    modifiers: list[dict]
    verts: NDArray[float32]
    tris_idx: NDArray[np.int32]
    extruder_ids: NDArray[np.int32]
    support_states: NDArray[np.int32]
    fuzzy_states: NDArray[np.int32]
    _bounds: tuple[float, float, float, float, float] | None

    def __init__(
        self,
        obj: Object,
        parent: str,
        depsgraph: Any = None,
        scene_scale: float | None = None,
    ) -> None:
        if not bpy.context.scene:
            raise Exception("No scene currently open!")

        self.name = str(obj.name)
        obj_pg = getattr(obj, TYPES_NAME)
        self.object_type = obj_pg.object_type
        self.extruder = obj_pg.extruder
        self.modifiers = [{k: item[k] for k in item.keys()} for item in obj_pg.modifiers]
        self.parent = parent

        if depsgraph is None:
            depsgraph = bpy.context.evaluated_depsgraph_get()
        if scene_scale is None:
            scene_scale = bpy.context.scene.unit_settings.scale_length

        eval_obj = obj.evaluated_get(depsgraph)
        self.verts, self.tris_idx, self.extruder_ids, self.support_states, self.fuzzy_states = _extract_mesh_data(
            eval_obj, depsgraph, 1000.0 * scene_scale
        )
        self._bounds = _bounds_from_verts(self.verts) if self.has_geometry else None

    @property
    def has_geometry(self) -> bool:
        return bool(self.tris_idx.size and self.verts.size)

    @property
    def bounds(self) -> tuple[float, float, float, float, float]:
        if self._bounds is None:
            self._bounds = _bounds_from_verts(self.verts)
        return self._bounds

    def offset(self, offset: NDArray) -> None:
        if not self.has_geometry:
            return
        dx, dy, dz = float(offset[0]), float(offset[1]), float(offset[2])
        self.verts += np.array([dx, dy, dz], dtype=np.float32)
        if self._bounds is not None:
            min_x, max_x, min_y, max_y, max_z = self._bounds
            self._bounds = (min_x + dx, max_x + dx, min_y + dy, max_y + dy, max_z + dz)

    def copy_with_transform(self, M_rel: NDArray[float64], new_parent: str) -> SlicingObject:
        new_obj = SlicingObject.__new__(SlicingObject)
        new_obj.name = self.name
        new_obj.parent = new_parent
        new_obj.object_type = "ModelPart" if self.object_type in ("Ignore", "Instance") else self.object_type
        new_obj.extruder = self.extruder
        new_obj.modifiers = [dict(mod) for mod in self.modifiers]
        new_obj.extruder_ids = self.extruder_ids.copy()
        new_obj.support_states = self.support_states.copy()
        new_obj.fuzzy_states = self.fuzzy_states.copy()
        new_obj.tris_idx = self.tris_idx.copy()

        if self.has_geometry:
            R = M_rel[:3, :3].T
            t = M_rel[:3, 3]
            new_obj.verts = (self.verts @ R + t).astype(np.float32, copy=False)
            new_obj._bounds = _bounds_from_verts(new_obj.verts)
        else:
            new_obj.verts = self.verts.copy()
            new_obj._bounds = None

        return new_obj

    @property
    def checksum(self) -> int:
        buf = bytearray()
        buf.extend(struct.pack(">I", crc32_array(self.verts)))
        buf.extend(struct.pack(">I", crc32_array(self.tris_idx)))
        buf.extend(struct.pack(">I", crc32_array(self.extruder_ids)))
        buf.extend(struct.pack(">I", crc32_array(self.support_states)))
        buf.extend(struct.pack(">I", crc32_array(self.fuzzy_states)))
        buf.extend(struct.pack(">I", zlib.crc32(self.name.encode("utf-8"))))
        buf.extend(struct.pack(">I", zlib.crc32(self.parent.encode("utf-8"))))
        buf.extend(struct.pack(">I", zlib.crc32(self.object_type.encode("utf-8"))))
        buf.extend(struct.pack(">I", zlib.crc32(str(self.extruder).encode("utf-8"))))

        modifiers_json = json.dumps(self.modifiers, sort_keys=True).encode("utf-8")
        buf.extend(struct.pack(">I", zlib.crc32(modifiers_json)))

        return zlib.crc32(buf) & 0xFFFFFFFF

    @property
    def height(self) -> float:
        return self.bounds[4]

    @property
    def min_x(self) -> float:
        return self.bounds[0]

    @property
    def max_x(self) -> float:
        return self.bounds[1]

    @property
    def min_y(self) -> float:
        return self.bounds[2]

    @property
    def max_y(self) -> float:
        return self.bounds[3]

    @property
    def min_xy(self) -> NDArray:
        b = self.bounds
        return np.array([b[0], b[2], 0.0])

    @property
    def max_xy(self) -> NDArray:
        b = self.bounds
        return np.array([b[1], b[3], 0.0])

    @property
    def center_xy(self) -> NDArray:
        b = self.bounds
        return np.array([(b[0] + b[1]) * 0.5, (b[2] + b[3]) * 0.5, 0.0])


class SlicingCollection:
    name: str
    objects: list[SlicingObject]

    def __init__(
        self,
        objs: list[Object],
        parent: str,
        depsgraph: Any = None,
        scene_scale: float | None = None,
    ):
        self.objects = [
            o
            for o in (SlicingObject(obj, parent, depsgraph=depsgraph, scene_scale=scene_scale) for obj in objs)
            if o.has_geometry
        ]
        self.name = parent

    @classmethod
    def from_existing_with_transform(
        cls,
        existing_coll: SlicingCollection,
        M_rel: NDArray[float64],
        new_name: str,
    ) -> SlicingCollection:
        new_coll = cls.__new__(cls)
        new_coll.name = new_name
        new_coll.objects = [
            o
            for o in (o.copy_with_transform(M_rel, new_name) for o in existing_coll.objects)
            if o.has_geometry
        ]
        return new_coll

    def offset(self, offset: NDArray) -> None:
        for so in self.objects:
            so.offset(offset)
        self.__dict__.pop("unique_verts", None)
        self.__dict__.pop("all_verts", None)

    @property
    def checksum(self) -> int:
        return crc32_array(np.array([o.checksum for o in self.objects], dtype=np.uint32))

    @property
    def bounds(self) -> tuple[float, float, float, float, float] | None:
        objs_b = [so.bounds for so in self.objects if so.has_geometry]
        if not objs_b:
            return None
        return (
            min(b[0] for b in objs_b),
            max(b[1] for b in objs_b),
            min(b[2] for b in objs_b),
            max(b[3] for b in objs_b),
            max(b[4] for b in objs_b),
        )

    @property
    def height(self) -> float:
        b = self.bounds
        return b[4] if b is not None else 0.0

    @property
    def meshes(self) -> list[NDArray[np.int32]]:
        return [o.tris_idx for o in self.objects]

    @cached_property
    def mesh_lengths_ids(self) -> NDArray:
        return np.array([len(o.tris_idx) for o in self.objects], dtype=np.int64)

    @cached_property
    def mesh_start_ids(self) -> NDArray:
        lengths = self.mesh_lengths_ids
        return np.insert(np.cumsum(lengths)[:-1], 0, 0)

    @cached_property
    def mesh_end_ids(self) -> NDArray:
        return self.mesh_start_ids + self.mesh_lengths_ids - 1

    @cached_property
    def all_verts(self) -> NDArray:
        if not self.objects:
            return np.empty((0, 3), dtype=np.float32)
        return np.vstack([o.verts[o.tris_idx].reshape(-1, 3) for o in self.objects])

    @cached_property
    def unique_verts(self) -> tuple[NDArray[float32], NDArray[np.int32]]:
        if not self.objects:
            return np.empty((0, 3), dtype=np.float32), np.empty((0, 3), dtype=np.int32)

        if len(self.objects) == 1:
            o = self.objects[0]
            return o.verts, o.tris_idx

        verts_list: list[NDArray[float32]] = []
        idxs: list[NDArray[np.int32]] = []
        vert_offset = 0
        for o in self.objects:
            verts_list.append(o.verts)
            idxs.append(o.tris_idx + vert_offset)
            vert_offset += o.verts.shape[0]

        return np.concatenate(verts_list, axis=0), np.concatenate(idxs, axis=0)

    @cached_property
    def extruder_ids(self) -> NDArray:
        if not self.objects:
            return np.empty(0, dtype=np.int32)
        return np.concatenate([o.extruder_ids for o in self.objects])

    @cached_property
    def support_states(self) -> NDArray:
        if not self.objects:
            return np.empty(0, dtype=np.int32)
        return np.concatenate([o.support_states for o in self.objects])

    @cached_property
    def fuzzy_states(self) -> NDArray:
        if not self.objects:
            return np.empty(0, dtype=np.int32)
        return np.concatenate([o.fuzzy_states for o in self.objects])

    @property
    def min_x(self) -> float | None:
        b = self.bounds
        return b[0] if b is not None else None

    @property
    def max_x(self) -> float | None:
        b = self.bounds
        return b[1] if b is not None else None

    @property
    def min_y(self) -> float | None:
        b = self.bounds
        return b[2] if b is not None else None

    @property
    def max_y(self) -> float | None:
        b = self.bounds
        return b[3] if b is not None else None

    @property
    def min_xy(self) -> NDArray | None:
        b = self.bounds
        return np.array([b[0], b[2], 0.0]) if b is not None else None

    @property
    def max_xy(self) -> NDArray | None:
        b = self.bounds
        return np.array([b[1], b[3], 0.0]) if b is not None else None

    @property
    def center_xy(self) -> NDArray | None:
        b = self.bounds
        return np.array([(b[0] + b[1]) * 0.5, (b[2] + b[3]) * 0.5, 0.0]) if b is not None else None


class SlicingInstance:
    name: str
    target_name: str
    target_collection: SlicingCollection
    inst_obj: Object
    target_obj: Object
    M_inst_mm: NDArray[float64]
    M_target_mm: NDArray[float64]
    M_rel: NDArray[float64]
    _offset: NDArray[float64]
    _bbox_corners: NDArray[float64] | None

    def __init__(
        self,
        inst_obj: Object,
        target_obj: Object,
        target_name: str,
        target_coll: SlicingCollection,
        mat_inst: NDArray[float64] | None = None,
        mat_target: NDArray[float64] | None = None,
        name: str | None = None,
        depsgraph: Any = None,
        scene_scale: float | None = None,
    ) -> None:
        self.name = name if name is not None else str(inst_obj.name)
        self.target_name = target_name
        self.target_collection = target_coll
        self.inst_obj = inst_obj
        self.target_obj = target_obj
        self._offset = np.array([0.0, 0.0, 0.0], dtype=np.float64)

        if depsgraph is None and bpy.context.scene:
            depsgraph = bpy.context.evaluated_depsgraph_get()
        if scene_scale is None:
            scene_scale = bpy.context.scene.unit_settings.scale_length if bpy.context.scene else 1.0
        scale_tx: float = 1000.0 * scene_scale

        if mat_inst is None:
            eval_inst = inst_obj.evaluated_get(depsgraph) if depsgraph else inst_obj
            mat_inst = np.array(eval_inst.matrix_world, dtype=np.float64)

        if mat_target is None:
            eval_target = target_obj.evaluated_get(depsgraph) if depsgraph else target_obj
            mat_target = np.array(eval_target.matrix_world, dtype=np.float64)

        M_inst_mm = mat_inst.copy()
        M_inst_mm[:3, 3] *= scale_tx

        M_target_mm = mat_target.copy()
        M_target_mm[:3, 3] *= scale_tx

        self.M_inst_mm = M_inst_mm
        self.M_target_mm = M_target_mm

        try:
            inv_target = np.linalg.inv(M_target_mm)
            self.M_rel = M_inst_mm @ inv_target
        except np.linalg.LinAlgError:
            self.M_rel = np.eye(4, dtype=np.float64)

        # Transform only the 8 local AABB corners instead of every triangle vertex.
        target_bounds = target_coll.bounds
        if target_bounds is not None:
            min_zs = [float(o.verts[:, 2].min()) for o in target_coll.objects if o.has_geometry]
            local_min_z = min(min_zs) if min_zs else 0.0
            corners = _corners_from_bounds(target_bounds, min_z=local_min_z)
            self._bbox_corners = corners @ self.M_rel[:3, :3].T + self.M_rel[:3, 3]
        else:
            self._bbox_corners = None

    def offset(self, offset: NDArray) -> None:
        self._offset = self._offset + offset
        if self._bbox_corners is not None:
            self._bbox_corners = self._bbox_corners + offset

    @property
    def transform_str(self) -> str:
        T = np.eye(4, dtype=np.float64)
        T[:3, 3] = self._offset
        W_A = T @ self.M_target_mm
        W_B = T @ self.M_inst_mm
        try:
            M_rel_bed = W_B @ np.linalg.inv(W_A)
        except np.linalg.LinAlgError:
            M_rel_bed = np.eye(4, dtype=np.float64)

        M_3mf = M_rel_bed.T
        vals = [
            M_3mf[0, 0], M_3mf[0, 1], M_3mf[0, 2],
            M_3mf[1, 0], M_3mf[1, 1], M_3mf[1, 2],
            M_3mf[2, 0], M_3mf[2, 1], M_3mf[2, 2],
            M_3mf[3, 0], M_3mf[3, 1], M_3mf[3, 2],
        ]
        return " ".join(f"{round(v, 6):.6f}".rstrip("0").rstrip(".") or "0" for v in vals)

    @property
    def min_x(self) -> float | None:
        return float(self._bbox_corners[:, 0].min()) if self._bbox_corners is not None else None

    @property
    def max_x(self) -> float | None:
        return float(self._bbox_corners[:, 0].max()) if self._bbox_corners is not None else None

    @property
    def min_y(self) -> float | None:
        return float(self._bbox_corners[:, 1].min()) if self._bbox_corners is not None else None

    @property
    def max_y(self) -> float | None:
        return float(self._bbox_corners[:, 1].max()) if self._bbox_corners is not None else None

    @property
    def height(self) -> float:
        return float(self._bbox_corners[:, 2].max()) if self._bbox_corners is not None else 0.0


def _index_depsgraph_instances(depsgraph: Any) -> dict[str, list[NDArray[float64]]]:
    by_name: dict[str, list[NDArray[float64]]] = {}
    if depsgraph is None:
        return by_name
    try:
        for dup in depsgraph.object_instances:
            if not dup.is_instance:
                continue
            mat: NDArray[float64] | None = None
            keys: set[str] = set()
            if dup.parent:
                keys.add(dup.parent.name)
                orig = getattr(dup.parent, "original", None)
                if orig:
                    keys.add(orig.name)
            if dup.object:
                keys.add(dup.object.name)
                orig = getattr(dup.object, "original", None)
                if orig:
                    keys.add(orig.name)
            if not keys:
                continue
            mat = np.array(dup.matrix_world, dtype=np.float64)
            for k in keys:
                by_name.setdefault(k, []).append(mat)
    except Exception:
        pass
    return by_name


def get_instance_matrices(
    inst_obj: Object,
    depsgraph: Any,
    instance_map: dict[str, list[NDArray[float64]]] | None = None,
) -> list[tuple[NDArray[float64], str]]:
    matrices: list[tuple[NDArray[float64], str]] = []

    if instance_map is None and depsgraph is not None:
        instance_map = _index_depsgraph_instances(depsgraph)

    if instance_map:
        eval_inst = inst_obj.evaluated_get(depsgraph) if depsgraph is not None else inst_obj
        found = instance_map.get(eval_inst.name) or instance_map.get(inst_obj.name) or []
        for idx, mat in enumerate(found, start=1):
            matrices.append((mat, f"{inst_obj.name}_{idx}"))

    if not matrices:
        eval_inst = inst_obj.evaluated_get(depsgraph) if depsgraph is not None else inst_obj
        mat = np.array(eval_inst.matrix_world, dtype=np.float64)
        matrices.append((mat, str(inst_obj.name)))

    return matrices


class SlicingGroup:
    collections: dict[str, SlicingCollection]
    instances: list[SlicingInstance]

    # Metadata
    wipe_tower_xy: NDArray = np.array([0, 0])
    wipe_tower_rotation_deg: float = 0
    _wipe_tower_is_scene_relative: bool = True

    def __init__(self, selected_objs: list[Object], pg: Any = None) -> None:
        family = []
        for obj in selected_objs:
            family.append(obj)
            family.extend(get_all_children(obj))
        # Remove duplicates preserving order
        family = list(dict.fromkeys(family))

        non_ignored = [
            o
            for o in family
            if hasattr(o, TYPES_NAME) and getattr(o, TYPES_NAME).object_type != "Ignore"
        ]

        base_objs = [o for o in non_ignored if getattr(o, TYPES_NAME).object_type != "Instance"]
        instance_objs = [o for o in non_ignored if getattr(o, TYPES_NAME).object_type == "Instance"]

        def find_top_parent(o):
            current = o
            while current.parent is not None:
                current = current.parent
            return current

        depsgraph = bpy.context.evaluated_depsgraph_get() if bpy.context.scene else None
        scene_scale: float = bpy.context.scene.unit_settings.scale_length if bpy.context.scene else 1.0
        scale_tx: float = 1000.0 * scene_scale

        parents: dict[str, list[Object]] = {}
        for o in base_objs:
            parents.setdefault(find_top_parent(o).name, []).append(o)

        self.collections = {}
        self.collection_top_parent_objs: dict[str, Object] = {}
        for k, objects in parents.items():
            top_obj = find_top_parent(objects[0])
            col = SlicingCollection(objects, k, depsgraph=depsgraph, scene_scale=scene_scale)
            if col.meshes:
                self.collections[k] = col
                self.collection_top_parent_objs[k] = top_obj

        # Group instance objects by their target top parent
        instances_by_target: dict[str, list[tuple[Object, Object, NDArray[float64], str]]] = {}
        instance_map = _index_depsgraph_instances(depsgraph) if instance_objs else {}

        for inst_obj in instance_objs:
            inst_pg = getattr(inst_obj, TYPES_NAME, None)
            if not inst_pg:
                continue
            target_ref = getattr(inst_pg, "instance_object", None)
            if not target_ref:
                continue
            target_top_parent = find_top_parent(target_ref)
            target_name = target_top_parent.name

            inst_matrices = get_instance_matrices(inst_obj, depsgraph, instance_map=instance_map)
            for mat_inst, inst_name in inst_matrices:
                instances_by_target.setdefault(target_name, []).append(
                    (inst_obj, target_top_parent, mat_inst, inst_name)
                )

        self.instances = []

        for target_name, inst_list in instances_by_target.items():
            if target_name in self.collections:
                target_coll = self.collections[target_name]
                target_top_parent = self.collection_top_parent_objs[target_name]
                eval_target = target_top_parent.evaluated_get(depsgraph) if depsgraph else target_top_parent
                mat_target = np.array(eval_target.matrix_world, dtype=np.float64)

                for inst_obj, _, mat_inst, inst_name in inst_list:
                    self.instances.append(
                        SlicingInstance(
                            inst_obj=inst_obj,
                            target_obj=target_top_parent,
                            target_name=target_name,
                            target_coll=target_coll,
                            mat_inst=mat_inst,
                            mat_target=mat_target,
                            name=inst_name,
                            depsgraph=depsgraph,
                            scene_scale=scene_scale,
                        )
                    )
            else:
                first_inst_obj, target_top_parent, mat_first_inst, first_inst_name = inst_list[0]
                target_family = [target_top_parent] + get_all_children(target_top_parent)
                target_filtered = [
                    o
                    for o in target_family
                    if hasattr(o, TYPES_NAME) and getattr(o, TYPES_NAME).object_type not in ("Ignore", "Instance")
                ]
                if not target_filtered:
                    target_filtered = [
                        o
                        for o in target_family
                        if not hasattr(o, TYPES_NAME) or getattr(o, TYPES_NAME).object_type != "Instance"
                    ]

                raw_target_coll = SlicingCollection(
                    target_filtered, target_name, depsgraph=depsgraph, scene_scale=scene_scale
                )
                if not raw_target_coll.meshes:
                    continue

                base_coll_name = str(first_inst_obj.name)

                eval_target = target_top_parent.evaluated_get(depsgraph) if depsgraph else target_top_parent
                mat_target = np.array(eval_target.matrix_world, dtype=np.float64)

                M_first_inst_mm = mat_first_inst.copy()
                M_first_inst_mm[:3, 3] *= scale_tx

                M_target_mm = mat_target.copy()
                M_target_mm[:3, 3] *= scale_tx

                try:
                    M_rel1 = M_first_inst_mm @ np.linalg.inv(M_target_mm)
                except np.linalg.LinAlgError:
                    M_rel1 = np.eye(4, dtype=np.float64)

                promoted_coll = SlicingCollection.from_existing_with_transform(
                    raw_target_coll, M_rel1, base_coll_name
                )
                self.collections[base_coll_name] = promoted_coll
                self.collection_top_parent_objs[base_coll_name] = first_inst_obj

                for rem_inst_obj, _, mat_rem_inst, rem_inst_name in inst_list[1:]:
                    self.instances.append(
                        SlicingInstance(
                            inst_obj=rem_inst_obj,
                            target_obj=first_inst_obj,
                            target_name=base_coll_name,
                            target_coll=promoted_coll,
                            mat_inst=mat_rem_inst,
                            mat_target=mat_first_inst,
                            name=rem_inst_name,
                            depsgraph=depsgraph,
                            scene_scale=scene_scale,
                        )
                    )

        self._extract_metadata(pg=pg, depsgraph=depsgraph, scene_scale=scene_scale)

    def instance_count_for(self, coll_name: str) -> int:
        return 1 + sum(1 for inst in self.instances if inst.target_name == coll_name)

    def _extract_metadata(
        self,
        pg: Any = None,
        depsgraph: Any = None,
        scene_scale: float | None = None,
    ) -> None:
        if scene_scale is None:
            scene = bpy.context.scene
            scene_scale = scene.unit_settings.scale_length if scene else 1.0
        scale_tx = 1000.0 * scene_scale

        b = self.bounds
        center = np.array([(b[0] + b[1]) * 0.5, (b[2] + b[3]) * 0.5]) if b is not None else np.array([0.0, 0.0])
        self.wipe_tower_xy = center
        self.wipe_tower_rotation_deg = 0.0
        self._wipe_tower_is_scene_relative = True

        if pg is not None:
            mode = getattr(pg, "wipe_tower_mode", "AUTO")
            if mode == "AUTO":
                min_x = b[0] if b is not None else 0.0
                max_y = b[3] if b is not None else 0.0
                self.wipe_tower_xy = np.array([min_x, max_y + 20.0])
                self.wipe_tower_rotation_deg = 0.0
                self._wipe_tower_is_scene_relative = True
            elif mode == "OBJECT":
                target_obj = getattr(pg, "wipe_tower_object", None)
                if target_obj:
                    if depsgraph is None:
                        depsgraph = bpy.context.evaluated_depsgraph_get()
                    eval_obj = target_obj.evaluated_get(depsgraph)
                    loc = eval_obj.matrix_world.translation
                    rot_z = eval_obj.matrix_world.to_euler("XYZ")[2]
                    self.wipe_tower_xy = np.array([loc.x, loc.y]) * scale_tx
                    self.wipe_tower_rotation_deg = round(math.degrees(rot_z), 5)
                    self._wipe_tower_is_scene_relative = True
                else:
                    self._wipe_tower_is_scene_relative = True
            else:
                loc = getattr(pg, "wipe_tower_location", (0.17, 0.14))
                rot = getattr(pg, "wipe_tower_rotation", 0.0)
                self.wipe_tower_xy = np.array([loc[0], loc[1]]) * scale_tx
                self.wipe_tower_rotation_deg = round(math.degrees(rot), 5)
                self._wipe_tower_is_scene_relative = False

    def offset(self, offset: NDArray) -> None:
        for so in self.collections.values():
            so.offset(offset)
        for inst in self.instances:
            inst.offset(offset)
        if self._wipe_tower_is_scene_relative:
            self.wipe_tower_xy = self.wipe_tower_xy + offset[0:2]

    @property
    def checksum(self) -> int:
        buf = bytearray()
        for key, col in sorted(self.collections.items(), key=lambda kv: kv[0]):
            key_bytes = key.encode("utf-8")
            buf.extend(struct.pack(">I", len(key_bytes)))
            buf.extend(key_bytes)
            buf.extend(struct.pack(">I", col.checksum))

        for inst in sorted(self.instances, key=lambda x: x.name):
            inst_bytes = inst.name.encode("utf-8")
            target_bytes = inst.target_name.encode("utf-8")
            buf.extend(struct.pack(">I", len(inst_bytes)))
            buf.extend(inst_bytes)
            buf.extend(struct.pack(">I", len(target_bytes)))
            buf.extend(target_bytes)
            buf.extend(struct.pack(">I", crc32_array(inst.M_inst_mm)))

        buf.extend(struct.pack(">I", crc32_array(self.wipe_tower_xy)))
        buf.extend(struct.pack(">I", crc32_array(np.array(self.wipe_tower_rotation_deg))))

        return zlib.crc32(buf) & 0xFFFFFFFF

    @property
    def bounds(self) -> tuple[float, float, float, float, float] | None:
        min_xs: list[float] = []
        max_xs: list[float] = []
        min_ys: list[float] = []
        max_ys: list[float] = []
        max_zs: list[float] = []

        for so in self.collections.values():
            b = so.bounds
            if b is not None:
                min_xs.append(b[0])
                max_xs.append(b[1])
                min_ys.append(b[2])
                max_ys.append(b[3])
                max_zs.append(b[4])

        for inst in self.instances:
            if inst._bbox_corners is not None:
                c = inst._bbox_corners
                min_xs.append(float(c[:, 0].min()))
                max_xs.append(float(c[:, 0].max()))
                min_ys.append(float(c[:, 1].min()))
                max_ys.append(float(c[:, 1].max()))
                max_zs.append(float(c[:, 2].max()))

        if not min_xs:
            return None
        return (min(min_xs), max(max_xs), min(min_ys), max(max_ys), max(max_zs))

    @property
    def height(self) -> float:
        b = self.bounds
        return b[4] if b is not None else 0.0

    @property
    def min_x(self) -> float:
        b = self.bounds
        return b[0] if b is not None else 0.0

    @property
    def max_x(self) -> float:
        b = self.bounds
        return b[1] if b is not None else 0.0

    @property
    def min_y(self) -> float:
        b = self.bounds
        return b[2] if b is not None else 0.0

    @property
    def max_y(self) -> float:
        b = self.bounds
        return b[3] if b is not None else 0.0

    @property
    def min_xy(self) -> NDArray:
        b = self.bounds
        return np.array([b[0], b[2], 0.0]) if b is not None else np.array([0.0, 0.0, 0.0])

    @property
    def max_xy(self) -> NDArray:
        b = self.bounds
        return np.array([b[1], b[3], 0.0]) if b is not None else np.array([0.0, 0.0, 0.0])

    @property
    def center_xy(self) -> NDArray:
        b = self.bounds
        if b is None:
            return np.array([0.0, 0.0, 0.0])
        return np.array([(b[0] + b[1]) * 0.5, (b[2] + b[3]) * 0.5, 0.0])
