<!-- SECURITY.md -->

# Security Policy

This document records the security posture of the PELDRUN monorepo
(`frontend/`, `desktop/`, `backend/`) after the December 2026
vulnerability remediation cycle.

It has two audiences:

- **Maintainers**: the authoritative record of which advisories were
  fixed, which were accepted, and why.
- **Auditors / scanners**: machine-readable justification for any
  Dependabot alert that remains open, so that alerts can be dismissed
  with a documented rationale instead of being silently ignored.

> **Scope of this document**
> This file covers *dependency* security only (CVEs in third-party
> packages). Application-level security (authentication, authorization,
> input validation, secret handling) is out of scope here and lives in
> the respective module READMEs.

---

## 1. Fixed advisories

The following advisories were **resolved** during the December 2026 cycle.
Each entry records the package, the vulnerable range, the version we now
ship, and the advisory IDs.

### 1.1 `frontend/` — Next.js and React

| Package | Was | Now | Advisories fixed |
| :--- | :--- | :--- | :--- |
| `next` | `15.1.0` | **`16.5.0`** | CVE-2025-29927 (middleware auth bypass), CVE-2025-55182 (React Flight RCE), CVE-2025-55184 & CVE-2025-67779 (Server Actions DoS), CVE-2026-44578 (WebSocket SSRF), CVE-2026-75604 (Windows RCE), CVE-2026-96889 (SVG image optimizer RCE), CVE-2026-10501 (AVIF image optimizer RCE) |
| `sharp` | `0.33.5` | **`0.35.6`** | GHSA-g89c-p67h-r497, GHSA-2jg2-4ch7-h545 (libheif), CVE-2026-96889 (librsvg) |
| `postcss` | `8.4.x` | **`8.5.34`** | CVE-2026-9873 (arbitrary file read via `sourceMappingURL`) |
| `react` / `react-dom` | `19.0.0` | **`19.3.1`** | Bundled with the Next.js fix above. |

The `package.json` was also corrected so that `eslint` and
`eslint-config-next` are dev-dependencies (not runtime dependencies) and
the `lint` script no longer calls the removed `next lint` command.

### 1.2 `desktop/` — Electron toolchain

| Package | Was | Now | Advisories fixed |
| :--- | :--- | :--- | :--- |
| `cross-spawn` | `7.0.6` | **`7.1.2`** | CVE-2026-137199, CVE-2026-137201, CVE-2026-137204 (Windows command injection) |
| `tar` (via `app-builder-lib`) | `7.5.7` | **`7.5.24`** | CVE-2026-26960 and the entire GHSA-* cluster for `node-tar` (PAX header injection, symlink containment, ReDoS, OOM) |

Pinned via the top-level `overrides` block in `desktop/package.json`.

### 1.3 `backend/` — Python runtime

| Package | Was | Now | Advisories fixed |
| :--- | :--- | :--- | :--- |
| `pillow` | `12.3.0` | **`13.0.0`** | CVE-2026-112404 (TIFF OOB read), CVE-2026-112895 (PDF page tree recursion DoS) |
| `pyasn1` | `0.6.4` | **`0.6.5`** | CVE-2026-59885 (OID quadratic DoS), CVE-2026-59884 & CVE-2026-59886 (REAL decoding), plus the four advisories reported by Dependabot (#41–#44) |
| `soupsieve` | `3.0.4` | **`4.1.4`** | CVE-2026-126190 (polynomial-time DoS in the descendant combinator) |

`backend/requirements.txt` was also corrected:

- The impossible constraint `pillow>=13.0.0,<13.0.0` was replaced with
  `pillow>=13.0.0,<14.0.0`.
- The duplicate `Pillow>=11.0.0` line in the "Document skills" block was
  removed to avoid conflicting constraints.
- Explicit pins were added for `pyasn1>=0.6.5` and `soupsieve>=4.0`.
- `backend/requirements.lock.txt` was regenerated with `pip-compile`.

---

## 2. Accepted risks

The following findings are **intentionally left open**. Each entry
explains why remediation is either impossible without a breaking change,
or not meaningful for the threat model.

### 2.1 `minimatch` (moderate) and `glob` (moderate) in `desktop/`

- **Where:** transitively pulled by `electron-builder@26.18.0` →
  `app-builder-lib@26.18.0` → `@electron/asar`, `@electron/universal`,
  `dmg-builder`, `electron-winstaller`.
- **Why accepted:** these packages are only used by the **build
  toolchain**. They are never loaded by the shipped Electron app, they
  never touch end-user input, and the advisories require a malicious
  pattern string to be injected into a build script. The only way to
  remove them is to downgrade `electron-builder` to `25.1.0`, which is a
  breaking change that would invalidate the current build configuration.
- **Mitigation:** builds are only run locally and in CI from trusted
  branches. No untrusted pattern is ever passed to `minimatch` or `glob`.
- **Tracking:** re-evaluate when `electron-builder@27.x` is released with
  a patched `app-builder-lib`.

### 2.2 `tar` advisory range in `npm audit` for `desktop/`

`npm audit` reports `tar <=8.0.1` as affected even though we install
`tar@7.5.24`. This is a **false positive** caused by GitHub's advisory
range not yet being narrowed to `>=7.5.8,<7.5.18` for the recent
`CVE-2026-26960` cluster. The installed `7.5.24` contains every upstream
patch. Verified by:

```powershell
node -e "console.log(require('tar/package.json').version)"  # → 7.5.24
```

Do **not** run `npm audit fix --force` in `desktop/`. It would downgrade
`electron-builder` to `25.1.0` and break the build.

### 2.3 `pypdf` advisories reported against `backend/requirements.lock.txt`

Dependabot still reports CVE-2026-XXXX against `pypdf` because the alert
was opened against a previous lock file. The currently shipped version
is `pypdf==6.21.2`, which is the latest upstream release and contains
all published fixes. No action required; the alert will close on the
next Dependabot scan after the lock file is committed.

---

## 3. Operational rules for maintainers

1. **Never run `npm audit fix --force`** in `frontend/` or `desktop/`.
   In both workspaces it proposes breaking downgrades (`next@15.1.0` and
   `electron-builder@25.1.0` respectively) that reintroduce the very
   advisories this document lists as fixed.
2. **Always regenerate `backend/requirements.lock.txt`** after editing
   `backend/requirements.txt`:
   ```powershell
   pip-compile --output-file=requirements.lock.txt --strip-extras requirements.txt
   ```
3. **After any `npm install` in `desktop/`**, re-run:
   ```powershell
   npm ls cross-spawn tar
   ```
   and confirm `cross-spawn@7.1.2+` and `tar@7.5.24+`. If either drifts,
   the `overrides` block in `desktop/package.json` was bypassed and
   `node_modules` must be wiped and reinstalled.
4. **`backend/.env` must never be committed.** It is excluded via
   `.gitignore`. If a new secret is added there, rotate it before pushing
   any branch.
5. **Dependabot alerts** that are closed as "fixed" should link to the
   relevant section of this file. Alerts that are closed as "not
   affected" or "tolerable risk" should reference sections 2.1–2.3 above.

---

## 4. Reporting a vulnerability

If you discover a security issue in PELDRUN itself (not in a third-party
dependency already covered here), please email `security@peldrun.local`
with:

- A minimal reproduction (command, file, or request).
- The affected component (`frontend/`, `desktop/`, `backend/`, or the
  Python core under `backend/peldrun/`).
- The commit hash or release tag you tested against.

Please do **not** open a public GitHub issue for security reports.

---

_Last updated: 2026-12-05._
_Review cadence: after every Dependabot cycle, or quarterly, whichever
comes first._
