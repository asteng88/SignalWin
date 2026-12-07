# License & Attribution — UnityCapture Modern

**UnityCapture Modern** is a modified and actively modernized fork of
[UnityCapture](https://github.com/schellingb/UnityCapture) (Copyright (c) 2018 Bernhard Schelling),
which itself is based on [UnityCam](https://github.com/mrayy/UnityCam) (Copyright (c) 2016 MHD Yamen Saraiji).

In accordance with the original project's dual-component licensing, this repository is divided into two separately licensed parts:

1. **Virtual Camera Backends** (`UnityCaptureFilter`, `UnityCaptureMFSource`, `UnityCaptureMFHost`) — **MIT License**
2. **Unity Plugin, Shared IPC & Language Bindings** (`UnityCapturePlugin`, `UnityCaptureLinux`, `shared.inl`, Unity C# UPM package, Python backend) — **zlib License**

*(Note: `Source/streams.h` and `Source/streams.cpp` contain embedded Microsoft DirectShow Base Classes originally Copyright (c) 1992-2001 Microsoft Corporation, preserved intact from upstream `schellingb/UnityCapture`.)*

---

## Part 1: MIT License (Virtual Camera Backends)

Applies to `Source/UnityCaptureFilter.cpp`, `Source/UnityCaptureMFSource.cpp`, `Source/UnityCaptureMFHost.cpp`, `Source/UnityCaptureMFGuids.h`, and compiled `UnityCaptureFilter*.dll`, `UnityCaptureMFSource*.dll`, and `UnityCaptureMFHost.exe` binaries.

```text
UnityCapture Modern (modified fork of Unity Capture)
Copyright (c) 2026 UnityCapture Modern Contributors

Original Unity Capture:
Copyright (c) 2018 Bernhard Schelling

Based on UnityCam (https://github.com/mrayy/UnityCam):
Copyright (c) 2016 MHD Yamen Saraiji

The MIT License (MIT)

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

---

## Part 2: zlib License (Unity Plugin, Linux Backend, Shared IPC & C#/Python Bindings)

Applies to `Source/UnityCapturePlugin.cpp`, `Source/shared.inl`, `Source/Linux/UnityCaptureLinux.c`, `Packages/com.unitycapture.core/**`, `Python/unitycapture_backend.py`, and compiled `UnityCapturePlugin.dll` / `libUnityCapturePlugin.so` binaries.

```text
UnityCapture Modern (modified fork of Unity Capture)
Copyright (c) 2026 UnityCapture Modern Contributors

Original Unity Capture:
Copyright (c) 2018 Bernhard Schelling
Feature contributors:
  Brandon J Matthews (low-level interface for custom texture capture)

Based on UnityCam (https://github.com/mrayy/UnityCam):
Copyright (c) 2016 MHD Yamen Saraiji

This software is provided 'as-is', without any express or implied
warranty.  In no event will the authors be held liable for any damages
arising from the use of this software.

Permission is granted to anyone to use this software for any purpose,
including commercial applications, and to alter it and redistribute it
freely, subject to the following restrictions:

1. The origin of this software must not be misrepresented; you must not
   claim that you wrote the original software. If you use this software
   in a product, an acknowledgment in the product documentation would be
   appreciated but is not required.
2. Altered source versions must be plainly marked as such, and must not be
   misrepresented as being the original software.
3. This notice may not be removed or altered from any source distribution.
```
