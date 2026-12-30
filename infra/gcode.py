import mmap
import os
import tempfile
import numpy as np
import re

BGCODE_MAGIC = b'GCDE'

def is_bgcode(path) -> bool:
    if str(path).lower().endswith('.bgcode'):
        return True
    try:
        with open(path, 'rb') as f:
            return f.read(4) == BGCODE_MAGIC
    except OSError:
        return False

def _bgcode_to_ascii_temp(path) -> str:
    import pybgcode

    fd, temp_path = tempfile.mkstemp(suffix='.gcode')
    os.close(fd)

    infile = None
    outfile = None
    try:
        infile = pybgcode.open(str(path), 'rb')
        if not pybgcode.is_open(infile):
            raise OSError(f"Failed to open binary gcode file: {path}")
        outfile = pybgcode.open(temp_path, 'wb')
        if not pybgcode.is_open(outfile):
            raise OSError(f"Failed to open temporary file for gcode conversion: {temp_path}")

        res = pybgcode.from_binary_to_ascii(infile, outfile, verify_checksum=True)
        if res != pybgcode.EResult.Success:
            raise ValueError(f"Failed to decode binary gcode: {pybgcode.translate_result(res)}")
        return temp_path
    except Exception:
        if os.path.exists(temp_path):
            os.remove(temp_path)
        raise
    finally:
        if outfile is not None and pybgcode.is_open(outfile):
            pybgcode.close(outfile)
        if infile is not None and pybgcode.is_open(infile):
            pybgcode.close(infile)

labels = [
    'Perimeter', #1
    'External perimeter', #2
    'Overhang perimeter', #3
    'Internal infill', #4
    'Solid infill', #5
    'Top solid infill', #6
    'Bridge infill', #7
    'Skirt/Brim', #8
    'Custom', #9
    'Support material', #10
    'Support material interface', #11
    'Gap fill', #12
    'Ironing', #13
]

class SegmentData():
    def __init__(self, n):
        self.length: int = n
        self.seg_count: int = 0
        self.pos = np.zeros((n, 3), dtype=np.float32)
        self.width = np.zeros((n), dtype=np.float16)
        self.height = np.zeros((n), dtype=np.float16)
        self.fan_speed = np.zeros((n), dtype=np.float16)
        self.temperature = np.zeros((n), dtype=np.float16)
        self.speed = np.zeros((n), dtype=np.float32)
        self.extrusion = np.zeros((n), dtype=np.float16)
        self.feature_type = np.zeros((n), dtype=np.uint8)
        self.extruder = np.zeros((n), dtype=np.uint8)
        self.pt_id_of_seg = np.full((n, 2), -1, dtype=np.int64)
        self.line_no = np.zeros((n), dtype=np.int32)
        self.retraction_pos = np.zeros((0, 3), dtype=np.float32)
        self.retraction_line_no = np.zeros((0,), dtype=np.int32)
        self.gcode_lines: list[str] = []
        self.extruder_colors: list[str] = []

def parse_gcode(path) -> SegmentData:
    if os.path.getsize(path) == 0:
        return SegmentData(0)

    temp_ascii_path = None
    parse_path = path
    if is_bgcode(path):
        temp_ascii_path = _bgcode_to_ascii_temp(path)
        parse_path = temp_ascii_path

    try:
        if os.path.getsize(parse_path) == 0:
            return SegmentData(0)

        with open(parse_path, "rb") as f:
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                x: float = .0
                y: float = .0
                z: float = .0
                prev_e: float = .0
                relative_e: bool = True
                in_retraction: bool = False
                width: float = .0
                height: float = .0
                temp: float = .0
                fan: float = .0
                feedrate: float = .0
                feature_type: int = 0
                extruder: int = 0

                width_i: int = 0
                height_i: int = 0
                temp_i: int = 0
                fan_i: int = 0
                feature_type_i: int = 0
                extruder_i: int = 0

                i: int = 0
                retraction_pos: list[tuple[float, float, float]] = []
                retraction_line: list[int] = []

                pattern = re.compile(rb'(([^\s;]+)(?:[ \t]+[^\s;]+)*|;.+)', flags=re.ASCII)
                # group(1): full command line (without comment) or comment
                # group(2): command word (None for comment lines)

                raw_data = mm[:]
                nl_pos = np.flatnonzero(np.frombuffer(raw_data, dtype=np.uint8) == 10)
                matches = list(pattern.finditer(raw_data))
    finally:
        if temp_ascii_path and os.path.exists(temp_ascii_path):
            os.remove(temp_ascii_path)

    gcode_lines = raw_data.decode('utf-8', errors='replace').splitlines()
    g1_count = sum(1 for m in matches if m.group(2) == b'G1')
    mesh = SegmentData(g1_count)
    mesh.gcode_lines = gcode_lines

    ext_col_match = re.search(rb'^;? ?extruder_colour ?= ?(.+)$', raw_data, re.MULTILINE)
    if ext_col_match:
        raw_cols = ext_col_match.group(1).decode('utf-8', errors='replace').strip()
        mesh.extruder_colors = [c.strip() for c in raw_cols.split(';') if c.strip()]

    for match in matches:
        m0 = match.group(1)
        m1 = match.group(2)
        if m1 == b'G1':
            prev_x, prev_y, prev_z = x, y, z
            has_xy = False
            e_raw: float | None = None
            for tok in m0.split()[1:]:
                code = tok[0]
                if code == 88:  # X
                    try:
                        x = float(tok[1:])
                        has_xy = True
                    except ValueError:
                        pass
                elif code == 89:  # Y
                    try:
                        y = float(tok[1:])
                        has_xy = True
                    except ValueError:
                        pass
                elif code == 90:  # Z
                    try:
                        z = float(tok[1:])
                    except ValueError:
                        pass
                elif code == 69:  # E
                    try:
                        e_raw = float(tok[1:])
                    except ValueError:
                        pass
                elif code == 70:  # F
                    try:
                        feedrate = float(tok[1:])
                    except ValueError:
                        pass
            mesh.pos[i] = x, y, z

            line_no = int(np.searchsorted(nl_pos, match.start(), side='right'))
            if e_raw is not None:
                e_delta = e_raw if relative_e else (e_raw - prev_e)
                prev_e = e_raw
                mesh.extrusion[i] = e_delta
                if e_delta < -1e-6:
                    if not in_retraction:
                        rx, ry, rz = (prev_x, prev_y, prev_z) if has_xy else (x, y, z)
                        retraction_pos.append((rx, ry, rz))
                        retraction_line.append(line_no)
                        in_retraction = True
                elif e_delta > 1e-6:
                    in_retraction = False
            mesh.speed[i] = feedrate / 60.0

            mesh.pt_id_of_seg[i] = i - 1, i
            mesh.line_no[i] = line_no
            
            i += 1
            continue

        if m1 == b'M82':
            relative_e = False
            continue

        if m1 == b'M83':
            relative_e = True
            continue

        if m1 == b'G92':
            for tok in m0.split()[1:]:
                if tok[0] == 69:  # E
                    try:
                        prev_e = float(tok[1:])
                    except ValueError:
                        pass
            continue

        if m1 == b'G10':
            if not in_retraction:
                retraction_pos.append((x, y, z))
                retraction_line.append(int(np.searchsorted(nl_pos, match.start(), side='right')))
                in_retraction = True
            continue

        if m1 == b'G11':
            in_retraction = False
            continue

        if (
            m1
            and len(m1) >= 2
            and m1[0:1] == b'T'
            and m1[1:].isdigit()
            and (match.start() == 0 or raw_data[match.start() - 1] == 10)
        ):
            tool_idx = int(m1[1:])
            if 0 <= tool_idx < 32:
                mesh.extruder[extruder_i:i] = extruder
                extruder_i = i
                extruder = tool_idx
            continue

        if m0[:6] == b';TYPE:':
            mesh.feature_type[feature_type_i:i] = feature_type

            feature_type_i = i
            txt = m0[6:].decode(errors="replace").strip()
            feature_type = labels.index(txt) if txt in labels else 0
            continue
            
        if m0[:7] == b';WIDTH:':
            mesh.width[width_i:i] = width
            
            width_i = i
            width = float(m0[7:])
            continue

        if m0[:8] == b';HEIGHT:':
            mesh.height[height_i:i] = height

            height_i = i
            height = float(m0[8:])
            continue

        if m1 and m1[:4] == b'M106':
            mesh.fan_speed[fan_i:i] = fan

            fan_i = i
            for tok in m0.split()[1:]:
                if tok[0] == 83:  # S
                    try:
                        fan = max(0.0, min(100.0, float(tok[1:]) * (100.0 / 255.0)))
                    except ValueError:
                        pass
            continue

        if m1 and m1[:4] == b'M107':
            mesh.fan_speed[fan_i:i] = fan

            fan_i = i
            fan = 0.0
            continue

        if m1 and m1[:4] in (b'M104', b'M109'):
            mesh.temperature[temp_i:i] = temp

            temp_i = i
            for tok in m0.split()[1:]:
                if tok[0] == 83:  # S
                    try:
                        temp = float(tok[1:])
                    except ValueError:
                        pass
            continue

    if i > 0:
        mesh.pt_id_of_seg[0] = 0, 0
    mesh.feature_type[feature_type_i:i] = feature_type
    mesh.extruder[extruder_i:i] = extruder
    mesh.width[width_i:i] = width
    mesh.height[height_i:i] = height
    mesh.fan_speed[fan_i:i] = fan
    mesh.temperature[temp_i:i] = temp
    mesh.seg_count = i
    if retraction_pos:
        mesh.retraction_pos = np.asarray(retraction_pos, dtype=np.float32)
        mesh.retraction_line_no = np.asarray(retraction_line, dtype=np.int32)

    return mesh

from typing import Any
from pathlib import Path

def parse_gcode_value(file_path, name) -> str | None:
    pattern = re.compile(rb'^;? ?' + name.encode('utf-8') + rb' ?= ?(.+)$', re.MULTILINE)
    path = Path(file_path)
    if not path.exists():
        return None

    file_size = path.stat().st_size
    with open(path, 'rb') as file:
        # Check header first (BGCode and files with metadata at the top)
        header_size = min(file_size, 1024 * 1024)
        header = file.read(header_size)
        matches = pattern.findall(header)
        if matches:
            return matches[-1].decode('utf-8', errors='replace').strip()

        # Check footer next (Standard ASCII GCode stores metadata at the end)
        if file_size > header_size:
            footer_size = min(file_size, 1024 * 1024)
            file.seek(file_size - footer_size)
            footer = file.read(footer_size)
            matches = pattern.findall(footer)
            if matches:
                return matches[-1].decode('utf-8', errors='replace').strip()

        # Fallback for full scan on small-medium files
        if file_size <= 10 * 1024 * 1024:
            file.seek(0)
            full_content = file.read()
            matches = pattern.findall(full_content)
            if matches:
                return matches[-1].decode('utf-8', errors='replace').strip()

    return None
