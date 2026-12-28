# Third-Party Notices

GAIA is licensed under the MIT License (see [LICENSE.md](LICENSE.md)). Some GAIA
distributions include the shared libraries below, which stay under their own licence. Unless
an entry says otherwise, that is the GNU Lesser General Public License, version 2.1 or later
(LGPL-2.1-or-later); the full text is in [licenses/LGPL-2.1.txt](licenses/LGPL-2.1.txt).
Unless otherwise specified, GAIA ships each library unmodified and dynamically linked; the source for each is the
published upstream release linked below.

## Lemonade

- **Ships in:** the GAIA desktop app, which carries Lemonade's unmodified embeddable release
  archive. This entry is under the Apache License 2.0, not the LGPL.
- **Copyright:** Copyright the Lemonade contributors.
- **Licence:** https://github.com/lemonade-sdk/lemonade/blob/main/LICENSE
- **Source:** https://github.com/lemonade-sdk/lemonade/releases

## FFmpeg

- **Ships in:** the GAIA desktop installers, inside Electron 45.0.0 (Chromium 156.0.8078.48).
  Electron's own `LICENSES.chromium.html`, installed alongside the app, carries its notice.
- **Copyright:** Copyright (c) the FFmpeg developers.
- **Source:** https://chromium.googlesource.com/chromium/src/+/refs/tags/156.0.8078.48/third_party/ffmpeg/

## Lua 5.4.9

gaiacpp statically links a subset of [Lua](https://www.lua.org/ftp/lua-5.4.9.tar.gz)
for local data transformations. Lua is distributed under the MIT license.

Copyright (C) 1994-2026 Lua.org, PUC-Rio.

Permission is hereby granted, free of charge, to any person obtaining
a copy of this software and associated documentation files (the
"Software"), to deal in the Software without restriction, including
without limitation the rights to use, copy, modify, merge, publish,
distribute, sublicense, and/or sell copies of the Software, and to
permit persons to whom the Software is furnished to do so, subject to
the following conditions:

The above copyright notice and this permission notice shall be
included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY
CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT,
TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
