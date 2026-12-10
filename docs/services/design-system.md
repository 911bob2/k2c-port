# Design system of the site

For whoever changes the website: read this first, then look at `apps/site/design/preview.html` (every
component, in every state, in both themes). The values are in `apps/site/design/tokens.css`, the
components in `apps/site/design/components.css`, and what only the public pages need (the day theme,
the skip link, steps, commands, downloads) in `apps/site/design/public.css`. If this text and the
preview disagree, the preview is right and this text gets fixed.

The site is the public website of `k2c.911bob.dev`: what K2C Port is, the two patchers, the page that
plays a browser file, running your own server, licences, and, on a server that has them, the
optional accounts' pages for cloud saves (`accounts.md`). It has no game files. It is not a product
page and sells nothing.

`tokens.css` and `components.css` are copied word for word into the browser player's style sheet
(`port/web-shell/page/k2c-page.css`, checked by `tests/unit/test_web_page_files.py`). A change there
has to be copied there too; rules only the public pages need go into `public.css` instead.

## The idea

**Every page is a place: sky, a ground line, water.** That is how every screen of the game is
composed, and it is the only decoration the site has. Content stands in the sky; the ground line
closes it; what can be ignored lies in the water: the fan notice, which every page carries once
(the home page in its "What it is not" section instead).

Three materials, each with one meaning:

| Material | Means | Used for |
|---|---|---|
| Wood (plank) | you can press it | every button and menu entry |
| Parchment | you read it or write on it | ledgers, input fields, dialogs |
| Gold (coin) | the one thing to do next | one button per screen at most, and keyboard focus |

Banner red means "this deletes something" or "this failed", nothing else.

## Where the look comes from

- The wood, parchment, sky and gold colours were measured on screenshots of a copy of
  the game running: the pause menu's plank buttons, the day plaque, the map, the night sky.
- From the official site (kingdomthegame.com): square bevelled buttons that move down when
  pressed, a blackletter display face over Garamond text, earthy dark backgrounds, no light theme.
- **Nothing of theirs is used.** No logo, no key art, no sprite, no screenshot. Frames, nails,
  stars and water are CSS; an icon, if one is ever needed, is drawn by us on a 16 x 16 grid. Raw
  Fury's fan content policy allows non-commercial fan work for people who own the game, forbids
  suggesting endorsement, and wants it called unofficial: the notice in the water says so once.
- The three fonts are under the SIL Open Font License 1.1 and are served by the site itself;
  nothing is loaded from another host, ever. The repository holds no binaries, so the font files
  are fetched once with `python -m k2c.sitefonts` (a pinned commit of the Google Fonts
  repository, checked by SHA-256) into `apps/site/fonts/`, where their licence texts are.

## Words

The rule: no flavour text, nothing said twice.

- A screen has a title, labels and buttons. A sentence appears only where an action deletes
  something or something failed.
- Each fact is shown once. If the ledger says "Pixel 8", no line above it says which device you
  last played on.
- A button says what it does, in one to three words: "Continue", "Save to a file", "Unlink".
  The same action has the same name everywhere, and its confirmation uses the same word
  ("Unlink" then "Pixel 8 is unlinked").
- An error says what happened and what to do, in that order: "The code was not used in time. Make
  a new one." No apology, no exclamation mark, no "Oops".
- Sentence case everywhere. Plank buttons are the exception only because their face (Silkscreen)
  has no lower case, as in the game's own menu.
- No taglines, no greetings, no "Welcome back", no descriptions under headings, no tooltips that
  repeat the label, no placeholder text in fields (the label is above the field).
- Days are Roman numerals, as the game shows them. Times are "Today 21:40", "Yesterday 18:02",
  then a date.

## Type

| Face | Token | For | Never for |
|---|---|---|---|
| Jacquard 24 (pixel blackletter) | `--face-display` | the page title, once per page, in mixed case | numerals, Roman numerals, capitals in a row, anything under 36 px |
| EB Garamond | `--face-text` | everything that is read: labels, ledgers, fields, sentences | buttons |
| Silkscreen (pixel capitals) | `--face-plank` | lettering on wood: buttons, the plaque, a link code | sentences |

Sizes are the tokens `--text-small` (16 px, the smallest there is), `--text` (18 px), `--text-large`
(22 px, section headings in Garamond 600), `--title` (44 px) and `--title-large` (68 px, the home
page's title only). Commands and setting names use the system's own monospace face
(`--face-code` in `public.css`); nothing is fetched for it. A column of text or a form is at most `--measure` wide.

## Colour

All colours are tokens in `tokens.css`, grouped by material. Do not write a hex value in a page
or a component; if a new one is needed, add a token with a name that says what it is, and add it
to the preview. Measured contrast (WCAG): text on the sky 8.9, quiet text on the water 8.5, ink
on parchment 8.0, secondary ink 4.6, lettering on wood 4.8, on gold 10.4, on banner red 4.8,
failure text on the sky 7.2. Keep new pairs at 4.5 or more.

There are two themes, chosen by the system's `prefers-color-scheme`. Night (dark) is the
default and the game's own look. Day (light) is in `public.css`: the same place with a pale sky and
water and dark words; wood, parchment and gold do not change. Its pairs: text 14.7 / 10.9 (pale
and dark end of the sky), quiet text 8.7 / 6.4, links 7.5 / 5.6 on the sky and 6.0 / 4.6 on the
water, failure text 7.4 / 5.5, focus ring 6.4 / 3.9. Day has no stars.

## Shape

- No rounded corners, no blurred shadows, no gradients except the sky and its reflection.
- Edges are hard pixel lines 2 px wide; depth is a bevel (light edge top and left, dark edge
  bottom and right) and a solid dark underside. Everything sits on a 4 px grid (`--space-*`).
- Something pressed moves down 2 px. That, the focus ring and the drifting light on the water
  are all the motion there is; the drift stops under "reduce motion".
- Anything a finger has to hit is at least 44 px high.

## Layout

- `body.place` is three rows: `.sky`, `.ground`, `.water`. The ground line sits at about two
  thirds of the screen on a short page and moves down with longer content.
- The plank menu is a column at the left (Home, Patcher, Play, Self-host, Licences), content
  (`main.column`) to its right, left-aligned. On a narrow screen (down to 360 px) the menu becomes
  two columns above the content and a ledger row becomes a block.
- The first thing on every page is a skip link to the content, out of sight until focused.
- One column standing on the ground (`.sky--alone`): the game's cover while it loads.
- The game itself fills the screen (`.stage`); the page's own controls stay out of it until asked for.

## Components

Each has a class in `components.css` and an example in the preview.

| Component | Class | Rules |
|---|---|---|
| Plank button | `.plank` | Default for every action. `.plank--coin` for the one main action of a screen, `.plank--banner` for what deletes. Never two coins on one screen. A link that looks like a button is still an `<a>`. |
| Menu | `.menu` with `.plank--wide` | The current page has `aria-current="page"` and looks pressed in, lettering gold. |
| Parchment | `.parchment` | A wood-framed sheet. Holds a ledger or a dialog's text. Do not nest one in another. |
| Ledger | `table.ledger` | Rows of the same kind of thing with column heads. Not cards. The row in use has `aria-selected="true"`. Actions on the whole selection are plank buttons under the sheet; an action on one row (`td.act`) only where it cannot be misread. A ledger whose rows do not start with a day is `.ledger--plain`: on a narrow screen its rows become a column of lines. A cell that could be misread without its column head (two times in one row) carries `data-label`, which a narrow screen shows in front of it. An action column's head is `<span class="unseen">`. A ledger whose cells hold words that must not break inside (names, buttons) adds `.ledger--words`, which breaks only at word ends. |
| Facts | `dl.facts` | A few named values: an account's name and role, a file's name, size, version and checksum (`dd.hash`). Not for rows of the same kind of thing (that is a ledger). |
| Field | `.field` | Label above, input below, the failure text (`.wrong`) under the input with `aria-invalid` and `aria-describedby`. No placeholder. A `select` in a field looks like the inputs (`public.css`). |
| Filters | `.filters` (`public.css`) | A row of fields above a ledger that narrow it (search, role, state, order); they wrap on a narrow screen. Filtering happens on the page, without a request. |
| Notice | `.notice`, `.notice--failed` | What just happened, once, above the thing it concerns. No pop-up toasts. A page puts it in an element with `role="status"` (a live region) and moves the keyboard there (`tabindex="-1"`, no focus ring) when the pressed button went away. |
| State | `.state`, `--waiting`, `--differs` | Always a word; the square only repeats it for the eye. |
| Plaque | `.plaque` | The game's day plaque: one short numeral. One per screen at most. |
| Code | `.code`, `.link-code` | A one-time code to type somewhere else (the account page's link code for a phone), on its plaque. One per screen at most. |
| Steps | `ol.steps` (`public.css`) | Numbered steps, each a heading and one or two sentences; the number sits on a plaque-red square. |
| Command | `pre.command` (`public.css`) | A command to type, on parchment; long lines scroll inside it. |
| Download | `section.download` (`public.css`) | A heading, one line on what it is and what it needs, facts on parchment, one plank. |
| Dialog | `dialog.parchment` | The page's own; never `alert`, `confirm` or `prompt`. The title is the question, the buttons are the two answers by name ("Keep it", "Delete"), the safe one first and focused when it opens; Escape is the safe answer, and focus goes back to the button that opened it. |
| Progress | `.progress` | Loading the game. |

Something shown only in some states is hidden with the `hidden` attribute, which wins over a
component's own `display`.

## Pages and scripts

Plain files, no build step, served as they are: `apps/site/index.html`, `get.html`,
`self-host.html`, `licences.html`, `play/index.html` (the player's page; its folder belongs to
the browser player), and the optional accounts' pages `account.html`, `admin.html`,
`set-password.html` and `connect.html` (`docs/services/accounts.md`). Links are relative, so the
site works under any path and on any static server. Every page but the account pages works
without JavaScript. `js/get.js` (with the shared `js/site.js`) fills in the patchers' version, size
and SHA-256 from `release.json`; `js/first-visit.js` asks `/api/v1/config` once on a first visit,
and never after the visitor chose to play without an account; the account pages' scripts
(`js/api.js` and one per page) talk to the account API on the same origin. `release.json` in the repository is a sample with placeholder values
(`"sample": true`); the page says so while it is one.

The licences page writes its ledgers out; they must say what `apps/site/design/licences.json` says
(the one list of third-party software, which the app's notices are written from too), and the test
prints the rows to paste when they differ.

The Content-Security-Policy, sent by the server as a header on every page but `/play/` and repeated
in each page's meta element (without `frame-ancestors`, which only a header can carry):

```
default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:;
connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'
```

`data:` images exist for one thing: `<link rel="icon" href="data:,">`, so the browser does not ask
for `/favicon.ico` and the site needs no icon file. No inline script, no `style` attribute, no inline
event handler, nothing from another host; the preview follows the same rule
(`apps/site/design/preview.js`). Text from a file is put in with `textContent`, never as HTML. No
query strings, no analytics, and no cookie but the optional account's session cookie, set by the
server (`HttpOnly`) when someone signs in. `tests/unit/test_site_static.py` checks these rules, the
landmarks, the menu, the fan notice (once per page) and the words.

## Adding or changing something

1. Can an existing component say it? Use it.
2. If not, build the new one from tokens, in `components.css`, with a comment that says what it
   is for, and add it to `preview.html` in every state it has.
3. Look at the preview at 1280 px and at 360 px wide, in light and dark, with the keyboard only,
   and with "reduce motion" on. Check the contrast of any new colour pair in both themes.
4. Read the screen's words against the rules above and cut what a player does not need.
5. Change this document in the same commit when a rule changes.

To see the preview: `python -m k2c.sitefonts` once, then serve the `apps/site/` folder (for example
`python -m http.server --directory apps/site 8123`) and open `/design/preview.html`.

## Not allowed

- Official artwork, logos or screenshots; fonts or scripts from another host.
- New colours, sizes or faces outside the tokens; rounded corners; soft shadows; decorative
  gradients; emoji; icons where a word does the job.
- Cards for rows of data, capitals for labels, labels above headings, arrows in link text,
  entrance animations, hover effects that only decorate.
- Text that describes, welcomes, reassures or repeats.
