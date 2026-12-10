// SPDX-License-Identifier: AGPL-3.0-or-later
// What the site's scripts share: notices and how sizes are written (docs/services/design-system.md).
// No framework and nothing from another host; the CSP allows scripts from the site only.
// Text from a file is put in with textContent, never as HTML.

// Shows one notice in a live region (an element with role="status"), replacing what was there.
export function say(region, text, failed = false) {
  const p = document.createElement('p');
  p.className = failed ? 'notice notice--failed' : 'notice';
  p.textContent = text;
  region.replaceChildren(p);
}

// A size in bytes as people read it: "58.0 MB", "1.60 GB" (decimal units, as Android and
// Windows show them), with the exact number of bytes after it for comparing.
export function size(bytes) {
  const units = [[1e9, 'GB', 2], [1e6, 'MB', 1], [1e3, 'kB', 0]];
  const exact = `${bytes.toLocaleString('en')} bytes`;
  for (const [step, unit, digits] of units) {
    if (bytes >= step) return `${(bytes / step).toFixed(digits)} ${unit} (${exact})`;
  }
  return exact;
}

// An https address, or null: nothing from a file becomes a link to anything else.
export function https(address) {
  try {
    const url = new URL(String(address));
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : null;
  } catch {
    return null;
  }
}
