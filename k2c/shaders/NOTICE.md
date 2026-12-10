# Third-party notice for `k2c/shaders`

Part of this package is derived from **portmaster-unity**
(<https://github.com/wild1walker/portmaster-unity>), used under the MIT licence below. It is
not a dependency: the derived parts were rewritten in Python for Unity 6000.x.

| File in this package | Derived from | What |
|---|---|---|
| `glparams.py` | `setup-rs/crates/shaderx/src/bindings.rs` (`gl_bindings`, `gl_globals_layout`) | the rules by which Unity's GL compiler builds a GL program's parameter entry from its text: `$Globals` layout, alignment, ordering, uniform blocks and texture bindings |

`blob.py` was written from the Shader objects in the Unity editor's resource files; its
description of the blob layout agrees with portmaster-unity's `setup-rs/crates/shaderx/src/blob.rs`
and `docs/port/shaders.md`, which were consulted while writing it. No code was taken from them.

The rest of the package (the MSL parser and translator, the conversion of Shader objects, the
convention rewrites, the define sets and the validator wrapper) is original to this project and
licensed under the AGPL-3.0-or-later, as is the Python code of `glparams.py` as a whole.

## portmaster-unity licence

```
MIT License

Copyright (c) 2026 wild1walker

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
