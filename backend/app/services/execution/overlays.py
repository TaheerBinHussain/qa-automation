"""Overlays that block interaction: cookie-consent banners, newsletter/promo popups, age gates, country selectors and
chat widgets. One component for discovery and tests, so both see the page the same way; what was present and how it
was handled is recorded.

Detection prefers structure over wording (consent-platform markup, dialogs, fixed layers covering the page, email
fields, birth-date inputs, vendor chat frames); words in several languages are only a fallback. Project settings
(`settings["overlays"]`) choose: cookie choice (reject by default, the privacy-preserving answer), whether to
confirm age gates (off by default: it is a statement about the visitor), and extra selectors to click.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from playwright.async_api import Page


@dataclass
class OverlayPolicy:
    dismiss: bool = True
    cookie_choice: str = "reject"  # "reject" | "accept"
    confirm_age_gate: bool = False
    click_selectors: list[str] = field(default_factory=list)  # project-specific buttons, clicked first if present

    @classmethod
    def from_settings(cls, raw: dict | None) -> "OverlayPolicy":
        raw = raw or {}
        return cls(dismiss=raw.get("dismiss", True) is not False,
                   cookie_choice="accept" if str(raw.get("cookie_choice", "reject")).lower() == "accept" else "reject",
                   confirm_age_gate=bool(raw.get("confirm_age_gate", False)),
                   click_selectors=[str(x) for x in (raw.get("click_selectors") or [])][:10])

    def as_dict(self) -> dict:
        return {"dismiss": self.dismiss, "cookie_choice": self.cookie_choice, "confirm_age_gate": self.confirm_age_gate,
                "click_selectors": self.click_selectors}


_JS = r"""(policy) => {
  const vis = (e) => { if (!e) return false; const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0'; };
  const label = (b) => ((b.getAttribute('aria-label') || '') + ' ' + (b.innerText || b.value || '')).trim().toLowerCase();
  const desc = (e) => e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') +
    (typeof e.className === 'string' && e.className.trim() ? '.' + e.className.trim().split(/\s+/)[0] : '');
  const found = [];
  const click = (b) => { if (policy.detect_only) return false; try { b.click(); return true; } catch (e) { return false; } };
  const buttons = (root) => Array.from(root.querySelectorAll('button, [role=button], a, input[type=button], input[type=submit]')).filter(vis);
  const CLOSE = /^(×|✕|✖|x)$|\b(close|dismiss|no,? thanks|not now|skip|schließen|fermer|cerrar|chiudi|fechar|sluiten|закрыть|إغلاق|关闭|閉じる|닫기)\b/i;

  for (const sel of policy.click_selectors || []) {
    const b = document.querySelector(sel);
    if (vis(b)) { click(b); found.push({type: 'configured', element: sel, action: 'clicked configured selector'}); }
  }

  // 1. Cookie consent: consent-management platforms by their markup, then generic cookie containers.
  const CMP = {
    reject: ['#onetrust-reject-all-handler', '#CybotCookiebotDialogBodyButtonDecline', '.didomi-continue-without-agreeing',
             '#didomi-notice-disagree-button', '[data-cookiefirst-action=reject]', '.cc-deny', '#truste-consent-required',
             '.cky-btn-reject', '#cookie_action_close_header_reject', '[data-testid=uc-deny-all-button]', '.osano-cm-denyAll'],
    accept: ['#onetrust-accept-btn-handler', '#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll', '#didomi-notice-agree-button',
             '[data-cookiefirst-action=accept]', '.cc-allow', '.cc-dismiss', '#truste-consent-button', '.cky-btn-accept',
             '#cookie_action_close_header', '[data-testid=uc-accept-all-button]', '.osano-cm-accept-all'],
  };
  const COOKIE_BOX = '#onetrust-banner-sdk, #CybotCookiebotDialog, #didomi-host, .qc-cmp2-container, #usercentrics-root, ' +
    '#cookie-law-info-bar, .cc-window, #truste-consent-track, .cky-consent-container, .osano-cm-window, ' +
    '[id*=cookie i][role=dialog], [class*=cookie i][role=dialog], [aria-label*=cookie i], [id*=consent i], [class*=consent-banner i], ' +
    '[id*=cookie-banner i], [class*=cookie-banner i], [id*=cookie-notice i], [class*=cookie-notice i]';
  const cookieBoxes = Array.from(document.querySelectorAll(COOKIE_BOX)).filter(vis);
  if (cookieBoxes.length) {
    const order = policy.cookie_choice === 'accept' ? ['accept', 'reject'] : ['reject', 'accept'];
    let done = '';
    for (const kind of order) {
      for (const sel of CMP[kind]) { const b = document.querySelector(sel); if (vis(b) && click(b)) { done = kind + ' (' + sel + ')'; break; } }
      if (done) break;
    }
    if (!done) {
      const words = {reject: /(reject|decline|deny|refuse|only (necessary|essential)|necessary only|ablehnen|nur notwendige|refuser|tout refuser|rechazar|rifiut|recusar|weiger|odrzu|reddet|отклон|رفض|拒绝|拒否)/i,
                     accept: /(accept|agree|allow|got it|ok\b|okay|understood|akzeptier|zustimmen|accepter|j'accepte|aceptar|acept|accett|aceitar|accepteer|akceptuj|kabul|принять|موافق|قبول|同意|接受|承諾)/i};
      const bs = cookieBoxes.flatMap(buttons);
      for (const kind of order) {
        const b = bs.find(x => words[kind].test(label(x)));
        if (b && click(b)) { done = kind + ' (by wording)'; break; }
      }
      if (!done) { const b = bs.find(x => CLOSE.test(label(x))); if (b && click(b)) done = 'closed'; }
    }
    found.push({type: 'cookie_consent', element: desc(cookieBoxes[0]), action: done || 'present, not dismissed'});
  }

  // 2. Dialogs and full-page layers: age gate, country selector, newsletter / promo popup.
  const layers = Array.from(document.querySelectorAll('dialog[open], [role=dialog], [aria-modal=true], body *')).filter(e => {
    if (cookieBoxes.some(c => c.contains(e) || e.contains(c))) return false;
    const s = getComputedStyle(e);
    const isDialog = e.matches('dialog[open], [role=dialog], [aria-modal=true]');
    if (!isDialog && !['fixed', 'sticky'].includes(s.position)) return false;
    const r = e.getBoundingClientRect();
    return vis(e) && (isDialog || r.width * r.height > innerWidth * innerHeight * 0.25) && s.pointerEvents !== 'none';
  });
  const outer = layers.filter(e => !layers.some(o => o !== e && o.contains(e))).slice(0, 4);
  for (const o of outer) {
    const text = (o.innerText || '').toLowerCase();
    const hasBirth = !!o.querySelector('input[type=date], input[name*=birth i], input[name*=dob i], select[name*=year i]');
    const isAge = hasBirth || /\b(18|19|21)\+?\b/.test(text) && /(age|old|years|alter|âge|edad|età|idade|leeftijd|возраст|سن|عمر|年齢)/i.test(text);
    const isCountry = o.querySelector('select[name*=country i], select[name*=region i], [data-country]') ||
      /(choose|select|ship to).{0,20}(country|region)|land wählen|choisir.{0,10}pays|selecciona.{0,10}país|اختر البلد/i.test(text);
    const isNewsletter = !!o.querySelector('input[type=email]');
    const type = isAge ? 'age_gate' : isCountry ? 'country_selector' : isNewsletter ? 'newsletter_popup' : 'modal';
    let action = 'present, not dismissed';
    const bs = buttons(o);
    if (type === 'age_gate') {
      if (policy.confirm_age_gate) {
        const yes = bs.find(b => /(yes|enter|i am|i'm|over|ja|oui|sí|si\b|sim|да|نعم|是|はい)/i.test(label(b)));
        if (yes && click(yes)) action = 'confirmed age (project setting)';
      } else action = 'present: age confirmation is off (project setting confirm_age_gate)';
    } else {
      const clickable = (e) => vis(e) && (getComputedStyle(e).cursor === 'pointer' || e.onclick || e.hasAttribute('onclick') ||
        e.closest('.modal-footer, [class*=footer i], [class*=close i]'));
      // Close controls that are not buttons: <p>Close</p>, <span class="close">×</span>, a clickable footer text.
      const textual = Array.from(o.querySelectorAll('p, span, div, i, svg')).filter(e => e.children.length <= 1 &&
        (e.innerText || e.getAttribute('aria-label') || '').trim().length <= 20 && clickable(e));
      const close = bs.find(b => CLOSE.test(label(b)) || b.matches('[aria-label*=close i], .close, [class*=close i]')) ||
        textual.find(e => CLOSE.test(label(e)));
      if (close && click(close)) action = 'closed';
      else if (type === 'country_selector') {
        const stay = bs.find(b => /(continue|stay|shop|weiter|continuer|continuar|continua|продолжить|متابعة)/i.test(label(b)));
        if (stay && click(stay)) action = 'continued with the default country';
      }
    }
    found.push({type, element: desc(o), action});
  }

  // 3. Chat widgets: recorded (they rarely block content; tests only close them when they intercept a click).
  const chat = Array.from(document.querySelectorAll('iframe, div[id], div[class]')).find(e => vis(e) &&
    /intercom|drift|tawk|crisp|zendesk|zopim|hubspot-messages|livechat|tidio|freshchat|olark|smartsupp|chatwoot|gorgias|helpscout|chat-widget/i
      .test((e.src || '') + ' ' + e.id + ' ' + (typeof e.className === 'string' ? e.className : '')));
  if (chat) found.push({type: 'chat_widget', element: desc(chat), action: 'present'});
  return found;
}"""


async def handle_overlays(page: Page, policy: OverlayPolicy | None = None, *, press_escape: bool = True) -> list[dict]:
    """Detect and (per policy) dismiss overlays. Returns what was found and done."""
    policy = policy or OverlayPolicy()
    try:
        found = await page.evaluate(_JS, {**policy.as_dict(), "detect_only": not policy.dismiss})
    except Exception:
        return []
    if found and any(f["action"].startswith(("closed", "reject", "accept", "confirmed", "continued", "clicked")) for f in found):
        await page.wait_for_timeout(400)
    elif found and press_escape and policy.dismiss:
        try:
            await page.keyboard.press("Escape")
        except Exception:
            pass
    return found
