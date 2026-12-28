from __future__ import annotations

from pathlib import Path
import numpy as np
import os, shutil, tempfile, zipfile
import xml.etree.ElementTree as ET
from datetime import date
from typing import Any

from ..infra.blender_mesh_capture import SlicingGroup, SlicingCollection

script_dir = os.path.dirname(os.path.abspath(__file__))


def write_metadata_xml(group: SlicingGroup, filepath: str | Path) -> None:
    # Custom sorting order for object types
    object_type_order = {
        'ModelPart': 0,
        'NegativeVolume': 1,
        'ParameterModifier': 2,
        'SupportBlocker': 3,
        'SupportEnforcer': 4
    }

    xml_content = ET.Element("config")

    valid_collections = {k: c for k, c in group.collections.items() if c.meshes}

    for j, (k, collection) in enumerate(valid_collections.items()):

        sorted_data = sorted(
            zip(collection.mesh_start_ids, collection.mesh_end_ids, collection.objects),
            key=lambda x: (
                0 if x[2].name == collection.name else 1,
                object_type_order.get(x[2].object_type, 5),
                x[2].name,
            ),
        )

        instances_count = group.instance_count_for(k)
        object_elem = ET.SubElement(xml_content, "object", id=str(j+1), instances_count=str(instances_count))
        ET.SubElement(object_elem, "metadata", type="object", key="name", value=collection.name)
        
        for i, (start, end, metadata) in enumerate(sorted_data):

            volume_elem = ET.SubElement(object_elem, "volume", firstid=str(start), lastid=str(end))
            ET.SubElement(volume_elem, "metadata", type="volume", key="name", value=metadata.name)

            if metadata.object_type == "ParameterModifier":
                ET.SubElement(volume_elem, "metadata", type="volume", key="modifier", value="1")
            
            if metadata.object_type in ["ModelPart", "ParameterModifier"]:
                for mod in metadata.modifiers:
                    if not mod: continue
                    ET.SubElement(volume_elem, "metadata", type="volume", key=mod['param_id'], value=mod['param_value'])

            ET.SubElement(volume_elem, "metadata", type="volume", key="volume_type", value=metadata.object_type)
            ET.SubElement(volume_elem, "metadata", type="volume", key="extruder", value=str(metadata.extruder))
            ET.SubElement(volume_elem, "metadata", type="volume", key="source_object_id", value="0")
            ET.SubElement(volume_elem, "metadata", type="volume", key="source_volume_id", value=str(i))
            ET.SubElement(volume_elem, "metadata", type="volume", key="matrix", value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1")
            ET.SubElement(volume_elem, "mesh", edges_fixed="0", degenerate_facets="0", facets_removed="0", facets_reversed="0", backwards_edges="0")

    ET.indent(xml_content)
    xml_tree = ET.ElementTree(xml_content)
    xml_tree.write(filepath, encoding="UTF-8", xml_declaration=True)


def write_wipe_tower_xml(group: SlicingGroup, filename: str | Path) -> None:
    with open(filename, 'w', encoding="UTF-8") as file:
        file.write('<?xml version="1.0" encoding="utf-8"?>\n')
        file.write(f'<wipe_tower_information bed_idx="0" position_x="{group.wipe_tower_xy[0]}" position_y="{group.wipe_tower_xy[1]}" rotation_deg="{group.wipe_tower_rotation_deg}"/>\n')


def write_model_xml(group: SlicingGroup, filename: str | Path) -> None:
    now = date.today().isoformat()
    
    # Open file for writing
    with open(filename, 'w', encoding="UTF-8") as file:
        # Write the XML declaration and opening model tag
        file.write('<?xml version="1.0" encoding="UTF-8"?>\n')
        file.write('<model xmlns="" unit="millimeter" xml:lang="en-US" xmlns:slic3rpe="">\n')
        
        # Write metadata entries using list comprehension
        metadata_entries: list[tuple[str, str]] = [
            ("slic3rpe:Version3mf", "1"),
            ("slic3rpe:MmPaintingVersion", "1"),
            ("slic3rpe:FdmSupportsPaintingVersion", "1"),
            ("slic3rpe:FuzzySkinPaintingVersion", "1"),
            ("Title", "box"),
            ("Designer", ""),
            ("Description", "box"),
            ("Copyright", ""),
            ("LicenseTerms", ""),
            ("Rating", ""),
            ("CreationDate", now),
            ("ModificationDate", now),
            ("Application", "PrusaSlicer-2.9.8")
        ]
        file.writelines([f'  <metadata name="{name}">{value}</metadata>\n' for name, value in metadata_entries])

        # Write resources element and object using list comprehension
        file.write('  <resources>\n')

        valid_collections: dict[str, SlicingCollection] = {k: c for k, c in group.collections.items() if c.meshes}
        valid_collection_keys = list(valid_collections.keys())
        cached_uv: dict[str, tuple[np.ndarray, np.ndarray]] = {}

        write_chunk_size = 50000

        for i, (k, collection) in enumerate(valid_collections.items()):
            if not collection.meshes: continue

            uv, t_idx = collection.unique_verts
            cached_uv[k] = (uv, t_idx)

            if uv.size and t_idx.size: 
                file.write(f'    <object id="{i+1}" type="model">\n')

                file.write('      <mesh>\n')

                file.write('        <vertices>\n')
                vx = uv[:, 0].tolist()
                vy = uv[:, 1].tolist()
                vz = uv[:, 2].tolist()
                n_verts = len(vx)
                for start in range(0, n_verts, write_chunk_size):
                    end = start + write_chunk_size
                    file.write(
                        "".join(
                            f'<vertex x="{x:.6f}" y="{y:.6f}" z="{z:.6f}" />\n'
                            for x, y, z in zip(vx[start:end], vy[start:end], vz[start:end])
                        )
                    )
                file.write('        </vertices>\n')

                file.write('        <triangles>\n')
                exts = getattr(collection, "extruder_ids", None)
                sups = getattr(collection, "support_states", None)
                fuzs = getattr(collection, "fuzzy_states", None)
                has_ext = bool(exts is not None and exts.size and np.any(exts))
                has_sup = bool(sups is not None and sups.size and np.any(sups))
                has_fuz = bool(fuzs is not None and fuzs.size and np.any(fuzs))

                v1 = t_idx[:, 0].tolist()
                v2 = t_idx[:, 1].tolist()
                v3 = t_idx[:, 2].tolist()
                n_tris = len(v1)

                if not (has_ext or has_sup or has_fuz):
                    for start in range(0, n_tris, write_chunk_size):
                        end = start + write_chunk_size
                        file.write(
                            "".join(
                                f'<triangle v1="{a}" v2="{b}" v3="{c}" />\n'
                                for a, b, c in zip(v1[start:end], v2[start:end], v3[start:end])
                            )
                        )
                else:
                    e_list = exts.tolist() if has_ext else [0] * n_tris
                    s_list = sups.tolist() if has_sup else [0] * n_tris
                    f_list = fuzs.tolist() if has_fuz else [0] * n_tris
                    for start in range(0, n_tris, write_chunk_size):
                        end = start + write_chunk_size
                        lines = []
                        for a, b, c, e, sup, fuz in zip(
                            v1[start:end],
                            v2[start:end],
                            v3[start:end],
                            e_list[start:end],
                            s_list[start:end],
                            f_list[start:end],
                        ):
                            attrs = ""
                            if e > 0:
                                val = e << 2
                                seg = f"{val:X}" if e <= 2 else f"{val:02X}"
                                attrs += f' slic3rpe:mmu_segmentation="{seg}"'
                            if sup in (1, 2):
                                attrs += f' slic3rpe:custom_supports="{sup << 2:X}"'
                            if fuz in (1, 2):
                                attrs += f' slic3rpe:fuzzy_skin="{fuz << 2:X}"'
                            lines.append(f'<triangle v1="{a}" v2="{b}" v3="{c}"{attrs} />\n')
                        file.write("".join(lines))
                file.write('        </triangles>\n')

                file.write('      </mesh>\n')
                file.write('    </object>\n')

        # Write instance objects in resources
        next_object_id = len(valid_collections) + 1
        for inst in group.instances:
            if inst.target_name not in valid_collection_keys:
                continue
            target_id = valid_collection_keys.index(inst.target_name) + 1
            file.write(f'    <object id="{str(next_object_id)}" type="model">\n')
            file.write('      <components>\n')
            file.write(f'        <component objectid="{str(target_id)}"/>\n')
            file.write('      </components>\n')
            file.write('    </object>\n')
            next_object_id += 1

        file.write('  </resources>\n')

        # Write build element
        file.write('  <build>\n')
        ox, oy, oz = getattr(group, "object_offset", (0.0, 0.0, 0.0))
        transform_str = f"1 0 0 0 1 0 0 0 1 {ox} {oy} {oz}"
        for i, k in enumerate(valid_collections):
            uv, _ = cached_uv[k]
            if not uv.size: continue
            file.write(f'    <item objectid="{i+1}" transform="{transform_str}" printable="1" />\n')

        next_object_id = len(valid_collections) + 1
        for inst in group.instances:
            if inst.target_name not in valid_collection_keys:
                continue
            file.writelines([f'    <item objectid="{str(next_object_id)}" transform="{inst.transform_str}" printable="1" />\n'])
            next_object_id += 1

        file.write('  </build>\n')

        # Close the model tag
        file.write('</model>\n')


def to_3mf(folder_path: str | Path, output_base_path: str | Path, *, compress: bool = True) -> None:
    folder = Path(folder_path)
    out_path = Path(os.path.splitext(output_base_path)[0] + '.3mf')
    compression = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
    with zipfile.ZipFile(out_path, 'w', compression=compression) as zf:
        for root, _, files in os.walk(folder):
            for fname in files:
                full_path = Path(root) / fname
                arcname = full_path.relative_to(folder).as_posix()
                zf.write(full_path, arcname)


def determine_custom_gcode_mode_and_extruder(geoms: Any, conf: Any) -> tuple[str, int]:
    num_extruders = 1
    if conf is not None:
        raw_ext = conf.get("num_extruders", 1) if hasattr(conf, "get") else getattr(conf, "num_extruders", 1)
        try:
            if isinstance(raw_ext, list):
                raw_ext = raw_ext[0]
            num_extruders = int(raw_ext)
        except (ValueError, TypeError):
            num_extruders = 1

    used_extruders: set[int] = set()
    if geoms and hasattr(geoms, "collections"):
        for col in geoms.collections.values():
            for obj in getattr(col, "objects", []):
                obj_type = getattr(obj, "object_type", "ModelPart")
                if obj_type in ("ModelPart", "Instance"):
                    ext = getattr(obj, "extruder", 0)
                    try:
                        ext_num = int(ext)
                    except (ValueError, TypeError):
                        ext_num = 0
                    used_extruders.add(1 if ext_num == 0 else ext_num)

                    extruder_ids = getattr(obj, "extruder_ids", None)
                    if extruder_ids is not None and hasattr(extruder_ids, "size") and extruder_ids.size > 0:
                        for e in np.unique(extruder_ids):
                            if e > 0:
                                used_extruders.add(int(e))

    default_extruder = sorted(used_extruders)[0] if used_extruders else 1

    if num_extruders <= 1:
        mode = "SingleExtruder"
    elif len(used_extruders) > 1:
        mode = "MultiExtruder"
    else:
        mode = "MultiAsSingle"

    return mode, default_extruder


def write_z_gcodes(
    z_gcodes,
    filename: str | Path,
    mode: str = "SingleExtruder",
    default_extruder: int = 1,
) -> None:
    root = ET.Element("custom_gcodes_per_print_z", bed_idx="0")

    for c in z_gcodes:
        c_type = int(getattr(c, "type", 0))
        c_extruder = int(getattr(c, "extruder", 1))

        if mode == "SingleExtruder":
            c_extruder = 1
        elif c_extruder < 1:
            c_extruder = default_extruder

        ET.SubElement(root, "code", {
            "print_z": str(c.z),
            "type": str(c_type),
            "extruder": str(c_extruder),
            "color": getattr(c, "color", "") or "",
            "extra": getattr(c, "extra", "") or "",
            "gcode": getattr(c, "gcode", "") or "",
        })

    ET.SubElement(root, "mode", {"value": mode})

    ET.ElementTree(root).write(filename, encoding="utf-8", xml_declaration=True)


def rgb_to_html_hex(rgb: tuple[float, float, float]) -> str:
    r: int = int(round(rgb[0] * 255))
    g: int = int(round(rgb[1] * 255))
    b: int = int(round(rgb[2] * 255))
    return "#{:02X}{:02X}{:02X}".format(r, g, b)


def generate_full_spectrum_data(pg: Any, cx: Any = None) -> dict:
    physical_colors = [
        pg.filament_color,
        pg.filament_2_color,
        pg.filament_3_color,
        pg.filament_4_color,
        pg.filament_5_color,
    ]
    
    physical_extruders = [
        {
            "color": rgb_to_html_hex(color),
            "id": i + 1
        }
        for i, color in enumerate(physical_colors)
    ]
    
    virtual_extruders = []
    
    if cx is not None:
        from ..infra.blender_bridge import get_inherited_virtual_extruders
        from .. import TYPES_NAME
        ve_list = get_inherited_virtual_extruders(cx, TYPES_NAME)
    else:
        ve_list = [
            {'id': 6 + idx, 'ratios': list(item.ratios), 'inherited': False}
            for idx, item in enumerate(getattr(pg, 'virtual_extruders', []))
        ]

    for ve_item in ve_list:
        idx_id = ve_item['id']
        raw_ratios = list(ve_item['ratios'])
        active = [(i + 1, r) for i, r in enumerate(raw_ratios) if r > 0.0]
        if len(active) > 3:
            active = sorted(active, key=lambda x: x[1], reverse=True)[:3]
            active.sort(key=lambda x: x[0])
        
        total_sum = sum(r for _, r in active)
        if total_sum > 1.0:
            normalized = [(ext, r / total_sum) for ext, r in active]
        else:
            normalized = active
            
        components = [
            {"extruder": ext, "ratio": round(r, 5)}
            for ext, r in normalized
        ]
        
        if total_sum > 0:
            calc_norm = 1.0 if total_sum > 1.0 else total_sum
            r_mix = sum(r * physical_colors[ext - 1][0] for ext, r in normalized) / calc_norm
            g_mix = sum(r * physical_colors[ext - 1][1] for ext, r in normalized) / calc_norm
            b_mix = sum(r * physical_colors[ext - 1][2] for ext, r in normalized) / calc_norm
            virt_color = rgb_to_html_hex((r_mix, g_mix, b_mix)).lower()
        else:
            virt_color = "#000000"
            
        virtual_extruders.append({
            "color": virt_color,
            "components": components,
            "id": idx_id,
            "kind": "fullspectrum"
        })
            
    return {
        "physical_extruders": physical_extruders,
        "version": 1,
        "virtual_extruders": virtual_extruders
    }


def write_full_spectrum_json(pg: Any, filepath: str | Path, cx: Any = None) -> None:
    import json
    data = generate_full_spectrum_data(pg, cx=cx)
    with open(filepath, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=4)


def prepare_3mf(
    filepath: Path,
    geoms: SlicingGroup,
    conf: Any,
    z_gcodes: Any,
    pg: Any = None,
    cx: Any = None,
    *,
    compress: bool = True,
) -> None:
    source_folder = os.path.join(script_dir, 'prusaslicer_3mf')
    with tempfile.TemporaryDirectory() as temp_dir:
        shutil.copytree(source_folder, temp_dir, dirs_exist_ok=True)
        
        os.makedirs(os.path.join(temp_dir, '3D'), exist_ok=True)
        os.makedirs(os.path.join(temp_dir, 'Metadata'), exist_ok=True)

        write_model_xml(geoms, os.path.join(temp_dir, '3D', '3dmodel.model'))

        write_metadata_xml(geoms, os.path.join(temp_dir, 'Metadata', 'Slic3r_PE_model.config'))
        write_wipe_tower_xml(geoms, os.path.join(temp_dir, 'Metadata', 'Prusa_Slicer_wipe_tower_information.xml'))
        mode, default_extruder = determine_custom_gcode_mode_and_extruder(geoms, conf)
        write_z_gcodes(
            z_gcodes,
            os.path.join(temp_dir, 'Metadata', 'Prusa_Slicer_custom_gcode_per_print_z.xml'),
            mode=mode,
            default_extruder=default_extruder,
        )
        conf.write_ini_3mf(os.path.join(temp_dir, 'Metadata', 'Slic3r_PE.config'))

        if pg is not None:
            full_spec = generate_full_spectrum_data(pg, cx=cx)
            if len(full_spec["virtual_extruders"]) > 0:
                import json
                with open(os.path.join(temp_dir, 'Metadata', 'Prusa_Slicer_full_spectrum.json'), 'w', encoding='utf-8') as f:
                    json.dump(full_spec, f, indent=4)

        to_3mf(temp_dir, filepath, compress=compress)