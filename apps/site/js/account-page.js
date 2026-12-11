// SPDX-License-Identifier: AGPL-3.0-or-later
// The account page (docs/services/accounts.md, "Pages" and "The API").
//
// It asks GET /config (no cookie) and GET /me; then shows one of three things: the server keeps
// no accounts; signed out (one panel: Sign in, or Create an account at #register, with Play
// without an account as a link to the Play page); signed in (the account, its cloud saves and
// Link a phone, password and deletion, and under "More" linked devices and signed-in browsers).
// Every change to the
// cloud save names the revision this page last read (If-Match), or If-None-Match: * when the
// cloud held none; when the cloud moved on (412) the person chooses which save stays. A save's
// summary is written by whoever uploaded it and is untrusted: it goes in with textContent only.
import { say, size } from './site.js';
import {
  api, ask, busy, button, cell, choice, choose, config, nameProblem, pageAfterSignIn, passwordProblem, problem,
  quiet, roman, ROLES, savedBy, sentence, when, wrong,
} from './api.js';

const $ = (id) => document.getElementById(id);
const notices = $('notices');
let settings = null;
let me = null;

function tell(region, text, failed = false) {
  say(region, text, failed);
  if (!document.activeElement || document.activeElement === document.body) region.focus();
}

// ---- which view -------------------------------------------------------------------------------

async function start() {
  settings = await config();
  if (settings.failed) {
    tell(notices, problem(settings.failed), true);
    return;
  }
  if (!settings.accounts) {
    $('none').hidden = false;
    return;
  }
  const result = await api('GET', '/me');
  if (result.ok && result.data && result.data.session) {
    me = result.data;
    choose('account');
    await signedIn();
    return;
  }
  if (result.status !== 401) {
    tell(notices, problem(result), true);
    return;
  }
  signedOut();
}

function signedOut() {
  $('signed-in').hidden = true;
  $('signed-out').hidden = false;
  $('local-chosen').hidden = choice() !== 'local';
  panel(true);
}

// The one signed-out panel: the register form at #register (when registration is open), the
// sign-in form otherwise. The links between them only change the address's fragment.
function panel(focus) {
  if (!settings || $('signed-out').hidden) return;
  const open = settings.registration === 'open';
  const register = open && location.hash === '#register';
  $('auth-title').textContent = register ? 'Create an account' : 'Sign in';
  $('sign-in').hidden = register;
  $('register').hidden = !register;
  $('show-register').hidden = register || !open;
  $('show-sign-in').hidden = !register;
  $('register-closed').hidden = open || location.hash !== '#register';
  quiet($('sign-in-notices'));
  quiet($('register-notices'));
  if (!focus) return;
  if (register) $('register-name').focus();
  else if (location.hash === '#sign-in' || location.hash === '#register') $('sign-in-name').focus();
}

window.addEventListener('hashchange', () => panel(true));

async function signedIn() {
  $('signed-out').hidden = true;
  $('signed-in').hidden = false;
  $('account-name').textContent = me.account;
  $('account-role').textContent = ROLES[me.role] || me.role;
  $('password-user').value = me.account;
  $('users').hidden = me.role !== 'admin';
  setPasswordForm(false);
  usage();
  await Promise.all([loadSaves(), loadDevices(), loadSessions()]);
}

function usage() {
  const s = me && me.saves;
  $('account-usage').textContent = s
    ? `${s.revisions} kept cop${s.revisions === 1 ? 'y' : 'ies'}, ${size(s.bytes)} of ${size(s.quota_bytes)}`
    : '';
}

async function refreshMe() {
  const result = await api('GET', '/me');
  if (result.ok && result.data) {
    me = result.data;
    usage();
  }
}

// An answer that says the session ended: back to the signed-out view.
function ended(result) {
  if (result.status !== 401) return false;
  me = null;
  signedOut();
  tell(notices, 'The session has ended. Sign in again.', true);
  return true;
}

// ---- signing in, registering, playing without an account ------------------------------------------

function afterSignIn() {
  choose('account');
  const next = pageAfterSignIn();
  if (next) {
    location.assign(next);
    return true;
  }
  return false;
}

$('sign-in').addEventListener('submit', async (event) => {
  event.preventDefault();
  const region = $('sign-in-notices');
  const name = $('sign-in-name');
  const password = $('sign-in-password');
  quiet(region);
  wrong(name, name.value.trim() ? '' : 'Type the name.');
  wrong(password, password.value ? '' : 'Type the password.');
  if (!name.value.trim()) { name.focus(); return; }
  if (!password.value) { password.focus(); return; }
  const result = await busy(event.submitter, () => api('POST', '/session', {
    json: { name: name.value.trim(), password: password.value },
  }));
  if (result.ok) {
    password.value = '';
    if (afterSignIn()) return;
    await start();
    $('account-name').focus();
    tell(notices, `Signed in as ${me ? me.account : name.value.trim()}.`);
    return;
  }
  say(region, problem(result, {
    sign_in_failed: 'The name or the password is not right. Check both and try again.',
    signed_in: 'This browser is signed in already. Reload the page.',
  }), true);
  if (result.code === 'sign_in_failed') {
    password.value = '';
    password.focus();
  }
});

$('register').addEventListener('submit', async (event) => {
  event.preventDefault();
  const region = $('register-notices');
  const name = $('register-name');
  const password = $('register-password');
  const again = $('register-again');
  quiet(region);
  const n = name.value.trim();
  const nameWrong = nameProblem(n);
  const passwordWrong = passwordProblem(password.value, n, settings.password_min, settings.password_max);
  const againWrong = !passwordWrong && password.value !== again.value ? 'The two passwords differ.' : '';
  wrong(name, nameWrong);
  wrong(password, passwordWrong);
  wrong(again, againWrong);
  if (nameWrong) { name.focus(); return; }
  if (passwordWrong) { password.focus(); return; }
  if (againWrong) { again.focus(); return; }
  const result = await busy(event.submitter, () => api('POST', '/register', { json: { name: n, password: password.value } }));
  if (result.ok) {
    password.value = '';
    again.value = '';
    if (afterSignIn()) return;
    await start();
    $('account-name').focus();
    tell(notices, `The account ${n} is made, and this browser is signed in.`);
    return;
  }
  if (result.code === 'name_taken' || result.code === 'bad_name') {
    wrong(name, result.code === 'name_taken' ? 'This name is taken. Pick another.' : sentence(result.data && result.data.message));
    name.focus();
    return;
  }
  if (result.code === 'password_rejected') {
    wrong(password, sentence(result.data && result.data.message));
    password.focus();
    return;
  }
  say(region, problem(result, {
    registration_closed: 'Registration is closed on this server. An admin of this server can make an account for you.',
    server_full: 'This server holds as many accounts as it takes. Ask its admin.',
    signed_in: 'This browser is signed in already. Reload the page.',
  }), true);
});

// The choice is kept in this browser only; the link then opens the Play page, which asks the
// server nothing.
$('local').addEventListener('click', () => choose('local'));

$('sign-out').addEventListener('click', async (event) => {
  const result = await busy(event.currentTarget, () => api('DELETE', '/session'));
  if (result.ok || result.status === 401) {
    me = null;
    signedOut();
    tell(notices, 'Signed out.');
    notices.focus();
    return;
  }
  tell(notices, problem(result), true);
});

// ---- cloud saves -----------------------------------------------------------------------------------

const savesNotices = $('saves-notices');
let current = null;
let revisions = [];

const ISLANDS = ['First', 'Second', 'Third', 'Fourth', 'Fifth', 'Sixth', 'Seventh', 'Eighth', 'Ninth', 'Tenth'];

function island(index) {
  if (!Number.isInteger(index) || index < 0) return '';
  return index < ISLANDS.length ? `${ISLANDS[index]} island` : `Island ${index + 1}`;
}

// One row per kingdom of the summary; without one, the server's reading of the archive gives the
// number of campaigns.
function kingdomRows(revision) {
  const out = [];
  const listed = revision.summary && Array.isArray(revision.summary.kingdoms) ? revision.summary.kingdoms : [];
  if (listed.length) {
    for (const k of [...listed].sort((a, b) => a.slot - b.slot)) {
      const name = k.title || (k.kind === 'challenge' ? 'Challenge' : `Campaign ${k.slot + 1}`);
      const notes = [];
      if (k.title && k.kind === 'challenge') notes.push('challenge');
      if (k.cheated) notes.push('debug console used');
      out.push({ day: k.day, name, notes, island: k.island });
    }
    return out;
  }
  const files = (revision.archive && revision.archive.files) || [];
  const global = files.find((f) => f.name === 'global-v35');
  const count = global && Number.isInteger(global.campaigns) ? global.campaigns : 0;
  for (let slot = 0; slot < count; slot += 1) out.push({ name: `Campaign ${slot + 1}`, notes: [] });
  return out;
}

function drawSaves() {
  $('cloud').hidden = !current;
  $('empty').hidden = !!current;
  $('delete-saves-part').hidden = !current;
  if (!current) return;
  const rows = $('kingdoms');
  const list = kingdomRows(current);
  rows.replaceChildren();
  for (const k of list) {
    const tr = document.createElement('tr');
    tr.append(cell(roman(k.day), 'day'));
    const name = cell(k.name);
    if (k.notes.length) {
      const note = document.createElement('span');
      note.className = 'quiet';
      note.textContent = ` (${k.notes.join(', ')})`;
      name.append(note);
    }
    tr.append(name, cell(island(k.island)));
    rows.append(tr);
  }
  if (!list.length) {
    const tr = document.createElement('tr');
    const td = cell('This save holds no campaign.');
    td.colSpan = 3;
    tr.append(td);
    rows.append(tr);
  }
  $('saved').textContent = `Saved ${when(current.created)} on ${savedBy(current.label)}, ${size(current.bytes)}.`;

  const older = revisions.filter((r) => r.revision !== current.revision);
  $('earlier').hidden = older.length === 0;
  if (!older.length) setCopies(false);
  const body = $('revisions');
  body.replaceChildren();
  for (const r of older) {
    const tr = document.createElement('tr');
    const act = document.createElement('td');
    act.className = 'act';
    act.append(button('Restore', { onClick: (event) => restore(r, event.currentTarget) }));
    tr.append(cell(when(r.created, { withTime: true })), cell(savedBy(r.label), '', 'On'), cell(size(r.bytes)), act);
    body.append(tr);
  }
}

function setCopies(open) {
  $('copies').hidden = !open;
  $('earlier').setAttribute('aria-expanded', String(open));
}

async function loadSaves() {
  const result = await api('GET', '/saves');
  if (ended(result)) return false;
  if (!result.ok) {
    tell(savesNotices, problem(result), true);
    return false;
  }
  current = result.data.current;
  revisions = result.data.revisions || [];
  drawSaves();
  return true;
}

function precondition(revision) {
  return revision ? { 'If-Match': `"${revision.revision}"` } : { 'If-None-Match': '*' };
}

function describe(revision) {
  if (!revision) return 'No save: it was deleted.';
  const first = kingdomRows(revision)[0];
  const day = first && roman(first.day) ? `Day ${roman(first.day)}, ` : '';
  return `${day}saved ${when(revision.created)} on ${savedBy(revision.label)}`;
}

async function upload(file, base) {
  const result = await api('PUT', '/saves/current', { body: file, type: 'application/octet-stream', headers: precondition(base) });
  if (ended(result)) return;
  if (result.ok) {
    await loadSaves();
    await refreshMe();
    tell(savesNotices, `${file.name} is the cloud save now.`);
    return;
  }
  if (result.status === 412) {
    const now = result.data ? result.data.current : null;
    $('conflict-cloud').textContent = describe(now);
    $('conflict-file').textContent = `${file.name}, ${size(file.size)}, changed ${when(file.lastModified)}`;
    if (await ask($('conflict')) === 'file') {
      await upload(file, now);
    } else {
      await loadSaves();
      tell(savesNotices, `${file.name} was not loaded. The cloud save stays.`);
    }
    return;
  }
  tell(savesNotices, problem(result, {
    invalid_archive: (r) => `${file.name} was refused: ${sentence(r.data && r.data.message) || 'it is not a save archive.'} Choose a .k2csave file.`,
    too_large: `${file.name} is larger than this server takes.`,
  }), true);
}

function chooseFile() {
  $('file').value = '';
  $('file').click();
}

$('file').addEventListener('change', async () => {
  const file = $('file').files && $('file').files[0];
  if (!file) return;
  quiet(savesNotices);
  if (!file.name.toLowerCase().endsWith('.k2csave')) {
    tell(savesNotices, `${file.name} is not a save archive. Choose a .k2csave file.`, true);
    return;
  }
  if (settings && file.size > settings.save_max_bytes) {
    tell(savesNotices, `${file.name} is larger than this server takes (${size(settings.save_max_bytes)}).`, true);
    return;
  }
  await upload(file, current);
});

$('load').addEventListener('click', chooseFile);
$('load-first').addEventListener('click', chooseFile);
$('earlier').addEventListener('click', () => setCopies($('copies').hidden));

// Fetched rather than linked, so that a busy server or an ended session is said in words instead
// of being saved as a file.
$('download').addEventListener('click', async (event) => {
  quiet(savesNotices);
  const result = await busy(event.currentTarget, () => api('GET', '/saves/current', { as: 'blob' }));
  if (ended(result)) return;
  if (!result.ok || !result.blob) {
    if (result.status === 404) await loadSaves();
    tell(savesNotices, problem(result, { not_found: 'There is no cloud save any more. Here is the page as it is now.' }), true);
    return;
  }
  const named = /filename="([A-Za-z0-9._-]+)"/.exec(result.headers.get('Content-Disposition') || '');
  const link = document.createElement('a');
  link.href = URL.createObjectURL(result.blob);
  link.download = named ? named[1] : 'kingdoms.k2csave';
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 60000);
});

async function restore(revision, control) {
  quiet(savesNotices);
  const result = await busy(control, () => api('POST', `/saves/revisions/${revision.revision}/restore`, {
    headers: precondition(current),
  }));
  if (ended(result)) return;
  if (result.ok) {
    await loadSaves();
    await refreshMe();
    tell(savesNotices, `The copy of ${when(revision.created, { withTime: true })} is the cloud save now.`);
    return;
  }
  if (result.status === 412 || result.status === 404) {
    await loadSaves();
    tell(savesNotices, result.status === 412
      ? 'The cloud save changed meanwhile. Here it is as it is now; choose again.'
      : 'That copy is no longer kept. Here is the list as it is now.', true);
    return;
  }
  tell(savesNotices, problem(result), true);
}

$('delete-saves').addEventListener('click', async () => {
  quiet(savesNotices);
  if (await ask($('remove-saves')) !== 'delete') return;
  const result = await api('DELETE', '/saves/current', { headers: precondition(current) });
  if (ended(result)) return;
  if (result.ok) {
    await loadSaves();
    await refreshMe();
    tell(savesNotices, 'The cloud saves are deleted. The saves on your devices stay.');
    return;
  }
  if (result.status === 412) {
    await loadSaves();
    tell(savesNotices, 'The cloud save changed meanwhile, so nothing was deleted. Look at it again first.', true);
    return;
  }
  tell(savesNotices, problem(result), true);
});

// ---- linked devices and link codes ------------------------------------------------------------

const devicesNotices = $('devices-notices');
const linkNotices = $('link-notices');
let codeTimer = null;

async function loadDevices() {
  const result = await api('GET', '/devices');
  if (ended(result)) return;
  if (!result.ok) {
    say(devicesNotices, problem(result), true);
    return;
  }
  const list = result.data.devices || [];
  const body = $('devices');
  body.replaceChildren();
  for (const d of list) {
    const tr = document.createElement('tr');
    const act = document.createElement('td');
    act.className = 'act';
    act.append(button('Remove', { onClick: (event) => removeDevice(d, event.currentTarget) }));
    tr.append(cell(d.name), cell(when(d.created), '', 'Linked'), cell(when(d.last_used, { withTime: true }), '', 'Last used'), act);
    body.append(tr);
  }
  $('devices-list').hidden = list.length === 0;
  $('devices-none').hidden = list.length !== 0;
}

async function removeDevice(device, control) {
  const result = await busy(control, () => api('DELETE', `/devices/${device.id}`));
  if (ended(result)) return;
  if (result.ok || result.status === 404) {
    await loadDevices();
    tell(devicesNotices, `${device.name} is no longer linked. Its saves stay on it.`);
    return;
  }
  tell(devicesNotices, problem(result), true);
}

function hideCode() {
  clearTimeout(codeTimer);
  codeTimer = null;
  $('code').hidden = true;
  $('code-cancel').hidden = true;
  $('link-phone').hidden = false;
}

$('link-phone').addEventListener('click', async (event) => {
  quiet(linkNotices);
  const result = await busy(event.currentTarget, () => api('POST', '/link-codes'));
  if (ended(result)) return;
  if (!result.ok || !result.data) {
    tell(linkNotices, problem(result), true);
    return;
  }
  $('code-value').textContent = result.data.code;
  const until = new Date(result.data.expires);
  $('code-caption').textContent = `Type this code on the Android game's saves screen, under Link to an account. It works once, until ${when(until, { withTime: true }).replace(/^Today /, '')}.`;
  $('code').hidden = false;
  $('code-cancel').hidden = false;
  $('link-phone').hidden = true;
  $('code-cancel').focus();
  clearTimeout(codeTimer);
  codeTimer = setTimeout(async () => {
    hideCode();
    await loadDevices();
    say(linkNotices, 'The code has run out. Make a new one when the phone is ready.');
  }, Math.max(0, until.getTime() - Date.now()));
});

$('code-cancel').addEventListener('click', async (event) => {
  const result = await busy(event.currentTarget, () => api('DELETE', '/link-codes'));
  if (ended(result)) return;
  hideCode();
  await loadDevices();
  $('link-phone').focus();
  say(linkNotices, result.ok ? 'The code no longer works.' : problem(result), !result.ok);
});

// ---- signed-in browsers ---------------------------------------------------------------------------

const sessionsNotices = $('sessions-notices');

async function loadSessions() {
  const result = await api('GET', '/sessions');
  if (ended(result)) return;
  if (!result.ok) {
    say(sessionsNotices, problem(result), true);
    return;
  }
  const body = $('sessions');
  body.replaceChildren();
  for (const s of result.data.sessions || []) {
    const tr = document.createElement('tr');
    const act = document.createElement('td');
    act.className = 'act';
    if (s.current) {
      act.textContent = 'This browser';
    } else {
      act.append(button('Sign out', { onClick: (event) => endSession(s, event.currentTarget) }));
    }
    tr.append(cell(s.label), cell(when(s.created), '', 'Signed in'), cell(when(s.last_used, { withTime: true }), '', 'Last used'), act);
    body.append(tr);
  }
}

async function endSession(session, control) {
  const result = await busy(control, () => api('DELETE', `/sessions/${session.id}`));
  if (ended(result)) return;
  if (result.ok || result.status === 404) {
    await loadSessions();
    tell(sessionsNotices, `${session.label} is signed out.`);
    return;
  }
  tell(sessionsNotices, problem(result), true);
}

// ---- password ---------------------------------------------------------------------------------------

// The form stays folded until it is asked for.
function setPasswordForm(open) {
  $('password-form').hidden = !open;
  $('change-password').hidden = open;
  $('change-password').setAttribute('aria-expanded', String(open));
}

$('change-password').addEventListener('click', () => {
  setPasswordForm(true);
  $('current').focus();
});

$('password-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const region = $('password-notices');
  const currentInput = $('current');
  const next = $('new');
  quiet(region);
  const nextWrong = passwordProblem(next.value, me && me.account, settings.password_min, settings.password_max);
  wrong(currentInput, currentInput.value ? '' : 'Type the current password.');
  wrong(next, nextWrong);
  if (!currentInput.value) { currentInput.focus(); return; }
  if (nextWrong) { next.focus(); return; }
  const result = await busy(event.submitter, () => api('PUT', '/password', { json: { current: currentInput.value, new: next.value } }));
  if (ended(result)) return;
  if (result.ok) {
    currentInput.value = '';
    next.value = '';
    setPasswordForm(false);
    await Promise.all([loadDevices(), loadSessions()]);
    tell(region, 'The password is changed. Every other browser and linked game is signed out.');
    return;
  }
  if (result.code === 'wrong_password') {
    wrong(currentInput, 'This is not the current password.');
    currentInput.value = '';
    currentInput.focus();
    return;
  }
  if (result.code === 'password_rejected') {
    wrong(next, sentence(result.data && result.data.message));
    next.focus();
    return;
  }
  tell(region, problem(result), true);
});

// ---- deleting the account ---------------------------------------------------------------------------

const removeDialog = $('remove-account');

$('delete-account').addEventListener('click', () => {
  $('remove-account-name').value = '';
  $('remove-account-password').value = '';
  wrong($('remove-account-name'), '');
  wrong($('remove-account-password'), '');
  quiet($('remove-account-notices'));
  ask(removeDialog);
});

$('remove-account-keep').addEventListener('click', () => removeDialog.close('keep'));

$('remove-account-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const name = $('remove-account-name');
  const password = $('remove-account-password');
  const nameWrong = name.value !== me.account ? `Type ${me.account} exactly.` : '';
  wrong(name, nameWrong);
  wrong(password, password.value ? '' : 'Type the password.');
  if (nameWrong) { name.focus(); return; }
  if (!password.value) { password.focus(); return; }
  const result = await busy(event.submitter, () => api('DELETE', '/account', { json: { password: password.value, confirm: name.value } }));
  if (result.ok) {
    removeDialog.close('deleted');
    const gone = me.account;
    me = null;
    choose('');
    signedOut();
    tell(notices, `The account ${gone} and its cloud saves are deleted.`);
    notices.focus();
    return;
  }
  if (result.code === 'wrong_password') {
    wrong(password, 'This is not the password.');
    password.value = '';
    password.focus();
    return;
  }
  say($('remove-account-notices'), problem(result, {
    last_admin: 'This is the last admin of this server. Make another admin first.',
  }), true);
});

start();
