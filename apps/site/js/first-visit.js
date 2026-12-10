// SPDX-License-Identifier: AGPL-3.0-or-later
// The home page's first visit (docs/services/accounts.md, "Pages"): when this server keeps
// accounts and this browser has not chosen yet, it offers Sign in, Create an account and Play
// without an account. After a choice it shows one line and asks the server nothing: the choice
// lives in this browser's storage only and is never sent.
import { choice, choose, config } from './api.js';

const panel = document.getElementById('cloud');
const line = document.getElementById('cloud-line');

function showLine(text) {
  line.textContent = text;
  line.hidden = false;
}

function chosen(value) {
  if (value === 'local') {
    showLine('This browser plays without an account: your kingdoms stay on your devices. To use cloud saves after all, go to the Account page.');
  } else if (value === 'account') {
    showLine('Your cloud saves and linked devices are on the Account page.');
  }
}

document.getElementById('cloud-local').addEventListener('click', () => {
  choose('local');
  panel.hidden = true;
  chosen('local');
  line.focus();
});

async function start() {
  const made = choice();
  if (made) {
    chosen(made);
    return;
  }
  // No choice yet: one request without a cookie, to learn whether this server keeps accounts.
  const settings = await config();
  if (settings.accounts) panel.hidden = false;
}

line.tabIndex = -1;
start();
