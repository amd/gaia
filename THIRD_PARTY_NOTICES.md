# Third-Party Notices

GAIA is licensed under the MIT License (see [LICENSE.md](LICENSE.md)). Some GAIA
distributions include the shared libraries below, which stay under their own licence. Unless
an entry says otherwise, that is the GNU Lesser General Public License, version 2.1 or later
(LGPL-2.1-or-later); the full text is in [licenses/LGPL-2.1.txt](licenses/LGPL-2.1.txt).
GAIA ships each library unmodified and dynamically linked; the source for each is the
published upstream release linked below.

## Lemonade

- **Ships in:** the GAIA desktop app, which carries Lemonade's unmodified embeddable release
  archive. This entry is under the Apache License 2.0, not the LGPL.
- **Copyright:** Copyright the Lemonade contributors.
- **Licence:** https://github.com/lemonade-sdk/lemonade/blob/main/LICENSE
- **Source:** https://github.com/lemonade-sdk/lemonade/releases

## Offline HTML preview

The desktop core includes Playwright for Python under Apache License 2.0.
Its driver carries Node.js and the corresponding notices in
`playwright/driver/LICENSE`, `playwright/driver/package/LICENSE`,
`playwright/driver/package/NOTICE` and
`playwright/driver/package/ThirdPartyNotices.txt`. The preview uses an installed
browser. It also includes greenlet under the MIT and PSF licences. Both
packages include licence files in their distribution metadata.

- [Playwright for Python source](https://github.com/microsoft/playwright-python)
- [greenlet source](https://github.com/python-greenlet/greenlet)

## FFmpeg

- **Ships in:** the GAIA desktop installers, inside Electron 45.0.0 (Chromium 156.0.8078.48).
  Electron's own `LICENSES.chromium.html`, installed alongside the app, carries its notice.
- **Copyright:** Copyright (c) the FFmpeg developers.
- **Source:** https://chromium.googlesource.com/chromium/src/+/refs/tags/156.0.8078.48/third_party/ffmpeg/

