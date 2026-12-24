# Acknowledgments

Odysseus stands on the shoulders of a lot of open-source work. This file
credits the projects whose code, assets, or designs are included in or
adapted by MyAI, and notes their licenses. Paths in this file name the
original layout: `static/` is now `myai/web/`, `src/` is `myai/engine/`,
`core/` is `myai/base/`, `routes/` is `myai/api/` and `services/` is
`myai/services/`.

Please report missing or incorrect attribution in an issue.

## Scope and MyAI provenance

This is the acknowledgment file shipped with the standalone MyAI repository.
The public Odysseus reference point is
[`odysseus-dev/odysseus@cf4e240ad1622da6a904f496b19d656a2b9c6393`](https://github.com/odysseus-dev/odysseus/commit/cf4e240ad1622da6a904f496b19d656a2b9c6393).
The files were taken over on 2026-11-09 and are changed by MyAI since then.
This source release is a snapshot without MyAI's internal development
history; the former lists `ODYSSEUS_ADAPTATIONS.json` and `ODYSSEUS_INTAKE.json`
(changes and original file hashes) are not part of it (see
[NOTICE.md](../NOTICE.md)). The application uses the in-tree files; nothing is
loaded from another repository.

---

## Adapted / borrowed code

Portions of this project were adapted from other open-source repositories.
Their original authors retain copyright over the adapted portions, under the
licenses noted below.

The sources below are under permissive licenses (MIT / Apache-2.0), which permit
this use as long as their original copyright and license notices are preserved.
The full license texts are kept in this directory.

- **[opencode](https://github.com/anomalyco/opencode)** — open-source AI coding
  agent (originally [opencode-ai/opencode](https://github.com/opencode-ai/opencode),
  archived Sep 2025; now maintained at `anomalyco/opencode`). Copyright © the
  opencode authors. **MIT License.** Adapted for agent-loop / tool-execution
  patterns and UI concepts (now `myai/engine/agent_loop.py`,
  `myai/engine/tool_execution.py` and `myai/engine/agent_tools/`). License text:
  [`opencode-MIT-LICENSE.txt`](opencode-MIT-LICENSE.txt).
- **[llmfit](https://github.com/AlexsJones/llmfit)** by **Alex Jones** — the
  engine behind the Cookbook's model download / serve / "What Fits?" feature.
  Copyright © Alex Jones. **MIT License.** The Odysseus starting point adapted
  it in `services/hwfit/` (hardware detection, quant-aware fit scoring, model
  catalog), `routes/cookbook_*.py`, `routes/hwfit_routes.py`,
  `static/js/cookbook*.js` and the Cookbook integration. Those files are no
  longer part of MyAI; notice and license text
  ([`llmfit-MIT-LICENSE.txt`](llmfit-MIT-LICENSE.txt)) stay because the
  starting point carried them.
- **[Tongyi DeepResearch](https://github.com/Alibaba-NLP/DeepResearch)** by
  **Alibaba-NLP / Tongyi Lab** — the multi-step deep-research agent pipeline.
  Copyright © Alibaba-NLP / Tongyi Lab. **Apache-2.0.** Adapted for Odysseus's
  Deep Research feature (now `myai/engine/deep_research.py`,
  `myai/engine/goal_based_extractor.py`, `myai/engine/research_utils.py` and
  `myai/services/search/`). Full text in
  [`DeepResearch-Apache-2.0.txt`](DeepResearch-Apache-2.0.txt).

---

## Services mentioned by the upstream project (not included here)

The original Odysseus project acknowledged these services as images pulled by
its `docker-compose.yml`. This standalone intake does not include that compose
file or the images. They are retained as upstream ecosystem attributions, not
as distributions made by MyAI.

| Service | Image | Purpose | License |
|---|---|---|---|
| [SearXNG](https://github.com/searxng/searxng) | `searxng/searxng:2026.5.31-7159b8aed` (tag from the upstream compose file) | Default metasearch backend | AGPL-3.0 |
| [ChromaDB](https://github.com/chroma-core/chroma) | `chromadb/chroma:latest` | Vector store for memory / RAG | Apache-2.0 |
| [ntfy](https://github.com/binwiederhier/ntfy) | `binwiederhier/ntfy` | Push notifications (self-hosted reminders) | Apache-2.0 / GPL-2.0 |

## Bundled front-end libraries

Vendored in `myai/web/lib/` and served directly (digests, versions and sources: [`web/SOURCES.json`](web/SOURCES.json)):

| Library | Purpose | License |
|---|---|---|
| [highlight.js](https://github.com/highlightjs/highlight.js) v11.9.0 | Code syntax highlighting | BSD-3-Clause |
| [Apache ECharts](https://echarts.apache.org/) 6.1.0 | Local charts from table data | Apache-2.0 |
| [ZRender](https://github.com/ecomfe/zrender) 6.1.0 (inside ECharts) | Drawing engine for the charts | BSD-3-Clause |
| [xterm.js](https://github.com/xtermjs/xterm.js) 6.0.0 with its fit addon 0.11.0 (`lib/xterm/`) | Shows the Terminal | MIT |
| [SheetJS / xlsx](https://github.com/SheetJS/sheetjs) (`xlsx.full.min.js`) | Spreadsheet (`.xlsx`) read/write | Apache-2.0 |
| [docx](https://github.com/dolanmiu/docx) 9.16.2 (`docx.umd.min.js`, `docx.charts.umd.js`) | Generate `.docx` documents with editable charts | MIT |
| [mammoth.js](https://github.com/mwilliamson/mammoth.js) | Convert `.docx` → HTML | BSD-2-Clause |
| [html2pdf.js](https://github.com/eKoopmans/html2pdf.js) 0.10.2 | HTML → PDF export (bundles jsPDF + html2canvas) | MIT |
| [jsPDF](https://github.com/parallax/jsPDF) (bundled in html2pdf) | PDF generation | MIT |
| [html2canvas](https://github.com/niklasvh/html2canvas) (bundled in html2pdf) | DOM → canvas rasterization | MIT |
| [pdfmake](https://github.com/bpampuch/pdfmake) 0.3.16 (`pdfmake.min.js`; bundles pdfkit, fontkit, linebreak, fflate and others, notices in [`web/pdfmake-0.3.16-bundled-notices.txt`](web/pdfmake-0.3.16-bundled-notices.txt)) | Text PDF from the same blocks as Word (documents) | MIT (sax: BlueOak-1.0.0) |
| [pdf.js](https://github.com/mozilla/pdf.js) 6.5.438 (`pdfjs/`, legacy build, with its JBIG2, OpenJPEG and qcms image decoders) | Showing PDF pages for filling and signing | Apache-2.0 (decoders: MIT, BSD-2-Clause) |

## Front-end libraries loaded at runtime (CDN)

Loaded from `cdn.jsdelivr.net` at runtime, only when a person runs Python code
in the browser — not vendored, not part of this source release:

| Library | Purpose | License |
|---|---|---|
| [Pyodide](https://github.com/pyodide/pyodide) 0.27.5 | In-browser Python runtime | MPL-2.0 |

## Fonts

Bundled in `myai/web/fonts/` (inventory: [`web/SOURCES.json`](web/SOURCES.json)):

| Font | License | Author |
|---|---|---|
| [Fira Code](https://github.com/tonsky/FiraCode) | SIL Open Font License 1.1 | Nikita Prokopov & contributors |
| [Noto Sans Devanagari](https://github.com/notofonts/devanagari) | SIL Open Font License 1.1 | The Noto Project Authors |
| [Inter](https://github.com/rsms/inter) | SIL Open Font License 1.1 | Rasmus Andersson |
| [OpenDyslexic](https://opendyslexic.org/) (`fonts/OpenDyslexic-{Regular,Bold}.woff2`) | SIL Open Font License 1.1 ([`OpenDyslexic-OFL.txt`](OpenDyslexic-OFL.txt)) | Abbie Gonzalez |
| [Caveat](https://github.com/googlefonts/caveat) (`fonts/Caveat-Regular.woff2`, latin subset) — typed signatures on PDFs | SIL Open Font License 1.1 ([`web/Caveat-OFL.txt`](web/Caveat-OFL.txt)) | The Caveat Project Authors |
| [Roboto](https://github.com/googlefonts/roboto-classic) 3.016 (`pdfmake.vfs_fonts.js`, base64 inside the script) — text in PDF downloads | SIL Open Font License 1.1 ([`web/Roboto-3.016-OFL.txt`](web/Roboto-3.016-OFL.txt)) | The Roboto Project Authors |

## Python dependencies

Direct dependencies that MyAI imports (pinned with hashes in the lock files at the repository root; the lock files also pin further transitive packages, for which their own license metadata applies):

| Package | License |
|---|---|
| FastAPI | MIT |
| Uvicorn | BSD-3-Clause |
| python-multipart | Apache-2.0 |
| python-dotenv | BSD-3-Clause |
| HTTPX / httpcore | BSD-3-Clause |
| httpx2 / httpcore2 (MCP transport, tests) | BSD-3-Clause |
| Pydantic / pydantic-settings | MIT |
| SQLAlchemy | MIT |
| pypdf | BSD-3-Clause |
| XlsxWriter (Excel files for „Herunterladen“) | BSD-2-Clause |
| BeautifulSoup4 | MIT |
| charset-normalizer | MIT |
| NumPy | BSD-3-Clause (parts: 0BSD, MIT, Zlib, CC0-1.0) |
| defusedxml | PSF-2.0 |
| Pillow | MIT-CMU |
| requests (via youtube-transcript-api) | Apache-2.0 |
| onnxruntime (local memory and photo search) | MIT |
| tokenizers | Apache-2.0 |
| spake2 (signing in on a new device) | MIT |
| sqlcipher3 (protected profile database; Python binding, with SQLCipher Community Edition) | zlib-style (binding); BSD-style (SQLCipher, Zetetic LLC) |
| youtube-transcript-api | MIT |
| markdown | BSD-3-Clause |
| nh3 | MIT |
| icalendar | BSD-2-Clause |
| python-dateutil | Apache-2.0 / BSD-3-Clause |
| caldav | GPL-3.0-or-later OR Apache-2.0 (dual; used under Apache-2.0) |
| cryptography | Apache-2.0 / BSD-3-Clause |
| bcrypt | Apache-2.0 |
| MCP (Model Context Protocol SDK) | MIT |
| pyotp | MIT |
| qrcode\[pil] | BSD-3-Clause |
| [pywinpty](https://github.com/andfoy/pywinpty) (Terminal, Windows only) | MIT |
| pytest / pytest-asyncio | MIT / Apache-2.0 |
| piper-tts (desktop voice; pinned in `requirements-desktop-voice-linux.lock` and `requirements-windows.lock`) | GPL-3.0 |
| [pathvalidate](https://pypi.org/project/pathvalidate/3.3.1/) (desktop voice) | MIT |
| ddgs (optional search provider) | MIT |
| markitdown (optional — Office/EPUB text extraction) | MIT |

The standalone MyAI intake excludes MyDL embedded/hosted runners and Rust
integration. No MyDL participant kernel is distributed or required by this
repository; older MyDL integration notes are historical evidence only.

## Companion services (interoperated with, not bundled)

Odysseus talks to these over the network/API. They are **not** distributed
with this project; their licenses do not bind this codebase, but they deserve
credit:

- [Ollama](https://github.com/ollama/ollama) — local model serving (MIT)
- [Radicale](https://github.com/Kozea/Radicale) — CardDAV/CalDAV server (GPL-3.0)
- [Dovecot](https://www.dovecot.org/) — IMAP server
- [isync / mbsync](https://isync.sourceforge.io/) — IMAP mailbox sync (GPL-2.0)
- [tmux](https://github.com/tmux/tmux) — terminal multiplexer; Cookbook shells out to it on Linux/macOS for background model downloads and serves (ISC)
- [OpenSSH](https://www.openssh.com/) (`ssh`, `ssh-keygen`, `ssh-copy-id`) — Cookbook shells out to it to manage remote model servers and provision keys (BSD-style permissive)
- Model/API providers: Anthropic, OpenAI, Google (Gemini), DuckDuckGo

---

### License-compatibility notes

The standalone MyAI application and its in-tree runtime are distributed under
**AGPL-3.0-or-later**. Dependencies and adapted components retain their own
notices and license terms:

- The source selection is the Git-tracked content of `myai/` and `licenses/`
  plus a fixed list of root, tool, test, documentation and Android files (rules:
  `tools/prepare_public_source.py`); [NOTICE.md](../NOTICE.md) names its upstream
  origin.

- **PDF text extraction** now uses **`pypdf`** (BSD-3-Clause) and **encoding
  detection** uses **`charset-normalizer`** (MIT). chardet (LGPL-2.1) has been
  removed entirely.
- **PDF forms** are read, filled and signed with **`pypdf`** as well; pages are shown with **pdf.js**
  (Apache-2.0). PyMuPDF is not used.
- **`caldav`** (Python lib) is **dual-licensed GPL-3.0-or-later OR Apache-2.0**.
  MyAI uses it under **Apache-2.0**.
- **`markitdown`** (Microsoft) is **MIT** and used only as an *optional* dependency for Office/EPUB text
  extraction (`myai/engine/markitdown_runtime.py`), lazy-imported with graceful fallback — MyAI runs without
  it. The cloud `az-doc-intel` extra is deliberately **not** installed, keeping extraction fully local.

### Notices for packaged files

The [website asset inventory](web/SOURCES.json) identifies the bundled
JavaScript and font files, their digests and their accompanying notices.
The html2pdf bundle notice sits alongside its script. A separate optional font
whose origin could not be confirmed was removed (see [NOTICE.md](../NOTICE.md)).
The inventory also records what could be verified about the SheetJS bundle.

The dependency table records upstream license metadata. Each binary package
also needs the applicable notices for the exact dependencies it ships.

---

## Thanks to

MyAI's saved-work status helpers in `myai/agent_work_state.py` are a modified
Python port of Nod v0.8.2, commit `0a16aa4d43aa637744fe4061f36dd89e3d529daa`,
copyright 2026 n8n GmbH, under Apache-2.0. The license, original NOTICE and source
bindings are included in [`nod/`](nod/). This reuse includes only the task
status/headline functions; it does not include Nod's runtime or speech processor.

The original Odysseus acknowledgments thank the AI language models that wrote much of
that code, and friends who helped debug. MyAI keeps that thanks without naming
the products.
