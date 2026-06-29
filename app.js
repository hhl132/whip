// =============================================
//  WHIP — app.js  (shared utilities)
// =============================================

// =============================================
//  API CALLS — hit our Express server,
//  which proxies to Congress.gov with the key
// =============================================

const API_BASE = 'http://localhost:3000/api';

async function fetchMembers(stateName) {
  const response = await fetch(`${API_BASE}/members?state=${encodeURIComponent(stateName)}`);
  if (!response.ok) throw new Error(`Failed to fetch members: ${response.status}`);
  return response.json();
}

// Resolve a ZIP to the user's two senators and their House rep.
// Results are cached in localStorage for 6 hours so repeat visits are instant.
async function fetchMembersByZip(zip) {
  const cacheKey = `whip_members_${zip}`;
  const TTL = 6 * 60 * 60 * 1000;
  try {
    const cached = JSON.parse(localStorage.getItem(cacheKey) || 'null');
    if (cached && Date.now() - cached.fetchedAt < TTL) return cached.data;
  } catch { /* ignore bad cache */ }
  const response = await fetch(`${API_BASE}/members/by-zip?zip=${encodeURIComponent(zip)}`);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `Failed to look up reps: ${response.status}`);
  try { localStorage.setItem(cacheKey, JSON.stringify({ data, fetchedAt: Date.now() })); } catch { /* quota */ }
  return data;
}

// ── Rep display helpers (shared by the dashboard) ──
function partyLetter(party) {
  if (!party) return 'I';
  if (party.startsWith('Democ')) return 'D';
  if (party.startsWith('Republ')) return 'R';
  return 'I';
}
function partyClass(party) {
  if (!party) return 'ind';
  if (party.startsWith('Democ')) return 'dem';
  if (party.startsWith('Republ')) return 'rep';
  return 'ind';
}
// Congress.gov returns "Last, First"; flip to "First Last" for display.
function flipName(name) {
  if (!name) return '';
  const commaIndex = name.indexOf(',');
  if (commaIndex < 0) return name;
  return `${name.slice(commaIndex + 1).trim()} ${name.slice(0, commaIndex).trim()}`;
}
function repInitials(name) {
  const parts = flipName(name).split(/\s+/).filter(Boolean);
  return ((parts[0]?.[0] || '') + (parts[parts.length - 1]?.[0] || '')).toUpperCase();
}
function repTitle(member, stateCode) {
  const partyTag = partyLetter(member.party);
  if (member.isSenator) return `U.S. Senator (${partyTag})`;
  const seat = member.district == null ? `${stateCode} At-Large` : `${stateCode}-${member.district}`;
  return `U.S. Representative, ${seat} (${partyTag})`;
}
// Swap a broken portrait <img> for the initials avatar.
function repImgFallback(image, initials) {
  const avatar = document.createElement('div');
  avatar.className = 'rep-avatar';
  avatar.textContent = initials;
  image.replaceWith(avatar);
}

async function fetchBills(policyAreas = [], limit = 10) {
  const params = new URLSearchParams({ limit });
  if (policyAreas.length) params.set('policyAreas', policyAreas.join(','));
  const response = await fetch(`${API_BASE}/bills?${params}`);
  if (!response.ok) throw new Error(`Failed to fetch bills: ${response.status}`);
  return response.json();
}

async function fetchFloorBills(policyAreas = []) {
  const params = new URLSearchParams();
  if (policyAreas.length) params.set('policyAreas', policyAreas.join(','));
  const response = await fetch(`${API_BASE}/bills/floor?${params}`);
  if (!response.ok) throw new Error(`Failed to fetch floor bills: ${response.status}`);
  return response.json();
}

async function fetchBillActions(type, number) {
  const response = await fetch(`${API_BASE}/bill/${type}/${number}/actions`);
  if (!response.ok) throw new Error(`Failed to fetch bill actions: ${response.status}`);
  return response.json();
}

// ── Profile storage ──
// The server's data/profile.json is the source of truth; localStorage is a
// cache so pages can paint before the server responds.
const PROFILE_KEY = 'whip_profile';

async function saveProfile(profile) {
  localStorage.setItem(PROFILE_KEY, JSON.stringify(profile));
  try {
    await fetch(`${API_BASE}/profile`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(profile),
    });
  } catch (err) {
    console.warn('Could not persist profile to server:', err.message);
  }
}

// Synchronous read from the local cache, for first paint.
function loadProfile() {
  try {
    return JSON.parse(localStorage.getItem(PROFILE_KEY)) || {};
  } catch { return {}; }
}

// Authoritative read from the server, falling back to the local cache.
async function fetchProfile() {
  try {
    const response = await fetch(`${API_BASE}/profile`);
    if (response.ok) {
      const profile = await response.json();
      if (profile && Object.keys(profile).length) {
        localStorage.setItem(PROFILE_KEY, JSON.stringify(profile));
        return profile;
      }
    }
  } catch { /* fall through to cache */ }
  return loadProfile();
}

// ── Contact details (PII) — browser-only ──
// Stored ONLY in localStorage, never sent to the server or the LLM. The draft
// flow substitutes these into the [Your Name]/[Your Address]/[Your Phone / Email]
// placeholders client-side.
const PII_KEY = 'whip_pii';

function savePII(pii) {
  try { localStorage.setItem(PII_KEY, JSON.stringify(pii || {})); } catch { /* quota */ }
}

function loadPII() {
  try { return JSON.parse(localStorage.getItem(PII_KEY)) || {}; } catch { return {}; }
}

function clearPII() {
  localStorage.removeItem(PII_KEY);
}

// Read the contact-detail inputs (on the profile page) into a PII object.
function collectPII() {
  const val = (id) => (document.getElementById(id)?.value || '').trim();
  return {
    firstName: val('piiFirstName'),
    lastName:  val('piiLastName'),
    address:   val('piiAddress'),
    phone:     val('piiPhone'),
    email:     val('piiEmail'),
  };
}

// ── Taxonomy (top-level policy area names) ──
// Used by the manual-picker fallback when AI extraction is unavailable.
async function fetchTaxonomy() {
  const response = await fetch(`${API_BASE}/taxonomy`);
  if (!response.ok) throw new Error(`Failed to fetch taxonomy: ${response.status}`);
  const data = await response.json();
  return data.policyAreas || [];
}

// ── Policy-area extraction ──
// Maps the user's free-text description onto policy areas with a for/against stance.
async function extractInterests(text) {
  const response = await fetch(`${API_BASE}/extract`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text }),
  });
  if (!response.ok) {
    const errorBody = await response.json().catch(() => ({}));
    throw new Error(errorBody.error || `Extraction failed: ${response.status}`);
  }
  const data = await response.json();
  return data.interests || [];
}

// ── Bill classification ──
// Returns the bill's single policy area and sub-issue, for sub-issue filtering.
async function classifyBill(text) {
  const response = await fetch(`${API_BASE}/classify`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text }),
  });
  if (!response.ok) {
    const errorBody = await response.json().catch(() => ({}));
    throw new Error(errorBody.error || `Classification failed: ${response.status}`);
  }
  return response.json();
}

// ── Bill summarization ──
// Returns { policyArea, position, relevant, summary } for the given stance.
async function summarizeBill(text, policyArea, position = 'for') {
  const response = await fetch(`${API_BASE}/summarize`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, policyArea, position }),
  });
  if (!response.ok) {
    const errorBody = await response.json().catch(() => ({}));
    throw new Error(errorBody.error || `Summarization failed: ${response.status}`);
  }
  return response.json();
}

// ── Draft generation ──
// Returns { subject, body } for the given bill/rep/stance/tone context.
// PII placeholders in `body` are filled in by the caller, in the browser.
async function draftLetter(payload) {
  const response = await fetch(`${API_BASE}/draft`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    const errorBody = await response.json().catch(() => ({}));
    throw new Error(errorBody.error || `Draft failed: ${response.status}`);
  }
  return response.json();
}

// Clear the profile from both the local cache and the server store.
async function resetProfile() {
  localStorage.removeItem(PROFILE_KEY);
  clearPII();
  try {
    await fetch(`${API_BASE}/profile`, { method: 'DELETE' });
  } catch (err) {
    console.warn('Could not delete server profile:', err.message);
  }
}

// Click the "Whip" logo five times to reset the profile and re-onboard. A normal
// single click still navigates, after a short delay to watch for more clicks.
function wireLogoEasterEgg() {
  const logo = document.querySelector('.nav-logo');
  if (!logo) return;
  let clickCount = 0;
  let navTimer = null;
  logo.addEventListener('click', (event) => {
    event.preventDefault();
    clickCount += 1;
    clearTimeout(navTimer);
    if (clickCount >= 5) {
      clickCount = 0;
      resetProfile().then(() => {
        showToast('🧪 Profile reset — back to onboarding');
        setTimeout(() => { window.location.href = 'index.html'; }, 800);
      });
      return;
    }
    navTimer = setTimeout(() => {
      const href = logo.getAttribute('href');
      clickCount = 0;
      if (href) window.location.href = href;
    }, 400);
  });
}

wireLogoEasterEgg();

// ── Toast ──
function showToast(message, duration = 2800) {
  let toast = document.getElementById('toast');
  if (!toast) {
    toast = document.createElement('div');
    toast.id = 'toast';
    toast.className = 'toast';
    document.body.appendChild(toast);
  }
  toast.textContent = message;
  toast.classList.add('show');
  setTimeout(() => toast.classList.remove('show'), duration);
}

// ── Render extracted interests as chips (shared by onboarding + profile view) ──
const CONTESTED_AREAS = new Set([
  'Immigration',
  'Taxation',
  'Environmental Protection',
  'Civil Rights and Liberties, Minority Issues',
  'Foreign Trade and International Finance',
]);

function stanceLabel(position, policyArea = '') {
  const contested = CONTESTED_AREAS.has(policyArea);
  if (position === 'for')     return contested ? 'Supports' : 'High Priority';
  if (position === 'against') return contested ? 'Opposes'  : 'Low Priority';
  return '';
}

// With { removable: true }, each card gets an × button wired to the global
// removeInterest(index), so the profile editor can drop a detected issue.
function interestsHtml(interests = [], { removable = false } = {}) {
  if (!interests.length) {
    return `<p class="text-muted">No policy areas extracted yet.</p>`;
  }
  return `<div class="interest-list">` + interests.map((interest, index) => `
    <div class="interest-card">
      <div class="interest-head">
        <span class="interest-area">${interest.policyArea}</span>
        <span class="interest-head-right">
          ${interest.position ? `<span class="stance stance-${interest.position}">${stanceLabel(interest.position, interest.policyArea)}</span>` : ''}
          ${removable ? `<button type="button" class="interest-remove" title="Remove this issue" onclick="removeInterest(${index})">×</button>` : ''}
        </span>
      </div>
      ${interest.subissue ? `<div class="interest-sub">${interest.subissue}</div>` : ''}
      ${interest.rationale ? `<div class="interest-why">${interest.rationale}</div>` : ''}
    </div>
  `).join('') + `</div>`;
}
