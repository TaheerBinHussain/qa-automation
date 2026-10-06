"""What stops automation, detected - never defeated (Part 3).

* Bot protection / web-application firewalls (Cloudflare, Akamai, PerimeterX, DataDome, Imperva, AWS WAF, Sucuri) and
  CAPTCHAs: the page or run is reported as Environment / Blocked with the reason. The platform does not try to pass
  them, rotate identities or slow-walk around rate limits.
* Login steps a test account cannot complete automatically: CAPTCHA on the login form, one-time codes (two-step
  verification), single sign-on at another domain, and login by email link. Affected tests are Blocked with the reason.

Detection uses structure first (headers, vendor markup, input autocomplete="one-time-code", a redirect to another
registrable domain); words are a fallback.
"""
from __future__ import annotations

from urllib.parse import urlparse

from app.services.execution.origin import registrable_domain

_WALL_JS = r"""() => {
  const html = document.documentElement ? document.documentElement.outerHTML.slice(0, 60000) : '';
  const title = document.title || '';
  const text = document.body ? document.body.innerText.slice(0, 4000) : '';
  const vendors = [
    // Not "/cdn-cgi/challenge-platform/scripts/jsd/": Cloudflare adds that passive script to ordinary pages.
    [/cf-chl-|__cf_chl|cdn-cgi\/challenge-platform\/(h|orchestrate)\//i, 'Cloudflare challenge'],
    [/_Incapsula_Resource|incapsula/i, 'Imperva Incapsula'],
    [/px-captcha|perimeterx|_pxCaptcha/i, 'PerimeterX (HUMAN) challenge'],
    [/captcha-delivery\.com|datadome/i, 'DataDome challenge'],
    [/awswaf|aws-waf-token|challenge\.js.*awswaf/i, 'AWS WAF challenge'],
    [/sucuri.{0,40}(firewall|cloudproxy)/i, 'Sucuri firewall'],
    [/errors\.edgesuite\.net|akamai.{0,40}reference/i, 'Akamai block page'],
  ];
  // Vendor markup only means a wall when the page is an interstitial: a site's own page that merely carries a vendor's
  // passive script (bot management, fraud tags) has content and controls (Pilot 3: Toolshop reported as blocked).
  const controls = document.querySelectorAll('a[href], button, input, select, textarea').length;
  const interstitial = controls < 15 && text.trim().length < 400;
  if (interstitial) for (const [rx, name] of vendors) if (rx.test(html)) return name;
  // Interstitial titles only (a site's own "Access denied" page for a protected area is not bot protection).
  if (/^(just a moment|attention required! \| cloudflare|checking your browser|pardon our interruption|ddos protection by)/i.test(title.trim()))
    return 'bot-protection page ("' + title.trim().slice(0, 60) + '")';
  if (/verify (that )?you are (a )?human|are you a robot|checking (if the site connection is secure|your browser)|enable javascript and cookies to continue|press (&|and) hold/i.test(text))
    return 'human-verification page';
  const frame = Array.from(document.querySelectorAll('iframe')).find(f =>
    /hcaptcha\.com|recaptcha\/(api2|enterprise)\/(anchor|bframe)|challenges\.cloudflare\.com|turnstile/.test(f.src || ''));
  if (frame && document.querySelectorAll('a[href], button, input').length < 15) return 'CAPTCHA wall (' + new URL(frame.src).hostname + ')';
  return '';
}"""

_HEADER_VENDORS = (("cf-mitigated", "Cloudflare"), ("x-datadome", "DataDome"), ("x-px-blocked", "PerimeterX"),
                   ("x-iinfo", "Imperva"), ("x-amzn-waf-action", "AWS WAF"), ("x-sucuri-block", "Sucuri"))


def wall_from_response(status: int | None, headers: dict | None) -> str:
    """A refusal recognisable from the response alone ('' if none)."""
    h = {k.lower(): str(v) for k, v in (headers or {}).items()}
    for header, vendor in _HEADER_VENDORS:
        if header in h and ((status or 0) >= 400 or header == "cf-mitigated"):
            return f"HTTP {status} {vendor} bot protection ({header}: {h[header][:40]})"
    if status == 429:
        return "HTTP 429 Too Many Requests (rate limited)"
    if status in (403, 503) and "retry-after" in h:
        return f"HTTP {status} with Retry-After: {h['retry-after']} (temporarily refused)"
    return ""


async def detect_wall(page, status: int | None = None, headers: dict | None = None) -> str:
    """Bot protection or a CAPTCHA wall in front of the page ('' if the page itself was served)."""
    reason = wall_from_response(status, headers)
    if reason:
        return reason
    try:
        found = await page.evaluate(_WALL_JS)
    except Exception:
        return ""
    return f"{found} (HTTP {status})" if found and status else found


# ---------------------------------------------------------------------------------------------------- login obstacles
_LOGIN_JS = r"""() => {
  const vis = (e) => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const inputs = Array.from(document.querySelectorAll('input')).filter(vis);
  const text = document.body ? document.body.innerText.slice(0, 4000) : '';
  const otp = inputs.find(i => i.autocomplete === 'one-time-code' ||
    /^(otp|totp|mfa|2fa|one[-_]?time|verification[-_]?code|auth[-_]?code|code|token|pin)$/i.test(i.name || i.id || '') ||
    (/^(numeric|tel)$/.test(i.inputMode || i.type) && +i.maxLength >= 4 && +i.maxLength <= 8 && !/phone|tel/i.test(i.name || '')));
  if (otp) return 'otp';
  if (/(verification code|one-time (pass)?code|two-(step|factor)|2fa|authenticator app|enter the code we sent|bestätigungscode|code de vérification|código de verificación|codice di verifica|код подтверждения|رمز التحقق|验证码|確認コード)/i.test(text)) return 'otp';
  const captcha = Array.from(document.querySelectorAll('iframe')).some(f => vis(f) &&
    /hcaptcha\.com|recaptcha|challenges\.cloudflare\.com|turnstile/.test(f.src || '')) || !!document.querySelector('.g-recaptcha, .h-captcha, .cf-turnstile');
  if (captcha) return 'captcha';
  const password = inputs.some(i => i.type === 'password');
  if (!password && /(check your (email|inbox)|we('ve| have)? (sent|emailed) you a (link|magic link|sign-in link)|magic link|login link|lien de connexion|anmeldelink|enlace de acceso|ссылк[ау] для входа)/i.test(text)) return 'email_link';
  return password ? 'password_form' : 'no_password_field';
}"""

_LINK_LOGIN_JS = (r"""() => /((e-?mail|send) me (a )?(sign[- ]?in |login |magic )?link|magic link|passwordless|"""
                  r"""sign[- ]?in link|login link|lien de connexion|anmeldelink|enlace (de acceso|mágico)|ссылк[ау] для входа)/i"""
                  r""".test(document.body ? document.body.innerText.slice(0, 4000) : '')""")

KNOWN_IDPS = ("accounts.google.com", "login.microsoftonline.com", "login.live.com", "appleid.apple.com", "okta.com",
              "auth0.com", "onelogin.com", "pingidentity.com", "duosecurity.com", "facebook.com", "github.com/login",
              "cognito", "keycloak", "b2clogin.com", "jumpcloud.com")

OBSTACLE_MESSAGES = {
    "captcha": "Login requires solving a CAPTCHA, which automated tests do not do",
    "otp": "Login requires a one-time code (two-step verification), which automated tests cannot provide",
    "sso": "Login goes through single sign-on at {host}, which needs a person or a test identity-provider account",
    "email_link": "Login works by an emailed link, which automated tests cannot receive",
    "wall": "The login page is behind bot protection ({detail})",
}


async def login_obstacle(page, login_url: str, *, after_submit: bool) -> tuple[str, str]:
    """(kind, message) when the login cannot be completed automatically; ('', '') when it can proceed."""
    wall = await detect_wall(page)
    if wall:
        return "wall", OBSTACLE_MESSAGES["wall"].format(detail=wall)
    host = (urlparse(page.url).hostname or "").lower()
    start = (urlparse(login_url).hostname or "").lower()
    if host and start and registrable_domain(host) != registrable_domain(start):
        known = next((i for i in KNOWN_IDPS if i.split("/")[0] in host), "")
        return "sso", OBSTACLE_MESSAGES["sso"].format(host=known or host)
    try:
        kind = await page.evaluate(_LOGIN_JS)
    except Exception:
        return "", ""
    if kind in ("otp", "captcha", "email_link"):
        return kind, OBSTACLE_MESSAGES[kind]
    if kind == "no_password_field" and not after_submit:
        sso_button = await page.evaluate("""() => Array.from(document.querySelectorAll('a[href], button')).some(b =>
            /(sign in|log in|continue) with|sso|single sign-on|okta|microsoft|google/i.test(b.innerText || ''))""")
        if sso_button:
            return "sso", OBSTACLE_MESSAGES["sso"].format(host="an identity provider")
        link_login = await page.evaluate(_LINK_LOGIN_JS)
        if link_login:
            return "email_link", OBSTACLE_MESSAGES["email_link"]
    return "", ""
