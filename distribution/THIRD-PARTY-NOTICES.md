# Third-party notices — draft, incomplete
Fly Watcher original source: MIT, see root LICENSE. Third-party software retains its own licences and copyright notices.
Audit the exact distributed image, including Debian packages, transitive Python packages, base Python, browser components and optional downloaded extensions. See audit artifacts inventory.txt, python-licenses.json, debian-notices.tar.gz, sbom.cdx.json and ffmpeg-build.txt. These artifacts are evidence, not complete compliance.
Initial licence mapping (verify exact installed metadata):
- FastAPI, Uvicorn, aiortc: BSD-3-Clause; websockets: BSD-3-Clause; python-xlib: LGPL; PyAV: BSD-3-Clause; Pillow: HPND-style licence. Verify licence texts and versions, not only classifiers.
- Firefox: MPL 2.0 and component-specific licences; Chromium: BSD-style plus many component-specific terms; coturn: BSD-style; PulseAudio: LGPL/GPL components; Debian utilities, X11, Openbox, fonts and libraries: mixed terms.
- FFmpeg: LGPL or GPL depending on configure flags and linked components. Debian build must be inspected. See https://ffmpeg.org/legal.html . Exact corresponding source, patches, build instructions and applicable licences must be made available as required. Review every copyleft package similarly, including base image and bundled dependencies. Upstream homepages alone are not sufficient evidence.
- Preserve actual copyright/licence texts and produce a source manifest with exact package/source versions and retrievable corresponding source. Verify availability before release, include Python package notices, and review extension distribution independently.
No blanket claim that the entire Docker image is MIT. Do not publish stable until notices and corresponding-source obligations are fulfilled.
