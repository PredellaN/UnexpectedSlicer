from pathlib import Path
import os

def get_bed_size(bed_shape: str) -> tuple[float, float]:
    try:
        coordinates: list[str] = [c.strip() for c in bed_shape.split(',') if c.strip()]
        if not coordinates:
            return 0.0, 0.0

        x_values: list[float] = [float(coord.split('x')[0]) for coord in coordinates]
        y_values: list[float] = [float(coord.split('x')[1]) for coord in coordinates]

        bed_width: float = max(x_values) - min(x_values)
        bed_height: float = max(y_values) - min(y_values)

        return bed_width, bed_height

    except (ValueError, IndexError):
        return 0.0, 0.0

def get_print_stats(gcode: Path) -> tuple[str, str]:
    from ..infra.gcode import parse_gcode_value
    if os.path.exists(gcode):
        print_time: str = (
            parse_gcode_value(gcode, 'estimated printing time \\(normal mode\\)')
            or parse_gcode_value(gcode, 'estimated printing time')
            or ''
        )
        print_weight: str = parse_gcode_value(gcode, 'filament used \\[g\\]') or ''
        return (print_time, print_weight)
    return ('', '')

from typing import Any
def filter_prusaslicer_dict_by_section(dict, section) -> dict[str, Any]:
    return {k.split(":", 1)[1]: v for k, v in dict.items() if ":" in k and k.split(":", 1)[0] == section}