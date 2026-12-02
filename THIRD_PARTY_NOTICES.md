# Third-party notices

Proxmox Monitor itself is MIT-licensed (see [LICENSE](LICENSE)). It bundles or
depends on the following third-party components.

## Bundled font

- `src/webapp/static/fonts/NotoSansSC.woff2` — Noto Sans SC, licensed under the
  SIL Open Font License 1.1 (<https://openfontlicense.org>).

## Python dependencies

Pinned with hashes in `src/webapp/requirements.txt`; installed from PyPI, not
bundled in this repository.

| Package | License |
| --- | --- |
| Flask | BSD-3-Clause |
| Werkzeug | BSD-3-Clause |
| Jinja2 | BSD-3-Clause |
| itsdangerous | BSD-3-Clause |
| click | BSD-3-Clause |
| blinker | MIT |
| MarkupSafe | BSD-3-Clause |
| argon2-cffi | MIT |
| argon2-cffi-bindings | MIT |
| cffi | MIT-0 |
| pycparser | BSD-3-Clause |
| packaging | Apache-2.0 OR BSD-2-Clause |
| gunicorn | MIT |

See each package's distribution for its full license text.
