# UnexpectedSlicer

![release_gfx](https://github.com/user-attachments/assets/c007e2e3-9dcc-4331-bfc3-5b0887a55834)

## Overview
This Blender add-on integrates PrusaSlicer directly within Blender, allowing for seamless 3D model slicing and export to G-code without leaving the Blender environment.

<img width="480" alt="image" src="https://github.com/user-attachments/assets/2a125b07-2967-49cc-a4ae-4aabeb1a0bcf" />

## Features
Slice models and open them in PrusaSlicer directly from Blender.

- **Profile Management & Search**: Searchable text fields for Printer, Filament, and Print configurations with automatic compatibility filtering based on the selected (or inherited) printer. Import configurations from a folder containing PrusaSlicer `.ini` files (exported via *File > Export > Export Config* or sourced online).
- **Collection-Based Slicing & Inheritance**: Settings, overrides, and virtual extruders are stored at the collection level and inherited by child collections, making it easy to manage different printers and variants in the same `.blend` file.
- **3MF Export & Slicing**: Export selections directly as `.3mf` files, slice to disk (saved in the same folder as your `.blend` file), slice to a chosen folder, open in PrusaSlicer, or slice directly to USB devices.

<img src="https://github.com/user-attachments/assets/22bf57ed-fedd-4bf5-827a-df8ac76a361c" width="480">

- **Searchable Configuration Overrides**: Customize slicing parameters using searchable overrides with full labels without modifying the original configuration files.
<img width="480" alt="image" src="https://github.com/user-attachments/assets/e9d4687d-829f-4d9e-81fe-922465633f14" />

- **Pauses, Color Changes & Custom G-Code**: Add pauses, color changes (with per-extruder selection and target color), and custom G-code commands at specific layers or heights.

<img width="480" alt="image" src="https://github.com/user-attachments/assets/09c8280e-e59f-410a-9e24-9f245ce99ef3" />

- **Multi-Material Slicing & Virtual Extruders**: Assign individual objects to up to 5 extruders with custom colors, or define **Virtual Extruders** (E6+) mixing ratios of the base extruders. Inherited virtual extruders are displayed on child collections.

<img width="480" alt="image" src="https://github.com/user-attachments/assets/54e6ab1f-32cc-44be-8459-a655573cf279" />

<img width="480" alt="image" src="https://github.com/user-attachments/assets/765715ca-ea48-4a02-850d-202b12ef01ab" />

- **Object Roles & Instancing**: Set objects as *Part*, *Negative Volume*, *Modifier*, *Support Blocker*, *Support Enforcer*, *Instance* (linked copy referencing another object), or *Ignore*. Modifier parameters can also be assigned directly to parts and modifiers.
- **Mesh Attribute Painting**: Paint multi-material and slicing attributes directly on mesh faces:
  - `extruder_id` (Face domain) to paint each triangle with an extruder.
  - `support_enforce` and `support_block` (Face domain, boolean) to paint custom supports.
  - `fuzzy_skin` (Face domain, boolean) to paint fuzzy skin regions.
- **Wipe Tower Panel**: Choose between *Auto* (places the wipe tower 2 cm above the top-left of the model), manual XY *Coordinates* and rotation, or *Object Picker* to drive the wipe tower position and rotation from a Blender object.

<img width="480" alt="image" src="https://github.com/user-attachments/assets/c7049c5b-4e7b-44af-b21a-efe34c8aa339" />

<img width="480" alt="image" src="https://github.com/user-attachments/assets/270c25c4-0717-4803-b861-38bf7a78211f" />

- **Physical Printers (Remote Control)**: Monitor status, temperatures, and progress, send prints, and pause/resume/stop jobs on Creality, PrusaLink, and Moonraker printers.

<img width="480" height="646" alt="image" src="https://github.com/user-attachments/assets/5fc503d9-c6c0-49b2-bcc5-42951745a266" />

- **Internal G-Code Preview**: Preview G-code and binary G-code (`.bgcode`, via `pybgcode`) directly inside Blender with Z-range sliders, per-feature visibility toggles (including Gap Fill), and view modes for *Feature Type*, *Height (mm)*, *Width (mm)*, *Fan speed (%)*, and *Temperature (C)*.
<img width="1024" alt="image" src="https://github.com/user-attachments/assets/b47846b2-a69a-4ed5-b392-5aaba5f592b2" />

- **Bundled Prusa Profiles**: PrusaSlicer profiles for Prusa printers are bundled for convenience. Non-Prusa profiles can be found at https://github.com/prusa3d/PrusaSlicer-settings-non-prusa-fff.
- **Custom Config Bundling**: Bundle your configuration with the addon to distribute it in your workplace or lab by exporting the configuration and placing it in the root folder as `bundled_conf.json` (manifest reloads automatically on addon registration).

## Installation
- Clone or download this repository.
- Open Blender and go to Edit > Preferences > Add-ons > arrow on the top-right corner > Install from Disk.
- Click Install and select the `.zip` file of the add-on matching your platform (`linux_x64`, `macos_arm64`, or `windows_x64`).
- Enable the add-on in the preferences.
- In the add-on preferences also specify the path to the PrusaSlicer executable. Commands (such as `flatpak run`) are also supported.

## Usage
- Select the objects to slice in Blender.
- Find the slicing section in the Collection menu.
- Select the configurations, and add any overrides, virtual extruders, or pause/color changes.
- Click "Slice and Preview" to generate and preview the G-code (it will be saved in the same folder as the `.blend` file), "Open with PrusaSlicer" to export and open the model in the PrusaSlicer UI, or use the adjacent file browser buttons to slice or export a `.3mf` to a chosen folder.

## Requirements
- Blender 4.3.0 or higher.
- PrusaSlicer installed and accessible from the command line.

## Troubleshooting
- Flatpak PrusaSlicer is automatically invoked with `--filesystem=/tmp` so it can access temporary files. If using another sandboxed PrusaSlicer setup, ensure it is allowed to write temporary files (on Linux, `/tmp`). When using Flatpak, you can also configure permissions with Flatseal.

## License
This project is licensed under GPL-3.0.
Prusaslicer (Licensed under AGPL-3.0) profiles for Prusa printers are bundled together with the addon; a copy of the license is provided.
