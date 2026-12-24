"""Read an application form the way a person does, and fill in one question.

The page is read top to bottom as words, headings and controls, whatever they are
built from: plain boxes, web components, lists that are really buttons, "Yes" and
"No" buttons. The words right by a control are its question, the heading above is
its section. Nothing here knows any particular site.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from playwright.sync_api import Error as PWError
from playwright.sync_api import Frame, Locator, Page

from app.answers import norm
from app.facts import parse_date, yes_no
from app.web.inspect import LOOK_JS

log = logging.getLogger(__name__)

CAPTCHA = re.compile(r"captcha|turnstile|challenges\.cloudflare|arkoselabs|datadome", re.I)

SEEN_JS = LOOK_JS + r"""
  // Can a person see it? Traps for robots are off the page, see-through or squashed.
  const seen = el => {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || r.right + scrollX <= 0 || r.bottom + scrollY <= 0) return false;
    if (!el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return false;
    for (let n = up(el); n && n !== document.body; n = up(n)) {
      const b = n.getBoundingClientRect(), st = getComputedStyle(n);
      if ((b.width < 2 || b.height < 2) && st.overflow !== 'visible' && st.display !== 'contents') return false;
    }
    return true;
  };
"""

READ_JS = "() => {" + SEEN_JS + r"""
  if (!document.body) return {};
  const made = window.__jaMade || (window.__jaMade = {ids: new WeakMap(), names: new WeakMap(), n: 0, born: Math.random()});
  const ref = el => {                       // a name tag that stays on the control
    if (!made.ids.has(el)) made.ids.set(el, String(++made.n));
    el.setAttribute('data-ja-f', made.ids.get(el));
    return made.ids.get(el);
  };
  const NOTHING = /^[-–—.…*<([\s]*(select|choose|pick|please|search|start typing|type here|make a (selection|choice)|none selected|not selected)\b|^[-–—.…\s]*$/i;
  const typeOf = el => el.localName === 'input' ? el.type : el.localName;
  const roleOf = el => (el.getAttribute('role') || '').toLowerCase();
  const near = (el, sel) => { while (el && !el.matches(sel)) el = up(el); return el; };
  const attr = (el, name) => el.getAttribute(name) || '';
  const holds = el => deep(el).some(x => /^(input|textarea|select)$/.test(x.localName) && typeOf(x) !== 'hidden');

  const seenNear = (el, levels) => { for (; el && levels >= 0; levels--, el = up(el)) if (seen(el)) return true; return false; };

  const shared = el => !!el.id && el.getRootNode().querySelectorAll(`[id="${CSS.escape(el.id)}"]`).length > 1;
  const labelsOf = el => {
    const own = [...(el.labels || [])];
    if (shared(el)) return own.filter(l => l.contains(el));
    return own.length || !el.id ? own : [...el.getRootNode().querySelectorAll(`label[for="${CSS.escape(el.id)}"]`)];
  };
  const pointed = (el, name, own = false) => attr(el, name).split(/\s+/).filter(Boolean)
    .map(id => el.getRootNode().getElementById(id)).filter(n => n && (own || !inside(el, n)));

  const opened = el => !!el.id && !!el.getRootNode().querySelector(['controls', 'owns'].map(a => `[aria-${a}~="${CSS.escape(el.id)}"]`).join());
  const kindOf = el => {
    const role = roleOf(el), type = typeOf(el);
    if (el.localName === 'input') {
      if (['hidden', 'range', 'color'].includes(type)) return '';
      if (['submit', 'button', 'image', 'reset'].includes(type)) return 'button';
      if (['file', 'radio', 'checkbox'].includes(type)) return type;
      return role === 'combobox' || /list|both/.test(attr(el, 'aria-autocomplete')) || attr(el, 'aria-haspopup') === 'listbox' ? 'list' : 'text';
    }
    if (type === 'select') return 'select';
    if (type === 'textarea') return 'text';
    if (role === 'radio') return holds(el) ? '' : 'radio';
    if (role === 'checkbox' || role === 'switch') return holds(el) ? '' : 'checkbox';
    if (role === 'combobox' || attr(el, 'aria-haspopup') === 'listbox') return holds(el) ? '' : 'list';
    if (attr(el, 'aria-haspopup') && (type === 'button' || role === 'button') && (labelsOf(el).length || squash(say(el)) && NOTHING.test(squash(say(el))))) return 'list';
    if (role === 'listbox') return el.tabIndex < 0 || holds(el) || opened(el) ? '' : 'list';     // one that shows its choices itself
    if (role === 'textbox' || (el.isContentEditable && !(el.parentElement && el.parentElement.isContentEditable))) return 'text';
    if (role === 'button' || (type === 'button' && !role)) return holds(el) ? '' : 'button';
    if (!role && /^(div|span|li|p)$/.test(type) && getComputedStyle(el).cursor === 'pointer' && getComputedStyle(up(el) || el).cursor !== 'pointer'
        && !near(el, 'a, label, button') && !deep(el).some(x => kindOf(x) || /^(a|label)$/.test(x.localName)) && /^.{1,40}$/.test(squash(say(el)))) return 'button';
    return '';
  };
  const usable = (el, kind) => {
    if (kind === 'file') return !el.disabled && (seenNear(el, 5) || labelsOf(el).some(seen));
    if (near(el, '[aria-hidden=true], [inert]')) return false;
    if (kind === 'button') return seen(el);
    if (el.disabled || attr(el, 'aria-disabled') === 'true') return false;
    if (kind === 'radio' || kind === 'checkbox') return seenNear(el, 1) || labelsOf(el).some(seen);
    if (kind === 'list') return seenNear(el, 3);
    return seen(el) && !el.readOnly;
  };

  // ---- the page in reading order: words, headings, controls
  const seq = [];
  const walk = (n, block) => {
    const last = seq[seq.length - 1], joins = last && last.words !== undefined && !last.head && last.block === block;
    if (n.nodeType === 3) {
      if (joins) last.words += n.data;
      else if (n.data.trim()) seq.push({words: n.data, block, at: up(n), node: n});
      return;
    }
    if (n.nodeType !== 1 || /^(script|style|noscript|template|svg|iframe|datalist)$/.test(n.localName)) return;
    if (n.localName === 'br') { if (joins) last.words += ' '; return; }
    const kind = kindOf(n);
    if (kind) { if (usable(n, kind)) seq.push({kind, el: n}); return; }
    const st = getComputedStyle(n);
    if (st.display === 'none' || st.visibility === 'hidden') {
      deep(n).filter(x => kindOf(x) === 'file' && usable(x, 'file')).forEach(el => seq.push({kind: 'file', el}));
      return;
    }
    if ((/^h[1-6]$/.test(n.localName) || roleOf(n) === 'heading') && !holds(n)) {
      const head = squash(say(n));
      if (head) seq.push({head, words: head, at: n});
      return;
    }
    kids(n).forEach(k => walk(k, st.display === 'inline' || st.display === 'contents' ? block : n));
  };
  walk(document.body, document.body);

  const label = el => squash(say(el)) || squash(el.value && String(el.value)) || attr(el, 'aria-label') || attr(el, 'title');
  const isInput = s => s.kind && s.kind !== 'button';
  const STAR = /^\s*[*✱＊]|[*✱＊]\s*(\([^)]*\))?\s*:?\s*$|\(required\)/i;
  const bare = t => squash(t.replace(/^[\s*]*\*|\*[\s*]*(?=:?\s*$)|[✱＊]|\(required\)/gi, ' '));
  const starred = n => ['::after', '::before'].some(p => /[*✱＊]/.test(getComputedStyle(n, p).content)) ||
    /(^|[\s_-])(required|asterisk)([\s_-]|$)/i.test(attr(n, 'class'));

  // Words belong to the question they share the smallest box with.
  const holders = new Map();                 // box -> the questions' controls in it
  const count = () => { holders.clear(); seq.filter(isInput).forEach(x => {
    for (let n = x.el; n; n = up(n)) if (!holders.get(n)?.push(x.el)) holders.set(n, [x.el]); }); };
  const about = (n, els) => {
    while (n && !holders.has(n) && !els.some(e => inside(n, e))) n = up(n);
    return !n || els.some(e => inside(n, e));
  };
  count();

  // The words right before control i, back to the control or heading before it.
  const above = (i, own) => {
    const parts = [], els = own.length ? own : [seq[i].el], row = near(els[0], 'tr, [role=row]');
    for (let j = i - 1; j >= 0 && parts.length < 4; j--) {
      const s = seq[j];
      if (s.head) { if (!parts.length) parts.push(s); break; }
      if (s.kind === 'button' && (label(s.el).length < 3 || seq[i].kind === 'file')) continue;   // a little "?", or "Upload"
      if (s.kind) break;
      const lab = near(s.at, 'label'), its = lab && lab.control;
      if (its && own.includes(its)) continue;                               // an option's own words
      if (its && !shared(its) && seq.some(x => isInput(x) && x.el === its)) break;   // another box's label
      if (!about(s.at, els) && !/:\s*$/.test(s.words)) break;                // it stands under that other box
      if (row && parts.length && inside(row, parts[0].at) && !inside(row, s.at)) break;   // the row above
      parts.unshift(s);
    }
    return parts;
  };
  // The words under its box, if they are about this question only.
  const below = (i, els) => {
    const s = seq[i + 1];
    let n = s && s.words && !s.head ? s.at : null;
    while (n && !holders.has(n)) n = up(n);
    return n && holders.get(n).every(e => els.includes(e)) && !/required|invalid|please|error/i.test(s.words) ? squash(s.words) : '';
  };
  // The nearest words straight above it, as in a table with headings over its columns.
  const straightUp = el => {
    const place = n => { const r = document.createRange(); r.selectNodeContents(n); return r.getBoundingClientRect(); };
    const r = el.getBoundingClientRect(), cell = near(el, 'td, [role=cell], [role=gridcell]');
    const over = b => b.bottom < r.top + 4 && b.left < r.right && b.right > r.left;
    let best = '', gap = 500;
    seq.filter(s => s.words && r.top - gap < s.at.getBoundingClientRect().bottom).forEach(s => {
      const b = place(s.node || s.at);
      if (over(b) && r.top - b.bottom < gap) { gap = r.top - b.bottom; best = squash(s.words); }
    });
    const between = seq.some(s => { const b = isInput(s) && s.el !== el && s.el.getBoundingClientRect(); return b && over(b) && r.top - b.bottom < gap; });
    return between && !cell ? '' : best;
  };
  // A heading over one question is that question; over several, it is their section.
  const alone = (head, els) => {
    const from = seq.indexOf(head), to = seq.findIndex((x, n) => n > from && x.head);
    return seq.slice(from, to < 0 ? undefined : to).every(x => !isInput(x) || els.includes(x.el));
  };
  const wordsOf = parts => {
    const out = [], star = t => /^[*✱＊]+$/.test(t);
    parts.map(p => squash(p.words)).filter(Boolean).forEach(t => star(t) && out.length || out.length && star(out[out.length - 1]) ? out.push(`${out.pop()} ${t}`) : out.push(t));
    return out;
  };
  const isQuestion = parts => parts.some(p => /[?:*✱＊]\s*$/.test(squash(p.words)) || starred(p.at) || near(p.at, 'label, legend')) ||
    /\b(select|choose|tick|check|mark|which)\b/i.test(wordsOf(parts).join(' '));

  // ---- answers that are plain buttons, such as "Yes" and "No" under a question
  const ACTION = /submit|\bnext\b|\bback\b|previous|continue|cancel|close|save|upload|attach|browse|\bfiles?\b|\badd\b|remove|delete|edit|clear|reset|search|sign|\blog ?(in|out)|apply|share|copy|print|menu|\bmore\b|show|hide|view|manually|dropbox|drive|locat|accept|reject|cookie|got it|expand|collapse/i;
  for (let i = 0; i < seq.length; i++) {
    if (seq[i].kind !== 'button') continue;
    const home = up(seq[i].el), beside = el => up(el) === home || up(up(el)) === up(home) && home.childElementCount === 1;
    let end = i + 1;
    while (end < seq.length && seq[end].kind === 'button' && beside(seq[end].el)) end++;
    const els = seq.slice(i, end).map(s => s.el), names = els.map(label);
    if (els.length > 1 && els.length < 9 && names.every(t => t.length > 1 && t.length < 41 && !ACTION.test(t)) &&
        !near(home, '[role=toolbar], [class*=toolbar i], nav, [role=tablist], [role=listbox], [role=menu]') && isQuestion(above(i, els))) {
      const box = els.length === home.querySelectorAll('button').length ? home : up(home);
      seq.splice(i, els.length, {kind: 'answers', el: els[0], els, names});
      for (let j = seq.length - 1; j > i; j--)                               // the hidden box behind them
        if (/radio|checkbox/.test(seq[j].kind) && inside(box, seq[j].el) && !seen(seq[j].el)) seq.splice(j, 1);
    } else i = end - 1;
  }

  // ---- which boxes make up one question
  const inputs = seq.filter(isInput);
  count();
  const title = set => {
    const legend = deep(set).find(x => x.localName === 'legend');
    return squash(legend ? say(legend) : pointed(set, 'aria-labelledby', true).map(n => say(n)).join(' ') || attr(set, 'aria-label'));
  };
  const mates = s => {
    const alike = inputs.filter(x => x.kind === s.kind);
    if (s.el.name) {
      const same = alike.filter(x => x.el.name === s.el.name && x.el.form === s.el.form).map(x => x.el);
      if (same.length > 1 || s.kind === 'radio') return same;
    }
    for (let box = up(s.el), n = 0; box && box !== document.body && n < 6; box = up(box), n++) {
      const here = inputs.filter(x => inside(box, x.el));
      if (here.length < 2) continue;
      if (!here.every(x => x.kind === s.kind)) break;
      const els = here.map(x => x.el);
      if (s.kind === 'radio' || (box.matches('fieldset, [role=group]') && title(box)) || isQuestion(above(seq.indexOf(here[0]), els))) return els;
    }
    return [s.el];
  };
  // One answer cut into pieces: a phone number in boxes of 3, 3 and 4.
  const pieces = s => {
    const own = el => labelsOf(el).length || ['aria-label', 'aria-labelledby', 'placeholder'].some(a => attr(el, a));
    const out = [];
    for (let j = inputs.indexOf(s); j < inputs.length && inputs[j].kind === 'text' && inputs[j].el.maxLength > 0 && inputs[j].el.maxLength < 6 && !own(inputs[j].el); j++) out.push(inputs[j].el);
    let box = s.el; while (box && !out.every(e => inside(box, e))) box = up(box);
    return out.length > 1 && holders.get(box).every(e => out.includes(e)) ? out : [s.el];
  };
  const land = els => {                     // the part of the page that is about this question only
    let box = els[0];
    while (!els.every(e => inside(box, e))) box = up(box);
    const others = inputs.filter(x => !els.includes(x.el)).map(x => x.el);
    for (let n = 0, next; n < 5 && (next = up(box)) && !/^(body|form|main)$/.test(next.localName) && !others.some(o => inside(next, o)); n++) box = next;
    return box;
  };

  // ---- a job-alert, newsletter, search or menu box is not part of an application
  const verdicts = new Map();
  const junk = el => {
    if (kindOf(el) !== 'list' && (el.type === 'search' || /^\s*search\b/i.test(attr(el, 'placeholder'))) || /search (for )?jobs|keyword|type (a|your) message/i.test(attr(el, 'placeholder'))) return true;
    if (near(el, 'nav, [role=navigation], [role=search], [role=banner], [role=contentinfo], body > header, body > footer')) return true;
    let box = near(el, 'form') || up(el);
    for (let n = 0; box && box !== document.body && n < 4; box = up(box), n++) {
      if (!verdicts.has(box)) {
        const typed = deep(box).filter(x => /^(input|textarea|select)$/.test(x.localName));
        const text = squash(say(box)) + ' ' + box.id + ' ' + attr(box, 'class');
        verdicts.set(box, typed.some(x => x.type === 'file') || typed.filter(x => !['hidden', 'submit', 'button', 'checkbox', 'radio'].includes(x.type)).length > 2 ? 'form'
          : /job[ -]?alert|newsletter|subscri|talent[ -]?(community|network|pool)|get notified|notify me|similar jobs|sign up for (job|updates|emails)/i.test(text) ? 'junk' : '');
      }
      if (verdicts.get(box)) return verdicts.get(box) === 'junk';
    }
    return false;
  };

  const on = el => el.localName === 'input' ? el.checked
    : ['aria-checked', 'aria-pressed', 'aria-selected'].some(a => attr(el, a) === 'true') ||
      /(^|[\s_-])(is-?)?(active|selected|checked|pressed)([\s_-]|$)/i.test(attr(el, 'class'));
  const chosen = el => {
    if (el.localName === 'input') {                                          // the choice is shown next to it
      for (let box = up(el), n = 0; box && n < 5 && !inputs.some(x => x.el !== el && inside(box, x.el)); box = up(box), n++) {
        const chips = deep(box).filter(x => /single-?value|multi-?value|select(ed|ion)-?(item|value|option)|chip|choices__item/i.test(attr(x, 'class')));
        const text = chips.filter(x => !chips.some(o => o !== x && inside(o, x))).map(x => squash(say(x))).filter(Boolean).join(', ');
        if (text) return text;
      }
      return el.value;
    }
    const own = deep(el).filter(o => roleOf(o) === 'option');
    const text = own.length ? own.filter(o => attr(o, 'aria-selected') === 'true').map(o => squash(say(o))).join(', ') : squash(say(el));
    return el.hasAttribute('data-placeholder') || NOTHING.test(text) ? '' : text;
  };

  const found = [], titles = new Set(), used = new Set();
  seq.forEach((s, i) => {
    if (!isInput(s) || used.has(s.el)) return;
    let kind = s.kind;
    const els = kind === 'answers' ? s.els : /radio|checkbox/.test(kind) ? mates(s) : kind === 'text' ? pieces(s) : [s.el], el = els[0];
    els.forEach(e => used.add(e));
    const box = land(els), over = above(i, els), asked = wordsOf(over);
    const lead = asked.filter(t => /[?:*✱＊]\s*$/.test(t)).pop() || asked.join(' ');
    const set = near(up(el), 'fieldset, [role=group], [role=radiogroup]');
    const group = set && els.every(e => inside(set, e)) && inputs.filter(x => inside(set, x.el)).length <= els.length + 6 ? title(set) : '';
    const marks = labelsOf(el), named = squash(marks.map(l => say(l, el)).join(' ')) || squash(pointed(el, 'aria-labelledby').map(n => say(n, el)).join(' '))
      || (attr(el, 'aria-label') !== attr(el, 'placeholder') ? attr(el, 'aria-label') : '');
    const follows = e => { const t = seq[seq.findIndex(x => x.el === e) + 1]; return t && t.words && !t.head && about(t.at, [e]) ? squash(t.words) : ''; };
    const beside = e => {                    // as it was at first: later an error message may stand there
      if (!made.names.has(e)) made.names.set(e, follows(e) || straightUp(e));
      return made.names.get(e);
    };
    const optionName = e => bare(squash(labelsOf(e).map(l => say(l, e)).join(' ')) || squash(pointed(e, 'aria-labelledby').map(n => say(n)).join(' '))
      || (e.localName === 'input' ? attr(e, 'aria-label') || beside(e) : '') || label(e).replace(/^on$/, '') || follows(e));

    let question = '', options = null, blank = '';
    if (kind === 'answers' || kind === 'radio' || els.length > 1 && kind !== 'text') {
      question = group || lead;
      options = s.names || els.map(optionName);
      // "A Yes", "B No": the letter is a key to press, not part of the answer.
      if (options.length > 1 && options.every((o, n) => new RegExp(`^(${String.fromCharCode(65 + n)}[.):]?|${n + 1}[.)]) \\S`).test(o))) options = options.map(o => o.replace(/^\w[.):]? /, ''));
      kind = kind === 'checkbox' ? 'multi' : 'radio';
    } else if (kind === 'checkbox') {
      const own = named || follows(el);
      question = own.split(' ').length > 3 && !group ? own : squash(`${group || lead} ${own}`);
    } else if (kind === 'file') question = squash([...new Set([group || (named ? '' : lead), named])].join(' '));
    else {
      const title = over.length > 0 && !!over[0].head, inBox = squash(attr(el, 'placeholder'));
      const says = NOTHING.test(inBox) || /^((type|enter|write|add)\b.{0,14}\b(answers?|responses?|text|reply|message|here)\b|your (answer|response|text)|e\.?g\b|ex\b|example|\W*\d|\W+$)/i.test(inBox) ? '' : inBox;
      const crowd = !over.length || over.length > 1 && !!seq[i + 1] && isInput(seq[i + 1]);          // several boxes under several words
      question = named || (els.length > 1 ? group : '') || (crowd ? says || straightUp(el) : '') || (title && !(alone(over[0], els) && (!says || isQuestion(over))) ? '' : lead) || attr(el, 'title') || says
        || below(i, els) || lead || inBox || el.name || el.id || '';
    }
    if (kind === 'select') {
      const all = [...el.options].map(o => ({text: squash(o.text), no: o.disabled || !o.value || NOTHING.test(squash(o.text))}));
      if (all.length && all[0].no) blank = all.shift().text;
      options = all.map(o => o.text).filter(Boolean);
    }

    question = bare(question);
    if (over.length && over[0].head && bare(over[0].head) === question) titles.add(over[0]);
    found.push({s, i, kind, els, el, box, over, asked, set, group, marks, named, question, options, blank});
  });

  // "Attach" beside a file box: choosing the file is not enough there.
  const attachButton = i => {
    const next = seq.slice(i + 1).find(x => x.kind);
    return next && next.kind === 'button' && /^(attach|upload|add)( (the |my |your )?(file|resume|cv|document)s?)?$/i.test(label(next.el)) ? ref(next.el) : '';
  };
  const red = e => {
    const [r, g, b] = (getComputedStyle(e).color.match(/\d+/g) || []).map(Number);
    return r > 140 && g < 90 && b < 90 && [...e.childNodes].some(n => n.nodeType === 3 && n.data.trim());
  };
  const items = found.map(({s, i, kind, els, el, box, over, asked, set, group, marks, named, question, options, blank}) => {
    const head = seq.slice(0, i).filter(x => x.head && !titles.has(x)).pop();
    const near_ = say(box).split('\n').map(squash).filter(Boolean).map(t => t.slice(0, 200)).slice(0, 60);
    const current = kind === 'radio' || kind === 'multi' ? options.filter((_, n) => on(els[n])).join(', ')
      : kind === 'checkbox' ? (on(el) ? 'Yes' : '') : kind === 'list' ? chosen(el) : kind === 'file' ? [...el.files].map(f => f.name).join(', ')
      : kind === 'select' ? (el.selectedIndex > 0 || (el.options[0] && el.options[0].defaultSelected) ? [...el.selectedOptions].map(o => squash(o.text)).filter(t => t !== blank).join(', ') : '')
      : 'value' in el ? els.map(e => e.value).join('').replace(el.type === 'tel' ? /^\s*\+?\d{0,3}\s*$/ : /^$/, '') : squash(el.innerText);     // "+1" is not a number yet
    const chain = []; for (let n = el; n && n !== up(box); n = up(n)) chain.push(n);
    const known = [question, group, head ? head.head : '', ...(options || []), current, blank].map(bare);
    const news = t => !NOTHING.test(t) && t.length > 2 && !known.some(k => k.includes(bare(t))) && !!(options || []).reduce((left, o) => left.replace(o, ''), t).trim();
    return {
      kind, question: question.slice(0, 400), options, blank, current, refs: els.map(ref),
      section: [head ? head.head : '', group && !question.includes(bare(group)) ? bare(group) : ''].filter(Boolean).join(' > ').slice(0, 120),
      required: els.some(e => e.required || attr(e, 'aria-required') === 'true') || (!!group && attr(set, 'aria-required') === 'true')
        || [question, group, named, ...asked].some(t => STAR.test(t)) || [...marks, ...marks.flatMap(deep), ...over.map(p => p.at), ...chain].some(starred),
      hint: [attr(el, 'placeholder'), ...pointed(el, 'aria-describedby').map(n => squash(say(n))), attr(el, 'title'),
             ...new Set(near_.filter(news))].filter(Boolean).join(' | ').slice(0, 300),
      around: near_, red: deep(box).filter(red).map(e => squash(say(e))), invalid: els.some(e => attr(e, 'aria-invalid') === 'true'), born: made.born,
      several: kind === 'select' ? !!el.multiple : kind === 'list' && (attr(el, 'aria-multiselectable') === 'true' || chain.some(n => /(^|[-_ ])multi(ple)?(?=$|\s|--|__)/i.test(attr(n, 'class')))
        || /\b(all that apply|one or more|as many as|multiple)\b/i.test([question, ...near_].join(' '))),
      bad: el.willValidate && !el.validity.valid ? squash(`${el.validationMessage} ${el.title}`) : '',
      type: kind === 'text' ? typeOf(el) : '', name: el.name || '', id: el.id || '',
      then: kind === 'file' && seen(el) ? attachButton(i) : '',
      pieces: els.length > 1 && kind === 'text' ? els.map(e => e.maxLength) : null,
      limit: el.maxLength > 0 && el.maxLength < 5000 ? el.maxLength : 0, junk: kind !== 'file' && junk(el), plain: !!s.names,
    };
  });

  // ---- "Upload resume" buttons that only make their file box when pressed
  seq.forEach((s, i) => {
    if (s.kind !== 'button' || !/\b(upload|attach|browse)\b|\b(choose|select|add)\b.*\b(file|resume|cv|document)\b/i.test(label(s.el))) return;
    let box = s.el; for (let n = 0; n < 4 && up(box) && up(box) !== document.body; n++) box = up(box);
    if (inputs.some(x => x.kind === 'file' && inside(box, x.el))) return;
    const asked = wordsOf(above(i, []));
    items.push({kind: 'file', press: true, question: squash(`${asked.map(bare).join(' ')} ${label(s.el)}`), options: null, blank: '', current: '', refs: [ref(s.el)],
      section: '', required: asked.some(t => STAR.test(t)), hint: '', around: [], red: [], invalid: false, bad: '', type: '', name: '', id: '', limit: 0, born: made.born, junk: junk(s.el)});
  });

  // ---- closed sections with questions in them
  const closed = deep(document.body).filter(e => {
    if (e.localName === 'summary') return up(e).localName === 'details' && !up(e).open && holds(up(e)) && seen(e);
    if (attr(e, 'aria-expanded') !== 'false' || e.hasAttribute('aria-haspopup') || kindOf(e) === 'list' || near(e, 'nav, [role=navigation]')) return false;
    const head = near(e, 'h1, h2, h3, h4, h5, h6, [role=heading]') || e, box = pointed(e, 'aria-controls', true)[0] || head.nextElementSibling;
    return !!box && holds(box) && !inputs.some(x => inside(box, x.el) && seen(x.el)) && seen(e);
  }).map(e => ({ref: ref(e), text: label(e)}));

  const mine = new Set(items.filter(i => !i.junk).flatMap(i => i.refs));
  const buttons = seq.map((s, i) => ({s, i})).filter(x => x.s.kind === 'button').map(({s: {el}, i}) => ({
    ref: ref(el), text: label(el), head: (seq.slice(0, i).filter(x => x.head).pop() || {head: ''}).head, off: !!el.disabled || attr(el, 'aria-disabled') === 'true',
    after: seq.slice(0, i).filter(x => isInput(x) && mine.has(ref(x.el))).length,
    holds: (() => { let n = el; while (n && !holders.has(n)) n = up(n); return n ? holders.get(n).filter(e => mine.has(ref(e))).length : 0; })(),
    same: !!el.form && inputs.some(x => x.el.form === el.form && mine.has(ref(x.el))),
    junk: !!near(el, 'nav, [role=navigation], [role=search], [role=toolbar]') || !!el.form && inputs.some(x => x.el.form === el.form) &&
          !inputs.some(x => x.el.form === el.form && mine.has(ref(x.el))),
  }));
  const reds = deep(document.body).filter(e => red(e) && seen(e)).map(e => squash(say(e)));
  return {items, buttons, closed, reds, heads: seq.filter(s => s.head).map(s => s.head), words: seq.filter(s => s.words).map(s => squash(s.words)).slice(0, 1500),
          alerts: deep(document.body).filter(e => roleOf(e) === 'alert' && seen(e)).map(e => squash(say(e))).filter(Boolean)};
}
"""


@dataclass
class Item:
    """One thing the form asks, however many boxes it uses."""
    kind: str                      # text | select | list | radio | multi | checkbox | file
    question: str
    box: dict                      # what READ_JS saw, and the frame it is in
    required: bool
    options: list[str] | None = None

    @property
    def label(self) -> str:
        return self.question[:90] or self.box.get("name") or "a question without words"

    @property
    def key(self) -> str:
        return self.box["key"]

    def at(self, n: int = 0) -> Locator:
        return self.box["_frame"].locator(f'[data-ja-f="{self.box["refs"][n]}"]').first


@dataclass
class Form:
    url: str = ""
    items: list[Item] = field(default_factory=list)      # the questions
    files: list[Item] = field(default_factory=list)
    buttons: list[dict] = field(default_factory=list)
    closed: list[dict] = field(default_factory=list)     # sections that hide some of its questions
    words: list[str] = field(default_factory=list)       # everything it says
    heads: list[str] = field(default_factory=list)
    alerts: list[str] = field(default_factory=list)
    password: str = ""                                   # "needed" | "there" | ""
    reds: list[str] = field(default_factory=list)        # what it says in red


def _look(frame: Frame) -> dict:
    try:
        return frame.evaluate(READ_JS) or {}
    except PWError:
        return {}                                        # the page is just changing


def read_form(page: Page) -> Form:
    """Everything the page asks right now, in reading order."""
    form, times = Form(url=page.url), {}
    looks = [(f, _look(f)) for f in page.frames if f == page.main_frame or f.url != "about:blank" and not CAPTCHA.search(f.url)]
    sizes = [sum(not i["junk"] for i in got.get("items") or []) for _, got in looks]
    for (frame, got), size in zip(looks, sizes):
        if size * 3 < max(sizes) and not any(i["kind"] == "file" for i in got.get("items") or []):
            continue                                     # a chat window beside the form
        for part in ("words", "heads", "alerts", "reds"):
            getattr(form, part).extend(got.get(part) or [])
        form.buttons += [dict(b, _frame=frame) for b in got.get("buttons") or []]
        form.closed += [dict(b, _frame=frame) for b in got.get("closed") or []]
        for box in got.get("items") or []:
            if box["junk"] or re.search(r"captcha|not a robot", box["question"] + box["name"], re.I):
                continue
            if box["type"] == "password":                # an account: yours to make or open
                form.password = "needed" if box["required"] else form.password or "there"
                continue
            box["_frame"] = frame
            name = (norm(box["question"]), box["kind"])
            box["nth"] = times[name] = times.get(name, -1) + 1
            box["key"] = f"{name[0]}|{name[1]}|{box['nth']}"
            (form.files if box["kind"] == "file" else form.items).append(
                Item(box["kind"], box["question"], box, box["required"], box["options"]))
    for item in form.items:
        item.box["twins"] = times[(norm(item.question), item.kind)] > 0
    # "(optional)" here and there, and no stars: then everything else is needed.
    if not any(i.required for i in form.items):
        optional = [bool(re.search(r"\boptional\b", f"{i.question} {i.box['hint']}", re.I)) for i in form.items]
        for item, spare in zip(form.items, optional):
            item.required = any(optional) and not spare and item.kind != "checkbox"
    return form


# ---------------------------------------------------------------------- #
# Which of these choices says the same as this answer?

SMALL = {"of", "at", "the", "and", "in", "a", "an", "or", "for", "to"}
NUMBER = re.compile(r"\s*[$€£]?\s*(\d[\d,]*(?:\.\d+)?)\s*(k\b)?\s*(\+|years?|yrs?|usd|per (year|annum|month|hour)|a year|annually|"
                    r"/ ?(yr|year|hr|hour))*\.?\s*", re.I)


def _tokens(text: str) -> set[str]:
    text = re.sub(r"\b(USA|U\.S\.A\.|U\.S\.|US)(?![\w])", "United States", text or "")
    text = re.sub(r"united states of america", "united states", text.lower().replace("\u2019", "'"))
    text = re.sub(r"'s\b", "", re.sub(r"(?<=\d),(?=\d{3})", "", text))
    return set(re.findall(r"[a-z0-9]+[+#]*", text)) - SMALL


def _range(option: str) -> tuple[float, float] | None:
    """"3-5 years" -> (3, 5), "10+" -> (10, inf), "Less than $90k" -> (0, 90000)."""
    text = re.sub(r"(?<=\d),(?=\d{3})", "", option.lower())
    found = [float(n) * (1000 if k else 1) for n, k in re.findall(r"(\d+(?:\.\d+)?)\s*(k\b)?", text)]
    if not found:
        return None
    if re.search(r"less|under|below|fewer|up to", text):
        return 0, found[0] - (0 if re.search(r"up to|or (less|fewer)", text) else 1e-6)
    if re.search(r"more|over|above|greater|at least|plus|\+", text):
        return found[0] + (1e-6 if re.search(r"(more|greater) than|over|above", text) else 0), float("inf")
    return found[0], found[1] if len(found) > 1 else found[0]


def choose_select_option(options: list[str], value: str, canonical: str | None = None) -> str:
    """The choice that says the same as `value`, or "" if that is not clear."""
    for same in (lambda o: o.strip() == value.strip(), lambda o: norm(o) == norm(value) and _tokens(o) == _tokens(value)):
        hit = next((o for o in options if same(o)), "")
        if hit:
            return hit
    # Yes/No lists: the word itself, never a word that merely contains it
    # ("no" is not "None of the above"). Two different "Yes, ..." = your call.
    answer = yes_no(value) if len(value) < 6 else ""
    if answer:
        hits = [o for o in options if re.match(rf"{answer.lower()}\b", norm(o))]
        return hits[0] if len(hits) == 1 else ""
    number = NUMBER.fullmatch(value)
    if number and any(_range(o) for o in options):
        amount = float(number.group(1).replace(",", "")) * (1000 if number.group(2) else 1)
        spans = [(o, _range(o)) for o in options]
        return next((o for o, r in spans if r and r[0] <= amount <= r[1]), "")
    want = _tokens(value)
    negative = {"no", "not", "none", "never", "without"}
    fits = []                                            # (words left over, choice)
    for option in options:
        have = _tokens(option)
        if want and have and (want <= have or have <= want and len(have) * 2 >= len(want)) and not (have ^ want) & negative:
            fits.append((len(have ^ want), option))
    fits.sort(key=lambda f: f[0])
    return fits[0][1] if fits and (len(fits) == 1 or fits[0][0] < fits[1][0]) else ""


def _pick(options: list[str], ways: list[str]) -> str:
    return next((hit for hit in (choose_select_option(options, way) for way in ways) if hit), "")


# ---------------------------------------------------------------------- #
# Filling, one kind of control at a time. Every one looks at what it did.


def fill(item: Item, value) -> str:
    """Put the answer on the page and return what the page then shows. `value` is a
    text, several ways to write the same thing, or for "multi" every box to tick.
    Raises ValueError when the control does not take it."""
    ways = [str(v) for v in value] if isinstance(value, (list, tuple)) else [str(value)]
    if item.kind in ("radio", "multi"):
        options = item.options or []
        picked = [_pick(options, [w]) for w in ways] if item.kind == "multi" else [_pick(options, ways)]
        if not all(picked):
            raise ValueError(f"no choice says '{ways[0]}'")
        for n, option in enumerate(options):
            if option in picked or item.kind == "multi":
                _tick(item.at(n), option in picked)
        return ", ".join(o for o in options if o in picked)
    if item.kind == "checkbox":
        ticked = value is True or yes_no(ways[0]) == "Yes"
        _tick(item.at(), ticked)
        return "Yes" if ticked else ""
    if item.kind == "select":
        picked = [_pick(item.options or [], [w]) for w in ways] if item.box["several"] else [_pick(item.options or [], ways)]
        if not all(picked):
            raise ValueError(f"no choice says '{ways[0]}'")
        texts = item.at().evaluate("el => [...el.options].map(o => o.text.replace(/\\s+/g, ' ').trim())")
        item.at().select_option(index=[texts.index(p) for p in picked], timeout=4000)
        return ", ".join(picked)
    if item.kind == "list":
        for each in ([w] for w in ways) if item.box["several"] else (ways,):
            shown = _pick_from_list(item, each)
        return shown
    return _type(item, ways)


def _tick(loc: Locator, on: bool) -> None:
    state = "el => el.localName === 'input' ? el.checked : el.getAttribute('aria-checked') === 'true'"
    if loc.evaluate(state) == on:
        return
    press = "el => (el.labels && el.labels[0] || el).click()"
    if loc.evaluate("el => el.localName === 'input'") and not loc.is_visible():
        loc.evaluate(press)                               # styled: the real box is hidden
    else:
        try:
            loc.click(timeout=2000)
        except PWError:                                   # or a drawn circle lies on top of it
            if loc.evaluate(state, timeout=1500) != on:
                loc.evaluate(press)
    try:
        same = loc.evaluate(f"el => !(el.localName === 'input' || el.hasAttribute('aria-checked')) || ({state})(el) === {str(on).lower()}", timeout=1500)
    except PWError:
        return                                            # the page drew it anew: the next look will tell
    if not same:
        raise ValueError("the box did not change")


_SHOWN = "el => 'value' in el ? el.value : el.innerText"


def _same(a: str, b: str) -> bool:
    """Alike apart from punctuation, which some boxes add or drop while you type."""
    abroad = [t.strip().startswith("+") for t in (a, b)]
    a, b = (re.sub(r"\W", "", t) for t in (a, b))
    if not (a.isdigit() and b.isdigit() and min(len(a), len(b)) > 9):
        return a == b
    # A phone number. "+51 255 50100" is one in Peru, not 512-555-0100.
    if abroad[0] != abroad[1]:
        whole, short = (a, b.lstrip("0")) if abroad[0] else (b, a.lstrip("0"))
        return whole == short if len(short) > 10 else whole.endswith(short) and len(whole) > len(short)
    return a[-10:] == b[-10:]


def alike(item: Item, text: str) -> bool:
    """Does the page still show this answer?"""
    now = item.box["current"]
    return _same(now, text) if item.kind == "text" else norm(now) == norm(text)


def _type(item: Item, ways: list[str]) -> str:
    if item.box.get("pieces"):
        return _type_pieces(item, ways[0])
    loc, trouble = item.at(), ""
    found = loc.evaluate(_SHOWN)
    # Some boxes only keep what you pick from the suggestions under them.
    if item.box.get("again") or re.search(r"(start|begin|keep) typing|\bsearch\b|suggest", item.box["hint"], re.I):
        shown = _pick_suggestion(item, ways)
        if shown:
            return shown
    for text in ways_to_write(ways[0], item.box):
        if text in item.box.get("no", ()):
            continue                                      # the site refused this one
        loc.fill(text, timeout=4000)
        if not _same(loc.evaluate(_SHOWN).lower(), text.lower()) and len(text) < 60:       # it formats key by key
            loc.fill("", timeout=4000)
            loc.press_sequentially(text, delay=20)
        shown = loc.evaluate(_SHOWN).strip()
        trouble = loc.evaluate("el => !el.validity || el.validity.valid ? '' : `${el.validationMessage} ${el.title}`").strip()
        if _same(shown.lower(), text.lower()) and not trouble:
            loc.evaluate("el => el.blur()")
            return shown
        trouble = trouble or f"the box turned '{text[:60]}' into '{shown[:60]}'"
    loc.fill(found, timeout=4000)                         # never leave half an answer behind
    raise ValueError(trouble or "the box does not take it")


def _type_pieces(item: Item, value: str) -> str:
    sizes, day = item.box["pieces"], parse_date(value)
    if day and sorted(sizes) == [2, 2, 4]:
        parts = ["%04d" % day[0], "%02d" % day[1], "%02d" % day[2]]
        whole = "".join(parts if sizes[0] == 4 else parts[1:] + parts[:1])
    else:
        whole = re.sub(r"\W", "", value)[-sum(sizes):]
    if len(whole) != sum(sizes):
        raise ValueError(f"'{value[:40]}' does not fit its boxes")
    for n, size in enumerate(sizes):
        item.at(n).fill(whole[sum(sizes[:n]):][:size], timeout=4000)
    return whole


def ways_to_write(value: str, box: dict) -> list[str]:
    """The same answer in the forms this box may want: a number, a date, digits."""
    kind, hint = box.get("type", ""), box.get("hint", "")
    for line in box.get("around", ()):                    # "linkedin.com/in/" already stands before the box
        start = line.split("://")[-1].removeprefix("www.")
        if re.fullmatch(r"[\w-]+(\.[\w-]+)+/(\S*/)?", start) and start in value:
            return [value.split(start, 1)[1].strip("/")]
    if kind == "number":
        found = re.search(r"-?\d[\d,]*(\.\d+)?", value)
        return [found.group().replace(",", "")] if found else []
    day = parse_date(value) if len(value) < 25 else None
    if kind in ("date", "month", "datetime-local"):
        return ["%04d-%02d-%02d%s" % (*day, "T09:00" if kind != "date" else "") if kind != "month" else "%04d-%02d" % day[:2]] if day else []
    shape = re.search(r"\b(mm|dd|yyyy|m|d)([/.-])(mm|dd|yyyy|m|d)(?:\2(yyyy|yy|dd|d))?\b", hint, re.I)
    if day and shape:
        parts = {"yyyy": "%04d" % day[0], "yy": "%02d" % (day[0] % 100), "mm": "%02d" % day[1], "m": str(day[1]),
                 "dd": "%02d" % day[2], "d": str(day[2])}
        return [re.sub(r"[a-z]+", lambda m: parts[m.group().lower()], shape.group(), flags=re.I)]
    if day:
        return [value, "%02d/%02d/%04d" % (day[1], day[2], day[0]), "%04d-%02d-%02d" % day]
    if kind == "url" and "://" not in value:
        return ["https://" + value]
    digits = re.sub(r"\D", "", value)
    if 10 <= len(digits) <= 13 and len(value) < 24 and not re.search(r"[A-Za-z]", value):      # a phone number
        near, whole = digits[-10:], digits if len(digits) > 10 else "1" + digits
        return list(dict.fromkeys([value, near, "+" + whole, whole, f"({near[:3]}) {near[3:6]}-{near[6:]}"]))
    if box.get("limit") and len(value) > box["limit"]:                      # stop after a whole sentence or word
        cut = value[:box["limit"]]
        end = max(cut.rfind(". "), cut.rfind("! ")) + 1
        return [cut[:end] if end > len(cut) // 2 else cut.rsplit(" ", 1)[0]]
    numbers = re.findall(r"\d+(?:\.\d+)?", value.replace(",", ""))
    return [value, numbers[0]] if len(value) < 40 and len(numbers) == 1 and numbers[0] != value else [value]


# ---------------------------------------------------------------------- #
# Lists that open when you press them, and often want a few letters first

# The choices on show for this control: what is marked as one, or else the rows of
# whatever appeared on the page since it was pressed.
CHOICES_JS = "(el, start) => {" + SEEN_JS + r"""
  const all = deep(document.body), role = (e, name) => e.getAttribute('role') === name;
  if (start) { window.__jaBefore = new WeakSet(all.filter(seen)); return null; }
  const before = window.__jaBefore || new WeakSet();
  const words = e => {                                                        // with a space where you see one
    let text = '', last = null;
    (function go(n) {
      if (n.nodeType === 1) return getComputedStyle(n).display === 'none' ? null : kids(n).forEach(go);
      if (n.nodeType !== 3 || !n.data.trim()) return;
      const r = document.createRange(); r.selectNodeContents(n); const b = r.getBoundingClientRect();
      text += (last && (b.left - last.right > 1 || b.top > last.bottom - 2) ? ' ' : '') + n.data; last = b;
    })(e);
    return squash(text) || squash(e.getAttribute('aria-label'));
  };
  const lists = ['aria-controls', 'aria-owns'].flatMap(a => (el.getAttribute(a) || '').split(/\s+/)).filter(Boolean)
    .map(id => el.getRootNode().getElementById(id) || document.getElementById(id)).filter(Boolean);
  const marked = all.filter(e => role(e, 'option') && seen(e)), own = marked.filter(e => inside(el, e) || lists.some(l => inside(l, e)));
  let rows = own.length ? own : marked.filter(e => !before.has(e));
  if (!rows.length) {
    const fresh = new Set(all.filter(e => !before.has(e) && !inside(el, e) && seen(e) && words(e)));
    new Set([...fresh].map(up)).forEach(box => {                              // the longest row of brothers
      const alike = {};
      kids(box).filter(k => fresh.has(k)).forEach(k => { const name = `${k.localName} ${k.classList[0]}`; (alike[name] = alike[name] || []).push(k); });
      Object.values(alike).forEach(g => { if (g.length > rows.length) rows = g; });
    });
  }
  rows = rows.filter(e => !/^\W*((please )?(select|choose|pick)( (an?|one|your|the|from)\b.*)?|make a (selection|choice)|(loading|searching|please wait)\b.*|no (options|results|matches|items|data|suggestions)\b.*|(start|keep) typing\b.*|type to search\b.*|)\W*$/i.test(words(e)));
  all.forEach(e => e.removeAttribute('data-ja-o'));
  rows.forEach((e, n) => e.setAttribute('data-ja-o', n));
  let box = rows.length ? up(rows[0]) : null;
  while (box && !(box.scrollHeight > box.clientHeight + 4 && getComputedStyle(box).overflowY !== 'visible')) box = box === document.body ? null : up(box);
  return {texts: rows.map(words), rolls: !!box && box !== document.body && !inside(box, el) || !!box && box === el, always: own.some(e => inside(el, e)) && !el.hasAttribute('aria-expanded')};
}"""


def _listed(item: Item) -> list[str]:
    item.box["shows"] = shows = item.at().evaluate(CHOICES_JS, False) or {}
    return shows.get("texts") or []


def _row(item: Item, n: int) -> Locator:
    return item.box["_frame"].locator(f'[data-ja-o="{n}"]').first


def _open(item: Item) -> list[str]:
    loc = item.at()
    loc.evaluate(CHOICES_JS, True)
    texts = _listed(item)
    if len(texts) > 1:
        return texts                                      # one that is always open
    try:
        loc.click(timeout=2500)
    except PWError:                                       # its own label or chip lies on top
        loc.click(timeout=2500, force=True)
    for attempt in range(8):
        texts = _listed(item)
        if texts:
            return texts
        if attempt == 2 and item.box["type"] != "button":
            loc.press("ArrowDown")
        item.box["_frame"].wait_for_timeout(200)
    return []


def _shut(item: Item) -> None:
    if item.box["shows"].get("always"):
        return
    item.at().evaluate("el => el.blur()")
    if _listed(item):
        item.box["_frame"].page.keyboard.press("Escape")


def _roll_on(item: Item, texts: list[str]) -> list[str]:
    """Turn the wheel over an open list. What it shows then, or [] at its end."""
    if not texts or not item.box["shows"].get("rolls"):
        return []
    _row(item, len(texts) - 1).hover(timeout=2000)
    item.box["_frame"].page.mouse.wheel(0, 300)
    item.box["_frame"].wait_for_timeout(250)
    now = _listed(item)
    return now if now != texts else []


def list_options(item: Item) -> list[str]:
    """What the list offers without typing (nothing, if it only searches)."""
    try:
        texts = _open(item)
        every = dict.fromkeys(texts)
        while texts and len(every) < 400:
            size = len(every)
            texts = _roll_on(item, texts)
            every.update(dict.fromkeys(texts))
            if len(every) == size:
                break
        _shut(item)
        return [t for t in every if t]
    except PWError:
        return []


def _search(item: Item, box: Locator, query: str) -> list[str]:
    """Type into the list and wait until its answers have settled."""
    frame, before, quiet, last = item.box["_frame"], _listed(item), 0, None
    box.fill(query[:60], timeout=4000)
    for beat in range(16):
        frame.wait_for_timeout(250)
        texts = _listed(item)
        quiet = quiet + 1 if texts == last else 0
        last = texts
        if texts and quiet >= (2 if texts != before else 5):
            return texts
        if not texts and quiet >= 2 and frame.get_by_text(re.compile(r"^\s*no (options|results|matches|items)", re.I)).count():
            return []
    return last or []


def _pick_from_list(item: Item, ways: list[str]) -> str:
    frame, texts = item.box["_frame"], _open(item)
    pick, first, rolls = _pick(texts, ways), texts, item.box["shows"].get("rolls")
    if not pick:
        # Type into the list, or into the search box that came with it. It may know the
        # answer by another name: "University of Texas - Austin".
        writable = "el => /^(input|textarea)$/.test(el.localName) && !el.readOnly && !el.disabled"
        box = next((b for b in (item.at(), frame.locator(":focus").first) if b.count() and b.evaluate(writable)), None)
        start = ways[0].split(",")[0].strip()
        words = re.sub(r"\b(bay area|greater|metro(politan)?|area)\b", "", start, flags=re.I).split()
        shorter = [" ".join(words[:n]) for n in range(len(words), 1, -1)][:4]
        for query in dict.fromkeys(q for q in (*ways, start, *shorter, max(words, key=len, default="")) if box and len(q) > 1):
            texts = _search(item, box, query)
            pick, first = _pick(texts, ways), first or texts
            if pick:
                break
        if not pick and box and rolls:
            texts = _search(item, box, "")
    for _ in range(40):                                   # further down a long list
        if pick or not (texts := _roll_on(item, texts)):
            break
        pick = _pick(texts, ways)
    if not pick:
        _shut(item)
        item.options = item.options or first or None      # what it did offer, for the AI to look at
        raise ValueError(f"'{ways[0]}' is not in the list")
    _row(item, texts.index(pick)).click(timeout=4000)
    frame.wait_for_timeout(250)
    now = next((b for b in _look(frame).get("items") or [] if b["refs"] == item.box["refs"]), None)
    if now is not None and not now["current"]:
        raise ValueError(f"the list did not keep '{pick}'")
    if item.box["several"]:
        _shut(item)
    return now["current"] if now else pick


def _pick_suggestion(item: Item, ways: list[str]) -> str:
    """Type slowly and take the suggestion that says the same, if any come up."""
    loc, frame = item.at(), item.box["_frame"]
    loc.fill("", timeout=4000)
    loc.evaluate(CHOICES_JS, True)
    loc.press_sequentially(ways[0].split(",")[0][:40], delay=30)
    for _ in range(8):
        frame.wait_for_timeout(250)
        texts = _listed(item)
        pick = _pick(texts, ways)
        if pick:
            _row(item, texts.index(pick)).click(timeout=4000)
            frame.wait_for_timeout(150)
            return loc.evaluate(_SHOWN).strip()
    return ""


def attach(item: Item, path: str) -> None:
    """Give a file to a file box, or to a button that opens one."""
    if item.box.get("press"):
        with item.box["_frame"].page.expect_file_chooser(timeout=5000) as chooser:
            item.at().click(timeout=4000)
        chooser.value.set_files(path)
    else:
        item.at().set_input_files(path, timeout=8000)
        if item.box.get("then"):
            item.box["_frame"].locator(f'[data-ja-f="{item.box["then"]}"]').first.click(timeout=4000)
