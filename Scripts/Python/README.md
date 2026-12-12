# LunaUX Python API

client for [lunaux-decompiler.dev](https://lunaux-decompiler.dev). same as the
[c#](../CSharp) / [rust](../Rust) ones: decompile / disassemble / cfg over https,
no key. **stdlib only**, no pip install — just `urllib` + `json` + `base64`.

one class, [`HttpAPI.py`](./HttpAPI.py):

- `decompile(bytecode, options=None)` -> source
- `disassemble(bytecode)` -> listing
- `cfg(bytecode)` -> json

## usage

```python
from HttpAPI import LunaUXClient

luna = LunaUXClient()

with open("script.luac", "rb") as f:
    bc = f.read() # raw bytecode (bytes)

src = luna.decompile(bc, {"useConst": True})
print(src)

dis = luna.disassemble(bc)
cfg = luna.cfg(bc) # json
```

## notes

- errors raise `LunaError` with `.status` + `.detail` (the server's message, e.g.
  `429` rate limited, `400` bad bytecode).
- point it elsewhere with `LunaUXClient("https://your-host")`.
- server scripts have no bytecode, nothing to decompile.
- same options as the [luau api](../Luau#options), docs on the
  [docs page](https://lunaux-decompiler.dev/documentation).

## local version

[`LocalAPI.py`](./LocalAPI.py) runs the engine **in your process**, offline, no key.
it loads `luna.pyd` / `luna.so` straight from its path with `importlib`, so
it needs the same python version the engine was built for (3.13).

```python
from LocalAPI import LunaUXClient

luna = LunaUXClient("./luna.pyd") # luna.so on linux
src = luna.decompile(bc, {"useConst": True})
dis = luna.disassemble(bc)
cfg = luna.cfg(bc) # json
```

errors raise `LunaError`.

## gui

[`GUI.py`](./GUI.py) is a desktop app on top of `LocalAPI.py`: fully offline,
**tkinter only**, nothing to pip install.

```
python GUI.py                # or: python GUI.py script.luauc
```

- put `luna.pyd` / `luna.so` next to `GUI.py`, or pick it with **Browse…**
  (same python version as the engine, 3.13).
- open a `.luauc` / `.luac` / `.bin` file, or paste base64 / hex bytecode.
- modes: decompile, disassemble, cfg (pretty-printed json).
- every decompile option as a checkbox (hover for a description).
- output has line numbers, luau highlighting, find (`ctrl+f`, `f3`), copy, save.
- shortcuts: `f5` run, `ctrl+o` open, `ctrl+s` save.
- engine path, mode and options are remembered in `~/.lunaux_gui.json`.
- linux needs tk installed (`sudo apt install python3-tk` on debian/ubuntu).

### places (.rbxlx / .rbxmx)

open a `.rbxlx` / `.rbxmx` in the gui (or use [`PlaceExport.py`](./PlaceExport.py))
and it exports the whole place as a folder tree, every script decompiled:

```
MyPlace/
  Workspace/Map/Door/            <- every instance is a folder, same place in the tree
  Workspace/Map/DoorScript.server.luau
  ReplicatedStorage/Util.luau    <- ModuleScript
  ReplicatedStorage/Util/Inner.luau   <- children of a script go in a folder next to it
  StarterPlayer/StarterPlayerScripts/Client.client.luau
MyPlace.decompiled.rbxlx         <- optional: same place, sources replaced by decompiled code
```

- `Script` -> `.server.luau`, `LocalScript` -> `.client.luau`, `ModuleScript` -> `.luau`.
- a script's `Source` can hold bytecode as raw bytes or base64; both are decompiled.
  plain source is written as is. identical bytecode is only decompiled once.
- names that windows can't use are cleaned up (`bad:name?` -> `bad_name_`),
  duplicate siblings get ` (2)`, ` (3)`…
- option to skip folders with no scripts in them.
- binary `.rbxl` / `.rbxm` aren't supported: save as xml first.

```
python PlaceExport.py MyPlace.rbxlx [out_dir] [--engine luna.pyd] [--no-rbxlx] [--skip-empty]
```


## links

- web: [lunaux-decompiler.dev](https://lunaux-decompiler.dev)
- docs: [lunaux-decompiler.dev/documentation](https://lunaux-decompiler.dev/documentation)
- discord: [discord.gg/2mJUD4XDDT](https://discord.gg/2mJUD4XDDT)
