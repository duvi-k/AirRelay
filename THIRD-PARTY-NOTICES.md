# Third-party notices

AirRelay is built from the packages below. Each remains under its own license;
this file records the components that are redistributed inside a release build.
Full license texts are collected in the `licenses/` folder of every release
(the build copies them out of the installed environment) and in the installed
program folder.

| Component | Version | License | Upstream |
| --- | --- | --- | --- |
| pyatv | 0.18.0 | MIT | https://github.com/postlund/pyatv |
| PyAudioWPatch | 0.2.12.8 | Apache-2.0 | https://github.com/s0d3s/PyAudioWPatch |
| audioop-lts | 0.2.2 | PSF-2.0 | https://github.com/AbstractUmbra/audioop |
| pycaw | 20260927 | MIT | https://github.com/AndreMiras/pycaw |
| comtypes | 1.4.17 | MIT | https://github.com/enthought/comtypes |
| customtkinter | 5.2.2 | CC0-1.0 | https://github.com/TomSchimansky/CustomTkinter |
| pystray | 0.19.5 | **LGPL-3.0** | https://github.com/moses-palmer/pystray |
| pillow | 12.3.0 | MIT-CMU | https://python-pillow.org |
| srptools | 1.0.1 | BSD-3-Clause | https://github.com/cocagne/pysrp |
| zeroconf | 0.154.0 | **LGPL-2.1-or-later** | https://github.com/python-zeroconf/python-zeroconf |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause | https://github.com/pyca/cryptography |
| cffi | 2.1.1 | MIT-0 | https://github.com/python-cffi/cffi |
| pycparser | 3.12 | BSD-3-Clause | https://github.com/eliben/pycparser |
| aiohttp | 3.14.5 | Apache-2.0 AND MIT | https://github.com/aio-libs/aiohttp |
| aiosignal | 1.4.0 | Apache-2.0 | https://github.com/aio-libs/aiosignal |
| aiohappyeyeballs | 2.7.1 | PSF-2.0 | https://github.com/aio-libs/aiohappyeyeballs |
| frozenlist | 1.8.0 | Apache-2.0 | https://github.com/aio-libs/frozenlist |
| multidict | 7.2.1 | Apache-2.0 | https://github.com/aio-libs/multidict |
| propcache | 0.5.4 | Apache-2.0 | https://github.com/aio-libs/propcache |
| yarl | 1.25.1 | Apache-2.0 | https://github.com/aio-libs/yarl |
| attrs | 26.1.0 | MIT | https://github.com/python-attrs/attrs |
| pydantic | 2.14.3 | MIT | https://github.com/pydantic/pydantic |
| pydantic_core | 2.50.4 | MIT | https://github.com/pydantic/pydantic-core |
| annotated-types | 0.8.0 | MIT | https://github.com/annotated-types/annotated-types |
| typing_extensions | 4.16.0 | PSF-2.0 | https://github.com/python/typing_extensions |
| typing_inspection | 0.4.5 | MIT | https://github.com/pydantic/typing-inspection |
| protobuf | 7.36.2 | BSD-3-Clause | https://github.com/protocolbuffers/protobuf |
| certifi | 2026.10.23 | **MPL-2.0** | https://github.com/certifi/python-certifi |
| charset-normalizer | 3.5.2 | MIT | https://github.com/jawah/charset_normalizer |
| idna | 3.20 | BSD-3-Clause | https://github.com/kjd/idna |
| ifaddr | 0.2.0 | MIT | https://github.com/pydron/ifaddr |
| psutil | 7.2.2 | BSD-3-Clause | https://github.com/giampaolo/psutil |
| chacha20poly1305-reuseable | 0.13.2 | Apache-2.0 OR BSD-3-Clause | https://github.com/oconnor663/chacha20poly1305-reuseable |
| miniaudio | 1.72 | MIT | https://github.com/irmen/pyminiaudio |
| six | 1.17.0 | MIT | https://github.com/benjaminp/six |
| darkdetect | 0.8.0 | BSD-3-Clause | https://github.com/albertosottile/darkdetect |
| PyInstaller (bootloader) | 6.22.3 | GPL-2.0-or-later with the PyInstaller bootloader exception | https://pyinstaller.org |

## LGPL components

`pystray` (LGPL-3.0) and `zeroconf` (LGPL-2.1-or-later) are redistributed
**unmodified** inside the frozen build.

The full license texts are shipped in `licenses/`. Because the complete build is
reproducible from the published source (`requirements.txt`, `packaging/AirRelay.spec`,
`build_release.ps1`), anyone may rebuild this application against a modified
version of either library, which is how the replacement requirement is met. The
corresponding library source is available at the upstream URLs above.

If you redistribute AirRelay, keep this file, the `licenses/` folder and the
`LICENSE` file next to the program.

## MPL-2.0 component

`certifi` is redistributed unmodified; its license text is in `licenses/`.
