// SPDX-License-Identifier: AGPL-3.0-or-later
// A one-time link (docs/services/accounts.md, "One-time links"): set-password.html#<token>.
// The token is taken out of the address at once (so it is not left in the history or shown over
// someone's shoulder) and kept in this page's memory only. POST /links/check says whose link it
// is; POST /links/redeem sets the password and signs this browser in.
import { say } from './site.js';
import { api, busy, choose, passwordProblem, problem, quiet, sentence, wrong } from './api.js';

const $ = (id) => document.getElementById(id);
const notices = $('notices');
const TOKEN = /^[A-Za-z0-9_-]{43}$/;

const token = location.hash.slice(1);
if (location.hash) history.replaceState(null, '', location.pathname);

let link = null;

const GONE = 'This link does not work: it was used already, it ran out, or a newer one replaced it. Ask an admin of this server for a new one.';

async function start() {
  if (!TOKEN.test(token)) {
    say(notices, token ? GONE : 'Open this page with the link you were sent. To reach it again, open the link from the message.', !!token);
    return;
  }
  const result = await api('POST', '/links/check', { json: { token } });
  if (!result.ok || !result.data) {
    say(notices, problem(result, { invalid_link: GONE, no_accounts: 'This server keeps no accounts.' }), true);
    return;
  }
  link = result.data;
  $('set-for').textContent = link.kind === 'reset'
    ? `A new password for ${link.account}. The link works once, until ${new Date(link.expires).toLocaleString('en-GB')}.`
    : `The password for the new account ${link.account}. The link works once, until ${new Date(link.expires).toLocaleString('en-GB')}.`;
  $('set-user').value = link.account;
  $('set').hidden = false;
  $('set-password').focus();
}

$('set').addEventListener('submit', async (event) => {
  event.preventDefault();
  const password = $('set-password');
  const again = $('set-again');
  quiet(notices);
  const why = passwordProblem(password.value, link.account, link.password_min, link.password_max);
  const differs = !why && password.value !== again.value ? 'The two passwords differ.' : '';
  wrong(password, why);
  wrong(again, differs);
  if (why) { password.focus(); return; }
  if (differs) { again.focus(); return; }
  const result = await busy(event.submitter, () => api('POST', '/links/redeem', { json: { token, password: password.value } }));
  if (result.ok) {
    password.value = '';
    again.value = '';
    choose('account');
    $('set').hidden = true;
    $('done').hidden = false;
    say(notices, `The password of ${link.account} is set, and this browser is signed in.`);
    notices.focus();
    return;
  }
  if (result.code === 'password_rejected') {
    wrong(password, sentence(result.data && result.data.message));
    password.focus();
    return;
  }
  say(notices, problem(result, { invalid_link: GONE }), true);
  if (result.code === 'invalid_link') $('set').hidden = true;
});

start();
