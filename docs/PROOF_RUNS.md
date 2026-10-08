# Client-delivery proof runs (October 2026)

Five sites, one run each, with the new design: Record login, guided exploration (gpt-4o-mini, one decision per
call), rule-based functional checks and the safety changes.
- **Rules:** no re-runs. Every confirmed defect is checked by hand in a plain browser session with no platform code.
- **Known-bug sites** (saucedemo `problem_user`, the buggy Toolshop): test-site setting, so data creation is allowed and
  purchases stay blocked.
- **Unseen sites:** production safe mode.

| # | Site | Run | Confirmed causes (real / false) | Known functional defects found | Unchecked passes | Created on site | Login held | AI cost |
|---|---|---|---|---|---|---|---|---|
| 1 | saucedemo `problem_user` | RUN-2026-000052 | 9 / **2** | 3 of 6 (1 partly) | 0 | nothing (no server) | yes (renewed once by replay) | $0.004 |

## 1. saucedemo `problem_user` (RUN-2026-000052)
- **Login:** recorded once. It held for the whole run. The site ends sessions after 10 minutes; the platform noticed
  and renewed it once by replaying the recorded steps (no AI).
- **Real (hand-checked):**
  - typing in Last Name writes into First Name (two checks);
  - the sort dropdown snaps back to "Name (A to Z)" and the order never changes;
  - "Add to cart" does nothing for the Fleece Jacket;
  - missing nosniff and frame protection headers;
  - no visible keyboard focus on the login form;
  - grey "Loading…" text at 4.12:1;
  - no `<h1>` on four pages.
- **False (platform bugs, fixed generally with fixture checks):**
  - "Login with valid credentials" (Critical). The login test types `{{credential.username}}` / `{{credential.password}}`,
    which a recorded login did not supply. They now come from what was typed in the recording.
  - "/ offers no way on" (dead end). The login page's only control is an `<input type=submit>`, which was not counted.
- **Known defects of `problem_user`:**
  - found: Last Name → First Name, and sorting broken;
  - partly found: 3 of 6 items can't be added. The Fleece Jacket was caught on its own page; the six inventory-page
    checks were merged into one as "duplicates" because the buttons share a name (fixed);
  - missed: every product shows the same picture. The item reader took the text-less image link as the item's name, so
    the picture, sort and filter checks could not judge (fixed);
  - not confirmed: spaces-only names accepted ("needs review");
  - not tested: an order completed with an empty cart (purchases blocked, as agreed).
- **Guided exploration did not run:** it planned 0 goals. Saucedemo's pages answer HTTP 404 from its static host
  although the app shows them; the goal planner skipped them as error pages (fixed: it uses the platform's
  "the app shows it" rule).
- **Passes:** all check their titles.
