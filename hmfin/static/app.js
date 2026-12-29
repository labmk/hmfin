// HMFin's only script: every page works without it (hmkit blocks/ui.md, progressive enhancement).
(function () {
  document.documentElement.classList.add('js');
  // About: the version read again, no-store, from the unauthenticated version route (healthz), and whether
  // this is the installed copy or a tab (hmkit design/webapp.md §7c).
  var aboutVersion = document.getElementById('about-version');
  if (aboutVersion) {
    var standalone = (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) || navigator.standalone;
    var mode = document.getElementById('about-mode');   // the page's words, in the reader's language (about_page)
    if (standalone && mode.dataset.installed) mode.textContent = mode.dataset.installed;
    fetch((document.body.dataset.base || '') + '/healthz', {cache: 'no-store'}).then(function (r) { return r.json(); }).then(function (j) {
      if (j && j.version) aboutVersion.textContent = j.version;
    }).catch(function () {});
  }
  // A document being read: its page is loaded again when the reading moves on. Refresh does it without this script.
  var wait = document.getElementById('wait');
  if (wait) {
    document.getElementById('wait-auto').hidden = false;
    setInterval(function () {
      if (document.hidden) return;
      fetch(wait.dataset.doc, {cache: 'no-store'}).then(function (r) { return r.ok ? r.json() : null; }).then(function (d) {
        if (d && d.state !== wait.dataset.state) location.replace(wait.href);
      }).catch(function () {});
    }, 4000);
  }
  // Upload: every link with data-upload opens the file picker, and choosing files sends them.
  var up = document.getElementById('up'), quick = document.getElementById('quick');
  if (up) up.addEventListener('change', function () { if (up.files.length) up.form.requestSubmit ? up.form.requestSubmit() : up.form.submit(); });
  document.addEventListener('click', function (e) {
    if (!quick || !e.target.closest('a[data-upload]')) return;
    e.preventDefault();
    var menu = e.target.closest('details.hdr-menu');
    if (menu) menu.open = false;
    up.click();
  });
  // A category chosen is sent at once; without this script the Set button does it.
  document.addEventListener('change', function (e) { if (e.target.matches('select.autosubmit')) e.target.form.requestSubmit(); });
  // Search's amount sliders say the amount they stand on while they move; Show sends them.
  document.addEventListener('input', function (e) {
    var r = e.target;
    if (r.matches('input[type=range][data-stops]')) r.parentNode.querySelector('output').textContent = r.dataset.stops.split('|')[r.value];
  });
  // The range: a finger drawn sideways over the header's name takes the menu's Earlier or Later.
  var named = document.querySelector('.top .name'), from = null;
  if (named && document.querySelector('.range a[data-step]')) {
    named.addEventListener('touchstart', function (e) { from = e.touches.length === 1 ? {x: e.touches[0].clientX, y: e.touches[0].clientY} : null; }, {passive: true});
    named.addEventListener('touchend', function (e) {
      if (!from) return;
      var dx = e.changedTouches[0].clientX - from.x, dy = e.changedTouches[0].clientY - from.y;
      from = null;
      if (Math.abs(dx) < 40 || Math.abs(dx) < 2 * Math.abs(dy)) return;
      location.href = document.querySelector('.range a[data-step="' + (dx > 0 ? -1 : 1) + '"]').href;
    }, {passive: true});
  }
  // Data completeness: each account's years swipe sideways, the latest in view; ‹ and › step one year.
  document.querySelectorAll('.dc-acct').forEach(function (a) {
    var track = a.querySelector('.dc-track');
    track.scrollLeft = track.scrollWidth;
    a.querySelectorAll('.dc-step').forEach(function (btn) {
      btn.addEventListener('click', function () {
        track.scrollBy({left: Number(btn.dataset.step) * track.clientWidth, behavior: 'smooth'});
      });
    });
  });
  // One loop binds every dialog.confirm to its <id>-open and <id>-close buttons (hmkit ui/gallery.html).
  document.querySelectorAll('dialog.confirm').forEach(function (d) {
    var open = document.getElementById(d.id + '-open');
    var close = document.getElementById(d.id + '-close');
    if (open && d.showModal) open.addEventListener('click', function (e) { e.preventDefault(); d.showModal(); });
    if (close) close.addEventListener('click', function (e) { e.preventDefault(); d.close(); });
  });
  // Trends: an account chip redraws the charts where they stand; the page neither loads again nor moves.
  // The answer to the form's own POST is the page, so its charts and chips are taken from it. Presses go
  // one after another; anything but that page (signed out) loads it, and a press that never arrived is taken back.
  var chips = document.querySelector('.acct-chips'), queue = Promise.resolve(), pressed = 0;
  if (chips && window.DOMParser) chips.addEventListener('submit', function (e) {
    var form = e.target, chip = form.querySelector('.acct-chip'), mine, sent = false;
    e.preventDefault();
    mine = ++pressed;
    chip.setAttribute('aria-pressed', chip.getAttribute('aria-pressed') === 'true' ? 'false' : 'true');
    queue = queue.then(function () {
      return fetch(form.action, {method: 'POST', body: new URLSearchParams(new FormData(form)), credentials: 'same-origin'});
    }).then(function (r) { sent = true; return r.ok ? r.text() : ''; }).then(function (html) {
      var doc = new DOMParser().parseFromString(html, 'text/html');
      var next = doc.getElementById('charts'), now = document.getElementById('charts');
      if (!next) { location.reload(); return; }
      if (mine !== pressed) return;            // a later press is on its way: its answer has both
      var open = Array.from(now.querySelectorAll('details')).map(function (d) { return d.open; });
      now.replaceChildren.apply(now, Array.from(next.childNodes));
      held = null;
      reachable();
      now.querySelectorAll('details').forEach(function (d, i) { d.open = !!open[i]; });
      doc.querySelectorAll('.acct-chips form').forEach(function (f) {
        var here = chips.querySelector('form[action="' + f.getAttribute('action') + '"] .acct-chip');
        if (here) here.setAttribute('aria-pressed', f.querySelector('.acct-chip').getAttribute('aria-pressed'));
      });
      var dot = doc.querySelector('.range > summary'), sum = document.querySelector('.range > summary');   // the dot: an account is left out
      if (dot && sum) sum.innerHTML = dot.innerHTML;
    }).catch(function () {
      if (sent) location.reload();
      else chip.setAttribute('aria-pressed', chip.getAttribute('aria-pressed') === 'true' ? 'false' : 'true');
    });
  });
  // The crosshair (web.plot): the mouse over a chart, or a finger tapped or slid along it, shows a line and the
  // values there. A tap keeps the box, whose In and Out then open the bookings; a mouse click on a bar opens
  // them at once. The arrow keys move it on a focused chart. Everything drawn comes from `data-tip`.
  var held = null;      // the chart whose box stands
  var touched = false;  // the last press was a finger: its click on a bar shows the box, not Search
  var NS = 'http://www.w3.org/2000/svg';
  function euro(c) {
    var a = Math.abs(c);
    return (c < 0 ? '\u2212' : '') + String(Math.floor(a / 100)).replace(/\B(?=(\d{3})+$)/g, '.') + ',' +
      String(a % 100).padStart(2, '0') + '\u00a0\u20ac';
  }
  function mark(svg, name, cls, attrs) {
    var n = document.createElementNS(NS, name);
    n.setAttribute('class', 'mk-tip ' + cls);
    Object.keys(attrs).forEach(function (k) { n.setAttribute(k, attrs[k]); });
    svg.appendChild(n);
  }
  function tipOff() {
    if (!held) return;
    held.querySelectorAll('.mk-tip').forEach(function (n) { n.remove(); });
    var box = held.parentNode.querySelector('.tip');
    if (box) box.remove();
    held = null;
  }
  function tipRow(tone, name, value, note, href) {
    var row = document.createElement(href ? 'a' : 'span'), s;
    row.className = 'tip-row';
    if (href) row.href = href;
    s = document.createElement('span');
    if (tone !== null) s.className = 'swatch t-' + tone;
    row.appendChild(s);
    [['n', name], ['num', value], ['faint', note]].forEach(function (p) {
      if (!p[1]) return;
      s = document.createElement('span'); s.className = p[0]; s.textContent = p[1]; row.appendChild(s);
    });
    return row;
  }
  // `at`: a day of a line chart, or a bar pair's number.
  function tipAt(svg, at, sticky) {
    var d = svg._tip || (svg._tip = JSON.parse(svg.dataset.tip)), vb = svg.viewBox.baseVal, wide = vb.width - d.left;
    var rows = [], title, x, max = d.kind === 'bars' ? d.bins.length - 1 : d.days;
    at = Math.max(0, Math.min(max, at));
    tipOff();
    held = svg; svg._at = at;
    svg.querySelectorAll('title').forEach(function (n) { n.remove(); });   // the browser's own box would cover this one
    if (d.kind === 'bars') {
      var bin = d.bins[at], slot = wide / d.bins.length;
      x = d.left + (at + .5) * slot;
      title = bin[0];
      mark(svg, 'rect', 'band', {x: d.left + at * slot, y: 20, width: slot, height: vb.height - 52});
      rows.push(tipRow(d.tones[0], d.names[0], euro(bin[1]), '', bin[1] ? bin[3] : ''));
      rows.push(tipRow(d.tones[1], d.names[1], euro(bin[2]), '', bin[2] ? bin[4] : ''));
      rows.push(tipRow(null, d.names[2], euro(bin[1] - bin[2]), '', ''));
    } else {
      var day = new Date(d.from + 'T00:00:00Z');
      day.setUTCDate(day.getUTCDate() + at);
      title = String(day.getUTCDate()).padStart(2, '0') + '.' + String(day.getUTCMonth() + 1).padStart(2, '0') + '.' + day.getUTCFullYear();
      x = d.left + wide * at / d.days;
      mark(svg, 'line', 'cross', {x1: x, x2: x, y1: d.top, y2: d.bottom});
      d.lines.forEach(function (l) {
        var v = null;
        for (var i = 0; i < l.points.length && l.points[i][0] <= at; i++) v = l.points[i][1];
        if (v === null) return;
        var open = l.gaps.some(function (g) { return g[0] <= at && at <= g[1]; });
        mark(svg, 'circle', 'dot t-' + l.tone, {cx: x, cy: d.bottom - (d.bottom - d.top) * (v - d.lo) / (d.hi - d.lo), r: 6});
        rows.push(tipRow(l.tone, l.name, euro(v), open ? d.gap : '', ''));
      });
    }
    var box = document.createElement('div'), b = document.createElement('b');
    box.className = 'tip' + (sticky ? ' held' : '');
    b.textContent = title;
    box.appendChild(b);
    rows.forEach(function (r) { box.appendChild(r); });
    svg.parentNode.appendChild(box);
    var w = svg.getBoundingClientRect().width, px = x * w / vb.width;   // beside the line, on the side with more room
    var left = px > w / 2 ? px - 12 - box.offsetWidth : px + 12;
    box.style.left = Math.max(0, Math.min(w - box.offsetWidth, left)) + 'px';
  }
  function tipFrom(svg, clientX, sticky) {
    var d = svg._tip || (svg._tip = JSON.parse(svg.dataset.tip)), r = svg.getBoundingClientRect(), vb = svg.viewBox.baseVal;
    var part = ((clientX - r.left) * vb.width / r.width - d.left) / (vb.width - d.left);
    tipAt(svg, d.kind === 'bars' ? Math.floor(part * d.bins.length) : Math.round(part * d.days), sticky);
  }
  function chartOf(e) { return e.target.closest ? e.target.closest('.plot svg') : null; }
  function reachable() {   // a chart without links takes the focus itself, for the arrow keys
    document.querySelectorAll('.plot svg').forEach(function (s) { if (!s.querySelector('a')) s.setAttribute('tabindex', '0'); });
  }
  reachable();
  document.addEventListener('pointerdown', function (e) {
    touched = e.pointerType !== 'mouse';
    var svg = chartOf(e);
    if (svg && touched) tipFrom(svg, e.clientX, true);
    else if (!(e.target.closest && e.target.closest('.tip'))) tipOff();
  });
  document.addEventListener('pointermove', function (e) {
    var svg = chartOf(e);
    if (e.pointerType === 'mouse') { if (svg) tipFrom(svg, e.clientX, false); else if (!touched) tipOff(); }
    else if (svg) tipFrom(svg, e.clientX, true);
  });
  document.addEventListener('click', function (e) { if (touched && e.detail && chartOf(e)) e.preventDefault(); });
  document.addEventListener('focusin', function (e) {
    var a = e.target.closest && e.target.closest('.plot a[data-bin]');
    if (a && a.matches(':focus-visible')) tipAt(a.closest('svg'), Number(a.dataset.bin), false);
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') tipOff();
    var svg = e.target.matches && e.target.matches('.plot svg') ? e.target : null;
    if (!svg || (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight')) return;
    e.preventDefault();
    var d = JSON.parse(svg.dataset.tip), step = Math.max(1, Math.round((d.days || 0) / 60));
    tipAt(svg, svg._at === undefined ? d.days : svg._at + (e.key === 'ArrowLeft' ? -step : step), false);
  });
  // A link to something inside a fold opens the fold: WebKit does not.
  function reach() {
    if (location.hash.length < 2) return;
    var goal = document.getElementById(location.hash.slice(1));
    for (var f = goal && goal.closest('details'); f; f = f.parentNode.closest('details')) f.open = true;
    if (goal) goal.scrollIntoView({block: 'center'});
  }
  reach();
  window.addEventListener('hashchange', reach);
  // Pressed and busy: a submitting button shows it and cannot repeat; the back cache clears it.
  document.addEventListener('submit', function (e) {
    if (e.target.method === 'dialog' || e.defaultPrevented) return;
    var b = e.submitter;
    if (b) setTimeout(function () { b.setAttribute('aria-busy', 'true'); b.disabled = true; }, 0);
  });
  window.addEventListener('pageshow', function () {
    document.querySelectorAll('[aria-busy]').forEach(function (b) { b.removeAttribute('aria-busy'); b.disabled = false; });
  });
  // Print the derivation too; CSS cannot force closed details open in WebKit.
  var printDetails = null;
  window.addEventListener('beforeprint', function () {
    if (printDetails !== null) return;
    printDetails = Array.from(document.querySelectorAll('details.tax-details:not([open])'));
    printDetails.forEach(function (d) { d.open = true; });
  });
  window.addEventListener('afterprint', function () {
    if (printDetails === null) return;
    printDetails.forEach(function (d) { d.open = false; });
    printDetails = null;
  });
  document.addEventListener('touchstart', function () {}, {passive: true});
})();
