# Unified module dashboard source map — 2026-12-12

## Scope

Read-only inventory of `GM888888456/Core-module` at `main`, focused on the merged plugin's dashboard and relationship WebUI. No source or runtime data was changed.

## Observed layout

The unified plugin currently has more than one dashboard tree:

1. `plugins/DeepSeek_Harness_Amo/views/dashboard/`
2. `plugins/DeepSeek_Harness_Amo/amo_terminal/views/dashboard/`
3. Domain-specific copies under `amo_finance/views/dashboard/`, `amo_market/views/dashboard/`, and `amo_medical/views/dashboard/`.

There are 75+ dashboard-related files across these trees. The root dashboard and `amo_terminal` dashboard share byte-identical `index.html` and many page scripts/styles, including the bank, company, hospital, host, life, memory, mood, photo, profile, relations, and world pages. Their `shell.js` files differ (26,004 bytes at the root vs 24,501 bytes under `amo_terminal`), and their `dashboard-base.css` files differ (33,950 vs 30,262 bytes). That means these are not safely interchangeable copies.

Relationship UI also exists in both `views/relationship/` and `amo_relationship/views/dashboard/`; the current `index.html`, `app.js`, `style.css`, `compat.css`, and README copies are byte-identical.

Finance, Market, and Medical each contain copies of shared terminal styles. Several files have identical Git blob hashes across all three domains, including the 40,587-byte `terminal-base.css`, 7,075-byte `terminal-overlay.css`, 11,266-byte `terminal-theme.css`, and 2,718-byte `tweak.css`. The Relationship base CSS is a different revision (32,280 bytes) from those 40,587-byte copies.

## Why this is a problem

- A bug fix in one copy may not reach the page actually served in production.
- Root and `amo_terminal` shell styles/scripts can drift independently even though their page modules are mostly identical.
- Domain plugins carry duplicated shared CSS that can become inconsistent after local edits.
- Deleting one tree based on folder names alone could break AstrBot's `content_path` resolution or compatibility paths.

## Safe recovery plan

1. Trace the actual runtime registration for `pages/dashboard` and `pages/relationship` in the deployed AstrBot process; record the exact `content_path` and the file opened by the browser.
2. Declare one canonical dashboard shell and one canonical shared token/theme/base stylesheet.
3. Keep the per-domain `page-*.js` and `page-*.css` modules separate; they represent independent feature behavior and should not be merged into one giant bundle.
4. Move shared CSS into the canonical dashboard asset directory and let domain pages import shared assets rather than carry full copies.
5. Preserve old paths with compatibility copies or a resolver until a staging test proves the old paths are unused.
6. Add a CI check that compares expected shared asset hashes (or verifies that compatibility files are generated from the canonical source).
7. Only then remove duplicate files in a dedicated cleanup change.

## Important non-assumption

The repository contents alone do not prove which of the root dashboard or `amo_terminal` dashboard is currently served by the installed AstrBot runtime. Do not choose a canonical source or delete either tree until the live page registration and returned `content_path` are checked.

## Validation checklist

- Open both dashboard entry points in a staging AstrBot instance.
- Confirm which asset directory is served for dashboard and relationship pages.
- Test navigation, all lazy-loaded tabs, theme switching, mobile viewport, auth/session behavior, and all write actions.
- Compare console/network errors and API paths before and after consolidation.
- Verify unified plugin load and unload still binds and tears down all five sub-systems.
