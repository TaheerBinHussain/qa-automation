"""In-page extraction script. Runs inside the target page (read-only: it never clicks, submits or mutates)."""

EXTRACT_JS = r"""
() => {
  const MAX_ELEMENTS = 400;
  const TESTID_ATTRS = ['data-testid', 'data-test-id', 'data-test', 'data-qa', 'data-cy', 'data-automation-id'];
  // English plus common other languages. Words are only an extra signal: during discovery every state-changing
  // request a click causes is blocked whatever the language (crawler.py, _mutation_guard).
  const DESTRUCTIVE = /\b(delete|remove|destroy|drop|erase|purge|wipe|deactivate|terminate|close account|cancel (subscription|order|account)|unsubscribe|place order|confirm order|buy now|purchase|pay( now)?|checkout now|submit payment|transfer|send money|reset (all|data)|revoke|löschen|entfernen|kündigen|abbestellen|bezahlen|jetzt kaufen|kaufen|bestellen|zahlungspflichtig|supprimer|effacer|résilier|se désabonner|désabonner|payer|acheter|commander|eliminar|borrar|darse de baja|cancelar suscripción|pagar|comprar|eliminare|cancellare|disiscriviti|pagare|acquista|excluir|apagar|remover|finalizar compra|verwijderen|afmelden|betalen|kopen|bestellen|usuń|zapłać|kup|sil|öde|satın al)\b|удалить|оплатить|купить|отписаться|حذف|إزالة|ادفع|شراء|اشتر|إلغاء الاشتراك|删除|支付|购买|退订|削除|購入|支払|退会|삭제|결제|구매/i;
  const LOGOUT = /\b(log ?out|sign ?out|logoff|abmelden|ausloggen|déconnexion|se déconnecter|cerrar sesión|esci|disconnetti|sair|uitloggen|wyloguj|çıkış yap)\b|выйти|تسجيل الخروج|退出登录|ログアウト|로그아웃/i;

  const clean = (s, n = 200) => (s || '').replace(/\s+/g, ' ').trim().slice(0, n);
  const isVisible = (el) => {
    const r = el.getBoundingClientRect();
    const st = window.getComputedStyle(el);
    // Off-canvas drawers/modals (translated beside the viewport) are not visible to users.
    const onScreenX = r.right > 0 && r.left < window.innerWidth;
    if (!(r.width > 0 && r.height > 0 && onScreenX)) return false;
    // checkVisibility also covers transparent or content-visibility-hidden ancestors.
    if (el.checkVisibility && !el.checkVisibility({opacityProperty: true, visibilityProperty: true})) return false;
    return st.visibility !== 'hidden' && st.display !== 'none' && st.opacity !== '0' && !el.closest('[aria-hidden="true"], [inert]');
  };
  // Screen-reader-only helpers (1-2 px, often clipped) exist for assistive tech, not for clicking.
  // The size that is actually painted: the element's box clipped by ancestors with overflow or clip set.
  const isTiny = (el) => {
    const r = el.getBoundingClientRect();
    let [l, t, rt, b] = [r.left, r.top, r.right, r.bottom];
    for (let a = el.parentElement, i = 0; a && a !== document.body && i < 8; a = a.parentElement, i++) {
      const s = window.getComputedStyle(a);
      if (s.overflowX === 'visible' && s.overflowY === 'visible' && (!s.clip || s.clip === 'auto')) continue;
      const ar = a.getBoundingClientRect();
      [l, t, rt, b] = [Math.max(l, ar.left), Math.max(t, ar.top), Math.min(rt, ar.right), Math.min(b, ar.bottom)];
    }
    return rt - l <= 2 || b - t <= 2;
  };
  // What a pointer at the element's centre would hit. Only meaningful inside the viewport.
  const coveredBy = (el) => {
    const r = el.getBoundingClientRect();
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) return '';
    const hit = document.elementFromPoint(x, y);
    if (!hit || hit === el || el.contains(hit) || hit.contains(el)) return '';
    if (hit.tagName === 'LABEL' && (hit.control === el)) return '';
    return clean(hit.tagName.toLowerCase() + (hit.id ? '#' + hit.id : '') + (typeof hit.className === 'string' && hit.className ? '.' + hit.className.split(/\s+/)[0] : ''), 80);
  };
  // Text as an accessible name sees it: DOM text without CSS text-transform, skipping hidden and aria-hidden parts.
  const domText = (root, n = 200) => {
    let out = '';
    const walk = (node) => {
      for (const c of node.childNodes) {
        if (c.nodeType === 3) { out += c.textContent; continue; }
        if (c.nodeType !== 1) continue;
        const tag = c.tagName;
        if (['SCRIPT', 'STYLE', 'TEMPLATE', 'NOSCRIPT'].includes(tag) || c.getAttribute('aria-hidden') === 'true') continue;
        const s = window.getComputedStyle(c);
        if (s.display === 'none' || s.visibility === 'hidden') continue;
        if (tag === 'IMG') { out += ' ' + (c.getAttribute('alt') || '') + ' '; continue; }
        walk(c);
        if (s.display !== 'inline') out += ' ';
      }
    };
    walk(root);
    return clean(out, n);
  };
  const cssEscape = (s) => (window.CSS && CSS.escape) ? CSS.escape(s) : s.replace(/([^a-zA-Z0-9_-])/g, '\\$1');

  const labelText = (el) => {
    if (el.labels && el.labels.length) return clean(Array.from(el.labels).map(l => domText(l)).join(' '));
    const lb = el.getAttribute('aria-labelledby');
    if (lb) return clean(lb.split(/\s+/).map(id => { const t = document.getElementById(id); return t ? domText(t) : ''; }).join(' '));
    const wrap = el.closest('label');
    if (wrap) return domText(wrap);
    return '';
  };

  const implicitRole = (el) => {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (el.getAttribute('role')) return el.getAttribute('role');
    if (tag === 'a' && el.hasAttribute('href')) return 'link';
    if (tag === 'button') return 'button';
    if (tag === 'select') return el.multiple ? 'listbox' : 'combobox';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'input') {
      if (['submit', 'button', 'reset', 'image'].includes(type)) return 'button';
      if (type === 'checkbox') return 'checkbox';
      if (type === 'radio') return 'radio';
      if (type === 'search') return 'searchbox';
      if (type === 'number') return 'spinbutton';
      if (type === 'range') return 'slider';
      if (['', 'text', 'email', 'tel', 'url'].includes(type)) return 'textbox';
    }
    return '';
  };

  const accessibleName = (el) => {
    const aria = el.getAttribute('aria-label');
    if (aria) return clean(aria);
    const lbl = labelText(el);
    if (lbl) return lbl;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && ['submit', 'button', 'reset'].includes(type)) return clean(el.value || type);
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return clean(el.getAttribute('placeholder') || el.getAttribute('title') || '');
    if (tag === 'img') return clean(el.getAttribute('alt'));
    return domText(el) || clean(el.getAttribute('title') || (el.querySelector('img[alt]') || {}).alt || '');
  };

  const uniqueCss = (el) => {
    if (el.id && document.querySelectorAll('#' + cssEscape(el.id)).length === 1) return '#' + cssEscape(el.id);
    for (const a of TESTID_ATTRS) {
      const v = el.getAttribute(a);
      if (v && document.querySelectorAll(`[${a}="${v}"]`).length === 1) return `[${a}="${v}"]`;
    }
    const name = el.getAttribute('name');
    const tag = el.tagName.toLowerCase();
    if (name) {
      const sel = `${tag}[name="${name}"]`;
      if (document.querySelectorAll(sel).length === 1) return sel;
    }
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && parts.length < 6) {
      let part = cur.tagName.toLowerCase();
      if (cur.id && document.querySelectorAll('#' + cssEscape(cur.id)).length === 1) { parts.unshift('#' + cssEscape(cur.id)); break; }
      const parent = cur.parentElement;
      if (parent) {
        const sibs = Array.from(parent.children).filter(c => c.tagName === cur.tagName);
        if (sibs.length > 1) part += `:nth-of-type(${sibs.indexOf(cur) + 1})`;
      }
      parts.unshift(part);
      cur = parent;
    }
    return parts.join(' > ');
  };

  const xpath = (el) => {
    if (el.id) return `//*[@id="${el.id}"]`;
    const segs = [];
    for (let cur = el; cur && cur.nodeType === 1; cur = cur.parentElement) {
      let i = 1;
      for (let s = cur.previousElementSibling; s; s = s.previousElementSibling) if (s.tagName === cur.tagName) i++;
      segs.unshift(`${cur.tagName.toLowerCase()}[${i}]`);
    }
    return '/' + segs.join('/');
  };

  const selectors = 'a[href], button, input:not([type=hidden]), select, textarea, [role=button], [role=link], [role=checkbox], [role=radio], [role=tab], [role=menuitem], [role=combobox], [role=switch], [role=textbox], [role=slider], input[type=range], [contenteditable=true], summary, a:not([href]), [onclick]';
  // Icon links and click handlers without href or role (a cart icon `<a class="cart">`): kept when they look clickable.
  const looksClickable = (el) => el.hasAttribute('onclick') || el.tabIndex >= 0 || getComputedStyle(el).cursor === 'pointer'
    || TESTID_ATTRS.some(a => el.hasAttribute(a));
  // Elements inside open shadow roots (web components) are collected too; role/label/text locators reach them.
  const deepAll = (root, sel, out = []) => {
    out.push(...root.querySelectorAll(sel));
    for (const host of root.querySelectorAll('*')) if (host.shadowRoot) deepAll(host.shadowRoot, sel, out);
    return out;
  };
  const nodes = deepAll(document, selectors).slice(0, MAX_ELEMENTS * 2);
  const forms = Array.from(document.querySelectorAll('form'));
  const elements = [];
  const seen = new Set();

  for (const el of nodes) {
    if (elements.length >= MAX_ELEMENTS) break;
    const tag = el.tagName.toLowerCase();
    if ((tag === 'a' && !el.hasAttribute('href') && !el.getAttribute('role')) || (tag !== 'a' && el.matches('[onclick]')
        && !el.matches(selectors.replace(', a:not([href]), [onclick]', '')))) {
      if (!looksClickable(el)) continue;
    }
    const visible = isVisible(el) && !(isTiny(el) && tag !== 'input');
    const type = (el.getAttribute('type') || (tag === 'input' ? 'text' : '')).toLowerCase();
    if (!visible && !(tag === 'input' && ['checkbox', 'radio', 'file'].includes(type))) continue;
    const css = uniqueCss(el);
    if (seen.has(css)) continue;
    seen.add(css);
    const role = implicitRole(el);
    const name = accessibleName(el);
    const label = labelText(el);
    let testId = '', testIdAttr = '';
    for (const a of TESTID_ATTRS) { if (el.getAttribute(a)) { testId = el.getAttribute(a); testIdAttr = a; break; } }
    let etype = 'other';
    if (tag === 'a') etype = 'link';
    else if (tag === 'button' || role === 'button' || el.matches('[onclick]')) etype = 'button';
    else if (tag === 'select') etype = 'dropdown';
    else if (tag === 'textarea') etype = 'textarea';
    else if (tag === 'input') etype = ({checkbox: 'checkbox', radio: 'radio', file: 'file_upload', submit: 'button', button: 'button', reset: 'button', image: 'button'})[type] || 'input';
    else if (role) etype = role;
    const form = el.form || el.closest('form');
    const formIndex = form ? forms.indexOf(form) : -1;
    const text = clean((el.innerText || el.value || ''), 120);
    const destructive = DESTRUCTIVE.test(name + ' ' + text);
    const validation = {};
    if (['input', 'textarea', 'select'].includes(tag)) {
      if (el.required || el.getAttribute('aria-required') === 'true') validation.required = true;
      for (const a of ['minlength', 'maxlength', 'min', 'max', 'pattern', 'step']) if (el.getAttribute(a) !== null) validation[a] = el.getAttribute(a);
      if (['email', 'url', 'number', 'tel', 'date', 'password'].includes(type)) validation.type = type;
      if (el.getAttribute('autocomplete')) validation.autocomplete = el.getAttribute('autocomplete');
      if (el.getAttribute('aria-invalid')) validation.aria_invalid = el.getAttribute('aria-invalid');
    }
    const options = tag === 'select' ? Array.from(el.options).slice(0, 50).map(o => ({value: o.value, label: clean(o.label || o.text, 80)})) : [];
    elements.push({
      element_type: etype, tag, role, accessible_name: name, label, test_id: testId, test_id_attr: testIdAttr,
      placeholder: clean(el.getAttribute('placeholder')), input_type: tag === 'input' ? type : '', field_name: el.getAttribute('name') || '',
      id_attr: el.id || '', css, xpath: xpath(el), text, validation, options, form_index: formIndex,
      href: tag === 'a' ? (el.href || '') : '', is_destructive: destructive, is_logout: LOGOUT.test(name + ' ' + text + ' ' + (el.getAttribute('href') || '')),
      visible, disabled: !!el.disabled, covered_by: visible ? coveredBy(el) : '',
    });
  }

  const regionOf = (el) => {
    const r = el.closest('dialog, [role=dialog], [aria-modal=true], header, footer, nav, aside, main');
    if (!r) return '';
    const t = r.tagName.toLowerCase();
    return (t === 'dialog' || r.getAttribute('role') === 'dialog' || r.getAttribute('aria-modal') === 'true') ? 'dialog' : t;
  };
  const formInfo = forms.map((f, i) => {
    // An explicit submit control wins over a plain <button> earlier in the form ("Cancel" before "Continue").
    const submit = f.querySelector('button[type=submit], input[type=submit], input[type=image]') || f.querySelector('button:not([type])');
    const controls = Array.from(f.elements || []).filter(c => c.type !== 'hidden' && c.tagName !== 'BUTTON' && c.tagName !== 'FIELDSET');
    const txt = clean((f.innerText || '') + ' ' + (f.getAttribute('action') || '') + ' ' + (f.id || '') + ' ' + (f.getAttribute('name') || ''), 400);
    return {
      form_index: i, id_attr: f.id || '', name: f.getAttribute('name') || '', action: f.getAttribute('action') || '',
      method: (f.getAttribute('method') || '').toLowerCase(),  // '' = not stated: a script may send it any way novalidate: f.noValidate,
      submit_text: submit ? clean(submit.innerText || submit.value) : '', text_excerpt: txt,
      has_password: !!f.querySelector('input[type=password]'),
      password_fields: f.querySelectorAll('input[type=password]').length,
      is_destructive: DESTRUCTIVE.test(submit ? (submit.innerText || submit.value || '') : ''),
      css: uniqueCss(f),
      region: regionOf(f),
      visible: controls.some(isVisible) || (!!submit && isVisible(submit)),
      // Field names and types (visible or not) identify the same form on every page it appears.
      control_signature: controls.map(c => `${c.getAttribute('name') || ''}:${(c.getAttribute('type') || c.tagName).toLowerCase()}`).sort().join('|'),
      submit_name: submit ? domText(submit, 80) || clean(submit.value || submit.getAttribute('aria-label') || '', 80) : '',
    };
  });

  const allHeadings = Array.from(document.querySelectorAll('h1, h2, h3')).slice(0, 60);
  // Only what a visitor can see is content. Hidden headings (closed age gates, popups, templates) are kept apart, so
  // generation never treats them as visible text and the validator can spot tests that expect them to be shown.
  const headings = allHeadings.filter(isVisible).slice(0, 30).map(h => ({level: h.tagName, text: clean(h.innerText, 150)})).filter(h => h.text);
  const hiddenTexts = Array.from(new Set(allHeadings.filter(h => !isVisible(h)).map(h => clean(h.textContent, 150))
    .concat(Array.from(document.querySelectorAll('dialog, [role=dialog], [aria-modal=true]')).filter(d => !isVisible(d))
      .map(d => clean(d.textContent, 150))))).filter(Boolean).slice(0, 20);
  const links = Array.from(document.querySelectorAll('a[href]')).slice(0, 500).map(a => ({href: a.href, text: clean(a.innerText || a.getAttribute('aria-label') || '', 100)}));
  const errorTexts = Array.from(document.querySelectorAll('[role=alert], .error, .errors, .invalid-feedback, .field-error, .help-block.error, [aria-live=assertive], .alert-danger'))
    .filter(isVisible).map(e => clean(e.innerText, 200)).filter(Boolean).slice(0, 20);
  return {
    title: document.title || '',
    url: location.href,
    lang: document.documentElement.lang || '',
    headings,
    hidden_texts: hiddenTexts,
    links,
    forms: formInfo,
    elements,
    visible_text: clean(document.body ? document.body.innerText : '', 10000),
    error_texts: errorTexts,
    meta_description: clean((document.querySelector('meta[name=description]') || {}).content || '', 300),
    canonical: (document.querySelector('link[rel=canonical]') || {}).href || '',
    frames: Array.from(document.querySelectorAll('iframe[src]')).slice(0, 20).map(f => ({src: f.src, title: clean(f.title || '', 80)})),
    // Language-independent signals of what kind of site this is (sitekind.py).
    signals: (() => {
      const types = [];
      for (const sc of document.querySelectorAll('script[type="application/ld+json"]')) {
        try { const walk = (o) => { if (!o || typeof o !== 'object') return; if (Array.isArray(o)) return o.forEach(walk);
          const t = o['@type']; if (t) types.push(...[].concat(t)); if (o['@graph']) walk(o['@graph']); };
          walk(JSON.parse(sc.textContent)); } catch (e) {}
      }
      for (const el of document.querySelectorAll('[itemtype]')) types.push((el.getAttribute('itemtype') || '').split('/').pop());
      const og = (document.querySelector('meta[property="og:type"]') || {}).content || '';
      const qty = document.querySelectorAll('input[type=number][name*=qty i], input[type=number][name*=quantity i], input[name=quantity]').length;
      const priceRx = /[$€£¥₹₩₽]\s?\d|\d[.,]\d{2}\s?(€|zł|kr|₺|د\.إ|ر\.س|EUR|USD|GBP|SAR|AED)/;
      const prices = Array.from(document.querySelectorAll('[class*=price i], [itemprop=price], [data-price]')).length +
        (priceRx.test((document.body && document.body.innerText || '').slice(0, 20000)) ? 1 : 0);
      return {jsonld_types: Array.from(new Set(types)).slice(0, 20), og_type: og,
              articles: document.querySelectorAll('article').length, times: document.querySelectorAll('time[datetime]').length,
              code_blocks: document.querySelectorAll('pre code, pre').length, prices, qty_inputs: qty,
              password_fields: document.querySelectorAll('input[type=password]').length,
              images: document.images.length,
              rss: !!document.querySelector('link[type="application/rss+xml"], link[type="application/atom+xml"]'),
              lang: document.documentElement.lang || '', dir: document.documentElement.dir || getComputedStyle(document.documentElement).direction || 'ltr',
              nav_links: document.querySelectorAll('nav a, aside a').length};
    })(),
    // In-page links to visible sections; not disclosure toggles (accordions) whose "target" is a hidden panel.
    fragment_targets: Array.from(new Set(Array.from(document.querySelectorAll('a[href*="#"]'))
      .filter(a => a.pathname === location.pathname && a.hash.length > 1
        && !['data-toggle', 'data-bs-toggle', 'aria-controls', 'aria-expanded', 'data-slide', 'data-bs-slide', 'data-slide-to',
             'data-bs-slide-to'].some(x => a.hasAttribute(x)) && a.getAttribute('role') !== 'button')
      .map(a => decodeURIComponent(a.hash.slice(1)))))
      // Only sections below the first screen: for one already in view, "scrolls to it" could never be observed.
      .filter(id => { const t = document.getElementById(id); return t && t.getClientRects().length > 0
        && t.getBoundingClientRect().top > window.innerHeight; }),
  };
}
"""

# Reads HTML5 constraint-validation messages without submitting anything.
PROBE_VALIDATION_JS = r"""
(formIndex) => {
  const form = document.querySelectorAll('form')[formIndex];
  if (!form) return [];
  const out = [];
  const fields = Array.from(form.querySelectorAll('input:not([type=hidden]):not([type=submit]):not([type=button]), textarea, select'));
  for (const el of fields) {
    const original = el.value;
    const entry = {name: el.getAttribute('name') || el.id || '', type: el.getAttribute('type') || el.tagName.toLowerCase(), probes: []};
    try {
      if (['checkbox', 'radio', 'file'].includes(entry.type) || el.tagName === 'SELECT') {
        entry.probes.push({input: '(unchanged)', valid: el.checkValidity(), message: el.validationMessage || ''});
      } else {
        el.value = '';
        entry.probes.push({input: '(empty)', valid: el.checkValidity(), message: el.validationMessage || ''});
        const t = (el.getAttribute('type') || '').toLowerCase();
        const bad = t === 'email' ? 'not-an-email' : t === 'url' ? 'not a url' : t === 'number' ? 'abc' : null;
        if (bad !== null) {
          el.value = bad;
          entry.probes.push({input: bad, valid: el.checkValidity(), message: el.validationMessage || ''});
        }
        const maxl = el.getAttribute('maxlength');
        if (maxl) entry.maxlength = parseInt(maxl);  // a constraint, not a message: browsers silently truncate
        const minl = el.getAttribute('minlength');
        if (minl && parseInt(minl) > 1) {
          el.value = 'a';
          entry.probes.push({input: `(1 char, minlength ${minl})`, valid: el.checkValidity(), message: el.validationMessage || ''});
        }
      }
    } catch (e) { entry.probes.push({input: 'error', valid: null, message: String(e)}); }
    el.value = original;
    if (entry.probes.some(p => p.valid === false || p.message)) out.push(entry);
  }
  return out;
}
"""
