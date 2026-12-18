# CHI Design System assets

- Version: **v2.0.0**（status／h／merch accent 跟主題色走）
- Source repository: https://github.com/47tsai/chi-system
- Pinned source commit: `ea0627330fa4d0ed3f8c9509c90928b1bea7d328`

Vendored generated assets (copied from the CHI `dist/` directory at the pinned commit):
- `tokens.css`
- `components.css`
- `theme.js`
- `icon.js`

Logo is referenced pinned, not vendored: the logo files are `logo/status-b.png` /
`logo/status-w.png` via
`https://raw.githubusercontent.com/47tsai/chi-system/ea0627330fa4d0ed3f8c9509c90928b1bea7d328/logo/status-*.png`
(no floating `main` branch). They are not copied into this repository because
the GitHub connector cannot push binary files; copy them locally under
`chi-system/logo/` if a future change makes local copies possible.

These files are copied from the CHI `dist/` directory at the pinned commit.
Do not edit them in this repository. Upgrade by copying a new pinned release and
reviewing the status integration before deployment.
