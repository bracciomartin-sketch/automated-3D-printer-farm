import asyncio
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from stl import mesh
import numpy as np


PRUSASLICER_PATH = r"C:\Program Files\Prusa3D\PrusaSlicer\prusa-slicer-console.exe"
_slicer_sema: asyncio.Semaphore | None = None


def _max_parallel_slices() -> int:
    try:
        n = int(os.getenv("SLICER_MAX_PARALLEL", "3"))
    except ValueError:
        n = 3
    return max(1, n)


def _slicer_semaphore() -> asyncio.Semaphore:
    global _slicer_sema
    if _slicer_sema is None:
        _slicer_sema = asyncio.Semaphore(_max_parallel_slices())
    return _slicer_sema


@dataclass
class _SlicerResult:
    returncode: int
    stdout: str
    stderr: str


def _needs_supports(stdout: str) -> bool:
    return "Detected print stability issues" in stdout or "Consider enabling supports" in stdout


def _write_supports_profile(profile_path: str | Path, dest_path: str) -> None:
    with open(profile_path, "r", encoding="utf-8", errors="ignore") as file:
        lines = [line for line in file if not line.strip().startswith("support_material")]
    lines.append("support_material=1\n")
    with open(dest_path, "w", encoding="utf-8") as file:
        file.writelines(lines)


async def _run_slicer(
    prusaslicer_path: str,
    config_path: str | Path,
    gcode_output: str,
    stl_file: str,
    datadir: str,
) -> _SlicerResult:
    command = [
        str(prusaslicer_path),
        "--datadir",
        datadir,
        "--load",
        str(config_path),
        "--export-gcode",
        "--output",
        str(gcode_output),
        str(stl_file),
    ]
    proc = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout_b, stderr_b = await proc.communicate()
    return _SlicerResult(
        returncode=int(proc.returncode or 0),
        stdout=stdout_b.decode("utf-8", errors="replace"),
        stderr=stderr_b.decode("utf-8", errors="replace"),
    )


async def slice_with_prusaslicer(stl_file, gcode_output, profile_path, prusaslicer_path='PrusaSlicer'):
    """
    Slice an STL into G-code with PrusaSlicer CLI without blocking the event loop.

    Each call uses its own --datadir so two uploads can slice at the same time.
    Automatically enables supports if stability issues are detected.
    """
    async with _slicer_semaphore():
        with tempfile.TemporaryDirectory(prefix="prusa-slicer-") as datadir:
            result = await _run_slicer(
                prusaslicer_path, profile_path, gcode_output, stl_file, datadir
            )
            if result.returncode != 0:
                return False
            if not _needs_supports(result.stdout):
                return True
            supported_profile_path = os.path.join(datadir, "profile_with_supports.ini")
            await asyncio.to_thread(_write_supports_profile, profile_path, supported_profile_path)
            retry = await _run_slicer(
                prusaslicer_path, supported_profile_path, gcode_output, stl_file, datadir
            )
            return retry.returncode == 0


def get_stl_dimensions(stl_file):
    """
    Returns the dimensions of the STL object as (width, depth, height)
    by calculating the bounding box.
    
    Args:
        stl_file (str): Path to STL file.
    
    Returns:
        tuple: (width, depth, height)
    
    Raises:
        ValueError: If the STL file is empty, corrupted, or has no vertices.
    """
    if not os.path.exists(stl_file):
        raise ValueError(f"STL file not found: {stl_file}")

    model = mesh.Mesh.from_file(stl_file)

    # Check for empty mesh (no vertices) - avoids np.min ValueError on zero-size array
    if model.x.size == 0 or model.y.size == 0 or model.z.size == 0:
        raise ValueError("STL file is empty or has no vertices (invalid or corrupted file)")

    min_x = np.min(model.x)
    max_x = np.max(model.x)
    min_y = np.min(model.y)
    max_y = np.max(model.y)
    min_z = np.min(model.z)
    max_z = np.max(model.z)

    width = max_x - min_x
    depth = max_y - min_y
    height = max_z - min_z

    
    return width, depth, height
def _extract_gcode_metadata_sync(gcode_path):
    metadata = {
        "print_time": None,
        "filament_length_mm": None,
        "filament_weight_g": None
    }

    if not os.path.exists(gcode_path):
        return metadata

    with open(gcode_path, 'r', encoding='utf-8', errors='ignore') as file:
        for line in file:
            line = line.strip()

            # Match print time
            match_time = re.search(r";\s*estimated printing time.*=\s*(.+)", line)
            if match_time:
                metadata["print_time"] = match_time.group(1).strip()

            # Match new format: filament used [mm]
            match_length = re.search(r";\s*filament used \[mm\]\s*=\s*([\d.]+)", line)
            if match_length:
                metadata["filament_length_mm"] = float(match_length.group(1))

            # Match new format: filament used [g]
            match_weight = re.search(r";\s*filament used \[g\]\s*=\s*([\d.]+)", line)
            if match_weight:
                metadata["filament_weight_g"] = float(match_weight.group(1))

            # (Optional fallback) Match old format with both mm and g in one line
            match_old = re.search(r"; filament used = ([\d.]+)mm \(([\d.]+)g\)", line)
            if match_old:
                metadata["filament_length_mm"] = float(match_old.group(1))
                metadata["filament_weight_g"] = float(match_old.group(2))

    return metadata


async def extract_gcode_metadata(gcode_path):
    """Extract print time and filament usage from a G-code file without blocking the event loop."""
    return await asyncio.to_thread(_extract_gcode_metadata_sync, gcode_path)

# -----------------------------------------------------------------------------
# UNUSED: slice_split_stl_with_prusaslicer, insert_gcode_*, setup_stl_file
# -----------------------------------------------------------------------------
# def slice_split_stl_with_prusaslicer(
#     stl_file,
#     output_gcode,
#     profile_path,
#     prusaslicer_path='PrusaSlicer.exe'
# ):
#     command = [
#         PRUSASLICER_PATH,
#         stl_file,
#         '--split',
#         '--load', profile_path,
#         '--export-gcode',
#         '--output', output_gcode
#     ]
#     result = subprocess.run(command, capture_output=True, text=True)
#     if result.returncode == 0:
#         return True
#     else:
#         return False
#
# def insert_gcode_after_layer(input_file, output_file, target_layer, custom_gcode):
#     with open(input_file, 'r', encoding='utf-8', errors='ignore') as f:
#         lines = f.readlines()
#     layer_count = 0
#     insert_index = None
#     for i, line in enumerate(lines):
#         if line.strip() == ";LAYER_CHANGE":
#             layer_count += 1
#         if layer_count == target_layer and line.strip() == ";AFTER_LAYER_CHANGE":
#             insert_index = i + 1
#             break
#     if insert_index is not None:
#         lines.insert(insert_index, custom_gcode + '\n')
#         with open(output_file, 'w', encoding='utf-8') as f:
#             f.writelines(lines)
#
# def insert_gcode_before_layer(input_file, output_file, target_layer, custom_gcode):
#     with open(input_file, 'r', encoding='utf-8', errors='ignore') as f:
#         lines = f.readlines()
#     layer_count = 0
#     insert_index = None
#     for i, line in enumerate(lines):
#         if line.strip() == ";LAYER_CHANGE":
#             layer_count += 1
#         if layer_count == target_layer and line.strip() == ";BEFORE_LAYER_CHANGE":
#             insert_index = i + 1
#             break
#     if insert_index is not None:
#         lines.insert(insert_index, custom_gcode + '\n')
#         with open(output_file, 'w', encoding='utf-8') as f:
#             f.writelines(lines)
#
# def insert_gcode_before_end(input_file, output_file, custom_gcode, end_marker=";END gcode for filament"):
#     with open(input_file, 'r', encoding='utf-8', errors='ignore') as f:
#         lines = f.readlines()
#     insert_index = None
#     for i in range(len(lines) - 1, -1, -1):
#         if lines[i].strip().lower() == end_marker.lower():
#             insert_index = i
#             break
#     if insert_index is not None:
#         lines.insert(insert_index+1, custom_gcode + '\n')
#         with open(output_file, 'w', encoding='utf-8') as f:
#             f.writelines(lines)
#
# def setup_stl_file():
#     stl_file = "zortrax_carabiner_three.stl"
#     stl_route = f"test_stl/{stl_file}"
#     gcode_output = f"{stl_file}.gcode"
#     profile_path = "printer_profiles/ender3v2.ini"
#     prusaslicer_binary = r"C:\Program Files\Prusa3D\PrusaSlicer\prusa-slicer-console.exe"
#     width, depth, height = get_stl_dimensions(stl_route)
#     success = slice_with_prusaslicer(stl_route, gcode_output, profile_path, prusaslicer_binary)
#     if success:
#         metadata = extract_gcode_metadata(gcode_output)
#     custom_gcode = "M117 Layer 4 Reached ; Display message on printer \n;THIS IS CUSTOM GCODE. "
#     insert_gcode_before_end(gcode_output, gcode_output, custom_gcode)


# Example usage
if __name__ == "__main__":
    #stl_file = "pi5-case-base.stl"
    stl_file = "Supermarket1-smaller_corner.stl"
    stl_route = f"test_stl/{stl_file}"
    gcode_output = f"{stl_file}.gcode"
    profile_path = "printer_profiles/prusa_mini.ini"
    prusaslicer_binary = r"C:\Program Files\Prusa3D\PrusaSlicer\prusa-slicer-console.exe"  # or full path like "/Applications/PrusaSlicer.app/Contents/MacOS/PrusaSlicer"
    get_stl_dimensions(stl_route)
    

    success = slice_with_prusaslicer(stl_route, gcode_output, profile_path, prusaslicer_binary)
    """if success:
        extract_gcode_metadata(gcode_output)"""
