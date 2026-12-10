// SPDX-License-Identifier: AGPL-3.0-or-later
// What the design previews need to work, kept out of their HTML: the site's CSP allows no inline
// script, style or event handler, and the previews are served by the same server. A classic
// script, so that the previews also work opened straight from the disk.
(function () {
  'use strict';

  // A button with data-opens="ID" opens the dialog with that id.
  document.querySelectorAll('[data-opens]').forEach(function (opener) {
    opener.addEventListener('click', function () {
      var dialog = document.getElementById(opener.getAttribute('data-opens'));
      if (dialog) dialog.showModal();
    });
  });

  // Forms in a preview send nothing.
  document.querySelectorAll('form:not([method="dialog"])').forEach(function (form) {
    form.addEventListener('submit', function (event) { event.preventDefault(); });
  });

  // A progress bar is as full as its aria-valuenow says (set through the CSSOM, which the CSP
  // allows, unlike a style attribute).
  document.querySelectorAll('.progress[aria-valuenow]').forEach(function (bar) {
    var fill = bar.firstElementChild;
    var value = Math.max(0, Math.min(100, Number(bar.getAttribute('aria-valuenow')) || 0));
    if (fill) fill.style.width = value + '%';
  });
})();
