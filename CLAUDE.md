# LunaUX Decompiler

Luau bytecode decompiler. The engine itself is closed source and ships separately
as `luna.pyd` (Windows) / `luna.so` (Linux), built for **Python 3.13**; it is not
in this repo (get it from lunaux-decompiler.dev/download).

## Layout

- `Scripts/<Language>/` - API clients. `HttpAPI.*` calls lunaux-decompiler.dev,
  `LocalAPI.*` loads the local engine.
- `Scripts/Python/GUI.py` - offline tkinter desktop app on top of `LocalAPI.py`
  (decompile / disassemble / CFG, all decompile options, place export).
- `Scripts/Python/PlaceExport.py` - exports a `.rbxlx`/`.rbxmx` as a folder tree
  mirroring the instance hierarchy, each script decompiled (also a CLI).
- `Tests/Binary/*.luauc` - sample bytecode; `Tests/Decompile` and
  `Tests/Disassembly` hold the expected output for each.

## Running

```
cd Scripts/Python
py -3.13 GUI.py                      # luna.pyd must sit next to GUI.py
py -3.13 PlaceExport.py Place.rbxlx --engine luna.pyd
```

## Conventions

- Python scripts are stdlib only (no pip dependencies).
- Decompile option names and defaults mirror the table in `README.md`; keep
  `OPTIONS` in `GUI.py` in sync with it.
- Without the real engine, test with a stand-in module: any `.py` file defining
  `decompile_bytecode(bytes, dict)`, `disassemble_bytecode(bytes)` and
  `generate_cfg(bytes)` can be passed as the engine path.
