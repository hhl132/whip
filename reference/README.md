# Bundled reference data

Two static lookup tables the app reads once at startup (`loadReferenceData` in
`server.js`). They're committed so rep lookup needs no extra API keys — the app
stays "clone and run." These are finished artifacts; the code that produced them
does not live in this repo.

## `zip_district.csv`  — ZIP → state + House district

Columns: `zip,state,district`

- `state` — 2-letter USPS code (drives the two senators). This is the only
  column the app reads.
- `district` — 119th-Congress House district number; `0` means at-large or a
  non-voting delegate seat. Loaded but currently unused — this is a
  senators-only MVP, so House district resolution is dormant rather than
  removed from the file.

A ZIP can straddle more than one district; each ZIP is assigned the single
district its **area centroid** falls in (the "primary" one) — an MVP
simplification. ~33,800 ZIPs are covered. PO-box-only ZIPs with no ZCTA (e.g.
the White House's 20500) are absent, and the app reports them as unmatched.

**Source:** built from two public-domain U.S. Census files — the 2023 ZCTA
Gazetteer (ZIP-area centroids) and the TIGER GENZ2024 119th-Congress district
boundaries — by point-in-polygon assignment.

## `member_photos.csv`  — ICPSR → portrait path

Columns: `icpsr,image`

Index of congressional portraits from
[voteview/member_photos](https://github.com/voteview/member_photos), keyed by
ICPSR id. At runtime the server bridges Congress.gov's bioguide ids to ICPSR
(via the `unitedstates/congress-legislators` data it already loads) and builds a
`raw.githubusercontent.com/voteview/member_photos/...` URL. Portraits prefer the
Congress.gov image (current and complete for sitting members); voteview is the
fallback when Congress.gov has none.
