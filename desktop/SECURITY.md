# Security Notes — desktop/

## Accepted Risks (as of 2026-12)

The following npm audit findings are accepted after manual review:

- `tar@7.5.24` reported as `<=8.0.1` affected — **false positive**.
  Actual installed version (7.5.24) includes all fixes for advisories
  GHSA-25mm-r35j-6hgm, GHSA-mhqm-9wj8-w7r4, GHSA-jmj2-9c5q-vw73, etc.
  The advisory range in GitHub's database has not been narrowed yet.

- `glob`, `minimatch`, `rimraf`, `temp` — all in devDependencies (via
  electron-builder). These affect the build toolchain only, not the
  shipped Electron app. Cannot be fixed without downgrading
  electron-builder to 25.1.0 (breaking change).

- `cross-spawn@7.1.2` — resolved via `overrides`. Not reported anymore.

Do **not** run `npm audit fix --force` in this directory.
