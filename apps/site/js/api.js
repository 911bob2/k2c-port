// SPDX-License-Identifier: AGPL-3.0-or-later
// What the account pages share (docs/services/accounts.md): talking to the API, the words for
// what went wrong, fields, dialogs, and how times are written. Only the account pages load this
// file; the other pages of the site make no account request.
// No framework and nothing from another host; text from the server goes in with textContent.

const API = '/api/v1';

// The choice of a first visit, kept in this browser only (never sent): 'local' after "Play
// without an account", 'account' after signing in or registering here.
const CHOICE_KEY = 'k2c.accounts';

export function choice() {
  try { return localStorage.getItem(CHOICE_KEY) || ''; } catch { return ''; }
}

export function choose(value) {
  try {
    if (value) localStorage.setItem(CHOICE_KEY, value); else localStorage.removeItem(CHOICE_KEY);
  } catch {
    // Storage is off: the choice lasts as long as the page.
  }
}

// Where to go after signing in, when a page sent the visitor to sign in first (connect.html, the
// Play page). Kept in sessionStorage: the address never says where to go.
const RETURN_KEY = 'k2c.return';
const RETURNS = ['connect.html', 'admin.html', 'play/'];

export function returnAfterSignIn(page) {
  try { sessionStorage.setItem(RETURN_KEY, page); } catch { /* storage off */ }
}

export function pageAfterSignIn() {
  let wanted = '';
  try {
    wanted = sessionStorage.getItem(RETURN_KEY) || '';
    sessionStorage.removeItem(RETURN_KEY);
  } catch { /* storage off */ }
  return RETURNS.includes(wanted) ? wanted : '';
}

// One API call. Resolves to {status, ok, data, headers, code} (and `blob` for an answer that is
// a file, with `as: 'blob'`); status 0 means no answer came. A request that changes something
// is sent as JSON (or octet-stream for a save), which the API requires; the browser adds Origin
// and Sec-Fetch-Site itself, and the session cookie (docs/services/accounts.md, "The session").
export async function api(method, path, { json, body, type, headers = {}, as = '' } = {}) {
  const init = { method, headers: { ...headers }, credentials: 'same-origin', cache: 'no-store', redirect: 'error' };
  if (method !== 'GET' && method !== 'HEAD') {
    init.headers['Content-Type'] = type || 'application/json';
    init.body = body !== undefined ? body : (json !== undefined ? JSON.stringify(json) : '');
  }
  let response;
  try {
    response = await fetch(API + path, init);
  } catch {
    return { status: 0, ok: false, data: null, headers: new Headers(), code: 'network' };
  }
  let data = null;
  let blob = null;
  if ((response.headers.get('Content-Type') || '').startsWith('application/json')) {
    try { data = await response.json(); } catch { data = null; }
  } else if (as === 'blob' && response.ok) {
    try { blob = await response.blob(); } catch { return { status: 0, ok: false, data: null, headers: new Headers(), code: 'network' }; }
  }
  return { status: response.status, ok: response.ok, data, blob, headers: response.headers,
           code: data && data.error ? data.error : '' };
}

// The server's settings, or null when it keeps no accounts ({accounts: false}) or did not answer
// ({failed: result}). No cookie is sent with it.
export async function config() {
  let response;
  try {
    response = await fetch(API + '/config', { credentials: 'omit', cache: 'no-store', redirect: 'error' });
  } catch {
    return { failed: { status: 0, ok: false, data: null, headers: new Headers(), code: 'network' } };
  }
  let data = null;
  try { data = await response.json(); } catch { data = null; }
  if (response.status === 404 || (response.ok && !(data && data.accounts === true))) return { accounts: false };
  if (!response.ok || !data) return { failed: { status: response.status, ok: false, data, headers: response.headers, code: data && data.error } };
  return data;
}

// "in 5 minutes", "in 30 seconds" from a Retry-After header (seconds), or "" when there is none.
export function retryIn(headers) {
  const seconds = parseInt(headers.get('Retry-After') || '', 10);
  if (!Number.isFinite(seconds) || seconds <= 0) return '';
  if (seconds < 60) return `in ${seconds} second${seconds === 1 ? '' : 's'}`;
  const minutes = Math.ceil(seconds / 60);
  return `in ${minutes} minute${minutes === 1 ? '' : 's'}`;
}

// The server's own message as a sentence: capital first letter, full stop at the end.
export function sentence(text) {
  const t = String(text || '').trim();
  if (!t) return '';
  return t[0].toUpperCase() + t.slice(1) + (/[.?]$/.test(t) ? '' : '.');
}

// What went wrong, then what to do. `own` maps an error code to a page's own words for it.
export function problem(result, own = {}) {
  if (own[result.code]) return typeof own[result.code] === 'function' ? own[result.code](result) : own[result.code];
  const later = retryIn(result.headers);
  switch (result.status) {
    case 0: return 'The server did not answer. Check the connection and try again.';
    case 401: return 'The session has ended. Sign in again.';
    case 403: return result.code === 'cross_origin' || result.code === 'origin_required'
      ? 'The server refused a request from this page. Reload it and try again.'
      : sentence(result.data && result.data.message) || 'This account may not do that.';
    case 404: return 'That is gone already. Reload the page.';
    case 409: return sentence(result.data && result.data.message) || 'That clashes with something that exists. Reload the page.';
    case 412: return 'The cloud save changed meanwhile. Reload the page and try again.';
    case 413: return 'That is larger than this server takes.';
    case 415: return 'The server refused a request from this page. Reload it and try again.';
    case 422: return sentence(result.data && result.data.message) || 'The server refused the file.';
    case 429: return `Too many attempts. Try again ${later || 'in a few minutes'}.`;
    case 503: return `The server is busy. Try again ${later || 'in a moment'}.`;
    case 507: return 'The server has no room for more saves. Your kingdoms stay on your devices; ask the server\'s admin.';
    default: {
      const told = sentence(result.data && result.data.message);
      if (told) return told;
      if (result.status === 400) return 'The server did not understand the request. Reload the page.';
      return `The server failed (${result.status}). Try again later.`;
    }
  }
}

// ---- notices and fields ------------------------------------------------------------------------

export function quiet(region) {
  region.replaceChildren();
}

// Marks a field as wrong, with the reason under it (`.wrong`, aria-invalid, aria-describedby).
export function wrong(input, text) {
  const id = input.id + '-wrong';
  let line = document.getElementById(id);
  if (!text) {
    input.removeAttribute('aria-invalid');
    input.removeAttribute('aria-describedby');
    if (line) line.remove();
    return;
  }
  if (!line) {
    line = document.createElement('p');
    line.className = 'wrong';
    line.id = id;
    input.after(line);
  }
  line.textContent = text;
  input.setAttribute('aria-invalid', 'true');
  input.setAttribute('aria-describedby', id);
}

// Characters as the server counts them (code points, not UTF-16 units).
export function length(text) {
  return [...text].length;
}

// Why a new password is refused before it is sent, or '' (the API's rules).
export function passwordProblem(password, account, min = 15, max = 128) {
  const n = length(password);
  if (n < min) return `At least ${min} characters.`;
  if (n > max) return `At most ${max} characters.`;
  if (/[\u0000-\u001f\u007f]/.test(password)) return 'No control characters.';
  if (account && password.trim().toLowerCase() === account.trim().toLowerCase()) return 'Not the account name.';
  return '';
}

// Why a name is refused before it is sent, or ''.
export function nameProblem(name) {
  if (!name) return 'Type a name.';
  if (!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$/.test(name)) {
    return 'Up to 32 letters, digits, dots, dashes and underscores, starting with a letter or a digit.';
  }
  return '';
}

// ---- dialogs: the page's own, never alert/confirm/prompt -----------------------------------------

// Opens a dialog and resolves to the value of the button that closed it ('' for Escape). Focus
// goes into the dialog (the element with autofocus, else the first field or button) and back.
export function ask(dialog) {
  if (dialog.open) return Promise.resolve('');
  const before = document.activeElement;
  dialog.returnValue = '';
  return new Promise((resolve) => {
    dialog.addEventListener('close', () => {
      if (before && typeof before.focus === 'function' && document.contains(before)) before.focus();
      resolve(dialog.returnValue);
    }, { once: true });
    dialog.showModal();
    const first = dialog.querySelector('[autofocus]') || dialog.querySelector('input, select, button');
    if (first) first.focus();
  });
}

// ---- words for times ---------------------------------------------------------------------------------

const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October',
                'November', 'December'];

function clock(d) {
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

function dayNumber(d) {
  return Math.round(new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime() / 86400000);
}

// "Today 21:40", "Yesterday 18:02", then a date ("3 December", with the year when it is not this
// one), in the browser's time zone.
export function when(value, { withTime = false, now = new Date() } = {}) {
  if (!value) return '';
  const d = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(d.getTime())) return '';
  const days = dayNumber(d) - dayNumber(now);
  if (days === 0) return `Today ${clock(d)}`;
  if (days === -1) return `Yesterday ${clock(d)}`;
  if (days === 1) return `Tomorrow ${clock(d)}`;
  let date = `${d.getDate()} ${MONTHS[d.getMonth()]}`;
  if (d.getFullYear() !== now.getFullYear()) date += ` ${d.getFullYear()}`;
  return withTime ? `${date} ${clock(d)}` : date;
}

const ROMAN = [[1000, 'M'], [900, 'CM'], [500, 'D'], [400, 'CD'], [100, 'C'], [90, 'XC'], [50, 'L'], [40, 'XL'],
               [10, 'X'], [9, 'IX'], [5, 'V'], [4, 'IV'], [1, 'I']];

// Days as the game shows them; past 3999 in digits.
export function roman(n) {
  if (!Number.isInteger(n) || n < 1 || n > 3999) return Number.isInteger(n) ? String(n) : '';
  let out = '';
  for (const [value, letters] of ROMAN) {
    while (n >= value) { out += letters; n -= value; }
  }
  return out;
}

// What saved a revision, from its label ("device: Pixel 8", "browser: Chrome on Windows").
export function savedBy(label) {
  const text = String(label || '');
  const cut = text.indexOf(': ');
  return cut >= 0 ? text.slice(cut + 2) : text;
}

export const ROLES = { admin: 'Admin', 'external-user': 'External user' };

// ---- building rows (untrusted text always goes in as text) -------------------------------------

export function cell(text, className, label) {
  const td = document.createElement('td');
  if (className) td.className = className;
  if (label) td.dataset.label = label;
  td.textContent = text == null ? '' : String(text);
  return td;
}

export function button(label, { kind = '', onClick } = {}) {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = kind ? `plank plank--${kind}` : 'plank';
  b.textContent = label;
  if (onClick) b.addEventListener('click', onClick);
  return b;
}

// Runs an action with its button disabled, so a second press does not send it twice.
export async function busy(control, action) {
  if (control) control.disabled = true;
  try {
    return await action();
  } finally {
    if (control && document.contains(control)) control.disabled = false;
  }
}
