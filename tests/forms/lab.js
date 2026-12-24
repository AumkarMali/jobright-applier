"use strict";
// Small copies of the controls real application sites are built from.
const el = html => { const t = document.createElement('template'); t.innerHTML = html.trim(); return t.content.firstElementChild; };
const star = need => need ? '<span aria-hidden="true">*</span>' : '';
const LAB = {data: {}};

// Everything the employer would receive.
LAB.values = () => {
  const out = {...LAB.data};
  (function walk(root) {
    for (const e of root.querySelectorAll('*')) {
      if (e.shadowRoot) walk(e.shadowRoot);
      if (!/^(INPUT|SELECT|TEXTAREA)$/.test(e.tagName) || !e.name) continue;
      if (e.type === 'file') out[e.name] = [...e.files].map(f => f.name).join();
      else if (e.type === 'radio') out[e.name] = e.checked ? e.value : (out[e.name] || '');
      else if (e.type === 'checkbox')
        out[e.name] = [out[e.name], e.checked ? (e.value === 'on' ? 'ticked' : e.value) : ''].filter(Boolean).join('|');
      else out[e.name] = e.value;
    }
  })(document);
  return out;
};
LAB.find = name => {
  const look = root => { for (const e of root.querySelectorAll('*')) {
    if (e.name === name || e.id === name || e.dataset?.field === name) return e;
    const deep = e.shadowRoot && look(e.shadowRoot); if (deep) return deep; } };
  return look(document);
};
// Red text next to each field that is wrong. rules: {field: "message" | [regex, "message"]}
LAB.check = (rules, aria = true) => {
  document.querySelectorAll('.field-error').forEach(e => e.remove());
  document.querySelectorAll('[aria-invalid=true]').forEach(e => e.setAttribute('aria-invalid', 'false'));
  const now = LAB.values(); let good = true;
  for (const [name, rule] of Object.entries(rules)) {
    const [test, text] = Array.isArray(rule) ? rule : [/\S/, rule];
    if (test.test(now[name] || '')) continue;
    good = false;
    const at = LAB.find(name); if (!at) continue;
    if (aria) at.setAttribute('aria-invalid', 'true');
    (at.closest('.field, fieldset, [data-field]') || at.parentElement).append(el(`<div class="field-error" style="color:#c00">${text}</div>`));
  }
  return good;
};
LAB.send = async (thanks = '<h1>Thank you for applying!</h1>') => {
  await fetch('/send', {method: 'POST', body: JSON.stringify(LAB.values())});
  document.body.innerHTML = thanks;
};

// react-select, as Greenhouse uses it: a text box that opens a list.
LAB.reactSelect = (host, id, label, need, options, {search = null, delay = 0, multi = false} = {}) => {
  const box = el(`<div class="field select"><label id="${id}-label" for="${id}" class="label">${label}${star(need)}</label>
    <div class="select-shell" style="position:relative"><div class="select__control" style="display:flex;border:1px solid #999;padding:6px;min-height:20px">
      <div class="select__value-container" style="display:grid;flex:1"><div class="select__placeholder" style="grid-area:1/1">Select...</div>
        <div class="select__input-container" style="grid-area:1/1"><input class="select__input" id="${id}" type="text" role="combobox" autocomplete="off"
          aria-autocomplete="list" aria-expanded="false" aria-haspopup="true" aria-labelledby="${id}-label" ${need ? 'aria-required="true"' : ''} style="border:0;outline:0;width:100%"></div></div>
      <button type="button" class="icon-button" aria-label="Toggle flyout" tabindex="-1">v</button></div></div></div>`);
  host.append(box);
  const input = box.querySelector('input'), shell = box.querySelector('.select-shell'), values = box.querySelector('.select__value-container');
  let menu = null, timer = 0; const chosen = []; LAB.data[id] = '';
  const close = () => { menu?.remove(); menu = null; input.value = ''; input.setAttribute('aria-expanded', 'false'); input.removeAttribute('aria-controls'); clearTimeout(timer); };
  const list = found => { const ul = menu?.firstElementChild; if (!ul) return; ul.replaceChildren();
    if (!found.length) ul.append(el('<div class="select__menu-notice">No options</div>'));
    found.forEach((text, i) => { const o = el(`<div class="select__option" role="option" id="react-select-${id}-option-${i}" aria-selected="false"></div>`);
      o.textContent = text; o.onclick = () => { if (!multi) chosen.length = 0; chosen.push(text); LAB.data[id] = chosen.join('|');
        values.querySelectorAll('.select__placeholder, .select__single-value, .select__multi-value').forEach(n => n.remove());
        for (const c of chosen) values.prepend(el(`<div class="select__${multi ? 'multi' : 'single'}-value" style="grid-area:1/1">${c}</div>`)); close(); };
      ul.append(o); }); };
  const draw = () => { const q = input.value.toLowerCase(); clearTimeout(timer);
    if (!search) return list(options.filter(o => o.toLowerCase().includes(q)));
    if (!q) return list([]);
    menu.firstElementChild.replaceChildren(el('<div class="select__menu-notice">Loading...</div>'));
    timer = setTimeout(() => list(options.filter(o => o.toLowerCase().includes(q))), delay); };
  const open = () => { if (!menu) { menu = el(`<div class="select__menu" style="position:absolute;background:#fff;z-index:9;max-height:200px;overflow:auto;border:1px solid"><div class="select__menu-list" role="listbox" id="react-select-${id}-listbox"></div></div>`);
      menu.onmousedown = e => e.preventDefault(); shell.append(menu); input.setAttribute('aria-expanded', 'true'); input.setAttribute('aria-controls', `react-select-${id}-listbox`); } draw(); };
  box.querySelector('.select__control').onmousedown = e => { if (e.target !== input) e.preventDefault(); input.focus(); open(); };
  input.oninput = open; input.onkeydown = e => { if (e.key === 'ArrowDown') open(); }; input.onblur = close;
};

// Workday-style drop-down: a button; its list appears at the end of the page.
LAB.listButton = (host, id, label, need, options, preset = '') => {
  const box = el(`<div class="field" data-automation-id="formField-${id}"><label for="${id}">${label}${need ? '<abbr title="required">*</abbr>' : ''}</label>
    <div><button type="button" aria-haspopup="listbox" id="${id}" aria-label="${label} ${preset || 'Select One'}${need ? ' Required' : ''}" value="${preset}">${preset || 'Select One'}</button></div></div>`);
  host.append(box); LAB.data[id] = preset;
  const button = box.querySelector('button');
  button.onclick = () => { document.querySelectorAll('.wd-popup').forEach(p => p.remove());
    const pop = el('<div class="wd-popup" style="position:absolute;background:#fff;border:1px solid"><ul role="listbox" tabindex="-1"></ul></div>');
    for (const text of options) { const o = el('<li role="option" tabindex="-1" aria-selected="false"><div></div></li>'); o.firstChild.textContent = text;
      o.onclick = () => { LAB.data[id] = button.textContent = text; button.value = text;
        button.setAttribute('aria-label', `${label} ${text}${need ? ' Required' : ''}`); pop.remove(); }; pop.firstChild.append(o); }
    document.body.append(pop); };
};

// Ashby-style Yes / No: two plain buttons and a hidden tick-box; the star is only in the CSS.
LAB.yesNo = (host, id, label, need) => {
  const box = el(`<div class="_fieldEntry_17tft_29" data-field-path="${id}" data-field="${id}"><label class="_heading_101oc_53 ${need ? '_required_101oc_92' : ''}" for="${id}">${label}</label>
    <div class="_container_y2cw4_29 _yesno_y2cw4_9"><button type="button" class="_option_y2cw4_33">Yes</button><button type="button" class="_option_y2cw4_33">No</button>
    <input type="checkbox" tabindex="-1" style="position:absolute;opacity:0;width:1px;height:1px;pointer-events:none"></div></div>`);
  host.append(box); LAB.data[id] = '';
  const buttons = box.querySelectorAll('button');
  buttons.forEach(b => b.onclick = () => { buttons.forEach(x => x.classList.toggle('_active_y2cw4_57', x === b)); LAB.data[id] = b.textContent; });
};

// Radix / shadcn-style widgets: buttons that only the ARIA roles explain.
LAB.ariaChoice = (host, id, label, need, options, multi = false) => {
  const role = multi ? 'checkbox' : 'radio';
  const box = el(`<div class="field" data-field="${id}"><p id="${id}-q">${label}${need ? ' *' : ''}</p><div role="${multi ? 'group' : 'radiogroup'}" aria-labelledby="${id}-q" ${need ? 'aria-required="true"' : ''}>
    ${options.map((o, i) => `<div><button type="button" role="${role}" aria-checked="false" data-state="unchecked" id="${id}-${i}" style="width:16px;height:16px"></button><label for="${id}-${i}">${o}</label></div>`).join('')}</div></div>`);
  host.append(box); LAB.data[id] = '';
  const all = [...box.querySelectorAll('button')];
  all.forEach((b, i) => b.onclick = () => { const on = b.getAttribute('aria-checked') !== 'true' || !multi;
    if (!multi) all.forEach(x => x.setAttribute('aria-checked', 'false')); b.setAttribute('aria-checked', String(on));
    LAB.data[id] = options.filter((_, n) => all[n].getAttribute('aria-checked') === 'true').join('|'); });
};
LAB.ariaSelect = (host, id, label, need, options) => {
  const box = el(`<div class="field" data-field="${id}"><label id="${id}-l">${label}${need ? ' *' : ''}</label>
    <button type="button" role="combobox" aria-expanded="false" aria-labelledby="${id}-l" data-placeholder=""><span>Choose an option</span></button></div>`);
  host.append(box); LAB.data[id] = '';
  const button = box.querySelector('button');
  button.onpointerdown = e => { e.preventDefault(); document.querySelectorAll('.rx').forEach(p => p.remove());
    const pop = el(`<div class="rx" role="listbox" id="rx-${id}" style="position:absolute;background:#fff;border:1px solid"></div>`); button.setAttribute('aria-expanded', 'true'); button.setAttribute('aria-controls', `rx-${id}`);
    for (const text of options) { const o = el('<div role="option" tabindex="-1" aria-selected="false"></div>'); o.textContent = text;
      o.onpointerup = () => { LAB.data[id] = button.firstElementChild.textContent = text; button.removeAttribute('data-placeholder'); button.setAttribute('aria-expanded', 'false'); pop.remove(); }; pop.append(o); }
    document.body.append(pop); };
};

// SmartRecruiters-style web components: the real box sits in a shadow root.
LAB.shadow = (host, name, label, need, inner = '<input>') => {
  const outer = el(`<spl-field class="field" data-field="${name}"></spl-field>`); host.append(outer);
  const root = outer.attachShadow({mode: 'open'});
  root.innerHTML = `<div class="c-spl-form-field"><label for="spl-1">${label}${star(need)}</label><div>${inner}</div></div>`;
  const box = root.querySelector('input, select, textarea'); box.id = 'spl-1'; box.name = name; if (need) box.setAttribute('aria-required', 'true');
  return box;
};

LAB.countries = `Afghanistan|Albania|Algeria|Andorra|Angola|Argentina|Armenia|Australia|Austria|Azerbaijan|Bahamas|Bahrain|Bangladesh|Barbados|Belarus|Belgium|Belize|Benin|Bhutan|Bolivia|Botswana|Brazil|Brunei|Bulgaria|Burkina Faso|Burundi|Cambodia|Cameroon|Canada|Cape Verde|Chad|Chile|China|Colombia|Comoros|Costa Rica|Croatia|Cuba|Cyprus|Czechia|Denmark|Djibouti|Dominica|Dominican Republic|Ecuador|Egypt|El Salvador|Eritrea|Estonia|Eswatini|Ethiopia|Fiji|Finland|France|Gabon|Gambia|Georgia|Germany|Ghana|Greece|Grenada|Guatemala|Guinea|Guyana|Haiti|Honduras|Hungary|Iceland|India|Indonesia|Iran|Iraq|Ireland|Israel|Italy|Jamaica|Japan|Jordan|Kazakhstan|Kenya|Kiribati|Kuwait|Laos|Latvia|Lebanon|Lesotho|Liberia|Libya|Lithuania|Luxembourg|Madagascar|Malawi|Malaysia|Maldives|Mali|Malta|Mauritius|Mexico|Moldova|Monaco|Mongolia|Montenegro|Morocco|Mozambique|Namibia|Nepal|Netherlands|New Zealand|Nicaragua|Niger|Nigeria|Norway|Oman|Pakistan|Palau|Panama|Paraguay|Peru|Philippines|Poland|Portugal|Qatar|Romania|Russia|Rwanda|Samoa|Senegal|Serbia|Singapore|Slovakia|Slovenia|Somalia|South Africa|South Korea|Spain|Sri Lanka|Sudan|Suriname|Sweden|Switzerland|Syria|Taiwan|Tanzania|Thailand|Togo|Tonga|Tunisia|Turkey|Uganda|Ukraine|United Arab Emirates|United Kingdom|United States|United States Minor Outlying Islands|Uruguay|Uzbekistan|Vanuatu|Venezuela|Vietnam|Yemen|Zambia|Zimbabwe`.split('|');
LAB.states = `Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|Wisconsin|Wyoming`.split('|');
