// SPDX-License-Identifier: AGPL-3.0-or-later
// The Play page's way to cloud saves (docs/services/accounts.md, "The Play page and cloud
// saves"). On this site's host the Play page uses the session itself, so signed in there is
// nothing to link: the page says so and leads back. With a Play host of its own
// (settings.play_link), Allow asks POST /play-link, whose answer is the Play page's address with
// a one-use link code in the fragment, made by the server from its configuration only (so no
// page can make it send a code elsewhere); this page then goes there.
import { say } from './site.js';
import { api, busy, choose, config, problem, returnAfterSignIn } from './api.js';

const $ = (id) => document.getElementById(id);
const notices = $('notices');

async function start() {
  const settings = await config();
  if (settings.failed) {
    say(notices, problem(settings.failed), true);
    return;
  }
  if (!settings.accounts || !settings.play) {
    $('none').hidden = false;
    return;
  }
  const me = await api('GET', '/me');
  if (me.status === 401) {
    returnAfterSignIn('connect.html');
    $('go-register').hidden = settings.registration !== 'open';
    $('sign-in-first').hidden = false;
    return;
  }
  if (!me.ok || !me.data) {
    say(notices, problem(me), true);
    return;
  }
  choose('account');
  if (!settings.play_link) {
    $('on-for').textContent = `Signed in as ${me.data.account}.`;
    $('on').hidden = false;
    $('on-back').focus();
    return;
  }
  $('allow-for').textContent = `Signed in as ${me.data.account}.`;
  $('allow').hidden = false;
  $('allow-button').focus();
}

// "Play without an account" keeps that choice, as on the other pages, then follows its link.
$('go-local').addEventListener('click', () => choose('local'));

$('allow-button').addEventListener('click', async (event) => {
  const result = await busy(event.currentTarget, () => api('POST', '/play-link'));
  if (result.ok && result.data && typeof result.data.url === 'string') {
    location.assign(result.data.url);
    return;
  }
  say(notices, problem(result, { no_play_page: 'This server has no Play page.' }), true);
  notices.focus();
});

start();
