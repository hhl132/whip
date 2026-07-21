// =============================================
//  WHIP — server.js
//  Local dev + EC2 production backend
//  Run with: node server.js
// =============================================

import express from 'express';
import fetch from 'node-fetch';
import dotenv from 'dotenv';
import path from 'path';
import fs from 'fs/promises';
import crypto from 'crypto';
import { fileURLToPath } from 'url';

dotenv.config();

const app = express();
app.set('trust proxy', 1); // behind nginx — needed so req.secure reflects X-Forwarded-Proto
const PORT = process.env.PORT || 3000;
// Loopback by default — in production nginx reverse-proxies :80/:443 to this
// port (see deploy/), so the Node process itself never needs to face the internet.
const HOST = process.env.HOST || '127.0.0.1';
const CONGRESS_API_KEY   = process.env.CONGRESS_API_KEY;
const CONGRESS_BASE      = 'https://api.congress.gov/v3';
const CURRENT_CONGRESS   = 119;

const GOVTRACK_BASE = 'https://www.govtrack.us/api/v2';

// The Python policy-area extractor service (see extractor_service/server.py).
const EXTRACTOR_URL = process.env.EXTRACTOR_URL || 'http://127.0.0.1:8000';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

// ─────────────────────────────────────────────
//  DEMO PASSCODE GATE
//  Set DEMO_PASSCODE + DEMO_COOKIE_SECRET in .env to require a shared
//  passcode before ANYTHING else on this site is reachable — including the
//  AI-backed /api/extract, /api/classify, /api/summarize routes, which are
//  what actually spend your Anthropic key. Leave both unset for local dev;
//  the gate is a no-op when either is missing.
// ─────────────────────────────────────────────
const DEMO_PASSCODE = process.env.DEMO_PASSCODE || '';
const GATE_SECRET   = process.env.DEMO_COOKIE_SECRET || '';
const GATE_ENABLED  = Boolean(DEMO_PASSCODE && GATE_SECRET);
const GATE_COOKIE   = 'whip_gate';
const GATE_TTL_MS   = 30 * 24 * 60 * 60 * 1000; // 30 days

function timingSafeEqualStr(a, b) {
  const bufA = Buffer.from(String(a));
  const bufB = Buffer.from(String(b));
  return bufA.length === bufB.length && crypto.timingSafeEqual(bufA, bufB);
}

function signGateToken(expiresAt) {
  const sig = crypto.createHmac('sha256', GATE_SECRET).update(String(expiresAt)).digest('hex');
  return `${expiresAt}.${sig}`;
}

function verifyGateToken(token) {
  if (!token) return false;
  const [expiresAtStr, sig] = token.split('.');
  const expiresAt = Number(expiresAtStr);
  if (!expiresAt || !sig || Date.now() > expiresAt) return false;
  const expected = crypto.createHmac('sha256', GATE_SECRET).update(String(expiresAt)).digest('hex');
  return timingSafeEqualStr(sig, expected);
}

function readCookie(req, name) {
  const header = req.headers.cookie;
  if (!header) return null;
  const found = header.split(';').map(part => part.trim()).find(part => part.startsWith(`${name}=`));
  return found ? decodeURIComponent(found.slice(name.length + 1)) : null;
}

app.use(express.json());

// Runs before the static file server and every route below, so a visitor
// without a valid passcode cookie can't reach index.html, dashboard.html,
// app.js, or any /api/* route — only /gate.html and POST /api/gate stay open.
app.use((req, res, next) => {
  if (!GATE_ENABLED) return next();
  if (req.path === '/gate.html' || req.path === '/api/gate') return next();
  if (verifyGateToken(readCookie(req, GATE_COOKIE))) return next();

  if (req.path.startsWith('/api/')) {
    return res.status(401).json({ error: 'Passcode required' });
  }
  const nextParam = req.path === '/' ? '' : `?next=${encodeURIComponent(req.path)}`;
  res.redirect(`/gate.html${nextParam}`);
});

app.post('/api/gate', (req, res) => {
  if (!GATE_ENABLED) return res.json({ ok: true });
  const passcode = (req.body && req.body.passcode) || '';
  if (!timingSafeEqualStr(passcode, DEMO_PASSCODE)) {
    return res.status(401).json({ error: 'Incorrect passcode' });
  }
  const expiresAt = Date.now() + GATE_TTL_MS;
  const token = signGateToken(expiresAt);
  const secure = req.secure ? '; Secure' : '';
  res.setHeader(
    'Set-Cookie',
    `${GATE_COOKIE}=${encodeURIComponent(token)}; Max-Age=${Math.floor(GATE_TTL_MS / 1000)}; Path=/; HttpOnly; SameSite=Lax${secure}`
  );
  res.json({ ok: true });
});

app.use(express.static(__dirname));

// ── State name → 2-letter code map ──
const STATE_CODES = {
  "Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR",
  "California": "CA", "Colorado": "CO", "Connecticut": "CT", "Delaware": "DE",
  "Florida": "FL", "Georgia": "GA", "Hawaii": "HI", "Idaho": "ID",
  "Illinois": "IL", "Indiana": "IN", "Iowa": "IA", "Kansas": "KS",
  "Kentucky": "KY", "Louisiana": "LA", "Maine": "ME", "Maryland": "MD",
  "Massachusetts": "MA", "Michigan": "MI", "Minnesota": "MN", "Mississippi": "MS",
  "Missouri": "MO", "Montana": "MT", "Nebraska": "NE", "Nevada": "NV",
  "New Hampshire": "NH", "New Jersey": "NJ", "New Mexico": "NM", "New York": "NY",
  "North Carolina": "NC", "North Dakota": "ND", "Ohio": "OH", "Oklahoma": "OK",
  "Oregon": "OR", "Pennsylvania": "PA", "Rhode Island": "RI", "South Carolina": "SC",
  "South Dakota": "SD", "Tennessee": "TN", "Texas": "TX", "Utah": "UT",
  "Vermont": "VT", "Virginia": "VA", "Washington": "WA", "West Virginia": "WV",
  "Wisconsin": "WI", "Wyoming": "WY", "District of Columbia": "DC"
};

// Reverse: 2-letter code → state name (for the by-ZIP lookup).
const CODE_TO_STATE = Object.fromEntries(
  Object.entries(STATE_CODES).map(([name, code]) => [code, name])
);

// =============================================
//  BUNDLED REFERENCE DATA (reference/ folder)
//  Loaded once at startup, fully local:
//   - zip_district.csv   ZIP → state (district column is loaded but unused —
//                         MVP is senators-only, see reference/README.md)
//   - member_photos.csv  ICPSR → voteview photo path
//  Static artifacts — see reference/README.md for column formats + provenance.
// =============================================

const REFERENCE_DIR = path.join(__dirname, 'reference');
const VOTEVIEW_PHOTO_BASE =
  'https://raw.githubusercontent.com/voteview/member_photos/master/';

let zipCrosswalk = {};   // { '94704': { state: 'CA', district: 12 } } — district unused
let photoByIcpsr = {};   // { '021545': 'images/wiki/021545.jpg' }

// Minimal CSV reader for our own well-formed, comma-only reference files.
async function readCsv(file) {
  const raw = await fs.readFile(file, 'utf8');
  const lines = raw.trim().split(/\r?\n/);  // tolerate CRLF
  const columns = lines[0].split(',').map(column => column.trim());
  return lines.slice(1).map(line => {
    const cells = line.split(',');
    return Object.fromEntries(columns.map((column, index) => [column, (cells[index] ?? '').trim()]));
  });
}

async function loadReferenceData() {
  try {
    const rows = await readCsv(path.join(REFERENCE_DIR, 'zip_district.csv'));
    for (const row of rows) {
      zipCrosswalk[row.zip] = { state: row.state, district: parseInt(row.district, 10) };
    }
    console.log(`  ✓ Loaded ${Object.keys(zipCrosswalk).length} ZIP→district rows`);
  } catch (err) {
    console.warn('  ⚠️  Could not load zip_district.csv:', err.message);
  }
  try {
    const rows = await readCsv(path.join(REFERENCE_DIR, 'member_photos.csv'));
    for (const row of rows) photoByIcpsr[row.icpsr] = row.image;
    console.log(`  ✓ Loaded ${Object.keys(photoByIcpsr).length} voteview photos`);
  } catch (err) {
    console.warn('  ⚠️  Could not load member_photos.csv:', err.message);
  }
}

// Prefer the Congress.gov portrait, fall back to the voteview photo (by ICPSR).
function resolvePhoto(congressImageUrl, icpsr) {
  if (congressImageUrl) return congressImageUrl;
  if (icpsr == null) return null;
  const key = String(icpsr).padStart(6, '0');
  const photoPath = photoByIcpsr[key];
  return photoPath ? VOTEVIEW_PHOTO_BASE + photoPath : null;
}

const POLICY_AREA_MAP = {
  "Congress": "Congress",
  "International Affairs": "International Affairs",
  "Commemorations": "Commemorations",
  "Armed Forces & National Security": "Armed Forces and National Security",
  "Government Operations & Politics": "Government Operations and Politics",
  "Economics & Public Finance": "Economics and Public Finance",
  "Public Lands & Natural Resources": "Public Lands and Natural Resources",
  "Crime & Law Enforcement": "Crime and Law Enforcement",
  "Health": "Health",
  "Finance & Financial Sector": "Finance and Financial Sector",
  "Taxation": "Taxation",
  "Transportation & Public Works": "Transportation and Public Works",
  "Education": "Education",
  "Science, Technology & Communications": "Science, Technology, Communications",
  "Commerce": "Commerce",
  "Emergency Management": "Emergency Management",
  "Energy": "Energy",
  "Environmental Protection": "Environmental Protection",
  "Labor & Employment": "Labor and Employment",
  "Foreign Trade & International Finance": "Foreign Trade and International Finance",
  "Immigration": "Immigration",
};

// =============================================
//  UNITEDSTATES LEGISLATOR CACHE
//  Fetched once on startup, keyed by bioguideId
//  Gives us: phone, contact_form, website
// =============================================

let legislatorCache = {};  // { bioguideId: { phone, contactForm, website } }
let cacheLastFetched = null;
const CACHE_TTL_MS = 7 * 24 * 60 * 60 * 1000; // refresh once a week
const LEGISLATORS_CACHE_PATH = path.join(__dirname, 'data', 'legislators_cache.json');

function buildLegislatorMap(legislators) {
  const cache = {};
  for (const legislator of legislators) {
    const bioguideId = legislator.id?.bioguide;
    if (!bioguideId) continue;
    const currentTerm = legislator.terms?.[legislator.terms.length - 1] || {};
    cache[bioguideId] = {
      phone:       currentTerm.phone        || null,
      contactForm: currentTerm.contact_form || currentTerm.url || null,
      website:     currentTerm.url          || null,
      office:      currentTerm.office       || null,
      icpsr:       legislator.id?.icpsr     || null,
      govtrack:    legislator.id?.govtrack  || null,
    };
  }
  return cache;
}

async function loadLegislatorCache() {
  // Try disk cache first — avoids a network round-trip on every restart.
  try {
    const raw = await fs.readFile(LEGISLATORS_CACHE_PATH, 'utf8');
    const { fetchedAt, cache } = JSON.parse(raw);
    if (Date.now() - fetchedAt < CACHE_TTL_MS) {
      legislatorCache = cache;
      cacheLastFetched = fetchedAt;
      console.log(`  ✓ Loaded ${Object.keys(cache).length} legislators from disk cache`);
      return;
    }
    console.log('  Disk cache is stale — fetching fresh legislator data...');
  } catch {
    console.log('  Fetching unitedstates legislator data...');
  }

  // Disk cache missing or stale — fetch from network and persist.
  try {
    const response = await fetch(
      'https://unitedstates.github.io/congress-legislators/legislators-current.json'
    );
    if (!response.ok) throw new Error(`unitedstates fetch failed: ${response.status}`);
    const legislators = await response.json();

    const cache = buildLegislatorMap(legislators);
    const fetchedAt = Date.now();

    legislatorCache = cache;
    cacheLastFetched = fetchedAt;
    console.log(`  ✓ Loaded ${Object.keys(cache).length} legislators from unitedstates`);

    // Persist to disk so next startup is instant.
    await fs.mkdir(path.dirname(LEGISLATORS_CACHE_PATH), { recursive: true });
    await fs.writeFile(LEGISLATORS_CACHE_PATH, JSON.stringify({ fetchedAt, cache }));
  } catch (err) {
    console.warn('  ⚠️  Could not load unitedstates data:', err.message);
    console.warn('     Phone/contact form info will be unavailable.');
  }
}

// Ensure cache is fresh before any request that needs it
async function ensureCache() {
  const isStale = !cacheLastFetched || (Date.now() - cacheLastFetched > CACHE_TTL_MS);
  if (isStale) await loadLegislatorCache();
}

// ── Helper: call Congress.gov and return JSON ──
async function congressFetch(path) {
  const separator = path.includes('?') ? '&' : '?';
  const url = `${CONGRESS_BASE}${path}${separator}api_key=${CONGRESS_API_KEY}&format=json`;
  const response = await fetch(url);
  if (!response.ok) throw new Error(`Congress.gov error: ${response.status} ${response.statusText}`);
  return response.json();
}

// Shape one Congress.gov member record into what the frontend needs.
// Chamber comes from the LAST term, not the first — members who moved from the
// House to the Senate (e.g. Schiff, Padilla) list the House first, so terms[0]
// would misclassify them.
function shapeMember(member) {
  const extra = legislatorCache[member.bioguideId] || {};
  const terms = member.terms?.item || [];
  const chamber = terms.length ? terms[terms.length - 1].chamber : '';
  return {
    name:        member.name,
    state:       member.state,
    party:       member.partyName,
    chamber,
    isSenator:   chamber === 'Senate',
    bioguideId:  member.bioguideId,
    icpsr:       extra.icpsr || null,
    // Congress.gov portrait preferred; voteview (by ICPSR) as fallback.
    photo:       resolvePhoto(member.depiction?.imageUrl || null, extra.icpsr),
    imageUrl:    member.depiction?.imageUrl || null,
    phone:       extra.phone       || null,
    contactForm: extra.contactForm || null,
    website:     extra.website     || null,
    office:      extra.office      || null,
  };
}

// In-process cache for state member lists — Congress.gov is slow (~2-4 s per
// state) and member rosters only change during elections or vacancies, so we
// hold results for 6 hours before re-fetching.
const stateMembersCache = new Map(); // stateCode → { members, fetchedAt }
const STATE_MEMBERS_TTL_MS = 6 * 60 * 60 * 1000;

async function fetchStateMembers(stateCode) {
  await ensureCache();
  const cached = stateMembersCache.get(stateCode);
  if (cached && Date.now() - cached.fetchedAt < STATE_MEMBERS_TTL_MS) {
    return cached.members;
  }
  const data = await congressFetch(`/member/${stateCode}?currentMember=true&limit=250`);
  const members = (data.members || []).map(shapeMember);
  stateMembersCache.set(stateCode, { members, fetchedAt: Date.now() });
  return members;
}

// ─────────────────────────────────────────────
//  ROUTE 1a: GET /api/members?state=California
//  All current senators for a state.
// ─────────────────────────────────────────────
app.get('/api/members', async (req, res) => {
  try {
    const { state } = req.query;
    if (!state) return res.status(400).json({ error: 'state is required' });

    const stateCode = STATE_CODES[state];
    if (!stateCode) return res.status(400).json({ error: `Unknown state: ${state}` });

    const all = await fetchStateMembers(stateCode);
    const members = all.filter(member => member.isSenator);
    res.json({ state, stateCode, members });
  } catch (err) {
    console.error('/api/members error:', err.message);
    res.status(500).json({ error: err.message });
  }
});

// ─────────────────────────────────────────────
//  ROUTE 1b: GET /api/members/by-zip?zip=94704
//  The user's two senators (by state), resolved through the bundled
//  ZIP→state crosswalk.
// ─────────────────────────────────────────────
app.get('/api/members/by-zip', async (req, res) => {
  try {
    const zip = String(req.query.zip || '').trim().slice(0, 5);
    if (!/^\d{5}$/.test(zip)) {
      return res.status(400).json({ error: 'Enter a valid 5-digit ZIP code.' });
    }

    const location = zipCrosswalk[zip];
    if (!location) {
      return res.status(404).json({
        error: `We couldn't match ZIP ${zip} to a state. Try a nearby residential ZIP.`,
      });
    }

    const stateName = CODE_TO_STATE[location.state] || location.state;
    const all = await fetchStateMembers(location.state);
    const senators = all.filter(member => member.isSenator);

    res.json({ zip, state: location.state, stateName, senators, members: senators });
  } catch (err) {
    console.error('/api/members/by-zip error:', err.message);
    res.status(500).json({ error: err.message });
  }
});

// ─────────────────────────────────────────────
//  ROUTE 2: GET /api/member/:bioguideId
//  Single member detail
// ─────────────────────────────────────────────
app.get('/api/member/:bioguideId', async (req, res) => {
  try {
    await ensureCache();
    const data = await congressFetch(`/member/${req.params.bioguideId}`);
    const m = data.member;
    const extra = legislatorCache[req.params.bioguideId] || {};

    res.json({
      name:        m.directOrderName || m.invertedOrderName,
      bioguideId:  m.bioguideId,
      party:       m.partyHistory?.[0]?.partyName,
      state:       m.state,
      chamber:     m.terms?.[0]?.chamber,
      district:    m.terms?.[0]?.district || null,
      imageUrl:    m.depiction?.imageUrl  || null,
      phone:       extra.phone            || null,
      contactForm: extra.contactForm      || null,
      website:     extra.website          || null,
      office:      extra.office           || null,
    });
  } catch (err) {
    console.error('/api/member error:', err.message);
    res.status(500).json({ error: err.message });
  }
});

// ─────────────────────────────────────────────
//  ROUTE 2b: GET /api/member/:bioguideId/votes?limit=20
//  Recent votes cast by a single member, shaped for the dashboard.
// ─────────────────────────────────────────────
const memberVotesCache = new Map(); // bioguideId → { votes, fetchedAt }
const MEMBER_VOTES_TTL_MS = 60 * 60 * 1000; // 1 hour — past votes don't change

function formatBillType(type) {
  const map = { HR: 'H.R.', S: 'S.', HJRES: 'H.J.Res.', SJRES: 'S.J.Res.', HRES: 'H.Res.', SRES: 'S.Res.' };
  return map[String(type).toUpperCase()] || type;
}

function shapeGovTrackVote(v) {
  const vote = v.vote || {};
  const bill  = vote.related_bill;
  let billId = (bill && bill.number != null)
    ? `${formatBillType((bill.bill_type || '').toUpperCase())}${bill.number}`
    : null;

  // Some votes reference a bill only in the question text (related_bill is null).
  if (!billId && vote.question) {
    const m = vote.question.match(/(H\.R\.|S\.|H\.Res\.|S\.Res\.|H\.J\.Res\.|S\.J\.Res\.|H\.Con\.Res\.|S\.Con\.Res\.)\s*(\d+)/i);
    if (m) billId = `${m[1].replace(/\s+/g, '')}${m[2]}`;
  }
  const label = billId
    ? (bill.title ? `${billId} — ${bill.title}` : billId)
    : (vote.question || 'Procedural vote');

  const optVal = (v.option?.value || '').toLowerCase();
  const position = optVal === 'yea' || optVal === 'yes' ? 'yea'
                 : optVal === 'nay' || optVal === 'no'  ? 'nay'
                 : 'miss';

  // Always provide a GovTrack vote page URL as fallback so every entry is linkable.
  const chamberCode = (vote.chamber_label || '').toLowerCase().startsWith('s') ? 's' : 'h';
  const votePageUrl = (vote.congress && vote.session && vote.number)
    ? `https://www.govtrack.us/congress/votes/${vote.congress}-${vote.session}/${chamberCode}${vote.number}`
    : null;

  return { bill: label, billId, date: vote.created || '', position,
           congress: vote.congress, chamber: vote.chamber_label,
           category: vote.category || null, votePageUrl };
}

app.get('/api/member/:bioguideId/votes', async (req, res) => {
  try {
    const { bioguideId } = req.params;
    const limit = Math.min(parseInt(req.query.limit || '20', 10), 50);

    const cached = memberVotesCache.get(bioguideId);
    if (cached && Date.now() - cached.fetchedAt < MEMBER_VOTES_TTL_MS) {
      return res.json({ votes: cached.votes.slice(0, limit) });
    }

    await ensureCache();
    const govtrackId = legislatorCache[bioguideId]?.govtrack;
    if (!govtrackId) {
      return res.status(404).json({ error: 'GovTrack ID not found for this member' });
    }

    const url = `${GOVTRACK_BASE}/vote_voter?person=${govtrackId}&limit=${limit}&order_by=-created`;
    const r = await fetch(url);
    if (!r.ok) throw new Error(`GovTrack error: ${r.status} ${r.statusText}`);
    const json = await r.json();

    const votes = (json.objects || []).map(shapeGovTrackVote);
    memberVotesCache.set(bioguideId, { votes, fetchedAt: Date.now() });
    res.json({ votes });
  } catch (err) {
    console.error('/api/member/votes error:', err.message);
    res.status(500).json({ error: err.message });
  }
});

// ─────────────────────────────────────────────
//  ROUTE 3: GET /api/bills?policyAreas=Health,Energy&limit=10
// ─────────────────────────────────────────────
app.get('/api/bills', async (req, res) => {
  try {
    const { policyAreas, limit = 10 } = req.query;

    if (!policyAreas) {
      const data = await congressFetch(
        `/bill/${CURRENT_CONGRESS}?sort=updateDate&limit=${limit}`
      );
      return res.json(shapeBills(data.bills));
    }

    const areas = policyAreas.split(',').map(area => area.trim());
    const fetches = areas.map(area => {
      const congressArea = POLICY_AREA_MAP[area] || area;
      return congressFetch(
        `/bill/${CURRENT_CONGRESS}?sort=updateDate&limit=${limit}&policyArea=${encodeURIComponent(congressArea)}`
      ).then(data => data.bills || []).catch(() => []);
    });

    const results = await Promise.all(fetches);
    const merged = results.flat();

    const seen = new Set();
    const deduped = merged
      .filter(bill => {
        if (seen.has(bill.number)) return false;
        seen.add(bill.number);
        return true;
      })
      .sort((billA, billB) => new Date(billB.updateDate) - new Date(billA.updateDate))
      .slice(0, parseInt(limit));

    res.json(shapeBills(deduped));
  } catch (err) {
    console.error('/api/bills error:', err.message);
    res.status(500).json({ error: err.message });
  }
});

// ─────────────────────────────────────────────
//  ROUTE 4: GET /api/bill/:type/:number/actions
// ─────────────────────────────────────────────
app.get('/api/bill/:type/:number/actions', async (req, res) => {
  try {
    const { type, number } = req.params;
    const data = await congressFetch(
      `/bill/${CURRENT_CONGRESS}/${type}/${number}/actions?limit=20`
    );

    const actions = (data.actions || []).map(action => ({
      date:    action.actionDate,
      text:    action.text,
      type:    action.type,
      chamber: action.sourceSystem?.name,
    }));

    const stages = actions.map(action => action.type);
    const alert = {
      onCalendar: stages.includes('Calendars'),
      onFloor:    stages.includes('Floor'),
      becameLaw:  stages.includes('BecameLaw'),
    };

    res.json({ type, number, congress: CURRENT_CONGRESS, alert, actions });
  } catch (err) {
    console.error('/api/bill actions error:', err.message);
    res.status(500).json({ error: err.message });
  }
});

// ─────────────────────────────────────────────
//  ROUTE 5: GET /api/bills/floor
//  Bills at Calendars or Floor stage — mobilization signal
// ─────────────────────────────────────────────
app.get('/api/bills/floor', async (req, res) => {
  try {
    const { policyAreas, limit = 20 } = req.query;
    const areas = policyAreas ? policyAreas.split(',').map(area => area.trim()) : [];

    const fetches = areas.length
      ? areas.map(area => {
          const congressArea = POLICY_AREA_MAP[area] || area;
          return congressFetch(
            `/bill/${CURRENT_CONGRESS}?sort=updateDate&limit=50&policyArea=${encodeURIComponent(congressArea)}`
          ).then(data => data.bills || []).catch(() => []);
        })
      : [congressFetch(`/bill/${CURRENT_CONGRESS}?sort=updateDate&limit=50`).then(data => data.bills || [])];

    const results = await Promise.all(fetches);
    const bills = results.flat().slice(0, 15);

    const withActions = await Promise.all(
      bills.map(async bill => {
        try {
          const actData = await congressFetch(
            `/bill/${CURRENT_CONGRESS}/${bill.type?.toLowerCase()}/${bill.number}/actions?limit=10`
          );
          const actionTypes = (actData.actions || []).map(action => action.type);
          return {
            ...bill,
            onFloor:    actionTypes.includes('Floor'),
            onCalendar: actionTypes.includes('Calendars'),
          };
        } catch {
          return { ...bill, onFloor: false, onCalendar: false };
        }
      })
    );

    res.json(shapeBills(withActions.filter(bill => bill.onFloor || bill.onCalendar)));
  } catch (err) {
    console.error('/api/bills/floor error:', err.message);
    res.status(500).json({ error: err.message });
  }
});

// ─────────────────────────────────────────────
//  ROUTE 5b: GET /api/taxonomy
//  Returns the top-level policy area names from the extractor taxonomy so the
//  frontend can power the manual-picker fallback without hardcoding them.
// ─────────────────────────────────────────────
const TAXONOMY_PATH = path.join(
  __dirname, 'extractor_service', 'data', 'expanded_policy_areas.json'
);

app.get('/api/taxonomy', async (req, res) => {
  try {
    const raw = await fs.readFile(TAXONOMY_PATH, 'utf8');
    const taxonomy = JSON.parse(raw);
    res.json({ policyAreas: Object.keys(taxonomy) });
  } catch (err) {
    console.error('/api/taxonomy error:', err.message);
    res.status(500).json({ error: err.message });
  }
});

// ─────────────────────────────────────────────
//  ROUTE 5c: GET /api/ai-available
//  Returns {available, hasApiKey} so the frontend can check AI readiness
//  without exposing the extractor port directly.
// ─────────────────────────────────────────────
app.get('/api/ai-available', async (req, res) => {
  try {
    const response = await fetch(`${EXTRACTOR_URL}/health`, { signal: AbortSignal.timeout(3000) });
    if (!response.ok) return res.json({ available: false, hasApiKey: false });
    const data = await response.json();
    res.json({ available: !!data.hasApiKey, hasApiKey: !!data.hasApiKey });
  } catch {
    res.json({ available: false, hasApiKey: false });
  }
});

// ─────────────────────────────────────────────
//  ROUTE 6: POST /api/extract  { text }
//  Proxies to the Python extractor service, which maps the user's free-text
//  description onto congressional policy areas (+ for/against stance).
// ─────────────────────────────────────────────
app.post('/api/extract', async (req, res) => {
  try {
    const text = (req.body?.text || '').trim();
    if (!text) return res.json({ interests: [] });

    const response = await fetch(`${EXTRACTOR_URL}/extract`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    });
    if (!response.ok) throw new Error(`extractor service error: ${response.status}`);
    res.json(await response.json());
  } catch (err) {
    console.error('/api/extract error:', err.message);
    res.status(502).json({
      error: 'Could not reach the extractor service. Is it running on port 8000?',
      detail: err.message,
    });
  }
});

// ─────────────────────────────────────────────
//  ROUTE 6a2: POST /api/classify  { text }
//  Proxies to the Python service, which maps a bill onto a single policy area
//  AND sub-issue — so the dashboard can filter bills at the sub-issue level.
// ─────────────────────────────────────────────
app.post('/api/classify', async (req, res) => {
  try {
    const text = (req.body?.text || '').trim();
    if (!text) return res.status(400).json({ error: 'text is required' });

    const response = await fetch(`${EXTRACTOR_URL}/classify`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    });
    if (!response.ok) throw new Error(`classifier service error: ${response.status}`);
    res.json(await response.json());
  } catch (err) {
    console.error('/api/classify error:', err.message);
    res.status(502).json({
      error: 'Could not reach the classifier service. Is it running on port 8000?',
      detail: err.message,
    });
  }
});

// ─────────────────────────────────────────────
//  ROUTE 6b: POST /api/summarize  { text, policyArea, position }
//  Proxies to the Python service, which summarizes the bill in plain language
//  framed through the policy area and the citizen's for/against stance.
// ─────────────────────────────────────────────
app.post('/api/summarize', async (req, res) => {
  try {
    const { text, policyArea, position } = req.body || {};
    if (!text || !String(text).trim()) {
      return res.status(400).json({ error: 'text is required' });
    }

    const response = await fetch(`${EXTRACTOR_URL}/summarize`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, policyArea: policyArea || '', position: position || 'for' }),
    });
    if (!response.ok) throw new Error(`summarizer service error: ${response.status}`);
    res.json(await response.json());
  } catch (err) {
    console.error('/api/summarize error:', err.message);
    res.status(502).json({
      error: 'Could not reach the summarizer service. Is it running on port 8000?',
      detail: err.message,
    });
  }
});

// ─────────────────────────────────────────────
//  ROUTE: POST /api/draft
//  Proxies to the Python /draft endpoint, which writes an AI constituent
//  letter. PII is never sent here — the browser fills placeholders locally.
// ─────────────────────────────────────────────
app.post('/api/draft', async (req, res) => {
  try {
    const { billText } = req.body || {};
    if (!billText || !String(billText).trim()) {
      return res.status(400).json({ error: 'billText is required' });
    }
    const response = await fetch(`${EXTRACTOR_URL}/draft`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(req.body),
    });
    if (!response.ok) {
      const err = await response.json().catch(() => ({}));
      return res.status(response.status).json(err);
    }
    res.json(await response.json());
  } catch (err) {
    console.error('/api/draft error:', err.message);
    res.status(502).json({
      error: 'Could not reach the drafting service. Is it running on port 8000?',
      detail: err.message,
    });
  }
});

// ─────────────────────────────────────────────
//  ROUTE: POST /api/predict
//  Proxies to the Python prediction service.
//  Returns { predictions: [{bioguideId, vote, probability}] }
// ─────────────────────────────────────────────
app.post('/api/predict', async (req, res) => {
  try {
    const response = await fetch(`${EXTRACTOR_URL}/predict`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(req.body),
    });
    if (!response.ok) {
      const err = await response.json().catch(() => ({}));
      return res.status(response.status).json(err);
    }
    res.json(await response.json());
  } catch (err) {
    console.error('/api/predict error:', err.message);
    res.status(502).json({
      error: 'Could not reach the prediction service. Is it running on port 8000?',
      detail: err.message,
    });
  }
});

// ── Shape bill objects for the frontend ──
function shapeBills(bills) {
  return (bills || []).map(bill => ({
    id:               `${bill.type?.toUpperCase()}.${bill.number}`,
    type:             bill.type,
    number:           bill.number,
    title:            bill.title,
    policyArea:       bill.policyArea?.name || '',
    updateDate:       bill.updateDate,
    latestAction:     bill.latestAction?.text || '',
    latestActionDate: bill.latestAction?.actionDate || '',
    url:              bill.url,
    onFloor:          bill.onFloor    || false,
    onCalendar:       bill.onCalendar || false,
  }));
}

// ── Start: load reference data (local), then listen immediately.
//    Legislator cache loads in the background — disk hit is near-instant anyway,
//    and ensureCache() on each route handles the rare cold-start race. ──
loadReferenceData().then(() => {
  loadLegislatorCache(); // fire-and-forget
  app.listen(PORT, HOST, () => {
    console.log(`
  ┌─────────────────────────────────────┐
  │   Whip server running               │
  │   Local:  http://localhost:${PORT}     │
  └─────────────────────────────────────┘
    `);
    if (!CONGRESS_API_KEY) {
      console.warn('  ⚠️  CONGRESS_API_KEY not set in .env — API calls will fail');
    }
    if (!GATE_ENABLED) {
      console.warn('  ⚠️  DEMO_PASSCODE / DEMO_COOKIE_SECRET not set — site is open to anyone. Fine for local dev; set both before hosting this publicly.');
    }
  });
});
