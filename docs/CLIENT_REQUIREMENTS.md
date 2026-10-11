# What a client must provide for full testing

The platform can test any public website it is authorised to test, but the depth of the result depends on what the
client provides. Without the items below, the report says which parts were **not tested** and why; it never guesses.

## 1. A test or staging site (strongly recommended)

**Why:** on a live (production) site, the platform protects real data. It never registers accounts, sends contact
forms, completes orders or payments, tries wrong passwords, or runs security probes there unless the client allows
it. A form submitted with invalid data is stopped in the browser before it reaches the server. That keeps the live
site safe, but it means checkout, sign-up, contact and other data-creating flows are not tested on production.

**Provide:**
- the address of a test or staging copy of the site that is safe to change;
- confirmation that test orders, messages and accounts may be created there;
- if payments should be tested: test payment details (for example a payment provider's sandbox cards). Purchases are
  completed only on a non-production site whose project explicitly allows it.

## 2. A test account

**Why:** signed-in areas (account pages, order history, dashboards, admin screens) can only be tested while signed in.
The client signs in once with **Record login**; the platform keeps that session encrypted, checks it before and
during every run, and signs in again by repeating the recorded steps when it expires. If it can't, the run is marked
"Run not valid" and the client is asked to record again.

**Provide:**
- a dedicated test account (not a real person's account) with the role whose screens should be tested; one account per
  role (customer, admin…) if several roles matter;
- an account that will keep working: not one that a practice site deletes overnight, and not one whose password
  rotates without notice;
- no second factor on that account (one-time codes, SMS, authenticator apps, emailed links), or a test account
  exempted from it. The platform never works around these;
- someone who can do the one-time **Record login** in the dashboard (about two minutes).

**Known limits (from the final proof, October 2026: sign-in worked on 4 of 6 sites with a recorded login):**
- **Slow sites:** on a site that took over 30 seconds to answer, the sign-in was given up and the run was marked
  "Run not valid". Not fixed yet. A test site that answers within a few seconds avoids it.
- **Logins picked from styled dropdowns** are recorded and repeated since the final proof (checked on the one site
  that needed it).
- **Sites that keep the sign-in only in the open page** are supported: each signed-in test signs in inside its own
  page. Checked on two earlier proof sites, outside a scored run.
- **The platform must find a page that needs the login.** If every page it reaches looks the same signed in and out,
  or the signed-in view appears at the same address as the login, the report says "Signed-in areas not tested". Tell
  us the addresses of the signed-in pages that matter, so they can be given as start pages.

## 3. Written requirements for business rules

**Why:** the platform finds defects that hold on any site:
- broken links and images, accessibility, security headers, page speed;
- sorting, filtering, cart arithmetic, form input, search and navigation that contradict themselves.

It cannot know a business rule it was never told: "orders over €50 ship free", "a discount code applies once",
"prices include VAT", "only admins can refund". Without written rules, wrong-but-working behaviour (a wrong price, a
wrong destination, a typo) is not reported. Tests built by exploring the site record what the site does, so they can
even treat an existing defect as expected (an error message seen while exploring is the exception: it's flagged for
review).

**Provide:**
- the business rules for the flows that matter, as short testable statements (one per line, in a document or
  spreadsheet), uploaded under **Requirements**;
- acceptance criteria for any recent change that should be checked;
- known defects you already track, so the report can tell new problems from known ones.

## 4. Access through bot protection

**Why:** many sites put Cloudflare, Akamai, a CAPTCHA or similar protection in front of their pages, and some
robots.txt files ask crawlers to stay away. The platform respects both: it never solves CAPTCHAs, never disguises
itself to get past protection, and never ignores robots.txt unless the owner turns that off. A protected site gets a
report that says **"blocked: nothing was tested"**.

**Provide:**
- an allow rule for the platform's traffic in the bot-protection service (by IP address, or by a header the platform
  sends on every request, agreed in advance), on the test site at least;
- if the site's robots.txt forbids crawlers: an allow line for the platform, or written permission to turn off
  "respect robots.txt" for this target;
- the list of other hosts the site loads data from (an API host, a CDN) if they are not on the same domain.

## 5. Written authorisation

**Provide** confirmation that you own the site, or have the owner's written permission, to run automated tests
against it within the configured scope. The dashboard records this confirmation (who, when, from where) before
anything is tested.

## Summary checklist

| Item | Without it |
|---|---|
| Test or staging site, data creation allowed | Forms, sign-up, checkout and other data-creating flows are not tested |
| Test account, recorded once | Signed-in areas are not tested |
| Written business rules | Wrong-but-working behaviour is not reported |
| Access through bot protection and robots.txt | The site, or the protected part, is not tested |
| Written authorisation | Nothing is tested |
