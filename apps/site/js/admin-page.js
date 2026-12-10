// SPDX-License-Identifier: AGPL-3.0-or-later
// Users, for admins (docs/services/accounts.md, "Pages", "The API" and "Admin rules").
//
// The list comes whole from GET /admin/users; search, filters and order are done here, so a
// search never reaches the server or its log. A row's Details asks GET /admin/users/{id}. Every
// action names the account by number, so a name freed by a deletion and taken again is never
// mistaken for the old one. The API refuses what an admin may not do to their own account (409
// self) and to the last enabled admin (409 last_admin); this page says so before asking.
import { say, size } from './site.js';
import { api, ask, busy, button, cell, config, nameProblem, problem, quiet, returnAfterSignIn, ROLES, sentence, when, wrong } from './api.js';

const $ = (id) => document.getElementById(id);
const notices = $('notices');
const STATES = { active: 'Active', waiting: 'Waiting for a password', disabled: 'Disabled' };

let users = [];
let you = 0;
let enabledAdmins = 0;
let registration = { open: false, pinned: false };
let shown = null;        // the account whose details are open

function tell(region, text, failed = false) {
  say(region, text, failed);
  if (!document.activeElement || document.activeElement === document.body) region.focus();
}

function ended(result) {
  if (result.status !== 401) return false;
  returnAfterSignIn('admin.html');
  location.assign('account.html#sign-in');
  return true;
}

async function start() {
  const settings = await config();
  if (settings.failed) {
    tell(notices, problem(settings.failed), true);
    return;
  }
  if (!settings.accounts) {
    say(notices, 'This server keeps no accounts.');
    return;
  }
  await load();
}

async function load() {
  const result = await api('GET', '/admin/users');
  if (ended(result)) return false;
  if (result.status === 403) {
    $('not-admin').hidden = false;
    $('admin').hidden = true;
    return false;
  }
  if (!result.ok || !result.data) {
    tell(notices, problem(result), true);
    return false;
  }
  users = result.data.users || [];
  you = result.data.you;
  enabledAdmins = result.data.enabled_admins;
  registration = result.data.registration || registration;
  $('admin').hidden = false;
  drawRegistration();
  drawList();
  if (shown) {
    const still = users.find((u) => u.id === shown.id);
    if (still) await details(still, false); else closeDetails();
  }
  return true;
}

// ---- registration --------------------------------------------------------------------------------

function drawRegistration() {
  const line = $('registration-state');
  const control = $('registration-switch');
  if (registration.pinned) {
    line.textContent = 'Registration is closed by the server\'s configuration (K2C_RELAY_REGISTRATION=closed). Accounts are made here only.';
    control.hidden = true;
    return;
  }
  line.textContent = registration.open
    ? 'Registration is open: anyone who reaches this site can make an external-user account for cloud saves.'
    : 'Registration is closed: accounts are made here only.';
  control.textContent = registration.open ? 'Close registration' : 'Open registration';
  control.hidden = false;
}

$('registration-switch').addEventListener('click', async (event) => {
  const open = !registration.open;
  const result = await busy(event.currentTarget, () => api('PUT', '/admin/registration', { json: { open } }));
  if (ended(result)) return;
  if (result.ok) {
    await load();
    tell(notices, open ? 'Registration is open.' : 'Registration is closed. Accounts that exist stay as they are.');
    return;
  }
  tell(notices, problem(result), true);
});

// ---- the list ------------------------------------------------------------------------------------------

function matching() {
  const term = $('search').value.trim().toLowerCase();
  const role = $('filter-role').value;
  const state = $('filter-state').value;
  const list = users.filter((u) => (!term || u.name.toLowerCase().includes(term)) && (!role || u.role === role)
    && (!state || u.state === state));
  const by = $('sort').value;
  const time = (value) => (value ? new Date(value).getTime() : 0);
  list.sort((a, b) => {
    if (by === 'created') return time(b.created) - time(a.created);
    if (by === 'used') return time(b.last_used) - time(a.last_used);
    if (by === 'saves') return b.save_bytes - a.save_bytes;
    return a.name.localeCompare(b.name, 'en', { sensitivity: 'base' });
  });
  return list;
}

function drawList() {
  const list = matching();
  const body = $('users');
  body.replaceChildren();
  for (const u of list) {
    const tr = document.createElement('tr');
    if (shown && shown.id === u.id) tr.setAttribute('aria-selected', 'true');
    const name = cell(u.name);
    if (u.id === you) {
      const note = document.createElement('span');
      note.className = 'quiet';
      note.textContent = ' (you)';
      name.append(note);
    }
    const act = document.createElement('td');
    act.className = 'act';
    act.append(button('Details', { onClick: () => details(u, true) }));
    tr.append(name, cell(ROLES[u.role] || u.role, '', 'Role'), cell(STATES[u.state] || u.state, '', 'State'),
      cell(u.revisions ? size(u.save_bytes) : 'None', '', 'Cloud saves'), cell(when(u.last_used, { withTime: true }) || 'Never', '', 'Last used'), act);
    body.append(tr);
  }
  $('list-none').hidden = list.length !== 0;
  const admins = users.filter((u) => u.role === 'admin').length;
  $('list-count').textContent = `${users.length} account${users.length === 1 ? '' : 's'}, ${admins} of them admin${admins === 1 ? '' : 's'}`
    + (list.length !== users.length ? `; ${list.length} shown.` : '.');
}

for (const id of ['search', 'filter-role', 'filter-state', 'sort']) $(id).addEventListener('input', drawList);

// ---- details -------------------------------------------------------------------------------------------

function closeDetails() {
  shown = null;
  $('details').hidden = true;
  drawList();
}

// The last enabled admin, which no one may disable, demote or delete.
function lastAdmin(u) {
  return u.role === 'admin' && u.state !== 'disabled' && enabledAdmins <= 1;
}

async function details(user, focus) {
  const result = await api('GET', `/admin/users/${user.id}`);
  if (ended(result)) return;
  if (result.status === 404) {
    await load();
    tell(notices, `${user.name} is gone already. Here is the list as it is now.`, true);
    return;
  }
  if (!result.ok || !result.data) {
    tell(notices, problem(result), true);
    return;
  }
  const d = result.data;
  const u = d.user;
  shown = u;
  $('details-title').textContent = u.name;
  $('details-role').textContent = ROLES[u.role] || u.role;
  $('details-state').textContent = STATES[u.state] || u.state;
  const by = { registration: 'by registration', admin: 'by an admin', command: 'by the server command' }[u.created_by] || '';
  $('details-created').textContent = `${when(u.created, { withTime: true })} ${by}`.trim();
  $('details-password').textContent = u.password_set ? when(u.password_set, { withTime: true }) : 'Not yet';
  const saves = d.saves || {};
  $('details-saves').textContent = saves.current
    ? `${saves.revisions} kept cop${saves.revisions === 1 ? 'y' : 'ies'}, ${size(saves.bytes)} of ${size(saves.quota_bytes)}; the newest from ${when(saves.current.created, { withTime: true })}`
    : 'None';
  $('details-sessions').textContent = list(d.sessions, (s) => s.label);
  $('details-devices').textContent = list(d.devices, (x) => x.name);

  const self = u.id === you;
  const last = lastAdmin(u);
  $('details-self').hidden = !self;
  $('do-reset').disabled = self || u.state === 'disabled';
  $('do-disable').textContent = u.state === 'disabled' ? 'Enable' : 'Disable';
  $('do-disable').disabled = self || (last && u.state !== 'disabled');
  $('do-role').textContent = u.role === 'admin' ? 'Make external user' : 'Make admin';
  $('do-role').disabled = self || (last && u.role === 'admin');
  $('do-delete').disabled = self || last;
  quiet($('details-notices'));
  if (last && !self) say($('details-notices'), 'This is the last enabled admin: it cannot be disabled, made an external user or deleted.');
  $('details').hidden = false;
  drawList();
  if (focus) $('details').focus();
}

function list(items, name) {
  if (!items || !items.length) return 'None';
  return items.map((x) => `${name(x)} (last used ${when(x.last_used, { withTime: true })})`).join('; ');
}

const detailsNotices = $('details-notices');

async function question(title, text, yes) {
  $('question-title').textContent = title;
  $('question-text').textContent = text;
  $('question-yes').textContent = yes;
  return (await ask($('question'))) === 'yes';
}

async function act(control, method, path, json, done) {
  const user = shown;
  const result = await busy(control, () => api(method, `/admin/users/${user.id}${path}`, { json }));
  if (ended(result)) return null;
  if (result.ok) {
    await load();
    if (done) tell(detailsNotices, done);
    return result;
  }
  if (result.status === 404) {
    await load();
    tell(notices, `${user.name} is gone already. Here is the list as it is now.`, true);
    return null;
  }
  await load();
  tell(detailsNotices, problem(result, {
    self: 'An admin cannot do that to their own account here. Use the account page.',
    last_admin: 'This is the last enabled admin. Make another admin first.',
    account_disabled: 'The account is disabled. Enable it first.',
  }), true);
  return null;
}

function showLink(title, note, link) {
  $('link-title').textContent = title;
  $('link-note').textContent = note;
  $('link-value').value = link;
  quiet($('link-notices'));
  ask($('link-dialog')).then(() => { $('link-value').value = ''; });
  $('link-value').select();
}

$('link-copy').addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText($('link-value').value);
    say($('link-notices'), 'Copied.');
  } catch {
    $('link-value').select();
    say($('link-notices'), 'The browser did not allow copying. The link is selected: copy it with the keyboard.', true);
  }
});

$('do-reset').addEventListener('click', async (event) => {
  const u = shown;
  if (!await question(`Reset the password of ${u.name}?`,
    'The password stops working at once, and every browser, linked game and Play page of the account is signed out. You get a one-time link with which its owner sets a new password.',
    'Reset')) return;
  const result = await act(event.currentTarget, 'POST', '/reset', undefined, '');
  if (result && result.data) {
    showLink(`A link for ${u.name}`, `With it, ${u.name} sets a new password until ${when(result.data.expires, { withTime: true })}.`, result.data.link);
  }
});

$('do-disable').addEventListener('click', async (event) => {
  const u = shown;
  if (u.state === 'disabled') {
    await act(event.currentTarget, 'POST', '/enable', undefined, `${u.name} is enabled and can sign in again.`);
    return;
  }
  if (!await question(`Disable ${u.name}?`,
    'The account is signed out everywhere and cannot sign in until it is enabled again. Its cloud saves stay.', 'Disable')) return;
  await act(event.currentTarget, 'POST', '/disable', undefined, `${u.name} is disabled and signed out everywhere.`);
});

$('do-role').addEventListener('click', async (event) => {
  const u = shown;
  const role = u.role === 'admin' ? 'external-user' : 'admin';
  const words = role === 'admin'
    ? 'An admin sees every account on this page and can create, reset, disable and delete them.'
    : 'The account keeps its cloud saves and loses this page.';
  if (!await question(`Make ${u.name} ${role === 'admin' ? 'an admin' : 'an external user'}?`,
    `${words} It is signed out everywhere.`, role === 'admin' ? 'Make admin' : 'Make external user')) return;
  await act(event.currentTarget, 'PUT', '/role', { role }, `${u.name} is ${role === 'admin' ? 'an admin' : 'an external user'} now.`);
});

$('do-sign-out').addEventListener('click', async (event) => {
  const u = shown;
  await act(event.currentTarget, 'POST', '/sign-out', undefined, `${u.name} is signed out of every browser, linked game and Play page.`);
});

// ---- delete ------------------------------------------------------------------------------------------------

const deleteDialog = $('delete-dialog');

$('do-delete').addEventListener('click', () => {
  const u = shown;
  $('delete-title').textContent = `Delete ${u.name}?`;
  $('delete-label').textContent = `Type ${u.name} to confirm`;
  $('delete-name').value = '';
  wrong($('delete-name'), '');
  quiet($('delete-notices'));
  ask(deleteDialog);
});

$('delete-cancel').addEventListener('click', () => deleteDialog.close('keep'));

$('delete-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const u = shown;
  const typed = $('delete-name');
  if (typed.value !== u.name) {
    wrong(typed, `Type ${u.name} exactly as it is written.`);
    typed.focus();
    return;
  }
  wrong(typed, '');
  const result = await busy(event.submitter, () => api('DELETE', `/admin/users/${u.id}`, { json: { confirm: typed.value } }));
  if (ended(result)) return;
  if (result.ok || result.status === 404) {
    deleteDialog.close('deleted');
    closeDetails();
    await load();
    tell(notices, result.ok ? `${u.name} and its cloud saves are deleted.` : `${u.name} is gone already.`);
    notices.focus();
    return;
  }
  say($('delete-notices'), problem(result, {
    self: 'You cannot delete your own account here. Use the account page.',
    last_admin: 'This is the last enabled admin. Make another admin first.',
    confirm_mismatch: `Type ${u.name} exactly as it is written.`,
  }), true);
});

// ---- create ------------------------------------------------------------------------------------------------

const createDialog = $('create-dialog');

$('create').addEventListener('click', () => {
  $('create-name').value = '';
  $('create-role').value = 'external-user';
  wrong($('create-name'), '');
  quiet($('create-notices'));
  ask(createDialog);
});

$('create-cancel').addEventListener('click', () => createDialog.close('cancel'));

$('create-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const name = $('create-name');
  const n = name.value.trim();
  const why = nameProblem(n);
  wrong(name, why);
  if (why) { name.focus(); return; }
  const role = $('create-role').value;
  const result = await busy(event.submitter, () => api('POST', '/admin/users', { json: { name: n, role } }));
  if (ended(result)) return;
  if (result.ok && result.data) {
    createDialog.close('created');
    await load();
    const made = users.find((u) => u.id === result.data.user.id);
    if (made) await details(made, false);
    showLink(`${n} is made`, `${n} is ${role === 'admin' ? 'an admin' : 'an external user'}. With this link its owner sets the password, until ${when(result.data.expires, { withTime: true })}.`, result.data.link);
    return;
  }
  if (result.code === 'name_taken' || result.code === 'bad_name') {
    wrong(name, result.code === 'name_taken' ? 'This name is taken. Pick another.' : sentence(result.data && result.data.message));
    name.focus();
    return;
  }
  say($('create-notices'), problem(result, { server_full: 'This server holds as many accounts as it takes (K2C_RELAY_MAX_ACCOUNTS).' }), true);
});

start();
