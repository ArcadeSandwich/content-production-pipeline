# Third-party software and licences

Every library, model and outside program this project uses. None of these licences limits commercial use.

| Name | Version | Licence | How we use it |
|---|---|---|---|
| Flask | 3.1.3 | BSD-3-Clause | Web framework for the app |
| Werkzeug | 3.1.9 | BSD-3-Clause | Comes with Flask: web server, password hashing |
| Jinja2 | 3.1.6 | BSD-3-Clause | Comes with Flask: page templates |
| MarkupSafe | 3.0.4 | BSD-3-Clause | Comes with Jinja2: safe HTML escaping |
| itsdangerous | 2.2.0 | BSD-3-Clause | Comes with Flask: signed session cookie |
| click | 8.5.1 | BSD-3-Clause | Comes with Flask |
| blinker | 1.9.0 | MIT | Comes with Flask |
| tzdata | 2026.6 | Apache-2.0 | Time zone data (Oslo time) on Windows |
| cryptography | 51.0.1 | Apache-2.0 or BSD-3-Clause | Encrypts the saved YouTube connections. Its ready-made package includes OpenSSL (Apache-2.0) |
| cffi | 2.1.1 | MIT-0 | Comes with cryptography |
| pycparser | 3.12 | BSD-3-Clause | Comes with cryptography |
| FFmpeg / ffprobe | 9.0.2 (existing build on this PC) | LGPL/GPL | Separate program, called to read video size and shape, and to make a picture and a light copy of each video. Not bundled or shipped with our code. |

Interface of prototype 3.1 and of Crosspost (files copied into `prototype3_1/static` and `crosspost/static`, nothing installed; the licences lie beside the files in both places):

| Name | Version | Licence | How we use it |
|---|---|---|---|
| Inter (font) | 4.1 | SIL Open Font License 1.1 | The interface font. `static/fonts/InterVariable.woff2`, licence in `static/fonts/Inter-LICENSE.txt` (also in `crosspost/static/fonts/`) |
| Lucide (icons) | 1.89.0 | ISC (some icons MIT, from Feather) | 66 icons in `static/icons/icons.svg`, licence in `static/icons/LICENSE-lucide.txt` (also in `crosspost/static/icons/`) |
| shadcn/ui (design only) | 2026 | MIT | Colours, sizes and spacing copied as CSS values in `static/tokens.css` (credit kept there; also in `crosspost/static/tokens.css`). No code used |

Looked at for ideas only, no code copied: Radix UI and Headless UI (MIT, how menus and dialogs should behave), Magic UI (MIT, motion ideas). React Bits was read but **not used**: its licence (MIT + Commons Clause) forbids selling its components, even in ported form.

Development tool, not part of the app: REA (rea-agents 7.0.0, MIT), installed in C:\tools\rea.
