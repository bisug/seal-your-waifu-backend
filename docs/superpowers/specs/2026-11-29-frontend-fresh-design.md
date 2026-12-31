# Frontend refresh design: Arcade ledger

Date: 2026-11-29

## Intent

The owner rejected the old `frontend/DESIGN.md` direction, Archive Cabinet.
Build a fresh visual language for the Telegram character-collection Mini App.
Keep every route, API call, auth flow, handler, and test. Replace only the
visual layer: tokens, type, spacing, surfaces, cards, controls, and page
headers. The app must still feel like the same product, only newly designed.

## Goals

- Distinct identity: quiet ink surfaces, ticket-stub cards, tabular figures,
  one amber accent.
- All 16 routes work at 390 px and desktop, light and dark, keyboard only.
- Text and UI boundaries meet WCAG AA. No horizontal overflow.
- No new runtime dependency. No anime.js. No build step.
- Preserve DOM contracts: `data-tab`, `data-action`, `data-field`, ids.
- Keep Bun 1.4.5 tests green and add static tests for the new identity.
- Remove `AGENTS.md` and `frontend/DESIGN.md` from version control. This
  document becomes the written direction.

## Non-goals

- Backend, API schema, database, Telegram calls, or route logic changes.
- New pages, new features, generated logos, avatars, or illustrations.
- Fabricated statistics, testimonials, or claims.
- Copying Linear, Vercel, Stripe, Notion, or any other product.

## Anti-goals

- Generic dashboard grids, glow, gradient washes, glass everywhere, pill
  everything, looping decoration, fake badges, emoji icons.
- Sterile grey default with no identity.

## Constraints

- Vanilla HTML, CSS, JS modules. Bun 1.4.5. Static publish to Cloudflare Pages.
- CSP lives in a meta tag. Telegram Web App script is deferred.
- Design tokens in `frontend/assets/styles/tokens.css`, components in
  `base.css`. Current 44 tests must stay green.
- Modern web guidance applied:
  - `<meta name="color-scheme" content="light dark">` plus CSS `:has()` mapping,
    because the meta is only a presentational hint.
  - `light-dark()` with `prefers-color-scheme` fallback, because `light-dark()`
    is newly available.
  - `clamp()` with font-relative bounds, because viewport units alone break
    browser zoom.
  - `dvh` for the app shell, `aspect-ratio` for media.
  - Native `<dialog>`, `:focus-visible`, `outline` plus offset, visible labels,
    single `h1`, skip link, `aria-current`, forced-colors fallbacks.
  - Reduced motion handled per effect, never a global `animation-duration: 0.01ms`.

## Approaches

1. **Pocket atlas.** Field-guide layout with specimen labels. Closest to the
   rejected Archive Cabinet, so it fails the fresh requirement.
2. **Arcade ledger.** Quiet ink neutral ramp, ticket-stub cards with a corner
   notch, ledger rows with tabular figures, one amber accent. Chosen. It fits
   a game with balances, ranks, eggs, and trades without inventing decoration.
3. **Club room.** Warmer social space with overlapping cards and avatar
   initials. More personality, but higher decoration and asset risk.

## Decided direction

Dials: ENERGY 2 / RHYTHM 2 / MOTION 1.

- Product. A Telegram game for hatching eggs, collecting characters, catching
  Pokémon, trading, and climbing ranks.
- Character. Exact, spirited, tactile.
- World. An arcade prize counter: ticket stubs, an ink ledger, numbered slips.
- Moments. Character images carry a price tab. The stat strip reads as a
  ledger with tabular numbers.
- Signature. A small cut-corner notch on cards and a hairline perforation on
  ledger rows. One detail, repeated only where it belongs.

### Palette and type

- Light: warm receipt paper background, ink foreground, amber accent.
- Dark: deep ink background, warm paper foreground, lighter amber accent.
- One accent.
- Display: Fraunces, chosen for printed-ticket warmth. Body: Public Sans.
  Figures: IBM Plex Mono, tabular. Fallbacks stay local system fonts.
- All token values are selected by the builder within these roles. Measure
  contrast against both themes and adjust before delivery.

### Components

- Header: quiet masthead, small top rule, text mark, menu, theme control.
- Cards: ticket-stub surface, 2px edge, cut-corner notch made with a
  pseudo-element, not `clip-path`, so focus rings are not clipped.
- Stat strip and leaderboard: ledger rows with hairline dividers and tabular
  figures, not six equal bordered cards.
- Buttons: compact, 8px radius, primary amber with ink text, ghost variant.
- Navigation: five items on bottom bar, full list in drawer, active state uses
  a bar and weight, not colour alone.
- Dialogs and toasts: keep native overlays. Blur only on dialog backdrop.
- Motion: keep view transition, toast entrance, dialog entrance, press
  feedback, and the live incubation spinner. Add nothing else.

### Themes

Keep the tri-state toggle: system default, explicit light, explicit dark.
Persist only explicit choices. Map the meta back to `color-scheme` in CSS.
Never depend on a JS-only class. Both themes must render and operate.

## What is left to the builder

- Exact token values and spacing steps, within the roles above.
- Class names and the order of CSS edits.
- Updating Google Fonts URL for Fraunces without adding a dependency.
- Updating static tests to assert the new identity and reject old tokens.
- Recording contrast measurements and the click-through at 390 px and desktop.
- Committing in small conventional commits after verification.

## Builder check calls

- Visual JS templates may be edited. `sectionHeader`, `statTile`, and the
  profile stat strip are generated in JS. Change their markup and classes for
  the ledger treatment. Keep every id, `data-tab`, `data-action`, and
  `data-field` contract. No handler or API logic changes.
- Keep purposeful motion already shipped: skeleton shimmer for loading, drawer
  scroll fade, drawer smooth scroll, and wheel rotation as the game mechanic.
  Add no new decorative motion. `MOTION 1` holds.
- Ticket-stub notch applies to character cards and Pokémon cards. Ledger
  perforation applies to stat strips and leaderboard rows. Panels, egg rows,
  milestones, tier cards, and list rows stay as quiet surfaces.

## Approval

Owner must approve this document before code is written. Deletion of
`AGENTS.md` and `frontend/DESIGN.md` is part of the approval and is reversible
through git history.
