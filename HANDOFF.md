# HANDOFF — plugin.video.nextgenrt

## Objective
Improve the NextGen RT Kodi addons. Clone of `poslogica/plugin.video.nextgenrt`,
working on branch **`improve_rt`** (tracks `origin/feat/improve_rt`).
Scope requested by the user: **all addons in the repo**, with TV Series suspected broken.

## Status
✅ **Audit complete, fixed, committed and pushed (`7307368` on `origin/feat/improve_rt`).**
All four content addons fixed and verified against the live upstreams (2026-12-02).
Version bumped 1.0.65 → **1.0.66**; `addons.xml` + `.md5` regenerated.
⚠️ rtdoc.tv itself is currently down (HTTP 500 on all content pages), so film/episode
*playback* is the one path that cannot be verified until RT fixes their backend.

## What changed
- `plugin.video.nextgenrt/resources/lib/main.py` — RT News channels.
- `plugin.video.nextgenrtfilms/resources/lib/main.py` — film catalogue.
- `plugin.video.nextgenrttvseries/resources/lib/main.py` — series/episodes.
- `plugin.video.nextgenpresstv/resources/lib/main.py` — PressTV.
- `plugin.video.nextgenrt/resources/language/en-US/strings.po` — dropped `#32011` (RT America).
- `plugin.video.nextgenpresstv/resources/language/en-US/strings.po` — added `#32018`.
- All four `addon.xml` — version, changelog, websites; **fixed malformed XML** in
  `plugin.video.nextgenrt/addon.xml` (leading newline before the declaration).
- `README.md` — 7 channels not 8, addon table, troubleshooting, dev/testing section.
- `addons.xml` + `addons.xml.md5` — regenerated (md5 `5f795fb0e06b873e74ba13057a8dcca7`).
- `.devtools/` — new Kodi API stub + smoke test (never shipped in the zips).

## Root causes found (evidence)

1. **TV Series was broken by wrong assumptions, not just an outage.** The old
   `_extract_episodes_list()` assumed the series page listed *every* season
   inline and **divided the episode count evenly across the detected season
   count**. In reality each season lives in its own `div.seasons__slider`.
   It also raised `ZeroDivisionError` when episodes < seasons, and
   `seasons[season_idx // episodes_per_season]` could IndexError. The `/serials`
   index regexes matched **0** links on today's page (now a JS SPA shell).
   → Rewritten to parse each slider and read the season number from the
   slider's own `aria-label`; `sitemap.xml` fallback for the series list.
   Verified against archived pages: 1-season (10 eps), 2-season (20/100), 3-season (11/8/20).

2. **RT Films' JSON API is gone.** `rtd.rt.com/films/?json=true…` used to return
   JSON; it now returns the rt.doc SPA as `text/html`, so `json.loads()` threw and
   the folder came up empty. → Response validated before parsing; falls back to
   scraping `/films`, then to `sitemap.xml` (340 films, locally paginated).

3. **PressTV moved domains.** `presstv.ir` was retired: its certificate
   (`CN=presstv.co.uk`) **expired 2026-11-22** and every request fails TLS
   verification; plain HTTP 302s to `presstv.co.uk`. VOD is now on
   `video.presstv.co.uk`, live on `live.presstv.co.uk`; the old
   `preview.presstv.ir` MP4 host is gone. → All URLs migrated.

4. **RT News: dead channel + dead page.** `rtd.rt.com/on-air/` now redirects to
   the rtdoc.tv homepage (no stream) and the code special-cased that host to one
   extractor with no fallback. RT America is defunct (`rtamerica.rttv.com` → 404,
   `/on-air/rt-america-air` just redirects to `/on-air/`). → switched to
   `en.rtdoc.tv/live`, dropped US, canonical domains, playlist fallback.

5. **Kodi 19 would crash on every listing.** `addon.xml` declares
   `xbmc.python 3.0.1` (Kodi 19) but the code called
   `list_item.getVideoInfoTag()`, which only exists from Kodi 20.
   → `apply_info()` shim: `getVideoInfoTag()` when present, `setInfo()` otherwise.
   Tested both paths.

6. **Transport hygiene.** No URL-encoding of `?url=` params (series/film URLs
   contain `/` and `:`), and gzip was only handled in two of four addons.
   → `urlencode()` everywhere + gzip-aware `_decode_body()` in all four.

7. **Silent failures.** All addons called `endOfDirectory()` on an empty list, so
   a down site looked like an empty folder. → notifications + `succeeded=False`.

## Verified

- RT News: all **7** channels resolve a live `#EXTM3U` playlist (scraped, not just the fallback).
- PressTV: root menu 9 items; section 601 → 9 docs; `/doc` → 30 docs; live and VOD
  resolve; VOD master has 4 variants and a `media_*.ts` segment returns 200 (MPEG-TS).
- RT Films: 340 films over 6 pages via sitemap fallback; page 1/2/6 render 61/62/41 items.
- TV Series: 12 series from sitemap (site index is empty); season parsing validated
  on 5 archived pages.
- All four: `py_compile` clean, run clean under both the Kodi 20 and Kodi 19 stub paths.
- All `addon.xml` and `addons.xml` are well-formed; `addons.xml.md5` matches.

## Next steps
1. ⚠️ **rtdoc.tv is currently down upstream** — every `/films`, `/episodes`,
   `/serials/<slug>` and `/search/site` page returns **HTTP 500** (Go panic:
   nil `*elastic.Client`). Only `/`, `/films`, `/serials`, `/live` and
   `sitemap.xml` still answer 200, and `/serials` renders empty. So film/episode
   *playback* cannot be verified end-to-end until RT fixes their backend. The
   addons now report this clearly instead of showing empty folders.
   Re-check with `.devtools/smoke_test.py`.
2. ✅ Pushed — `improve_rt` is at `7307368` on `origin/feat/improve_rt`.
   To release: merge into `main`. The `auto-release` workflow only runs on `main`;
   it bumps the patch again, builds the four zips, publishes a GitHub release and
   uploads to archive.org.
3. Consider whether `inputstream.adaptive` should stay a hard `<requires>` for
   RT Films / TV Series — with `application/vnd.apple.mpegurl` set, plain ffmpeg
   can play HLS too.

## Gotchas & commands

```bash
export SSL_CERT_FILE="$(python3 -c 'import certifi;print(certifi.where())')"   # local-only quirk
python3 .devtools/smoke_test.py all
for a in plugin.video.*/; do python3 -m py_compile "$a/resources/lib/main.py"; done
```

- **Local TLS quirk:** this Mac's Python.org `cert.pem` is stale and lacks the
  **Actalis TLS Server RSA Root CA 2025** root that `*.presstv.co.uk` chains to,
  so `urlopen` fails with *"self-signed certificate in certificate chain"* while
  `curl` (system keychain) succeeds. This is **not** an addon bug — do not disable
  verification in the addons. Kodi ships its own CA bundle. Set `SSL_CERT_FILE` as
  above for local testing.
- rtdoc.tv serves gzip to anything that asks. `curl` needs `--compressed`, and
  `urlopen` must not be handed raw bytes.
- `addons.xml` is generated by CI by `sed`-extracting `<addon>…</addon>` from each
  addon dir, in the order rt, tvseries, presstv, rtf ilms; `.md5` is the hash of
  the file with no filename appended.
- `repository.nextgenrt` is deliberately **not** listed inside `addons.xml`.
- `repository.nextgenrt/addon.xml` points at
  `archive.org/download/nextgenrtkodirepository/` — verified 200 for both
  `addons.xml` and `addons.xml.md5`.
- Pushing to `improve_rt` does **not** cut a release; only `main` triggers
  `.github/workflows/auto-release.yml`.
