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
| FFmpeg / ffprobe | 9.0.2 (existing build on this PC) | LGPL/GPL | Separate program, called to read video size and shape. Not bundled or shipped with our code. |

Development tool, not part of the app: REA (rea-agents 7.0.0, MIT), installed in C:\tools\rea.
