(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c];
    });
  }
  function fmtDateTime(s) {
    if (!s) return '';
    return s.slice(0, 10) + (s.length > 10 ? ' ' + s.slice(11, 16) : '');
  }
  function fmtShortDate(s) { return s ? s.slice(0, 10) : ''; }
  function toast(msg) {
    var t = $('toast');
    t.textContent = msg;
    t.classList.add('is-visible');
    window.clearTimeout(toast._timer);
    toast._timer = window.setTimeout(function () { t.classList.remove('is-visible'); }, 3200);
  }
  function debounce(fn, ms) {
    var t;
    return function () {
      var args = arguments, ctx = this;
      window.clearTimeout(t);
      t = window.setTimeout(function () { fn.apply(ctx, args); }, ms);
    };
  }

  var DATA = null;
  var review = { units: {}, photos: {} };
  var maps = { photos: new Map(), units: new Map() };
  var speciesNames = [];

  var state = {
    view: 'identify',
    unitFilter: 'all',
    unitSearch: '',
    unitSort: 'newest',
    unitLimit: 80,
    identifyAll: [],
    selectedUnit: null,
    unitIdx: 0,
    draft: null,
    rankFilter: 'all',
    rankSearch: '',
    rankSpecies: 'all',
    rankSort: 'species',
    rankLimit: 120,
    rankAll: [],
    shortSpecies: 'all',
    includeSuggested: true,
    lbList: [],
    lbIndex: 0,
    compare: [],
    shortMap: {},
    shortIds: {},
    unitScope: 'burst',
    photoDraft: null,
    candFilter: '',
    stripSel: [],
    libraryPrompted: false
  };

  // ---------------------------------------------------------------- networking / offline queue
  var PENDING_KEY = 'bird-review-pending-v1';
  function readPending() {
    try {
      var q = JSON.parse(window.localStorage.getItem(PENDING_KEY) || '[]');
      return Array.isArray(q) ? q : [];
    } catch (e) { return []; }
  }
  function writePending(q) {
    try {
      if (q && q.length) window.localStorage.setItem(PENDING_KEY, JSON.stringify(q));
      else window.localStorage.removeItem(PENDING_KEY);
    } catch (e) { /* private mode etc */ }
  }
  function setOffline(on) {
    var b = $('offlineBanner');
    if (!b) return;
    b.hidden = !on;
    if (on) {
      var n = readPending().length;
      $('offlineText').textContent = 'Can’t reach the local review server' +
        (n ? ' — ' + n + ' change' + (n === 1 ? '' : 's') + ' saved in this browser' : ' — thumbnails/previews may be missing') +
        '. Start it with Check Bird Photos.command (or ./check.sh), then click Retry / reload.';
    }
  }
  function post(path, body) {
    return fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    }).then(function (r) {
      if (!r.ok) {
        var err = new Error('HTTP ' + r.status);
        err.status = r.status;
        throw err;
      }
      return r.json();
    }).catch(function (e) {
      if (!e.status) setOffline(true);
      throw e;
    });
  }
  function postReview(body) {
    return post('/api/review', body).catch(function (e) {
      if (!e.status) {
        var q = readPending();
        q.push(body);
        writePending(q);
        setOffline(true);
      }
      throw e;
    });
  }
  function flushPending() {
    var q = readPending();
    if (!q.length) return Promise.resolve(0);
    var sent = 0;
    function step() {
      if (sent >= q.length) return Promise.resolve(sent);
      return post('/api/review', q[sent]).then(function () { sent += 1; return step(); });
    }
    return step().then(function () {
      writePending(q.slice(sent));
      return sent;
    }).catch(function (e) {
      writePending(q.slice(sent));
      throw e;
    });
  }
  function setSave(text, cls) {
    var e = $('saveStatus');
    e.textContent = text;
    e.className = 'save' + (cls ? ' ' + cls : '');
  }
  function loadData() {
    setSave('Loading…');
    return flushPending().catch(function () { return 0; }).then(function (sent) {
      return fetch('/api/data').then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      }).then(function (d) {
        DATA = d;
        review = d.review || {};
        review.units = review.units || {};
        review.photos = review.photos || {};
        review.tagHistory = Array.isArray(review.tagHistory) ? review.tagHistory : [];
        maps.photos.clear();
        maps.units.clear();
        (DATA.photos || []).forEach(function (p) { maps.photos.set(p.id, p); });
        (DATA.units || []).forEach(function (u) { maps.units.set(u.id, u); });
        speciesNames = Object.keys(DATA.species || {}).sort();
        $('speciesList').innerHTML = speciesNames.map(function (n) {
          return '<option value="' + esc(n) + '"></option>';
        }).join('');
        $('locList').innerHTML = (((DATA.ebirdMeta || {}).locations) || []).map(function (n) {
          return '<option value="' + esc(n) + '"></option>';
        }).join('');
        state.compare = state.compare.filter(function (id) { return maps.photos.has(id); });
        renderAll();
        renderLibrary();
        if (DATA.library && DATA.library.onboarded === false && !state.libraryPrompted) {
          state.libraryPrompted = true;
          openLibraryModal();
        }
        setOffline(false);
        setSave('Saved locally', 'is-ok');
        if (sent) toast('Synced ' + sent + ' queued change' + (sent === 1 ? '' : 's'));
      });
    }).catch(function (e) {
      setSave('Server offline — queued', 'is-err');
      setOffline(true);
      toast('Can’t reach the local server — run Check Bird Photos.command, then click Retry / reload.');
    });
  }

  // ---------------------------------------------------------------- resolution
  function resolvedUnit(u) {
    var rv = review.units[u.id] || {};
    var sug = u.suggested || null;
    var common = rv.species || (sug ? sug.common : '') || '';
    var sci = rv.species ? (rv.sci || '') : (sug ? (sug.sci || '') : '');
    var confirmed = !!(rv.species && rv.confirmed !== false);
    var confidence = rv.species ? (rv.confidence || '') : (sug ? (sug.confidence || '') : '');
    var checklist = (rv.checklist && (rv.checklist.id || rv.checklist.location)) ? rv.checklist : (u.checklist || null);
    var notes = rv.notes || '';
    var reason = (!rv.species && sug) ? (sug.reason || '') : '';
    return {
      common: common, sci: sci, confirmed: confirmed, confidence: confidence,
      checklist: checklist, notes: notes, reason: reason, suggested: !rv.species && !!common,
      extras: extraListFrom(rv.extraSpecies)
    };
  }
  var SPECIES_WORD_VARIANTS = {
    sulfur: 'sulphur', gray: 'grey', grayish: 'greyish', colored: 'coloured', color: 'colour',
    greyish: 'greyish', geese: 'goose', gulls: 'gull', ducks: 'duck', hawks: 'hawk', owls: 'owl'
  };
  function normSpeciesWords(s) {
    return String(s || '').toLowerCase()
      .replace(/[^a-z0-9]+/g, ' ')
      .trim()
      .split(/\s+/)
      .filter(Boolean)
      .map(function (w) {
        w = SPECIES_WORD_VARIANTS[w] || w;
        if (w.length > 3 && w.charAt(w.length - 1) === 's' && w !== 'swiss') w = w.slice(0, -1);
        return w;
      });
  }
  function editDist(a, b) {
    if (a === b) return 0;
    var la = a.length, lb = b.length;
    if (Math.abs(la - lb) > 2) return 3;
    var prev = [], cur = [];
    var i, j;
    for (j = 0; j <= lb; j++) prev[j] = j;
    for (i = 1; i <= la; i++) {
      cur[0] = i;
      for (j = 1; j <= lb; j++) {
        var cost = a.charAt(i - 1) === b.charAt(j - 1) ? 0 : 1;
        cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost);
      }
      prev = cur.slice();
    }
    return prev[lb];
  }
  function speciesWordScore(qw, nw) {
    if (nw === qw) return 1;
    if (nw.indexOf(qw) === 0 || qw.indexOf(nw) === 0) return 0.9;
    if (qw.length >= 4) {
      var d = editDist(qw, nw);
      if (d <= 1) return 0.8;
      if (d <= 2 && qw.length >= 6) return 0.55;
    }
    return 0;
  }
  function fuzzySpecies(query, limit) {
    var qw = normSpeciesWords(query);
    if (!qw.length) return [];
    var qnorm = qw.join(' ');
    var scored = [];
    for (var i = 0; i < speciesNames.length; i++) {
      var name = speciesNames[i];
      var nw = normSpeciesWords(name);
      if (!nw.length) continue;
      var nnorm = nw.join(' ');
      var sc;
      if (nnorm === qnorm) sc = 1.2;
      else if (nnorm.indexOf(qnorm) === 0) sc = 1.0;
      else if (qnorm.length >= 3 && nnorm.indexOf(qnorm) !== -1) sc = 0.92;
      else {
        var matched = 0;
        qw.forEach(function (q) {
          var best = 0;
          nw.forEach(function (n) { best = Math.max(best, speciesWordScore(q, n)); });
          matched += best;
        });
        sc = matched / qw.length;
      }
      if (sc >= 0.5) scored.push({ name: name, score: sc });
    }
    scored.sort(function (a, b) { return b.score - a.score || a.name.length - b.name.length || (a.name < b.name ? -1 : 1); });
    return scored.slice(0, limit || 6);
  }
  function resolveSpeciesName(input) {
    var raw = String(input || '').trim();
    if (!raw) return '';
    if (DATA && DATA.species && DATA.species[raw]) return raw;
    for (var i = 0; i < speciesNames.length; i++) {
      if (speciesNames[i].toLowerCase() === raw.toLowerCase()) return speciesNames[i];
    }
    var matches = fuzzySpecies(raw, 2);
    if (matches.length && matches[0].score >= 0.78) return matches[0].name;
    if (state.selectedUnit && maps.units.has(state.selectedUnit)) {
      var u = maps.units.get(state.selectedUnit);
      var rawNorm = normSpeciesWords(raw).join(' ');
      var hit = (u.candidates || []).find(function (c) {
        return c.common.toLowerCase() === raw.toLowerCase() || normSpeciesWords(c.common).join(' ') === rawNorm;
      });
      if (hit) return hit.common;
    }
    return raw;
  }
  function lookupSci(name) {
    if (!name) return '';
    if (DATA && DATA.species && DATA.species[name]) return DATA.species[name];
    var canon = resolveSpeciesName(name);
    if (canon && DATA && DATA.species && DATA.species[canon]) return DATA.species[canon];
    var target = name.trim().toLowerCase();
    for (var i = 0; i < speciesNames.length; i++) {
      if (speciesNames[i].toLowerCase() === target) return DATA.species[speciesNames[i]] || '';
    }
    return '';
  }
  function extraListFrom(list) {
    var out = [], seen = {};
    (Array.isArray(list) ? list : []).forEach(function (ex) {
      var common = typeof ex === 'string' ? ex : ((ex && ex.common) || '');
      common = String(common || '').trim();
      if (!common) return;
      var sci = (typeof ex === 'object' && ex && ex.sci) ? String(ex.sci).trim() : '';
      var key = common.toLowerCase();
      if (seen[key]) return;
      seen[key] = true;
      out.push({ common: common, sci: sci || lookupSci(common) || '' });
    });
    return out;
  }
  function mergeExtras(a, b) {
    var out = [], seen = {};
    (Array.isArray(a) ? a : []).concat(Array.isArray(b) ? b : []).forEach(function (ex) {
      var common = typeof ex === 'string' ? ex : ((ex && ex.common) || '');
      common = String(common || '').trim();
      if (!common) return;
      var key = common.toLowerCase();
      if (seen[key]) return;
      seen[key] = true;
      var sci = (typeof ex === 'object' && ex && ex.sci) ? String(ex.sci).trim() : '';
      out.push({ common: common, sci: sci || lookupSci(common) || '' });
    });
    return out;
  }
  function normTag(s) {
    return String(s == null ? '' : s).trim().replace(/^#+/, '').replace(/\s+/g, ' ').toLowerCase();
  }
  function tagListFrom(v) {
    var out = [], seen = {};
    (Array.isArray(v) ? v : []).forEach(function (t) {
      var n = normTag(t);
      if (n && !seen[n]) { seen[n] = true; out.push(n); }
    });
    return out;
  }
  function parseTagInput(text) {
    return String(text || '').split(/[,\n;]+/).map(normTag).filter(Boolean);
  }
  function mergeTagLists(a, b) {
    var out = [], seen = {};
    tagListFrom(a).concat(tagListFrom(b)).forEach(function (t) {
      if (!seen[t]) { seen[t] = true; out.push(t); }
    });
    return out;
  }
  function allTagSuggestions() {
    var counts = {}, order = [];
    function note(t, weight) {
      t = normTag(t);
      if (!t) return;
      if (order.indexOf(t) === -1) order.push(t);
      counts[t] = (counts[t] || 0) + weight;
    }
    ((review && Array.isArray(review.tagHistory)) ? review.tagHistory : []).forEach(function (t) { note(t, 1); });
    Object.keys(review.units || {}).forEach(function (uid) {
      tagListFrom((review.units[uid] || {}).tags).forEach(function (t) { note(t, 5); });
    });
    Object.keys(review.photos || {}).forEach(function (pid) {
      tagListFrom((review.photos[pid] || {}).tags).forEach(function (t) { note(t, 5); });
    });
    return order.slice().sort(function (a, b) {
      if (counts[b] !== counts[a]) return counts[b] - counts[a];
      return order.indexOf(a) - order.indexOf(b);
    });
  }
  function speciesKeywords(species, sci, checklist, extras, tags) {
    var kw = [];
    if (species) kw.push(species);
    if (sci) kw.push(sci);
    (Array.isArray(extras) ? extras : []).forEach(function (ex) {
      var common = typeof ex === 'string' ? ex : ((ex && ex.common) || '');
      if (!common || (species && common.toLowerCase() === species.toLowerCase())) return;
      if (kw.indexOf(common) === -1) kw.push(common);
      var exsci = (typeof ex === 'object' && ex && ex.sci) ? ex.sci : '';
      if (exsci && kw.indexOf(exsci) === -1) kw.push(exsci);
    });
    (Array.isArray(tags) ? tags : []).forEach(function (tag) {
      var t = normTag(tag);
      if (!t) return;
      if (!kw.some(function (k) { return String(k).toLowerCase() === t; })) kw.push(t);
    });
    if (checklist) {
      if (checklist.date) kw.push(checklist.date);
      if (checklist.location) kw.push(checklist.location);
      (Array.isArray(checklist.locationTags) ? checklist.locationTags : []).forEach(function (tag) {
        var t = String(tag || '').trim();
        if (!t) return;
        if (!kw.some(function (k) { return String(k).toLowerCase() === t.toLowerCase(); })) kw.push(t);
      });
      if (checklist.id) kw.push('eBird ' + checklist.id);
    }
    return kw;
  }
  function resolvedPhoto(p) {
    var u = maps.units.get(p.unitId) || null;
    var s = u ? resolvedUnit(u) : null;
    var pr = review.photos[p.id] || {};
    var noBird = !!pr.nonBird;
    var hasOverride = !!pr.species && !noBird;
    var species = noBird ? '' : (hasOverride ? pr.species : (s ? s.common : ''));
    var sci = '';
    if (!noBird) sci = hasOverride ? (pr.sci || lookupSci(pr.species) || '') : (s ? s.sci : '');
    var checklist = s ? s.checklist : null;
    var confidence = noBird ? '' : (hasOverride ? (pr.confidence || '') : (s ? s.confidence : ''));
    var notes = pr.notes || ((hasOverride || noBird) ? '' : (s ? s.notes : ''));
    var unitExtras = (u && review.units[u.id]) ? review.units[u.id].extraSpecies : null;
    var extras = noBird ? [] : mergeExtras(mergeExtras(unitExtras, pr.extraSpecies), []).filter(function (ex) {
      return !species || ex.common.toLowerCase() !== species.toLowerCase();
    });
    var unitTags = (u && review.units[u.id]) ? review.units[u.id].tags : null;
    var tags = mergeTagLists(unitTags, pr.tags);
    return {
      id: p.id, rel: p.rel, name: p.name, unitId: p.unitId, width: p.width, height: p.height,
      date: p.date, timeSource: p.timeSource, gps: p.gps, techScore: p.techScore,
      sharpPct: p.sharpPct, exposureScore: p.exposureScore, resolutionScore: p.resolutionScore,
      species: species, sci: sci, noBird: noBird, override: hasOverride, extras: extras, tags: tags,
      confirmed: hasOverride ? true : (s ? s.confirmed : false),
      suggested: !hasOverride && !noBird && s ? s.suggested : false,
      confidence: confidence, checklist: checklist, notes: notes,
      rating: pr.rating || 0, decision: pr.decision || '', unit: u, matchQuality: u ? u.matchQuality : '',
      tagged: !!p.tagged, taggedStale: !!p.taggedStale, taggedPath: p.taggedPath || '',
      keywords: speciesKeywords(species, sci, checklist, extras, tags)
    };
  }
  function photoNeedsTag(rp) {
    if (!rp) return false;
    if (rp.tagged) return !!rp.taggedStale;
    if (rp.noBird) return !!((rp.notes && String(rp.notes).trim()) || (rp.tags && rp.tags.length));
    return !!(rp.confirmed && rp.species);
  }
  function unitTagInfo(u) {
    var pids = u.photoIds || [];
    var tagged = 0, stale = 0, pending = 0;
    pids.forEach(function (pid) {
      var p = maps.photos.get(pid);
      if (!p) return;
      if (p.tagged) {
        tagged++;
        if (p.taggedStale) stale++;
      } else if (photoNeedsTag(resolvedPhoto(p))) {
        pending++;
      }
    });
    return { total: pids.length, tagged: tagged, stale: stale, pending: pending };
  }
  function unitAllNonBird(u) {
    var pids = u.photoIds || [];
    if (!pids.length) return false;
    return pids.every(function (pid) {
      var pr = review.photos[pid] || {};
      return !!pr.nonBird;
    });
  }
  function unitAllAssigned(u) {
    var pids = u.photoIds || [];
    if (!pids.length) return false;
    return pids.every(function (pid) {
      var pr = review.photos[pid] || {};
      return !!(pr.nonBird || pr.species);
    });
  }
  function unitMarks(u) {
    var res = resolvedUnit(u);
    var ov = 0, nb = 0, mixed = false, counts = {}, assigned = 0;
    var pids = u.photoIds || [];
    pids.forEach(function (pid) {
      var pr = review.photos[pid] || {};
      if (pr.nonBird) { nb++; assigned++; }
      else if (pr.species) {
        ov++;
        assigned++;
        counts[pr.species] = (counts[pr.species] || 0) + 1;
        if ((pr.species || '').toLowerCase() !== (res.common || '').toLowerCase()) mixed = true;
      }
    });
    return {
      overrides: ov, nonBirds: nb, mixed: mixed, speciesCounts: counts,
      allAssigned: pids.length > 0 && assigned === pids.length
    };
  }
  function qualityLabel(q) {
    return ({ strong: 'strong match', likely: 'likely match', weak: 'weak match', loose: 'loose match', none: 'no match' })[q] || q || '';
  }

  // ---------------------------------------------------------------- render: header
  function renderStats() {
    var confirmedUnits = 0, speciesSet = {}, rated = 0, picks = 0, tagged = 0;
    (DATA.units || []).forEach(function (u) {
      var s = resolvedUnit(u);
      if (s.confirmed && !unitAllNonBird(u)) {
        confirmedUnits++;
        if (s.common) speciesSet[s.common] = true;
      }
    });
    (DATA.photos || []).forEach(function (p) {
      var pr = review.photos[p.id];
      if (pr) {
        if (pr.rating) rated++;
        if (pr.decision === 'pick') picks++;
      }
      if (p.tagged) tagged++;
    });
    var photos = (DATA.photos || []).length, units = (DATA.units || []).length;
    var items = [
      [photos, 'photos'], [units, 'bursts'], [confirmedUnits, 'bursts confirmed'],
      [Object.keys(speciesSet).length, 'species confirmed'], [rated, 'rated'], [picks, 'picks'],
      [tagged, 'tagged']
    ];
    $('stats').innerHTML = items.map(function (it, i) {
      return '<div class="stat' + (i === 3 ? ' is-gold' : '') + '"><strong>' + it[0] +
        '</strong><span>' + it[1] + '</span></div>';
    }).join('');
    $('tabIdentifyCount').textContent = units ? '(' + confirmedUnits + '/' + units + ')' : '';
    $('tabRankCount').textContent = photos ? '(' + photos + ')' : '';
    var incl = $('shortIncludeSuggested');
    if (incl) incl.checked = state.includeSuggested;
  }

  function renderAll() {
    renderStats();
    renderIdentify();
    renderRank();
    renderShortlist();
    renderCompareBar();
  }

  // ---------------------------------------------------------------- identify
  var unitFilters = [
    { id: 'all', label: 'All' },
    { id: 'needs', label: 'Needs ID' },
    { id: 'suggested', label: 'Suggested' },
    { id: 'confirmed', label: 'Confirmed' },
    { id: 'weak', label: 'Loose/weak match' },
    { id: 'mixed', label: 'Mixed / non-bird' },
    { id: 'tagged', label: 'Tagged' },
    { id: 'notwritten', label: 'Not written' }
  ];
  function unitFilterOk(u, s, f) {
    var allNB = unitAllNonBird(u);
    var allSet = unitAllAssigned(u);
    if (f === 'needs') return !s.confirmed && !allSet;
    if (f === 'suggested') return s.suggested && !!s.common && !allNB && !allSet;
    if (f === 'confirmed') return s.confirmed && !allNB;
    if (f === 'weak') return u.matchQuality === 'weak' || u.matchQuality === 'loose' || !u.checklist;
    if (f === 'mixed') {
      var m = unitMarks(u);
      return m.overrides > 0 || m.nonBirds > 0;
    }
    if (f === 'tagged') return unitTagInfo(u).tagged > 0;
    if (f === 'notwritten') {
      var ti = unitTagInfo(u);
      return ti.pending > 0 || ti.stale > 0;
    }
    return true;
  }
  function unitHay(u, s) {
    var parts = [u.hint || '', u.start || '', u.date || '', u.matchQuality || ''];
    if (u.checklist) parts.push(u.checklist.location, u.checklist.id, u.checklist.date, u.checklist.time || '');
    if (s.common) parts.push(s.common, s.sci, s.reason);
    (u.candidates || []).forEach(function (c) { parts.push(c.common); });
    var ur = review.units[u.id] || {};
    (ur.tags || []).forEach(function (t) { parts.push(t); });
    (u.photoIds || []).forEach(function (pid) {
      var pr = review.photos[pid] || {};
      (pr.tags || []).forEach(function (t) { parts.push(t); });
    });
    return parts.join(' ').toLowerCase();
  }
  function filteredUnits() {
    var needle = state.unitSearch.trim().toLowerCase();
    var list = [];
    (DATA.units || []).forEach(function (u) {
      var s = resolvedUnit(u);
      if (!unitFilterOk(u, s, state.unitFilter)) return;
      if (needle && unitHay(u, s).indexOf(needle) === -1) return;
      list.push({ unit: u, res: s });
    });
    list.sort(function (a, b) {
      var cmp = (a.unit.start || '').localeCompare(b.unit.start || '');
      return state.unitSort === 'newest' ? -cmp : cmp;
    });
    return list;
  }
  function renderUnitChips() {
    var counts = {};
    unitFilters.forEach(function (f) { counts[f.id] = 0; });
    (DATA.units || []).forEach(function (u) {
      var s = resolvedUnit(u);
      unitFilters.forEach(function (f) { if (unitFilterOk(u, s, f.id)) counts[f.id]++; });
    });
    $('identifyFilters').innerHTML = unitFilters.map(function (f) {
      return '<button type="button" class="chip' + (state.unitFilter === f.id ? ' is-active' : '') +
        '" data-ufilter="' + f.id + '">' + esc(f.label) + '<small>' + counts[f.id] + '</small></button>';
    }).join('');
  }
  function unitCardHtml(u, s) {
    var firstId = (u.photoIds || [])[0];
    var ck = s.checklist;
    var loc = ck ? ck.location : 'No checklist match';
    var status, statusCls;
    var marks = unitMarks(u);
    var allNB = unitAllNonBird(u);
    if (allNB) {
      status = 'Not a bird (' + (u.photoIds || []).length + (u.photoIds.length === 1 ? ' photo' : ' photos') + ')';
      statusCls = ' is-none';
    } else if (s.confirmed) {
      status = 'Confirmed: ' + s.common;
      statusCls = ' is-confirmed';
    } else if (marks.allAssigned) {
      status = 'Species set per photo';
      statusCls = ' is-confirmed';
    } else if (s.suggested) {
      status = 'Suggested: ' + s.common + (s.confidence ? ' · ' + s.confidence : '');
      statusCls = '';
    } else {
      status = 'Unidentified — click to choose';
      statusCls = ' is-none';
    }
    var q = u.matchQuality || 'none';
    var markHtml = '';
    if (marks.overrides || marks.nonBirds) {
      var entries = Object.keys(marks.speciesCounts).map(function (n) {
        return { name: n, count: marks.speciesCounts[n] };
      });
      entries.sort(function (a, b) { return b.count - a.count || a.name.localeCompare(b.name); });
      var pills = entries.slice(0, 6).map(function (e) {
        return '<span class="mark-pill">' + esc(e.name) + ' ×' + e.count + '</span>';
      }).join('');
      if (entries.length > 6) pills += '<span class="mark-pill">+' + (entries.length - 6) + ' more species</span>';
      if (marks.nonBirds) pills += '<span class="mark-pill is-nonbird">Non-bird ×' + marks.nonBirds + '</span>';
      markHtml = '<div class="umarks">' + pills + '</div>';
    }
    var tagInfo = unitTagInfo(u);
    var tagBadge = '';
    if (tagInfo.tagged) {
      var tagCount = tagInfo.tagged === tagInfo.total ? '' : ' ' + tagInfo.tagged + '/' + tagInfo.total;
      var tagStale = tagInfo.stale ? ' · ' + tagInfo.stale + ' to update' : '';
      var tagTitle = tagInfo.tagged + ' of ' + tagInfo.total + ' photo' + (tagInfo.total === 1 ? '' : 's') +
        ' written to output/tagged' + (tagInfo.stale ? ' — ' + tagInfo.stale + ' need updating' : '');
      tagBadge = '<span class="tbadge' + (tagInfo.stale ? ' is-stale' : '') + '" title="' + esc(tagTitle) + '">' +
        esc((tagInfo.stale ? 'Tagged' : '✓ Tagged') + tagCount + tagStale) + '</span>';
    } else if (tagInfo.pending) {
      tagBadge = '<span class="tbadge is-pending" title="Confirmed photo' + (tagInfo.pending === 1 ? '' : 's') +
        ' not written to output/tagged yet — use Write tagged copies">Not written</span>';
    }
    return '<article class="ucard' + (s.confirmed ? ' is-confirmed' : '') + '" data-unit="' + esc(u.id) + '">' +
      '<div class="ucard-thumb"><img loading="lazy" src="/api/thumb/' + esc(firstId) + '" alt="">' +
      tagBadge +
      '<span class="ubadge">' + (u.photoIds || []).length + (u.photoIds.length === 1 ? ' photo' : ' photos') + '</span></div>' +
      '<div class="ucard-body">' +
      '<div class="urow"><span class="udate">' + esc(fmtDateTime(u.start)) + '</span>' +
      '<span class="pill q-' + esc(q) + '">' + esc(qualityLabel(q)) + '</span></div>' +
      '<div class="uloc">' + esc(loc) + '</div>' +
      '<div class="ustatus' + statusCls + '">' + esc(status) + '</div>' +
      markHtml +
      '</div></article>';
  }
  function renderIdentify() {
    if (!DATA) return;
    $('identifySort').value = state.unitSort;
    renderUnitChips();
    state.identifyAll = filteredUnits();
    var list = state.identifyAll;
    var slice = list.slice(0, state.unitLimit);
    $('identifyGrid').innerHTML = slice.length ? slice.map(function (x) {
      return unitCardHtml(x.unit, x.res);
    }).join('') : '<p class="empty">No bursts match this filter.</p>';
    $('identifyMore').hidden = list.length <= state.unitLimit;
    $('identifyMore').textContent = 'Load more bursts (' + Math.max(0, list.length - slice.length) + ' remaining)';
    var unresolved = 0;
    list.forEach(function (x) { if (!x.res.confirmed && !unitAllAssigned(x.unit)) unresolved++; });
    var ebMeta = DATA.ebirdMeta || {};
    var ebLine = ebMeta.sourceFile ? ' · eBird cached data: ' + ebMeta.sourceFile + ' (latest checklist ' + (ebMeta.latestChecklist || '?') + ')' : '';
    $('identifyNote').textContent = list.length + ' bursts in this view · ' + unresolved + ' still need a decision. Click a burst to review its checklist and pick a species.' + ebLine;
    var sugBtn = $('btnConfirmSuggested');
    var sugg = (DATA.units || []).filter(function (u) {
      var s = resolvedUnit(u);
      return s.suggested && s.common && (s.confidence === 'high' || s.confidence === 'medium') && !unitAllAssigned(u);
    }).length;
    sugBtn.disabled = sugg === 0;
    sugBtn.textContent = sugg ? 'Accept ' + sugg + ' suggestions' : 'Accept suggestions';
    var shots = (DATA.shotChecklists || []).length;
    $('btnShots').hidden = shots === 0;
    $('btnShots').textContent = 'Checklist screenshots (' + shots + ')';
  }

  // ---------------------------------------------------------------- unit modal
  function openUnit(uid, focusPhotoId) {
    var u = maps.units.get(uid);
    if (!u) return;
    var r = review.units[uid] || {};
    var res = resolvedUnit(u);
    state.selectedUnit = uid;
    state.unitIdx = 0;
    if (focusPhotoId && Array.isArray(u.photoIds)) {
      var focusIdx = u.photoIds.indexOf(focusPhotoId);
      if (focusIdx !== -1) state.unitIdx = focusIdx;
    }
    state.unitScope = 'burst';
    state.photoDraft = null;
    state.candFilter = '';
    state.stripSel = [];
    $('umSpeciesSuggest').hidden = true;
    $('umSpeciesSuggest').innerHTML = '';
    var hasExplicit = !!r.species;
    state.draft = {
      species: hasExplicit ? r.species : (u.suggested ? u.suggested.common : ''),
      sci: hasExplicit ? (r.sci || '') : (u.suggested ? (u.suggested.sci || '') : ''),
      confidence: r.confidence || (u.suggested ? u.suggested.confidence : 'high') || 'high',
      notes: r.notes || '',
      checklist: res.checklist || null,
      locLabel: res.checklist ? (res.checklist.location || '') : (u.fallbackLocation ? (u.fallbackLocation.location || '') : ''),
      checklistCustom: !!(r.checklist && (r.checklist.id || r.checklist.location)) &&
        !(u.checklist && (r.checklist.id || r.checklist.location) === (u.checklist.id || u.checklist.location)),
      extras: extraListFrom(r.extraSpecies),
      tags: tagListFrom(r.tags),
      confirmed: !!r.species
    };
    $('unitModal').hidden = false;
    renderUnitModal();
    window.setTimeout(function () { $('umSpecies').focus(); }, 30);
  }
  function closeUnit() {
    $('unitModal').hidden = true;
    state.selectedUnit = null;
    state.draft = null;
    state.photoDraft = null;
    state.unitScope = 'burst';
    state.stripSel = [];
  }
  function currentPhotoId() {
    var u = maps.units.get(state.selectedUnit);
    if (!u || !u.photoIds) return null;
    if (state.unitIdx >= u.photoIds.length) state.unitIdx = 0;
    return u.photoIds[state.unitIdx] || null;
  }
  function activeDraft() {
    return state.unitScope === 'photo' ? state.photoDraft : state.draft;
  }
  function loadPhotoDraft() {
    var u = maps.units.get(state.selectedUnit);
    if (!u || !state.draft) { state.photoDraft = null; return; }
    var burst = state.draft;
    var idxs = selectedStripIndexes();
    if (!idxs.length) { state.photoDraft = null; return; }
    var pids = idxs.map(function (i) { return u.photoIds[i]; });
    var unitExtras = extraListFrom((review.units[u.id] || {}).extraSpecies);
    var unitTags = tagListFrom((review.units[u.id] || {}).tags);
    var infos = pids.map(function (pid) {
      var pr = review.photos[pid] || {};
      var override = !!pr.species && !pr.nonBird;
      var effectiveExtras = mergeExtras(unitExtras, pr.extraSpecies);
      var effectiveTags = mergeTagLists(unitTags, pr.tags);
      return {
        species: pr.nonBird ? '' : (override ? pr.species : (burst.species || '')),
        sci: pr.nonBird ? '' : (override ? (pr.sci || lookupSci(pr.species) || '') : (burst.sci || '')),
        confidence: pr.nonBird ? 'medium' : (pr.confidence || burst.confidence || 'medium'),
        notes: pr.notes || '',
        noBird: !!pr.nonBird,
        overrideExists: !!(pr.species || pr.nonBird),
        extras: effectiveExtras,
        tags: effectiveTags
      };
    });
    var first = infos[0];
    function allSame(key) { return infos.every(function (x) { return (x[key] || '') === (first[key] || ''); }); }
    var anyNB = infos.some(function (x) { return x.noBird; });
    var allNB = infos.every(function (x) { return x.noBird; });
    var commonExtras = infos[0].extras.filter(function (ex) {
      var k = ex.common.toLowerCase();
      return infos.every(function (x) { return x.extras.some(function (y) { return y.common.toLowerCase() === k; }); });
    });
    var commonTags = infos[0].tags.filter(function (t) {
      return infos.every(function (x) { return x.tags.indexOf(t) !== -1; });
    });
    state.photoDraft = {
      species: allSame('species') ? first.species : '',
      speciesMixed: !allSame('species'),
      speciesTouched: false,
      sci: allSame('sci') ? first.sci : '',
      confidence: allSame('confidence') ? first.confidence : 'medium',
      notes: allSame('notes') ? first.notes : '',
      notesMixed: !allSame('notes'),
      notesDirty: false,
      extras: commonExtras.slice(),
      extraBaseline: commonExtras.slice(),
      extrasDirty: false,
      tags: commonTags.slice(),
      tagBaseline: commonTags.slice(),
      tagsDirty: false,
      noBird: allNB,
      noBirdMixed: anyNB && !allNB,
      noBirdTouched: false,
      overrideExists: infos.some(function (x) { return x.overrideExists; }),
      selectionCount: pids.length,
      checklist: burst.checklist,
      checklistCustom: burst.checklistCustom
    };
  }
  function checklistHtml(ck, u, draft) {
    if (!ck) {
      var fb = u.fallbackLocation;
      return '<div class="cl-loc">No eBird checklist matched</div>' +
        '<div class="cl-sub">Today\'s checklist may not be in the cached eBird export yet. Species will be tagged with the photo date' +
        (u.date ? ' (' + esc(u.date) + ')' : '') + ' and the location label below.</div>' +
        '<label class="field-label" for="umLocInput">Location label for keywords/caption</label>' +
        '<input type="text" id="umLocInput" list="locList" value="' + esc(draft.locLabel || '') + '" placeholder="Location label, e.g. Revelstoke Greenbelt" autocomplete="off">' +
        (fb ? '<div class="cl-warn">Nearest cached eBird location: ' + esc(fb.location) + ' (' + fb.distKm + ' km away; last checklist ' + esc(fb.lastChecklistDate || '') + ')</div>' : '') +
        (!u.gps ? '<div class="cl-sub">No GPS on this burst — matched by capture time only.</div>' : '');
    }
    if (!ck.id) {
      return '<div class="cl-loc">Manual location label</div>' +
        '<label class="field-label" for="umLocInput">Location label for keywords/caption</label>' +
        '<input type="text" id="umLocInput" list="locList" value="' + esc(draft.locLabel != null ? draft.locLabel : (ck.location || '')) + '" placeholder="Location label" autocomplete="off">' +
        '<div class="cl-sub" style="margin-top:6px">No eBird checklist ID — date ' + esc(ck.date || u.date || '') + ' taken from the photo.</div>';
    }
    var sub = [];
    if (ck.date) sub.push(esc(ck.date) + (ck.time ? ' · ' + esc(ck.time) : ''));
    if (ck.protocol) sub.push(esc(ck.protocol));
    if (ck.durationMin) sub.push(esc(String(ck.durationMin)) + ' min');
    if (ck.id) sub.push('eBird ' + esc(ck.id));
    var m = u.match || {};
    var bits = [];
    if (m.timeDiffMin != null) bits.push('time gap ' + Math.round(m.timeDiffMin) + ' min');
    if (m.distKm != null) bits.push(m.distKm + ' km away');
    if (m.assumption && m.assumption !== 'camera clock') bits.push(m.assumption);
    var html = '<div class="cl-loc">' + esc(ck.location || 'Checklist') + '</div>' +
      '<div class="cl-sub">' + sub.filter(Boolean).join(' · ') + '</div>';
    if (Array.isArray(ck.locationTags) && ck.locationTags.length) {
      html += '<div class="cl-sub">Auto location tags: ' + esc(ck.locationTags.join(' · ')) + '</div>';
    }
    if (bits.length) html += '<div class="cl-sub">Match: ' + esc(bits.join(' · ')) + '</div>';
    if (draft.checklistCustom) html += '<div class="cl-warn">Using a checklist you chose manually (saved on confirm).</div>';
    if (m.clockAssumed) html += '<div class="cl-warn">Camera clock time zone was inferred — check the date/time above.</div>';
    if (m.relaxed) html += '<div class="cl-warn">Loose match: no strong checklist fit; double-check this one.</div>';
    if (!u.gps) html += '<div class="cl-sub">No GPS on this burst — matched by capture time only.</div>';
    return html;
  }
  function renderUnitModal() {
    var u = maps.units.get(state.selectedUnit);
    if (!u) return;
    var pids = u.photoIds || [];
    if (state.unitIdx >= pids.length) state.unitIdx = 0;
    if (state.unitScope === 'photo' && !state.photoDraft) loadPhotoDraft();
    var d = state.unitScope === 'photo' ? state.photoDraft : state.draft;
    if (!d) return;
    var burst = state.draft;
    var p = maps.photos.get(pids[state.unitIdx]);
    var pid = p ? p.id : null;
    $('umTitle').textContent = 'Burst · ' + fmtDateTime(u.start) + ' · ' + pids.length + (pids.length === 1 ? ' photo' : ' photos');
    $('umSub').textContent = u.hint ? 'Filename hint: ' + u.hint : '';
    var q = u.matchQuality || 'none';
    $('umQuality').className = 'pill q-' + q;
    $('umQuality').textContent = qualityLabel(q) + (u.checklist ? ' · ' + u.checklist.id : '');
    $('umPreview').src = p ? '/api/preview/' + p.id : '';
    $('umPrevPhoto').hidden = pids.length <= 1;
    $('umNextPhoto').hidden = pids.length <= 1;
    $('umStrip').innerHTML = pids.length > 1 ? pids.map(function (id, i) {
      var pr = review.photos[id] || {};
      var badge = '';
      var markLabel = '';
      if (pr.nonBird) {
        badge = '<span class="strip-badge is-nonbird">∅</span>';
        markLabel = ' · Not a bird';
      } else if (pr.species) {
        badge = '<span class="strip-badge">' + esc((pr.species || '?').charAt(0).toUpperCase()) + '</span>';
        markLabel = ' · ' + pr.species;
      }
      var title = 'Photo ' + (i + 1) + markLabel;
      var mp = maps.photos.get(id);
      var tagMark = '';
      if (mp && mp.tagged) {
        tagMark = '<span class="strip-tag' + (mp.taggedStale ? ' is-stale' : '') + '" title="' +
          esc(mp.taggedStale ? 'Tagged copy needs update' : 'Tagged copy written') + '">✓</span>';
        title += mp.taggedStale ? ' · Tagged (needs update)' : ' · Tagged';
      }
      var checked = state.stripSel.indexOf(i) !== -1;
      return '<div class="strip-item' + (checked ? ' is-selected' : '') + '">' +
        '<button type="button" data-strip="' + i + '" class="' + (i === state.unitIdx ? 'is-active' : '') +
        '" title="' + esc(title) + '"><img loading="lazy" src="/api/thumb/' + id + '" alt="">' + badge + tagMark + '</button>' +
        '<label class="strip-check" title="Select photo for batch actions"><input type="checkbox" data-strip-select="' + i + '"' + (checked ? ' checked' : '') + '></label>' +
        '</div>';
    }).join('') : '';
    $('umStripHint').hidden = pids.length <= 1;
    renderStripActions();
    if (p) {
      var rp = resolvedPhoto(p);
      var meta = [];
      meta.push(esc(p.name));
      if (p.width) meta.push(p.width + '×' + p.height);
      meta.push('Time: ' + esc(fmtDateTime(p.date)) + ' (' + esc(p.timeSource || 'unknown source') + ')');
      meta.push(p.gps ? 'GPS ' + Number(p.gps[0]).toFixed(4) + ', ' + Number(p.gps[1]).toFixed(4) : 'No GPS');
      if (rp.techScore != null) meta.push('Technical score ' + rp.techScore);
      if (pids.length > 1) meta.push('Photo ' + (state.unitIdx + 1) + ' of ' + pids.length);
      if (rp.noBird) meta.push('Marked: not a bird');
      else if (rp.override) meta.push('Override: ' + rp.species);
      if (rp.tagged) meta.push(rp.taggedStale ? 'Tagged copy needs update' : 'Tagged copy written');
      else if (photoNeedsTag(rp)) meta.push('Not written to output yet');
      $('umMeta').innerHTML = meta.join(' · ');
    } else {
      $('umMeta').textContent = '';
    }
    // editing scope controls
    var selIdx = selectedStripIndexes();
    var selCount = selIdx.length;
    $('umScopeBurst').classList.toggle('is-active', state.unitScope !== 'photo');
    $('umScopePhoto').classList.toggle('is-active', state.unitScope === 'photo');
    $('umScopePhoto').textContent = selCount > 1 ? 'Selection (' + selCount + ')' : 'Selection';
    $('umSpeciesHeading').textContent = state.unitScope === 'photo'
      ? (selCount > 1 ? 'Species — selection (' + selCount + ' photos)' : 'Species — selection (' + (p ? p.name : 'photo') + ')')
      : 'Species — whole burst (' + pids.length + (pids.length === 1 ? ' photo' : ' photos') + ')';
    $('umNonBirdWrap').hidden = state.unitScope !== 'photo';
    syncPhotoNonBirdUI();
    $('umResetPhoto').hidden = !(state.unitScope === 'photo' && d.overrideExists);
    $('umResetPhoto').textContent = selCount > 1 ? 'Reset selected to burst species' : 'Reset to burst species';
    var allNB = unitAllNonBird(u);
    $('umMarkAllNonBird').hidden = state.unitScope === 'photo';
    $('umMarkAllNonBird').textContent = allNB ? 'Restore burst to birds' : 'Mark burst not a bird';
    $('umChecklist').innerHTML = checklistHtml(burst.checklist, u, burst);
    // alternatives
    var alts = [];
    if (u.checklist) {
      alts.push({ id: u.checklist.id, label: u.checklist.location + ' · ' + u.checklist.date + ' ' + (u.checklist.time || '') + ' (matched)' });
    }
    (u.alternatives || []).forEach(function (a) {
      alts.push({
        id: a.id,
        label: a.location + ' · ' + a.date + ' ' + (a.time || '') + ' · ' + (a.distKm != null ? a.distKm + ' km' : 'no GPS') + ' · gap ' + Math.round(a.timeDiffMin) + ' min',
        raw: a
      });
    });
    if (alts.length > 1) {
      var curId = burst.checklist ? burst.checklist.id : '';
      $('umAlts').innerHTML = '<div class="field-label" style="margin:0 0 2px">Checklist match — choose another if this is wrong</div>' +
        alts.map(function (a) {
          return '<label><input type="radio" name="umAlt" value="' + esc(a.id) + '"' +
            (a.id === curId ? ' checked' : '') + '><span>' + esc(a.label) + '</span></label>';
        }).join('');
    } else {
      $('umAlts').innerHTML = '';
    }
    // candidates (filterable; species field also accepts fuzzy variants)
    $('umCandFilter').value = state.candFilter || '';
    renderUmCands();
    renderSpeciesSuggest('');
    renderExtras();
    renderExtraSuggest('');
    renderPhotoTags();
    $('umTagInput').value = '';
    renderTagSuggest('');
    $('umSpecies').value = d.species || '';
    $('umSpecies').placeholder = (state.unitScope === 'photo' && d.speciesMixed)
      ? 'Mixed species — choose one to apply to all selected'
      : 'Type a species — partial names and spelling variants work…';
    $('umConfidence').value = d.confidence || 'high';
    $('umNotes').value = d.notes || '';
    $('umNotes').placeholder = (state.unitScope === 'photo' && d.notesMixed)
      ? 'Mixed notes — typing replaces notes for all selected'
      : 'Age/sex, behaviour, uncertainty…';
    $('umConfirmNext').textContent = state.unitScope === 'photo'
      ? (selCount > 1 ? 'Save selection (' + selCount + ')' : 'Save for this photo →')
      : ((unitAllNonBird(u) || (unitAllAssigned(u) && !resolvedUnit(u).confirmed)) ? 'Next burst →' : 'Confirm & next');
    updateUmSci();
    $('umPendingNote').textContent = state.unitScope === 'photo' ? selectionNoteText(d, burst, selCount) : '';
  }
  function selectionNoteText(d, burst, selCount) {
    if (!d) return '';
    var parts = [];
    if (selCount > 1) parts.push('Selection: ' + selCount + ' photos — species/notes/Not-a-bird apply to all selected when saved.');
    else parts.push(burst && burst.species
      ? 'Burst species: ' + burst.species + ' (a saved override applies to this photo only).'
      : 'No whole-burst species yet — choose one for this photo or switch to Whole burst.');
    if (d.noBirdMixed) parts.push('Some selected photos are marked not a bird.');
    if (d.noBird && ((d.notes || '').trim() || (d.tags || []).length)) parts.push('Marked not a bird — skipped in Shortlist; will be exported as Non-bird with your notes/tags when saved.');
    else if (d.noBird) parts.push('Marked not a bird — skipped in Shortlist. Add notes or photo tags to export a tagged copy.');
    if (d.notesMixed && !d.noBird) parts.push('Selected photos have different notes — typing replaces them for all selected.');
    if (d.extrasDirty) parts.push('Additional species tags changed — saved when you save this selection.');
    if (d.tagsDirty) parts.push('Photo tags changed — saved when you save this selection.');
    return parts.join(' ');
  }
  function updateSelectionNote() {
    if (state.unitScope !== 'photo' || !state.photoDraft) return;
    $('umPendingNote').textContent = selectionNoteText(state.photoDraft, state.draft || {}, selectedStripIndexes().length);
  }
  function syncPhotoNonBirdUI() {
    var cb = $('umNonBird');
    if (state.unitScope === 'photo' && state.photoDraft) {
      cb.checked = !!state.photoDraft.noBird && !state.photoDraft.noBirdMixed;
      cb.indeterminate = !!state.photoDraft.noBirdMixed;
    } else {
      cb.checked = false;
      cb.indeterminate = false;
    }
  }
  function updateUmSci() {
    var d = activeDraft();
    if (!d) return;
    $('umSci').textContent = d.noBird ? '' : (d.species ? (d.sci ? 'Scientific: ' + d.sci : 'Scientific name not matched (free text)') : '');
  }
  function renderExtras() {
    var d = activeDraft();
    if (!d) return;
    var ex = d.extras || [];
    $('umExtras').innerHTML = ex.length ? ex.map(function (e, i) {
      return '<span class="extra-chip">' + esc(e.common) +
        '<button type="button" data-extra-remove="' + i + '" aria-label="Remove extra tag ' + esc(e.common) + '">×</button></span>';
    }).join('') : '<span class="note">None — only the primary species above is tagged.</span>';
  }
  function renderExtraSuggest(q) {
    var box = $('umExtraSuggest');
    if (!box) return;
    var raw = String(q || '').trim();
    if (raw.length < 2) { box.hidden = true; box.innerHTML = ''; return; }
    var matches = fuzzySpecies(raw, 5);
    if (!matches.length) { box.hidden = true; box.innerHTML = ''; return; }
    box.hidden = false;
    box.innerHTML = '<span class="note">Matching eBird species:</span>' + matches.map(function (m) {
      return '<button type="button" class="cand" data-extra-pick="' + esc(m.name) + '">' + esc(m.name) + '</button>';
    }).join('');
  }
  function addExtraTag(name) {
    var d = activeDraft();
    if (!d) return;
    var raw = String(name || '').trim();
    if (!raw) return;
    var canon = resolveSpeciesName(raw);
    var primary = d.noBird ? '' : String(d.species || '').trim();
    if (primary && canon.toLowerCase() === primary.toLowerCase()) {
      toast('Already the primary species');
      return;
    }
    d.extras = d.extras || [];
    if (d.extras.some(function (e) { return e.common.toLowerCase() === canon.toLowerCase(); })) {
      toast('Already in additional species tags');
      return;
    }
    d.extras.push({ common: canon, sci: lookupSci(canon) || '' });
    if ('extrasDirty' in d) d.extrasDirty = true;
    $('umExtraInput').value = '';
    $('umExtraSuggest').hidden = true;
    $('umExtraSuggest').innerHTML = '';
    renderExtras();
    if (state.unitScope === 'photo') updateSelectionNote();
    else $('umPendingNote').textContent = 'Extra species tags will be saved for the whole burst when you confirm.';
    toast('Added extra tag: ' + canon);
  }
  function removeExtraTag(i) {
    var d = activeDraft();
    if (!d) return;
    var removed = (d.extras || []).splice(i, 1)[0];
    if ('extrasDirty' in d) d.extrasDirty = true;
    renderExtras();
    if (state.unitScope === 'photo') updateSelectionNote();
    if (removed) toast('Removed extra tag: ' + removed.common);
  }
  function renderPhotoTags() {
    var d = activeDraft();
    if (!d) return;
    var tags = d.tags || [];
    $('umTags').innerHTML = tags.length ? tags.map(function (t, i) {
      return '<span class="photo-tag-chip"><span>#' + esc(t) + '</span>' +
        '<button type="button" data-tag-remove="' + i + '" aria-label="Remove tag ' + esc(t) + '">×</button></span>';
    }).join('') : '<span class="note">None — add free-form keywords like river, ice, mountain, snow.</span>';
  }
  function renderTagSuggest(q) {
    var box = $('umTagSuggest');
    if (!box) return;
    var d = activeDraft();
    var current = tagListFrom(d ? d.tags : []);
    var raw = normTag(q || '');
    var all = allTagSuggestions().filter(function (t) { return current.indexOf(t) === -1; });
    var matches = all.filter(function (t) { return !raw || t.indexOf(raw) !== -1; });
    matches.sort(function (a, b) {
      var ap = raw && a.indexOf(raw) === 0 ? 0 : 1, bp = raw && b.indexOf(raw) === 0 ? 0 : 1;
      if (ap !== bp) return ap - bp;
      return all.indexOf(a) - all.indexOf(b);
    });
    matches = matches.slice(0, 8);
    if (!matches.length) { box.hidden = true; box.innerHTML = ''; return; }
    box.hidden = false;
    box.innerHTML = '<span class="note">' + (raw ? 'Matching tags:' : 'Previous tags:') + '</span>' + matches.map(function (t) {
      return '<button type="button" class="cand" data-tag-pick="' + esc(t) + '">#' + esc(t) + '</button>';
    }).join('');
  }
  function addPhotoTags(raw) {
    var d = activeDraft();
    if (!d) return;
    var incoming = parseTagInput(raw);
    if (!incoming.length) return;
    d.tags = tagListFrom(d.tags);
    var added = [], dup = 0;
    incoming.forEach(function (t) {
      if (t.length > 60) { toast('Tag too long (60 characters max)'); return; }
      if (d.tags.indexOf(t) !== -1) { dup++; return; }
      if (d.tags.length >= 30) { toast('Up to 30 photo tags per photo or burst'); return; }
      d.tags.push(t);
      added.push(t);
    });
    $('umTagInput').value = '';
    if (!added.length) {
      if (dup) toast('Already tagged: ' + incoming.join(', '));
      renderTagSuggest('');
      return;
    }
    if (state.unitScope === 'photo') d.tagsDirty = true;
    renderPhotoTags();
    renderTagSuggest('');
    if (state.unitScope === 'photo') updateSelectionNote();
    else $('umPendingNote').textContent = 'Photo tags will be saved for the whole burst when you confirm.';
    toast('Added tag' + (added.length === 1 ? '' : 's') + ': ' + added.join(', '));
  }
  function removePhotoTag(i) {
    var d = activeDraft();
    if (!d) return;
    var removed = (d.tags || []).splice(i, 1)[0];
    if (state.unitScope === 'photo') d.tagsDirty = true;
    renderPhotoTags();
    renderTagSuggest($('umTagInput').value || '');
    if (state.unitScope === 'photo') updateSelectionNote();
    if (removed) toast('Removed tag: ' + removed);
  }
  function renderUmCands() {
    var u = maps.units.get(state.selectedUnit);
    var d = activeDraft();
    if (!u || !d) return;
    var all = u.candidates || [];
    var filterInput = $('umCandFilter');
    filterInput.hidden = all.length <= 8;
    filterInput.placeholder = 'Filter ' + all.length + ' candidates by name…';
    if (!all.length) {
      $('umCands').innerHTML = '<span class="note">No checklist candidates — type the species name below.</span>';
      return;
    }
    var q = (state.candFilter || '').trim().toLowerCase();
    var shown = [];
    all.forEach(function (c, i) {
      if (!q || c.common.toLowerCase().indexOf(q) !== -1) shown.push({ c: c, i: i });
    });
    if (q && !shown.length) {
      var fz = fuzzySpecies(q, 3);
      $('umCands').innerHTML = '<span class="note">No candidate matches “' + esc(state.candFilter) + '”.' +
        (fz.length ? ' Try: ' + fz.map(function (m) {
          return '<button type="button" class="cand" data-cand-name="' + esc(m.name) + '">' + esc(m.name) + '</button>';
        }).join(' ') : '') + '</span>';
      return;
    }
    var selSpecies = d.noBird ? '' : resolveSpeciesName(d.species || '');
    var selLower = (selSpecies || '').toLowerCase();
    $('umCands').innerHTML = shown.map(function (x) {
      var c = x.c;
      var sel = selLower && c.common.toLowerCase() === selLower;
      var cnt = c.count != null && c.count !== '' ? '<small>×' + esc(c.count) + '</small>' : '';
      return '<button type="button" class="cand' + (sel ? ' is-selected' : '') + (c.hint ? ' is-hint' : '') +
        '" data-cand="' + x.i + '">' + (c.hint ? '<span class="star-mark">✦</span>' : '') + esc(c.common) + cnt + '</button>';
    }).join('');
  }
  function renderSpeciesSuggest(q) {
    var box = $('umSpeciesSuggest');
    if (!box) return;
    var raw = String(q || '').trim();
    if (raw.length < 2) { box.hidden = true; box.innerHTML = ''; return; }
    var matches = fuzzySpecies(raw, 5);
    if (!matches.length) { box.hidden = true; box.innerHTML = ''; return; }
    box.hidden = false;
    box.innerHTML = '<span class="note">Matching eBird species:</span>' + matches.map(function (m) {
      return '<button type="button" class="cand" data-species-pick="' + esc(m.name) + '">' + esc(m.name) + '</button>';
    }).join('');
  }
  function applySpeciesToActive(name) {
    var d = activeDraft();
    if (!d) return;
    var canon = resolveSpeciesName(name);
    d.species = canon;
    d.sci = lookupSci(canon) || '';
    d.noBird = false;
    if ('noBirdMixed' in d) d.noBirdMixed = false;
    if ('speciesMixed' in d) d.speciesMixed = false;
    if ('speciesTouched' in d) d.speciesTouched = true;
    if (state.unitScope === 'photo') {
      $('umNonBird').checked = false;
      $('umNonBird').indeterminate = false;
    }
    var u = maps.units.get(state.selectedUnit);
    if (u && u.suggested && u.suggested.common === canon && u.suggested.confidence) d.confidence = u.suggested.confidence;
    else if (!d.confidence) d.confidence = 'medium';
    $('umSpecies').value = canon;
    $('umConfidence').value = d.confidence;
    $('umSpeciesSuggest').hidden = true;
    $('umSpeciesSuggest').innerHTML = '';
    renderUmCands();
    updateUmSci();
    if (canon !== name) toast('Matched eBird name: ' + canon);
    if (state.unitScope === 'photo') updateSelectionNote(); else $('umPendingNote').textContent = '';
  }
  function updateCandSelection() {
    var d = activeDraft();
    if (!d) return;
    var btns = $('umCands').querySelectorAll('.cand');
    var target = d.noBird ? '' : (d.species || '');
    var resolved = target ? resolveSpeciesName(target).toLowerCase() : '';
    var targetLower = target.toLowerCase();
    Array.prototype.forEach.call(btns, function (b) {
      var name = b.getAttribute('data-cand-name') || b.textContent.replace(/^✦/, '').replace(/×.*$/, '').trim();
      b.classList.toggle('is-selected', !!target && (name.toLowerCase() === targetLower || name.toLowerCase() === resolved));
    });
  }
  function selectCandidate(idx) {
    var u = maps.units.get(state.selectedUnit);
    if (!u) return;
    var c = (u.candidates || [])[idx];
    if (!c) return;
    var d = activeDraft();
    if (!d) return;
    d.species = c.common;
    d.sci = c.sci || lookupSci(c.common);
    d.noBird = false;
    if ('noBirdMixed' in d) d.noBirdMixed = false;
    if ('speciesMixed' in d) d.speciesMixed = false;
    if ('speciesTouched' in d) d.speciesTouched = true;
    if (u.suggested && u.suggested.common === c.common && u.suggested.confidence) {
      d.confidence = u.suggested.confidence;
    } else {
      d.confidence = (u.checklist && u.checklist.speciesCount === 1) ? 'high' : 'medium';
    }
    $('umSpecies').value = d.species;
    $('umConfidence').value = d.confidence;
    if (state.unitScope === 'photo') {
      $('umNonBird').checked = false;
      $('umNonBird').indeterminate = false;
    }
    $('umSpeciesSuggest').hidden = true;
    $('umSpeciesSuggest').innerHTML = '';
    if (state.unitScope === 'photo') updateSelectionNote(); else $('umPendingNote').textContent = '';
    updateCandSelection();
    updateUmSci();
  }
  function advanceToNextUnit(u) {
    var list = state.identifyAll;
    var idx = -1;
    for (var i = 0; i < list.length; i++) { if (list[i].unit.id === u.id) { idx = i; break; } }
    var next = null;
    for (var j = idx + 1; j < list.length; j++) {
      if (!resolvedUnit(list[j].unit).confirmed && !unitAllAssigned(list[j].unit)) { next = list[j].unit; break; }
    }
    if (!next) {
      for (var k = 0; k < idx; k++) {
        if (!resolvedUnit(list[k].unit).confirmed && !unitAllAssigned(list[k].unit)) { next = list[k].unit; break; }
      }
    }
    if (next) openUnit(next.id);
    else { closeUnit(); toast('No more bursts needing a decision in this view'); }
  }
  function confirmUnitAndNext() {
    if (state.unitScope === 'photo') { savePhotoOverride(); return; }
    var u = maps.units.get(state.selectedUnit);
    if (!u) return;
    if (unitAllNonBird(u) || (unitAllAssigned(u) && !resolvedUnit(u).confirmed)) {
      var dd = state.draft || {};
      var oldTags = tagListFrom((review.units[u.id] || {}).tags);
      var newTags = tagListFrom(dd.tags);
      if (newTags.join('\n') !== oldTags.join('\n')) {
        var ru0 = Object.assign({}, review.units[u.id] || {});
        if (newTags.length) ru0.tags = newTags; else delete ru0.tags;
        review.units[u.id] = ru0;
        setSave('Saving…');
        postReview({ unitId: u.id, patch: { tags: newTags } }).then(function () {
          setSave('Saved locally', 'is-ok');
        }).catch(function (e) {
          if (e.status) { setSave('Save failed', 'is-err'); toast('Save failed: ' + e.message); }
          else { setSave('Queued — server offline', 'is-err'); toast('Server offline — change queued; start it and click Retry / reload.'); }
        });
        renderIdentify();
        renderRank();
      }
      advanceToNextUnit(u);
      return;
    }
    var d = state.draft;
    var rawSp = (d.species || '').trim();
    if (!rawSp) {
      toast('Choose a candidate or type a species first');
      $('umSpecies').focus();
      return;
    }
    var sp = resolveSpeciesName(rawSp);
    var sci = lookupSci(sp) || (sp === rawSp ? (d.sci || '') : '');
    if (sp !== rawSp) {
      d.species = sp;
      d.sci = sci;
      $('umSpecies').value = sp;
    }
    var patch = {
      species: sp, sci: sci, confidence: d.confidence || 'medium',
      notes: d.notes || '', confirmed: true,
      extraSpecies: (d.extras || []).map(function (e) { return { common: e.common, sci: e.sci || lookupSci(e.common) || '' }; }),
      tags: tagListFrom(d.tags)
    };
    var ckOut = d.checklist ? Object.assign({}, d.checklist) : null;
    if ((!ckOut || !ckOut.id) && d.locLabel != null && d.locLabel.trim()) {
      ckOut = ckOut || {
        id: '', date: u.date || '', time: u.time || '',
        lat: u.gps ? u.gps[0] : null, lon: u.gps ? u.gps[1] : null
      };
      ckOut.location = d.locLabel.trim();
    }
    if (ckOut && (ckOut.id || ckOut.location)) {
      patch.checklist = {
        id: ckOut.id || '', location: ckOut.location || '', date: ckOut.date || u.date || '',
        time: ckOut.time || '', lat: ckOut.lat != null ? ckOut.lat : null,
        lon: ckOut.lon != null ? ckOut.lon : null, protocol: ckOut.protocol || '',
        locationId: ckOut.locationId || '', state: ckOut.state || '', county: ckOut.county || '',
        locationTags: Array.isArray(ckOut.locationTags) ? ckOut.locationTags : []
      };
    }
    var ru = Object.assign({}, review.units[u.id] || {});
    ru.species = sp; ru.sci = sci; ru.confidence = patch.confidence; ru.notes = patch.notes; ru.confirmed = true;
    if (patch.extraSpecies && patch.extraSpecies.length) ru.extraSpecies = patch.extraSpecies; else delete ru.extraSpecies;
    if (patch.tags && patch.tags.length) ru.tags = patch.tags; else delete ru.tags;
    if (patch.checklist) { ru.checklist = patch.checklist; ru.checklistId = patch.checklist.id || ''; }
    review.units[u.id] = ru;
    setSave('Saving…');
    postReview({ unitId: u.id, patch: patch }).then(function () {
      setSave('Saved locally', 'is-ok');
    }).catch(function (e) {
      if (e.status) {
        setSave('Save failed', 'is-err');
        toast('Save failed: ' + e.message);
      } else {
        setSave('Queued — server offline', 'is-err');
        toast('Server offline — change queued; start it and click Retry / reload.');
      }
    });
    renderStats();
    renderIdentify();
    renderRank();
    advanceToNextUnit(u);
  }
  function savePhotoOverride() {
    var u = maps.units.get(state.selectedUnit);
    if (!u) return;
    var idxs = selectedStripIndexes();
    if (!idxs.length) { toast('Tick one or more photos first'); return; }
    var pids = idxs.map(function (i) { return u.photoIds[i]; });
    var pd = state.photoDraft;
    if (!pd) { loadPhotoDraft(); pd = state.photoDraft; }
    if (!pd) return;
    var burst = state.draft || {};
    var unitExtras = extraListFrom((review.units[u.id] || {}).extraSpecies);
    var unitExtraKeys = {};
    unitExtras.forEach(function (e) { unitExtraKeys[e.common.toLowerCase()] = true; });
    var unitTags = tagListFrom((review.units[u.id] || {}).tags);
    var unitTagKeys = {};
    unitTags.forEach(function (t) { unitTagKeys[t] = true; });

    function tagsForPhoto(pid) {
      var pr = review.photos[pid] || {};
      var existing = mergeTagLists(unitTags, pr.tags);
      var baseline = pd.tagBaseline || [];
      var desired = tagListFrom(pd.tags);
      var baseKeys = {}, desiredKeys = {}, seen = {};
      baseline.forEach(function (t) { baseKeys[t] = true; });
      desired.forEach(function (t) { desiredKeys[t] = true; });
      var result = [];
      existing.forEach(function (t) {
        if (baseKeys[t] && !desiredKeys[t]) return;
        if (!seen[t]) { seen[t] = true; result.push(t); }
      });
      desired.forEach(function (t) {
        if (!seen[t]) { seen[t] = true; result.push(t); }
      });
      return result.filter(function (t) { return !unitTagKeys[t]; });
    }

    function extrasForPhoto(pid) {
      var pr = review.photos[pid] || {};
      var existing = mergeExtras(unitExtras, pr.extraSpecies);
      var baseline = pd.extraBaseline || [];
      var desired = pd.extras || [];
      var baseKeys = {}, desiredKeys = {}, seen = {};
      baseline.forEach(function (e) { baseKeys[e.common.toLowerCase()] = true; });
      desired.forEach(function (e) { desiredKeys[e.common.toLowerCase()] = true; });
      var result = [];
      existing.forEach(function (e) {
        var k = e.common.toLowerCase();
        if (baseKeys[k] && !desiredKeys[k]) return;
        if (!seen[k]) { seen[k] = true; result.push(e); }
      });
      desired.forEach(function (e) {
        var k = e.common.toLowerCase();
        if (!seen[k]) { seen[k] = true; result.push({ common: e.common, sci: e.sci || lookupSci(e.common) || '' }); }
      });
      return result.filter(function (e) { return !unitExtraKeys[e.common.toLowerCase()]; });
    }
    function extrasPatchFor(pid, primaryLower) {
      var list = extrasForPhoto(pid);
      if (primaryLower) list = list.filter(function (e) { return e.common.toLowerCase() !== primaryLower; });
      return list;
    }

    var mixedPrimary = pd.speciesMixed || pd.noBirdMixed || (!pd.noBird && !String(pd.species || '').trim());
    var onlySecondary = (pd.extrasDirty || pd.tagsDirty || pd.notesDirty) && !pd.speciesTouched && !pd.noBirdTouched && mixedPrimary;
    var patches = [];
    var label;
    if (onlySecondary) {
      pids.forEach(function (pid) {
        var pr = review.photos[pid] || {};
        var patch = {};
        if (pd.notesDirty) patch.notes = pd.notes || '';
        if (pd.extrasDirty) {
          var primaryLower = '';
          if (!pr.nonBird) primaryLower = ((pr.species || burst.species || '') + '').toLowerCase();
          patch.extraSpecies = extrasPatchFor(pid, primaryLower);
        }
        if (pd.tagsDirty) patch.tags = tagsForPhoto(pid);
        if (Object.keys(patch).length) patches.push({ photoId: pid, patch: patch });
      });
      if (!patches.length) { toast('Nothing to save'); return; }
      var changedParts = [];
      if (pd.extrasDirty) changedParts.push('extra species tags');
      if (pd.tagsDirty) changedParts.push('photo tags');
      if (pd.notesDirty) changedParts.push('notes');
      label = 'Saved ' + changedParts.join(' + ') + (pids.length > 1 ? ' for ' + pids.length + ' photos' : '');
    } else if (pd.noBird) {
      pids.forEach(function (pid) {
        var pr = review.photos[pid] || {};
        var patch = { nonBird: true, species: '', sci: '', confidence: '' };
        if (pd.notesDirty) patch.notes = pd.notes || '';
        if (pd.extrasDirty) {
          var primaryLower = ((pr.species || burst.species || '') + '').toLowerCase();
          patch.extraSpecies = extrasPatchFor(pid, primaryLower);
        }
        if (pd.tagsDirty) patch.tags = tagsForPhoto(pid);
        patches.push({ photoId: pid, patch: patch });
      });
      label = (pd.notes || '').trim() ? 'Marked not a bird — will export with notes' : 'Marked not a bird (skipped)';
    } else {
      var rawSp = (pd.species || '').trim();
      if (!rawSp) { toast('Pick a species or tick Not a bird'); $('umSpecies').focus(); return; }
      var sp = resolveSpeciesName(rawSp);
      var burstSp = (burst.species || '').trim();
      var sameAsBurst = !!(burstSp && sp.toLowerCase() === burstSp.toLowerCase());
      pids.forEach(function (pid) {
        var patch;
        if (sameAsBurst) patch = { nonBird: false, species: '', sci: '', confidence: '' };
        else patch = { nonBird: false, species: sp, sci: lookupSci(sp) || pd.sci || '', confidence: pd.confidence || 'medium' };
        if (pd.notesDirty) patch.notes = pd.notes || '';
        else if (sameAsBurst) patch.notes = '';
        if (pd.extrasDirty) patch.extraSpecies = extrasPatchFor(pid, sp.toLowerCase());
        if (pd.tagsDirty) patch.tags = tagsForPhoto(pid);
        patches.push({ photoId: pid, patch: patch });
      });
      label = sameAsBurst
        ? (pids.length > 1 ? 'Cleared override for ' + pids.length + ' photos' : 'Uses burst species')
        : ('Saved ' + sp + (pids.length > 1 ? ' for ' + pids.length + ' photos' : ''));
    }
    patches.forEach(function (it) { applyLocalPhotoPatch(it.photoId, it.patch); });
    setSave('Saving…');
    postReview({ photos: patches }).then(function () {
      setSave('Saved locally', 'is-ok');
    }).catch(function (e) {
      if (e.status) { setSave('Save failed', 'is-err'); toast('Save failed: ' + e.message); }
      else { setSave('Queued — server offline', 'is-err'); toast('Server offline — changes queued; start it and click Retry / reload.'); }
    });
    renderStats();
    renderIdentify();
    renderRank();
    renderShortlist();
    if (onlySecondary) {
      loadPhotoDraft();
      renderUnitModal();
      toast(label);
      return;
    }
    if (pids.length > 1) {
      state.stripSel = [];
      state.unitScope = 'burst';
      state.photoDraft = null;
      if (unitAllAssigned(u)) {
        advanceToNextUnit(u);
        if (state.selectedUnit) toast(label);
      } else {
        renderUnitModal();
        toast(label);
      }
    } else {
      state.stripSel = [];
      if (state.unitIdx < (u.photoIds || []).length - 1) {
        state.unitIdx++;
        state.stripSel = [state.unitIdx];
        state.unitScope = 'photo';
        loadPhotoDraft();
        renderUnitModal();
        toast(label + ' — photo ' + (state.unitIdx + 1) + ' of ' + u.photoIds.length);
      } else {
        state.unitScope = 'burst';
        state.photoDraft = null;
        advanceToNextUnit(u);
        if (state.selectedUnit) toast(label + ' — next burst');
      }
    }
  }
  function resetPhotoOverride() {
    var u = maps.units.get(state.selectedUnit);
    var idxs = selectedStripIndexes();
    if (!u || !idxs.length) return;
    var pids = idxs.map(function (i) { return u.photoIds[i]; });
    var patches = pids.map(function (pid) {
      return { photoId: pid, patch: { nonBird: false, species: '', sci: '', confidence: '', notes: '' } };
    });
    patches.forEach(function (it) { applyLocalPhotoPatch(it.photoId, it.patch); });
    setSave('Saving…');
    postReview({ photos: patches }).then(function () {
      setSave('Saved locally', 'is-ok');
    }).catch(function (e) {
      if (e.status) { setSave('Save failed', 'is-err'); toast('Save failed: ' + e.message); }
      else { setSave('Queued — server offline', 'is-err'); }
    });
    renderStats();
    renderIdentify();
    renderRank();
    renderShortlist();
    state.stripSel = [];
    state.unitScope = 'burst';
    state.photoDraft = null;
    renderUnitModal();
    toast('Reset to burst species');
  }
  function selectedStripIndexes() {
    var u = maps.units.get(state.selectedUnit);
    var pids = u ? (u.photoIds || []) : [];
    return state.stripSel.filter(function (i) { return i >= 0 && i < pids.length; });
  }
  function renderStripActions() {
    var u = maps.units.get(state.selectedUnit);
    var pids = u ? (u.photoIds || []) : [];
    var sel = selectedStripIndexes();
    $('umStripActions').hidden = pids.length <= 1 || sel.length === 0;
    $('umStripCount').textContent = sel.length + ' selected';
    var items = $('umStrip').querySelectorAll('.strip-item');
    Array.prototype.forEach.call(items, function (el, i) {
      el.classList.toggle('is-selected', state.stripSel.indexOf(i) !== -1);
    });
  }
  function applyLocalPhotoPatch(pid, patch) {
    var cur = Object.assign({}, review.photos[pid] || {});
    Object.keys(patch).forEach(function (k) { cur[k] = patch[k]; });
    if (patch.nonBird === true) {
      ['species', 'sci', 'confidence'].forEach(function (k) { delete cur[k]; });
    }
    if ('notes' in patch) {
      if (String(patch.notes || '').trim()) cur.notes = patch.notes;
      else delete cur.notes;
    }
    if (cur.nonBird === false) delete cur.nonBird;
    ['species', 'sci', 'confidence'].forEach(function (k) { if (!cur[k]) delete cur[k]; });
    if (cur.rating === 0) delete cur.rating;
    if (cur.decision === '') delete cur.decision;
    if ('extraSpecies' in cur && (!Array.isArray(cur.extraSpecies) || !cur.extraSpecies.length)) delete cur.extraSpecies;
    if ('tags' in cur && (!Array.isArray(cur.tags) || !cur.tags.length)) delete cur.tags;
    var keep = Object.keys(cur).some(function (k) {
      return k !== 'updatedAt' && cur[k] !== '' && cur[k] !== null && cur[k] !== undefined;
    });
    if (keep) review.photos[pid] = cur;
    else delete review.photos[pid];
  }
  function batchPhotoPatch(patches, label) {
    if (!patches.length) return;
    patches.forEach(function (it) { applyLocalPhotoPatch(it.photoId, it.patch); });
    setSave('Saving…');
    postReview({ photos: patches }).then(function () {
      setSave('Saved locally', 'is-ok');
    }).catch(function (e) {
      if (e.status) { setSave('Save failed', 'is-err'); toast('Save failed: ' + e.message); }
      else { setSave('Queued — server offline', 'is-err'); toast('Server offline — changes queued; start it and click Retry / reload.'); }
    });
    state.stripSel = [];
    if (state.unitScope === 'photo') {
      state.unitScope = 'burst';
      state.photoDraft = null;
    }
    renderStats();
    renderIdentify();
    renderRank();
    renderShortlist();
    if (state.selectedUnit && !$('unitModal').hidden) renderUnitModal();
    toast(label);
  }
  function markSelectedNonBird() {
    var u = maps.units.get(state.selectedUnit);
    if (!u) return;
    var sel = selectedStripIndexes();
    if (!sel.length) { toast('Tick thumbnails first'); return; }
    var patches = sel.map(function (i) {
      return { photoId: u.photoIds[i], patch: { nonBird: true, species: '', sci: '', confidence: '' } };
    });
    batchPhotoPatch(patches, 'Marked ' + patches.length + ' photo' + (patches.length === 1 ? '' : 's') + ' not a bird');
    if (unitAllAssigned(u)) advanceToNextUnit(u);
  }
  function restoreSelectedPhotos() {
    var u = maps.units.get(state.selectedUnit);
    if (!u) return;
    var sel = selectedStripIndexes();
    if (!sel.length) { toast('Tick thumbnails first'); return; }
    var patches = sel.map(function (i) {
      return { photoId: u.photoIds[i], patch: { nonBird: false, species: '', sci: '', confidence: '', notes: '' } };
    });
    batchPhotoPatch(patches, 'Restored ' + patches.length + ' photo' + (patches.length === 1 ? '' : 's') + ' to burst species');
  }
  function toggleWholeBurstNonBird() {
    var u = maps.units.get(state.selectedUnit);
    if (!u) return;
    var allNB = unitAllNonBird(u);
    var patches = (u.photoIds || []).map(function (pid) {
      return {
        photoId: pid,
        patch: allNB
          ? { nonBird: false, species: '', sci: '', confidence: '', notes: '' }
          : { nonBird: true, species: '', sci: '', confidence: '' }
      };
    });
    batchPhotoPatch(patches, allNB ? 'Restored burst to birds' : 'Marked burst not a bird (' + patches.length + ' photos)');
    if (!allNB) advanceToNextUnit(u);
  }
  function stepUnit(delta) {
    var list = state.identifyAll;
    if (!list.length || !state.selectedUnit) return;
    var idx = list.findIndex(function (x) { return x.unit.id === state.selectedUnit; });
    if (idx === -1) return;
    var n = (idx + delta + list.length) % list.length;
    openUnit(list[n].unit.id);
  }

  // ---------------------------------------------------------------- rank
  var rankFilters = [
    { id: 'all', label: 'All' },
    { id: 'unrated', label: 'Unrated' },
    { id: 'rated', label: 'Rated' },
    { id: 'picks', label: 'Picks' },
    { id: 'rejects', label: 'Rejects' },
    { id: 'fourplus', label: '4★+' },
    { id: 'unidentified', label: 'No species yet' },
    { id: 'nonbird', label: 'Non-bird' },
    { id: 'tagged', label: 'Tagged' },
    { id: 'notwritten', label: 'Not written' }
  ];
  function rankFilterOk(rp, f) {
    if (f === 'unrated') return !rp.rating;
    if (f === 'rated') return !!rp.rating;
    if (f === 'picks') return rp.decision === 'pick';
    if (f === 'rejects') return rp.decision === 'reject';
    if (f === 'fourplus') return rp.rating >= 4;
    if (f === 'unidentified') return !rp.species && !rp.noBird;
    if (f === 'nonbird') return !!rp.noBird;
    if (f === 'tagged') return !!rp.tagged;
    if (f === 'notwritten') return photoNeedsTag(rp);
    return true;
  }
  function rankHay(rp) {
    var parts = [rp.species, rp.sci, rp.name, rp.date, rp.matchQuality];
    (rp.extras || []).forEach(function (ex) { parts.push(ex.common, ex.sci); });
    (rp.tags || []).forEach(function (t) { parts.push(t); });
    if (rp.checklist) parts.push(rp.checklist.location, rp.checklist.id, rp.checklist.date);
    return parts.join(' ').toLowerCase();
  }
  function rankedRows() {
    var needle = state.rankSearch.trim().toLowerCase();
    var rows = (DATA.photos || []).map(resolvedPhoto).filter(function (rp) {
      if (!rankFilterOk(rp, state.rankFilter)) return false;
      if (state.rankSpecies === 'unidentified') { if (rp.species || rp.noBird) return false; }
      else if (state.rankSpecies !== 'all' && rp.species !== state.rankSpecies) return false;
      if (needle && rankHay(rp).indexOf(needle) === -1) return false;
      return true;
    });
    var s = state.rankSort;
    rows.sort(function (a, b) {
      if (s === 'rating-desc') return (b.rating - a.rating) || (b.techScore || 0) - (a.techScore || 0);
      if (s === 'tech-desc') return ((b.techScore || 0) - (a.techScore || 0)) || (b.rating - a.rating);
      if (s === 'date-desc') return (b.date || '').localeCompare(a.date || '');
      if (s === 'date-asc') return (a.date || '').localeCompare(b.date || '');
      var sa = (a.species || '~').toLowerCase(), sb = (b.species || '~').toLowerCase();
      if (sa !== sb) return sa < sb ? -1 : 1;
      return (a.date || '').localeCompare(b.date || '');
    });
    return rows;
  }
  function renderRankChips() {
    var rows = (DATA.photos || []).map(resolvedPhoto);
    var counts = {};
    rankFilters.forEach(function (f) { counts[f.id] = 0; });
    rows.forEach(function (rp) {
      rankFilters.forEach(function (f) { if (rankFilterOk(rp, f.id)) counts[f.id]++; });
    });
    $('rankFilters').innerHTML = rankFilters.map(function (f) {
      return '<button type="button" class="chip' + (state.rankFilter === f.id ? ' is-active' : '') +
        '" data-rfilter="' + f.id + '">' + esc(f.label) + '<small>' + counts[f.id] + '</small></button>';
    }).join('');
  }
  function renderSpeciesSelect() {
    var present = {};
    (DATA.photos || []).forEach(function (p) {
      var rp = resolvedPhoto(p);
      if (rp.species && !rp.noBird) present[rp.species] = true;
    });
    var names = Object.keys(present).sort();
    var opts = ['<option value="all">Species: all</option>'];
    names.forEach(function (n) {
      opts.push('<option value="' + esc(n) + '"' + (state.rankSpecies === n ? ' selected' : '') + '>' + esc(n) + '</option>');
    });
    opts.push('<option value="unidentified"' + (state.rankSpecies === 'unidentified' ? ' selected' : '') + '>No species yet</option>');
    $('rankSpecies').innerHTML = opts.join('');
    if (state.rankSpecies !== 'all' && state.rankSpecies !== 'unidentified' && names.indexOf(state.rankSpecies) === -1) {
      state.rankSpecies = 'all';
      $('rankSpecies').value = 'all';
    }
    $('rankSort').value = state.rankSort;
  }
  function starsHtml(rp, attr) {
    var out = '';
    for (var i = 1; i <= 5; i++) {
      out += '<button type="button" class="star' + (i <= rp.rating ? ' is-on' : '') + '" ' + attr + '="' + i +
        '" aria-label="Rate ' + i + ' star' + (i > 1 ? 's' : '') + '" title="' + i + '★">★</button>';
    }
    return out;
  }
  function photoCardHtml(rp) {
    var spCls = rp.noBird ? ' is-none' : (rp.species ? (rp.confirmed ? '' : ' is-suggested') : ' is-none');
    var spText = rp.noBird ? 'Non-bird' : (rp.species ? rp.species : 'Unidentified');
    var pill = '';
    if (rp.noBird) pill = ' <span class="pill">not a bird</span>';
    else if (rp.override) pill = ' <span class="pill sug">override</span>';
    else if (rp.species && !rp.confirmed) pill = ' <span class="pill sug">sugg</span>';
    if (!rp.noBird && rp.extras && rp.extras.length) {
      pill += ' <span class="pill" title="Additional species tags: ' + esc(rp.extras.map(function (e) { return e.common; }).join(', ')) + '">+' + rp.extras.length + ' extra sp</span>';
    }
    var meta = [];
    meta.push(fmtShortDate(rp.date));
    if (rp.checklist && rp.checklist.location) meta.push(rp.checklist.location);
    var tech = rp.techScore != null ? Math.round(rp.techScore) : '–';
    var techTitle = 'Technical heuristic ' + tech + '/100' + (rp.sharpPct != null ? ' · sharpness percentile ' + Math.round(rp.sharpPct) : '') +
      (rp.exposureScore != null ? ' · exposure ' + Math.round(rp.exposureScore) : '') +
      (rp.resolutionScore != null ? ' · resolution ' + Math.round(rp.resolutionScore) : '');
    var cmp = state.compare.indexOf(rp.id) !== -1;
    var tagBadge = '';
    if (rp.tagged) {
      tagBadge = '<span class="tag-badge' + (rp.taggedStale ? ' is-stale' : '') + '" title="' +
        esc(rp.taggedStale ? 'Tagged copy exists but needs updating' : 'Tagged copy written to ' + (rp.taggedPath || 'output/tagged')) +
        '">' + (rp.taggedStale ? 'update tag' : '✓ tagged') + '</span>';
    } else if (photoNeedsTag(rp)) {
      tagBadge = '<span class="tag-badge is-pending" title="Confirmed — not written to output/tagged yet">not written</span>';
    }
    return '<article class="pcard' + (rp.noBird ? ' is-nonbird' : '') +
      (rp.decision === 'pick' ? ' is-pick' : rp.decision === 'reject' ? ' is-reject' : '') +
      '" data-card="' + esc(rp.id) + '">' +
      '<div class="pcard-thumb" data-open="' + esc(rp.id) + '">' +
      '<img loading="lazy" src="/api/thumb/' + esc(rp.id) + '" alt="">' +
      '<span class="tech-badge" title="' + esc(techTitle) + '">T ' + tech + '</span>' +
      tagBadge +
      (rp.noBird ? '<span class="nb-badge">not a bird</span>' : '') +
      '<label class="cmp-flag"><input type="checkbox" data-compare="' + esc(rp.id) + '"' + (cmp ? ' checked' : '') + '>compare</label>' +
      '</div>' +
      '<div class="pcard-body">' +
      '<div class="pspecies' + spCls + '">' + esc(spText) + pill + '</div>' +
      '<div class="pmeta">' + esc(meta.filter(Boolean).join(' · ')) + '</div>' +
      '<div class="pcontrols">' +
      '<div class="stars" role="group" aria-label="Star rating">' + starsHtml(rp, 'data-star') + '</div>' +
      '<div class="dec-group">' +
      '<button type="button" class="decision pick" data-dec="pick" aria-pressed="' + (rp.decision === 'pick') + '" title="Pick">✓</button>' +
      '<button type="button" class="decision reject" data-dec="reject" aria-pressed="' + (rp.decision === 'reject') + '" title="Reject">✕</button>' +
      '</div></div></div></article>';
  }
  function renderRank() {
    if (!DATA) return;
    renderRankChips();
    renderSpeciesSelect();
    state.rankAll = rankedRows();
    var list = state.rankAll;
    var slice = list.slice(0, state.rankLimit);
    $('rankGrid').innerHTML = slice.length ? slice.map(photoCardHtml).join('') : '<p class="empty">No photos match these filters.</p>';
    $('rankMore').hidden = list.length <= state.rankLimit;
    $('rankMore').textContent = 'Load more photos (' + Math.max(0, list.length - slice.length) + ' remaining)';
    $('rankNote').textContent = list.length + ' photos shown · technical score T is a local sharpness/exposure/resolution heuristic (0–100), not a visual judgement. Use stars and pick/reject; everything saves automatically.';
    renderCompareBar();
  }
  function updatePhotoCard(pid) {
    var p = maps.photos.get(pid);
    var node = $('rankGrid').querySelector('[data-card="' + pid + '"]');
    if (!p || !node) return;
    var tmp = document.createElement('div');
    tmp.innerHTML = photoCardHtml(resolvedPhoto(p));
    var fresh = tmp.firstChild;
    if (fresh) node.replaceWith(fresh);
  }
  function setPhotoPatch(pid, patch) {
    var cur = Object.assign({ rating: 0, decision: '' }, review.photos[pid] || {});
    Object.keys(patch).forEach(function (k) { cur[k] = patch[k]; });
    if (patch.nonBird === true) {
      ['species', 'sci', 'confidence', 'notes'].forEach(function (k) { delete cur[k]; });
    }
    if (cur.rating || cur.decision || cur.nonBird || cur.species) review.photos[pid] = cur;
    else delete review.photos[pid];
    setSave('Saving…');
    postReview({ photoId: pid, patch: patch }).then(function () {
      setSave('Saved locally', 'is-ok');
    }).catch(function (e) {
      if (e.status) {
        setSave('Save failed', 'is-err');
        toast('Save failed: ' + e.message);
      } else {
        setSave('Queued — server offline', 'is-err');
        toast('Server offline — change queued; start it and click Retry / reload.');
      }
    });
    renderStats();
    renderRankChips();
    updatePhotoCard(pid);
    if (!$('lightbox').hidden) renderLightbox();
    if (!$('compareModal').hidden) renderCompare();
  }
  function toggleDecision(pid, dec) {
    var cur = (review.photos[pid] || {}).decision || '';
    setPhotoPatch(pid, { decision: cur === dec ? '' : dec });
  }
  function toggleCompare(pid) {
    var i = state.compare.indexOf(pid);
    if (i !== -1) state.compare.splice(i, 1);
    else if (state.compare.length >= 2) { toast('Compare holds two photos — remove one first'); return; }
    else state.compare.push(pid);
    renderCompareBar();
    var cb = document.querySelector('[data-compare="' + pid + '"]');
    if (cb) cb.checked = state.compare.indexOf(pid) !== -1;
  }
  function renderCompareBar() {
    var n = state.compare.length;
    $('compareBar').hidden = n === 0;
    $('compareText').textContent = n + ' of 2 photos selected for comparison';
    $('openCompare').disabled = n !== 2;
  }
  function openCompare() {
    if (state.compare.length !== 2) return;
    $('compareModal').hidden = false;
    renderCompare();
  }
  function renderCompare() {
    if (state.compare.length < 2) return;
    $('compareGrid').innerHTML = state.compare.map(function (pid, i) {
      var p = maps.photos.get(pid);
      if (!p) return '';
      var rp = resolvedPhoto(p);
      return '<div class="cmp-card"><img src="/api/preview/' + esc(pid) + '" alt="">' +
        '<div class="cmp-info"><strong>' + esc(rp.species || 'Unidentified') + '</strong>' +
        '<div class="muted">' + esc(fmtDateTime(rp.date)) + (rp.checklist ? ' · ' + esc(rp.checklist.location) : '') + '</div>' +
        '<div class="muted">' + (i === 0 ? 'Left' : 'Right') + ' · T ' + (rp.techScore != null ? Math.round(rp.techScore) : '–') +
        ' · ' + (rp.rating ? rp.rating + '★' : 'unrated') + (rp.decision ? ' · ' + rp.decision : '') + '</div></div></div>';
    }).join('');
  }
  function pickInCompare(side) {
    if (state.compare.length !== 2) return;
    var left = state.compare[0], right = state.compare[1];
    if (side === 'left') {
      setPhotoPatch(left, { decision: 'pick' });
      setPhotoPatch(right, { decision: 'reject' });
    } else {
      setPhotoPatch(right, { decision: 'pick' });
      setPhotoPatch(left, { decision: 'reject' });
    }
    renderCompare();
    toast('Saved: ' + (side === 'left' ? 'left' : 'right') + ' photo is the pick');
  }

  // ---------------------------------------------------------------- lightbox
  function openLightbox(ids, index) {
    if (!ids || !ids.length) return;
    state.lbList = ids.slice();
    state.lbIndex = Math.max(0, Math.min(index || 0, ids.length - 1));
    $('lightbox').hidden = false;
    renderLightbox();
  }
  function closeLightbox() { $('lightbox').hidden = true; }
  function renderLightbox() {
    var ids = state.lbList;
    if (!ids.length) { closeLightbox(); return; }
    if (state.lbIndex < 0) state.lbIndex = 0;
    if (state.lbIndex >= ids.length) state.lbIndex = ids.length - 1;
    var pid = ids[state.lbIndex];
    var p = maps.photos.get(pid);
    if (!p) { closeLightbox(); return; }
    var rp = resolvedPhoto(p);
    $('lbImage').src = '/api/preview/' + pid;
    $('lbCount').textContent = (state.lbIndex + 1) + ' / ' + ids.length;
    var q = rp.matchQuality || 'none';
    $('lbQuality').className = 'pill q-' + q;
    $('lbQuality').textContent = qualityLabel(q);
    $('lbSpecies').textContent = rp.noBird ? 'Non-bird' : (rp.species || 'Unidentified');
    var sub = [];
    if (rp.noBird) sub.push('marked not a bird');
    else {
      if (rp.sci) sub.push(rp.sci);
      if (rp.species) sub.push(rp.override ? 'photo override' : (rp.confirmed ? 'confirmed' : 'suggested (' + (rp.confidence || '?') + ')'));
    }
    $('lbSub').textContent = sub.join(' · ');
    var info = [];
    info.push(fmtDateTime(rp.date));
    if (rp.checklist) info.push(rp.checklist.location + (rp.checklist.date ? ' · checklist ' + rp.checklist.date + ' ' + (rp.checklist.time || '') + ' · eBird ' + rp.checklist.id : ''));
    if (p.width) info.push(p.width + '×' + p.height);
    if (rp.rating || rp.decision) info.push((rp.rating ? rp.rating + '★' : 'unrated') + (rp.decision ? ' · ' + rp.decision : ''));
    if (rp.tags && rp.tags.length) info.push('Photo tags: ' + rp.tags.map(function (t) { return '#' + t; }).join(' '));
    if (rp.tagged) info.push(rp.taggedStale ? 'Tagged copy needs update' : 'Tagged copy written (' + (rp.taggedPath || 'output/tagged') + ')');
    else if (photoNeedsTag(rp)) info.push('Not written to output yet');
    $('lbMetaInfo').textContent = info.join(' · ');
    if (rp.techScore != null) {
      $('lbTech').textContent = 'Technical ' + Math.round(rp.techScore) + '/100 · sharpness percentile ' + Math.round(rp.sharpPct || 0) +
        ' · exposure ' + Math.round(rp.exposureScore || 0) + ' · resolution ' + Math.round(rp.resolutionScore || 0);
    } else {
      $('lbTech').textContent = 'No technical score yet — run thumbs.';
    }
    $('lbKeywords').textContent = rp.noBird
      ? (((rp.notes || '').trim() || (rp.tags && rp.tags.length))
          ? 'Not a bird — exported as Non-bird with your ' +
            [((rp.notes || '').trim() ? 'notes' : ''), ((rp.tags && rp.tags.length) ? 'photo tags' : '')].filter(Boolean).join(' and ') +
            '; skipped in Shortlist.'
          : 'Not a bird — skipped in tags and Shortlist. Add notes or photo tags in Identify to export it.')
      : (rp.keywords.length ? 'Will be written: ' + rp.keywords.join(' · ') : 'No species yet — confirm it in Identify to tag this photo.');
    var warns = [];
    if (rp.timeSource && rp.timeSource.indexOf('exif') !== 0) warns.push('Capture time source: ' + rp.timeSource);
    if (rp.unit && rp.unit.match && rp.unit.match.clockAssumed) warns.push('Camera clock time zone was inferred for checklist matching.');
    if (rp.matchQuality === 'weak' || rp.matchQuality === 'loose') warns.push('Checklist match is ' + qualityLabel(rp.matchQuality) + ' — verify location/date.');
    if (rp.noBird) warns.push(((rp.notes || '').trim() || (rp.tags && rp.tags.length))
      ? 'Marked not a bird — exported as Non-bird with your notes/tags (skipped in Shortlist).'
      : 'Marked not a bird — skipped in tags and Shortlist. Add notes or photo tags in Identify to export it.');
    else if (rp.override) warns.push('Species override for this photo only.');
    else if (rp.species && !rp.confirmed) warns.push('Species is still a suggestion.');
    else if (!rp.species) warns.push('No species yet — confirm it in Identify.');
    $('lbWarn').textContent = warns.join(' ');
    $('lbStars').innerHTML = starsHtml(rp, 'data-lb-star');
    $('lbPick').setAttribute('aria-pressed', rp.decision === 'pick' ? 'true' : 'false');
    $('lbReject').setAttribute('aria-pressed', rp.decision === 'reject' ? 'true' : 'false');
    $('lbNonBird').setAttribute('aria-pressed', rp.noBird ? 'true' : 'false');
  }
  function openInIdentifyFromLightbox() {
    var pid = state.lbList[state.lbIndex];
    var p = pid ? maps.photos.get(pid) : null;
    if (!p || !p.unitId) {
      closeLightbox();
      switchView('identify');
      toast('No burst found for this photo — search for its filename in Identify.');
      return;
    }
    closeLightbox();
    switchView('identify');
    openUnit(p.unitId, pid);
  }
  function stepLightbox(delta) {
    var n = state.lbList.length;
    if (!n) return;
    state.lbIndex = (state.lbIndex + delta + n) % n;
    renderLightbox();
  }

  // ---------------------------------------------------------------- shortlist
  function recScore(rp) {
    var s = (rp.techScore || 0) * 0.4 + rp.rating * 12;
    if (rp.decision === 'pick') s += 30;
    if (rp.decision === 'reject') s -= 45;
    return s;
  }
  function reasonsFor(rp, rank, total) {
    var out = [];
    if (rp.decision === 'pick') out.push('Marked Pick');
    if (rp.decision === 'reject') out.push('Marked Reject');
    if (rp.rating) out.push(rp.rating + '★ rated');
    if (rp.sharpPct != null) {
      if (rp.sharpPct >= 80) out.push('Very sharp (top ' + Math.max(1, Math.round(100 - rp.sharpPct)) + '% sharpness)');
      else if (rp.sharpPct < 35) out.push('Softer than average (sharpness ' + Math.round(rp.sharpPct) + 'th percentile)');
    }
    if (rp.exposureScore != null) {
      if (rp.exposureScore >= 75) out.push('Good exposure');
      else if (rp.exposureScore < 45) out.push('Exposure flagged (' + Math.round(rp.exposureScore) + '/100)');
    }
    if (rp.resolutionScore != null && rp.resolutionScore >= 70) out.push('High resolution ' + rp.width + '×' + rp.height);
    if (rank === 1 && total > 1) out.push('Top heuristic score in this species');
    out.push('Heuristic score ' + Math.round(recScore(rp)));
    return out;
  }
  function renderShortlist() {
    if (!DATA) return;
    var groups = {};
    (DATA.photos || []).forEach(function (p) {
      var rp = resolvedPhoto(p);
      if (!rp.species || rp.noBird) return;
      if (!state.includeSuggested && !rp.confirmed) return;
      var g = groups[rp.species] || (groups[rp.species] = { common: rp.species, sci: rp.sci, photos: [] });
      if (!g.sci && rp.sci) g.sci = rp.sci;
      g.photos.push(rp);
    });
    var names = Object.keys(groups).sort();
    var sel = $('shortSpeciesSel');
    var opts = ['<option value="all">Shortlist: all species (' + names.length + ')</option>'];
    names.forEach(function (n) {
      opts.push('<option value="' + esc(n) + '"' + (state.shortSpecies === n ? ' selected' : '') + '>' + esc(n) + ' (' + groups[n].photos.length + ')</option>');
    });
    sel.innerHTML = opts.join('');
    if (state.shortSpecies !== 'all' && !groups[state.shortSpecies]) state.shortSpecies = 'all';
    sel.value = state.shortSpecies;
    state.shortMap = {};
    state.shortIds = {};
    if (!names.length) {
      $('shortlistWrap').innerHTML = '<p class="empty">No identified species yet. Confirm or accept suggestions in Identify, then come back here for shortlists.</p>';
      return;
    }
    var show = names.filter(function (n) { return state.shortSpecies === 'all' || state.shortSpecies === n; });
    var html = show.map(function (name) {
      var g = groups[name];
      g.photos.sort(function (a, b) { return recScore(b) - recScore(a); });
      var top = g.photos.slice(0, 3);
      var ids = top.map(function (x) { return x.id; });
      state.shortIds[name] = ids;
      ids.forEach(function (id) { state.shortMap[id] = { ids: ids, name: name }; });
      var locs = {};
      g.photos.forEach(function (x) { if (x.checklist && x.checklist.location) locs[x.checklist.location] = true; });
      var dates = {};
      g.photos.forEach(function (x) { if (x.date) dates[fmtShortDate(x.date)] = true; });
      var meta = g.photos.length + ' photo' + (g.photos.length === 1 ? '' : 's') + ' · ' +
        Object.keys(locs).length + ' location' + (Object.keys(locs).length === 1 ? '' : 's') +
        ' · ' + Object.keys(dates).length + ' day' + (Object.keys(dates).length === 1 ? '' : 's') +
        ' · ' + g.photos.filter(function (x) { return x.confirmed; }).length + ' confirmed';
      var cards = top.map(function (rp, i) {
        return '<div class="sl-card">' +
          '<div class="sl-card-top" data-sl-open="' + esc(rp.id) + '">' +
          '<img loading="lazy" src="/api/thumb/' + esc(rp.id) + '" alt="">' +
          '<span class="sl-rank">Pick ' + (i + 1) + '</span></div>' +
          '<div class="sl-body">' +
          '<div class="sl-name">' + esc(rp.name) + ' · ' + esc(fmtDateTime(rp.date)) + '</div>' +
          '<ul>' + reasonsFor(rp, i + 1, g.photos.length).map(function (r) { return '<li>' + esc(r) + '</li>'; }).join('') + '</ul>' +
          '<div class="sl-actions">' +
          '<button type="button" class="btn btn-ghost" data-sl-view="' + esc(rp.id) + '">View</button>' +
          '<button type="button" class="btn btn-ghost" data-sl-rank="' + esc(name) + '">Rank this species</button>' +
          '</div></div></div>';
      }).join('');
      return '<section class="sl-group" data-species="' + esc(name) + '">' +
        '<div class="sl-head"><div><h2>' + esc(g.common) + '<span class="sci">' + esc(g.sci || '') + '</span></h2>' +
        '<div class="meta">' + esc(meta) + '</div></div>' +
        '<span class="pill' + (g.photos.every(function (x) { return x.confirmed; }) ? ' ok' : ' sug') + '">' +
        (g.photos.every(function (x) { return x.confirmed; }) ? 'confirmed' : 'includes suggestions') + '</span></div>' +
        '<div class="sl-cards">' + cards + '</div></section>';
    }).join('');
    $('shortlistWrap').innerHTML = html +
      '<p class="note">Picks are scored as 0.4 × technical score + 12 × stars, ±30 for Pick/Reject. Always check them by eye before culling or exporting.</p>';
  }

  // ---------------------------------------------------------------- library / folder picker
  function renderLibrary() {
    var lib = (DATA && DATA.library) || {};
    var active = lib.active || {};
    $('libraryName').textContent = active.name || 'No folder selected';
    $('libraryName').title = active.path || '';
    $('libraryPath').textContent = active.path || '';
    $('libraryPath').title = active.path || '';
    $('libraryMissing').hidden = !active || !active.path || active.exists !== false;
    if ($('librarySourcePath')) {
      $('librarySourcePath').textContent = active.path || 'Choose a folder of untagged photos.';
      $('libraryOutputPath').textContent = active.outputDir || 'Choose an output folder…';
      $('libraryOutputNote').textContent = active.outputDir
        ? (active.outputCustom
            ? 'Custom folder — tagged/, sidecars/ and catalog.csv are saved inside it.'
            : 'App default — tagged/, sidecars/ and catalog.csv are saved inside this library.')
        : '';
    }
    if (!$('libraryModal').hidden) renderLibraryRecent();
  }
  function renderLibraryRecent() {
    var lib = (DATA && DATA.library) || {};
    var recent = lib.recent || [];
    var activeId = lib.active ? lib.active.id : '';
    if (!recent.length) {
      $('libraryRecent').innerHTML = '<p class="empty">No folders remembered yet. Choose the folder where your photos arrive — for example your Incoming Photos folder.</p>';
      return;
    }
    $('libraryRecent').innerHTML = recent.map(function (r) {
      var isActive = r.id === activeId;
      var when = r.lastOpenedAt ? fmtDateTime(r.lastOpenedAt) : '';
      var missing = r.exists === false ? '<span class="library-missing-pill">not found</span>' : '';
      return '<button type="button" class="library-item' + (isActive ? ' is-active' : '') +
        '" data-lib-id="' + esc(r.id) + '" title="' + esc(r.path || '') + '">' +
        '<span class="library-item-top"><strong>' + esc(r.name || r.path || 'Folder') + '</strong>' +
        (isActive ? '<span class="pill ok">current</span>' : '') + missing + '</span>' +
        '<span class="library-item-path">' + esc(r.path || '') + '</span>' +
        (when ? '<span class="library-item-meta">Last opened ' + esc(when) + '</span>' : '') +
        '</button>';
    }).join('');
  }
  function openLibraryModal() {
    $('libraryError').textContent = '';
    $('libraryPathInput').value = '';
    $('libraryChoose').disabled = false;
    $('libraryChoose').textContent = 'Choose photos folder…';
    $('libraryChooseOutput').disabled = false;
    $('libraryChooseOutput').textContent = 'Choose output folder…';
    $('libraryModal').hidden = false;
    renderLibrary();
    renderLibraryRecent();
  }
  function closeLibraryModal(markOnboarded) {
    $('libraryModal').hidden = true;
    if (markOnboarded && DATA && DATA.library && DATA.library.onboarded === false) {
      DATA.library.onboarded = true;
      post('/api/library/onboarded', { value: true }).catch(function () {});
    }
  }
  function libraryRequest(path, body) {
    return flushPending().catch(function () { return 0; }).then(function () {
      return post(path, body);
    });
  }
  function applyLibraryResult(res) {
    if (!res || !res.ok) {
      $('libraryError').textContent = (res && res.error) || 'Could not open that folder.';
      return;
    }
    if (res.canceled) return;
    var created = !!res.created;
    closeLibraryModal(true);
    setSave('Opening folder…');
    loadData().then(function () {
      var lib = (DATA && DATA.library && DATA.library.active) || {};
      toast('Folder: ' + (lib.name || 'opened') + (created ? ' — scanning…' : ''));
      if (created || !((DATA.photos || []).length)) runCheck();
    }).catch(function (e) {
      toast('Could not load folder: ' + e.message);
    });
  }
  function chooseLibraryFolder() {
    $('libraryError').textContent = '';
    var btn = $('libraryChoose');
    btn.disabled = true;
    btn.textContent = 'Waiting for folder…';
    libraryRequest('/api/library/choose', {}).then(function (res) {
      btn.disabled = false;
      btn.textContent = 'Choose photos folder…';
      if (!res.ok) { $('libraryError').textContent = res.error || 'Could not open the folder picker.'; return; }
      if (res.canceled) return;
      applyLibraryResult(res);
    }).catch(function (e) {
      btn.disabled = false;
      btn.textContent = 'Choose photos folder…';
      $('libraryError').textContent = 'Could not open the folder picker: ' + e.message + '. You can enter a folder path below instead.';
    });
  }
  function chooseLibraryOutputFolder() {
    $('libraryError').textContent = '';
    var btn = $('libraryChooseOutput');
    btn.disabled = true;
    btn.textContent = 'Waiting for folder…';
    libraryRequest('/api/library/output/choose', {}).then(function (res) {
      btn.disabled = false;
      btn.textContent = 'Choose output folder…';
      if (!res.ok) { $('libraryError').textContent = res.error || 'Could not set the output folder.'; return; }
      if (res.canceled) return;
      if (res.library) DATA.library = res.library;
      renderLibrary();
      loadData().then(function () {
        var active = (DATA.library && DATA.library.active) || {};
        toast((res.moved ? 'Tagged output folder set (existing tagged files moved): ' : 'Tagged output folder set: ') +
          (active.outputDir || ''));
      });
    }).catch(function (e) {
      btn.disabled = false;
      btn.textContent = 'Choose output folder…';
      $('libraryError').textContent = 'Could not set the output folder: ' + e.message;
    });
  }
  function openLibraryById(id) {
    var lib = (DATA && DATA.library) || {};
    if (lib.active && lib.active.id === id) { closeLibraryModal(true); return; }
    $('libraryError').textContent = '';
    libraryRequest('/api/library/open', { id: id }).then(function (res) {
      applyLibraryResult(res);
    }).catch(function (e) {
      $('libraryError').textContent = 'Could not open folder: ' + e.message;
    });
  }
  function openLibraryFromPath() {
    var p = ($('libraryPathInput').value || '').trim();
    if (!p) { $('libraryError').textContent = 'Enter a folder path first.'; return; }
    $('libraryError').textContent = '';
    var btn = $('libraryOpenPath');
    btn.disabled = true;
    libraryRequest('/api/library/open', { path: p }).then(function (res) {
      btn.disabled = false;
      if (!res.ok) { $('libraryError').textContent = res.error || 'Could not open that folder.'; return; }
      applyLibraryResult(res);
    }).catch(function (e) {
      btn.disabled = false;
      $('libraryError').textContent = 'Could not open folder: ' + e.message;
    });
  }

  // ---------------------------------------------------------------- tagging / export / import
  function openTagModal() {
    $('tagModal').hidden = false;
    $('tagResult').hidden = true;
    $('tagResult').textContent = '';
    $('tagRun').disabled = false;
  }
  function closeTagModal() { $('tagModal').hidden = true; }
  function runTag() {
    $('tagRun').disabled = true;
    var res = $('tagResult');
    res.hidden = false;
    res.textContent = 'Writing tagged copies… for large batches this can take a while (files are copied).';
    post('/api/tag', { includeSuggested: $('tagIncludeSuggested').checked }).then(function (r) {
      $('tagRun').disabled = false;
      if (r.summary) {
        var s = r.summary;
        res.textContent = 'Done.\n' + JSON.stringify(s, null, 2) + (r.stderr ? '\n\n' + r.stderr : '');
        toast('Wrote ' + s.photosTagged + ' tagged copies (' + s.embeddedXmp + ' embedded XMP' +
          (s.photosUnchanged ? ', ' + s.photosUnchanged + ' unchanged' : '') + ')');
      } else {
        res.textContent = (r.output || '') + (r.stderr ? '\n' + r.stderr : '') || 'Done.';
        toast(r.ok ? 'Tagging finished' : 'Tagging finished with warnings');
      }
      loadData();
    }).catch(function (e) {
      $('tagRun').disabled = false;
      res.textContent = 'Tagging failed: ' + e.message;
      toast('Tagging failed: ' + e.message);
    });
  }
  function importFile(file) {
    var reader = new FileReader();
    reader.onload = function () {
      var parsed;
      try { parsed = JSON.parse(reader.result); } catch (e) { toast('Invalid JSON file'); return; }
      post('/api/import', parsed).then(function (r) {
        toast('Imported ' + (r.unitsImported || 0) + ' bursts and ' + (r.photosImported || 0) + ' ratings');
        return loadData();
      }).catch(function (e) { toast('Import failed: ' + e.message); });
    };
    reader.readAsText(file);
  }
  function runCheck() {
    setSave('Checking…');
    post('/api/check', {}).then(function (r) {
      var s = r.summary || {};
      var tag = s.tag || {};
      toast('Check done: ' + (s.newPhotos || 0) + ' new photos, ' + (s.newBursts || 0) + ' new bursts' +
        (tag.photosTagged ? ', ' + tag.photosTagged + ' tagged updated' : '') +
        (tag.photosUnchanged ? ', ' + tag.photosUnchanged + ' unchanged' : '') +
        (s.ebirdImported ? ' · eBird export refreshed' : ''));
      return loadData();
    }).catch(function (e) {
      setSave('Check failed', 'is-err');
      toast('Check failed: ' + e.message);
    });
  }
  function uploadEbirdFile(file) {
    if (!file) return;
    var btn = $('btnEbird');
    if (btn) btn.disabled = true;
    setSave('Importing eBird data…');
    fetch('/api/ebird?name=' + encodeURIComponent(file.name), {
      method: 'POST',
      headers: { 'Content-Type': file.type || 'application/octet-stream' },
      body: file
    }).then(function (r) {
      return r.json().catch(function () { return { ok: false, error: 'Server error (HTTP ' + r.status + ')' }; }).then(function (d) {
        if (!r.ok) d.ok = false;
        return d;
      });
    }).then(function (res) {
      if (btn) btn.disabled = false;
      if (!res.ok) {
        setSave('eBird import failed', 'is-err');
        toast(res.error || 'eBird import failed');
        return;
      }
      toast('eBird imported: ' + res.checklists + ' checklists, ' + res.species + ' species' +
        (res.latestChecklist ? ' · latest ' + res.latestChecklist : ''));
      return loadData().then(function () { setSave('Saved locally', 'is-ok'); });
    }).catch(function (e) {
      if (btn) btn.disabled = false;
      setSave('eBird import failed', 'is-err');
      toast('eBird import failed: ' + (e.message || 'check the file'));
    });
  }
  function acceptSuggestions() {
    var targets = (DATA.units || []).filter(function (u) {
      var s = resolvedUnit(u);
      return s.suggested && s.common && (s.confidence === 'high' || s.confidence === 'medium') && !unitAllAssigned(u);
    });
    if (!targets.length) { toast('No high/medium suggestions to accept'); return; }
    if (!window.confirm('Confirm ' + targets.length + ' suggested species (single-species checklists and filename matches)?\nYou can still change any of them afterwards in Identify.')) return;
    setSave('Saving…');
    var chain = Promise.resolve();
    targets.forEach(function (u) {
      chain = chain.then(function () {
        var s = resolvedUnit(u);
        var patch = { species: s.common, sci: s.sci || lookupSci(s.common) || '', confidence: s.confidence || 'medium', notes: '', confirmed: true };
        return postReview({ unitId: u.id, patch: patch }).then(function () {
          var ru = Object.assign({}, review.units[u.id] || {});
          ru.species = s.common; ru.sci = patch.sci; ru.confidence = patch.confidence; ru.confirmed = true;
          review.units[u.id] = ru;
        });
      });
    });
    chain.then(function () {
      setSave('Saved locally', 'is-ok');
      renderAll();
      toast('Confirmed ' + targets.length + ' bursts');
    }).catch(function (e) {
      if (e.status) {
        setSave('Save failed', 'is-err');
        toast('Some saves failed: ' + e.message);
      } else {
        setSave('Queued — server offline', 'is-err');
        toast('Server offline — confirmations queued; start it and click Retry / reload.');
      }
      renderAll();
    });
  }
  function switchView(view) {
    state.view = view;
    ['identify', 'rank', 'shortlist'].forEach(function (v) {
      var sec = $('view' + v.charAt(0).toUpperCase() + v.slice(1));
      if (sec) sec.hidden = v !== view;
      var tab = $('tab' + v.charAt(0).toUpperCase() + v.slice(1));
      if (tab) tab.classList.toggle('is-active', v === view);
    });
    if (view === 'rank') renderRank();
    if (view === 'shortlist') renderShortlist();
    if (view === 'identify') renderIdentify();
  }

  // ---------------------------------------------------------------- checklist screenshots
  function parseShotSpeciesText(text) {
    var out = [];
    String(text || '').split(/\r?\n/).forEach(function (line) {
      line = line.trim();
      if (!line) return;
      var common = line, count = null;
      var idx = line.lastIndexOf('|');
      if (idx !== -1) {
        common = line.slice(0, idx).trim();
        var c = line.slice(idx + 1).trim();
        if (c) count = c;
      } else {
        var m = line.match(/^(.*?)\s+(\d{1,4}|[xX])\s*$/);
        if (m && m[1].trim().length >= 3) { common = m[1].trim(); count = m[2]; }
      }
      if (!common) return;
      out.push({ common: common, count: count });
    });
    return out;
  }
  function shotSpeciesText(entry) {
    return ((entry && entry.species) || []).map(function (s) {
      return s.common + (s.count != null && s.count !== '' ? ' | ' + s.count : '');
    }).join('\n');
  }
  function openShotModal(entry) {
    if (!entry) return;
    state.shot = entry;
    $('shotImg').src = '/api/shot/image?file=' + encodeURIComponent(entry.sourceFile) + '&t=' + Date.now();
    $('shotFileMeta').textContent = entry.sourceFile + (entry.reviewed ? ' · saved' : ' · parsed');
    $('shotWarnings').innerHTML = (entry.warnings || []).map(function (w) {
      return '<div>⚠ ' + esc(w) + '</div>';
    }).join('');
    $('shotLocation').value = entry.location || '';
    $('shotDate').value = entry.date || '';
    $('shotTime').value = entry.time || '';
    $('shotSpecies').value = shotSpeciesText(entry);
    $('shotError').textContent = '';
    $('shotsModal').hidden = true;
    $('shotModal').hidden = false;
  }
  function closeShotModal() { $('shotModal').hidden = true; state.shot = null; }
  function renderShotsList() {
    var list = (DATA && DATA.shotChecklists) || [];
    if (!list.length) {
      $('shotsList').innerHTML = '<p class="empty">No checklist screenshots yet. Use “Add checklist screenshot…” in Identify, or drop images into the checklist_shots folder and run the checker.</p>';
      return;
    }
    $('shotsList').innerHTML = list.map(function (e) {
      var warn = (e.warnings || []).length ? '<div class="warn">' + esc(e.warnings[0]) + '</div>' : '';
      return '<div class="shot-row">' +
        '<img src="/api/shot/image?file=' + encodeURIComponent(e.sourceFile) + '" alt="">' +
        '<div class="meta"><strong>' + esc(e.location || 'Location not set') + '</strong> · ' +
        esc(fmtDateTime((e.date || '') + (e.time ? ' ' + e.time : ''))) + ' · ' + ((e.species || []).length) + ' species · ' +
        (e.reviewed ? 'saved' : 'parsed') +
        '<div class="muted">' + esc(e.sourceFile) + '</div>' + warn + '</div>' +
        '<button type="button" class="btn btn-ghost" data-shot-edit="' + esc(e.sourceFile) + '">Edit</button>' +
        '</div>';
    }).join('');
  }
  function openShotsList() {
    renderShotsList();
    $('shotsModal').hidden = false;
  }
  function uploadShotFile(file) {
    if (!file) return;
    setSave('Reading screenshot…');
    fetch('/api/shot?name=' + encodeURIComponent(file.name), {
      method: 'POST',
      headers: { 'Content-Type': file.type || 'application/octet-stream' },
      body: file
    }).then(function (r) { return r.json(); }).then(function (r) {
      setSave('Saved locally', 'is-ok');
      if (!r.ok) { toast(r.error || 'Could not read screenshot'); return; }
      return loadData().then(function () { openShotModal(r.entry); });
    }).catch(function (e) {
      setSave('Saved locally', 'is-ok');
      toast('Screenshot upload failed: ' + e.message);
    });
  }
  function saveShot() {
    var entry = state.shot;
    if (!entry) return;
    var species = parseShotSpeciesText($('shotSpecies').value);
    var location = $('shotLocation').value.trim();
    var date = $('shotDate').value;
    var time = $('shotTime').value.slice(0, 5);
    if (!date) { $('shotError').textContent = 'Pick a date before saving.'; return; }
    if (!species.length) { $('shotError').textContent = 'Add at least one species line.'; return; }
    if (!location) { $('shotError').textContent = 'Add a location label (used for matching and tags).'; return; }
    $('shotError').textContent = '';
    setSave('Matching checklist…');
    post('/api/shot/save', {
      file: entry.sourceFile, location: location, date: date, time: time, species: species
    }).then(function (r) {
      if (!r.ok) {
        $('shotError').textContent = r.error || 'Save failed';
        setSave('Save failed', 'is-err');
        return;
      }
      closeShotModal();
      setSave('Saved locally', 'is-ok');
      toast('Checklist saved — matched ' + (r.matchedUnits || 0) + ' burst' + (r.matchedUnits === 1 ? '' : 's'));
      return loadData();
    }).catch(function (e) {
      $('shotError').textContent = 'Save failed: ' + e.message;
      setSave('Save failed', 'is-err');
    });
  }
  function deleteShot() {
    var entry = state.shot;
    if (!entry) return;
    if (!window.confirm('Delete this checklist screenshot and its parsed checklist?')) return;
    post('/api/shot/delete', { file: entry.sourceFile }).then(function () {
      closeShotModal();
      toast('Screenshot deleted');
      return loadData();
    }).catch(function (e) { toast('Delete failed: ' + e.message); });
  }

  // ---------------------------------------------------------------- events
  function bindEvents() {
    Array.prototype.forEach.call(document.querySelectorAll('.tab'), function (t) {
      t.addEventListener('click', function () { switchView(t.getAttribute('data-view')); });
    });
    $('identifySearch').addEventListener('input', debounce(function (e) {
      state.unitSearch = e.target.value;
      state.unitLimit = 80;
      renderIdentify();
    }, 160));
    $('rankSearch').addEventListener('input', debounce(function (e) {
      state.rankSearch = e.target.value;
      state.rankLimit = 120;
      renderRank();
    }, 160));
    $('identifyFilters').addEventListener('click', function (e) {
      var b = e.target.closest('[data-ufilter]');
      if (!b) return;
      state.unitFilter = b.getAttribute('data-ufilter');
      state.unitLimit = 80;
      renderIdentify();
    });
    $('identifySort').addEventListener('change', function (e) {
      state.unitSort = e.target.value === 'newest' ? 'newest' : 'oldest';
      state.unitLimit = 80;
      renderIdentify();
    });
    $('rankFilters').addEventListener('click', function (e) {
      var b = e.target.closest('[data-rfilter]');
      if (!b) return;
      state.rankFilter = b.getAttribute('data-rfilter');
      state.rankLimit = 120;
      renderRank();
    });
    $('rankSpecies').addEventListener('change', function (e) {
      state.rankSpecies = e.target.value;
      state.rankLimit = 120;
      renderRank();
    });
    $('rankSort').addEventListener('change', function (e) {
      state.rankSort = e.target.value;
      renderRank();
    });
    $('identifyMore').addEventListener('click', function () {
      state.unitLimit += 120;
      renderIdentify();
    });
    $('rankMore').addEventListener('click', function () {
      state.rankLimit += 120;
      renderRank();
    });
    $('btnConfirmSuggested').addEventListener('click', acceptSuggestions);
    $('identifyGrid').addEventListener('click', function (e) {
      var c = e.target.closest('[data-unit]');
      if (c) openUnit(c.getAttribute('data-unit'));
    });
    $('rankGrid').addEventListener('click', function (e) {
      var star = e.target.closest('[data-star]');
      if (star) {
        var card = star.closest('[data-card]');
        if (!card) return;
        var pid = card.getAttribute('data-card');
        var n = parseInt(star.getAttribute('data-star'), 10);
        var cur = (review.photos[pid] || {}).rating || 0;
        setPhotoPatch(pid, { rating: cur === n ? 0 : n });
        return;
      }
      var dec = e.target.closest('[data-dec]');
      if (dec) {
        var card2 = dec.closest('[data-card]');
        if (card2) toggleDecision(card2.getAttribute('data-card'), dec.getAttribute('data-dec'));
        return;
      }
      if (e.target.closest('[data-compare]')) return;
      var openBtn = e.target.closest('[data-open]');
      if (openBtn) {
        var id = openBtn.getAttribute('data-open');
        var ids = state.rankAll.map(function (r) { return r.id; });
        var idx = ids.indexOf(id);
        openLightbox(ids, idx === -1 ? 0 : idx);
      }
    });
    $('rankGrid').addEventListener('change', function (e) {
      if (e.target && e.target.getAttribute && e.target.getAttribute('data-compare')) {
        toggleCompare(e.target.getAttribute('data-compare'));
      }
    });
    $('compareBar').querySelector('#clearCompare').addEventListener('click', function () {
      var old = state.compare.slice();
      state.compare = [];
      old.forEach(function (id) {
        var cb = document.querySelector('[data-compare="' + id + '"]');
        if (cb) cb.checked = false;
      });
      renderCompareBar();
    });
    $('openCompare').addEventListener('click', openCompare);
    $('compareClose').addEventListener('click', function () { $('compareModal').hidden = true; });
    $('compareDone').addEventListener('click', function () { $('compareModal').hidden = true; });
    $('pickLeft').addEventListener('click', function () { pickInCompare('left'); });
    $('pickRight').addEventListener('click', function () { pickInCompare('right'); });

    // unit modal events
    $('umClose').addEventListener('click', closeUnit);
    $('umNext').addEventListener('click', function () { stepUnit(1); });
    $('umPrevUnit').addEventListener('click', function () { stepUnit(-1); });
    $('umConfirmNext').addEventListener('click', confirmUnitAndNext);
    $('umClearSpecies').addEventListener('click', function () {
      var d = activeDraft();
      if (!d) return;
      d.species = '';
      d.sci = '';
      if ('speciesMixed' in d) d.speciesMixed = false;
      if ('speciesTouched' in d) d.speciesTouched = true;
      $('umSpecies').value = '';
      updateCandSelection();
      updateUmSci();
      if (state.unitScope === 'photo') updateSelectionNote();
      $('umNotes').focus();
    });
    $('umScopeBurst').addEventListener('click', function () {
      if (state.unitScope === 'burst') return;
      state.unitScope = 'burst';
      state.stripSel = [];
      state.photoDraft = null;
      renderUnitModal();
    });
    $('umScopePhoto').addEventListener('click', function () {
      if (state.unitScope === 'photo') return;
      state.unitScope = 'photo';
      if (!selectedStripIndexes().length) state.stripSel = [state.unitIdx];
      loadPhotoDraft();
      renderUnitModal();
    });
    $('umNonBird').addEventListener('change', function (e) {
      if (state.unitScope !== 'photo' || !state.photoDraft) return;
      state.photoDraft.noBird = !!e.target.checked;
      state.photoDraft.noBirdMixed = false;
      if ('noBirdTouched' in state.photoDraft) state.photoDraft.noBirdTouched = true;
      e.target.indeterminate = false;
      updateCandSelection();
      updateUmSci();
      updateSelectionNote();
    });
    $('umResetPhoto').addEventListener('click', resetPhotoOverride);
    $('umPrevPhoto').addEventListener('click', function () { stepUnitPhoto(-1); });
    $('umNextPhoto').addEventListener('click', function () { stepUnitPhoto(1); });
    $('umStrip').addEventListener('click', function (e) {
      var b = e.target.closest('[data-strip]');
      if (b) {
        var newIdx = parseInt(b.getAttribute('data-strip'), 10);
        state.unitIdx = newIdx;
        if (state.unitScope === 'photo') {
          var sel = selectedStripIndexes();
          if (sel.length === 1) state.stripSel = [newIdx];
          loadPhotoDraft();
        }
        renderUnitModal();
      }
    });
    $('umStrip').addEventListener('change', function (e) {
      var cb = e.target.closest('[data-strip-select]');
      if (!cb) return;
      var i = parseInt(cb.getAttribute('data-strip-select'), 10);
      var pos = state.stripSel.indexOf(i);
      if (cb.checked) { if (pos === -1) state.stripSel.push(i); }
      else if (pos !== -1) state.stripSel.splice(pos, 1);
      var sel = selectedStripIndexes();
      if (sel.length && state.unitScope !== 'photo') {
        state.unitScope = 'photo';
        loadPhotoDraft();
        renderUnitModal();
      } else if (!sel.length && state.unitScope === 'photo') {
        state.unitScope = 'burst';
        state.photoDraft = null;
        renderUnitModal();
      } else if (state.unitScope === 'photo') {
        loadPhotoDraft();
        renderUnitModal();
      } else {
        renderStripActions();
      }
    });
    $('umMarkSelectedNonBird').addEventListener('click', markSelectedNonBird);
    $('umRestoreSelected').addEventListener('click', restoreSelectedPhotos);
    $('umClearStripSel').addEventListener('click', function () {
      state.stripSel = [];
      if (state.unitScope === 'photo') {
        state.unitScope = 'burst';
        state.photoDraft = null;
      }
      renderUnitModal();
    });
    $('umMarkAllNonBird').addEventListener('click', toggleWholeBurstNonBird);
    $('umCands').addEventListener('click', function (e) {
      var byName = e.target.closest('[data-cand-name]');
      if (byName) { applySpeciesToActive(byName.getAttribute('data-cand-name')); return; }
      var b = e.target.closest('[data-cand]');
      if (b) selectCandidate(parseInt(b.getAttribute('data-cand'), 10));
    });
    $('umCandFilter').addEventListener('input', function (e) {
      state.candFilter = e.target.value;
      renderUmCands();
    });
    $('umSpeciesSuggest').addEventListener('click', function (e) {
      var b = e.target.closest('[data-species-pick]');
      if (b) applySpeciesToActive(b.getAttribute('data-species-pick'));
    });
    $('umExtraAdd').addEventListener('click', function () { addExtraTag($('umExtraInput').value); });
    $('umExtraInput').addEventListener('input', function (e) { renderExtraSuggest(e.target.value); });
    $('umExtraInput').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); addExtraTag(e.target.value); }
    });
    $('umExtraSuggest').addEventListener('click', function (e) {
      var b = e.target.closest('[data-extra-pick]');
      if (b) addExtraTag(b.getAttribute('data-extra-pick'));
    });
    $('umExtras').addEventListener('click', function (e) {
      var b = e.target.closest('[data-extra-remove]');
      if (b) removeExtraTag(parseInt(b.getAttribute('data-extra-remove'), 10));
    });
    $('umTagAdd').addEventListener('click', function () { addPhotoTags($('umTagInput').value); });
    $('umTagInput').addEventListener('input', function (e) { renderTagSuggest(e.target.value); });
    $('umTagInput').addEventListener('keydown', function (e) {
      if (e.key === 'Enter' || e.key === ',') {
        e.preventDefault();
        addPhotoTags(e.target.value);
      }
    });
    $('umTagSuggest').addEventListener('click', function (e) {
      var b = e.target.closest('[data-tag-pick]');
      if (b) addPhotoTags(b.getAttribute('data-tag-pick'));
    });
    $('umTags').addEventListener('click', function (e) {
      var b = e.target.closest('[data-tag-remove]');
      if (b) removePhotoTag(parseInt(b.getAttribute('data-tag-remove'), 10));
    });
    $('umSpecies').addEventListener('input', function (e) {
      var d = activeDraft();
      if (!d) return;
      d.species = e.target.value;
      if ('speciesMixed' in d) d.speciesMixed = false;
      if ('speciesTouched' in d) d.speciesTouched = true;
      if (d.noBird || d.noBirdMixed) {
        d.noBird = false;
        d.noBirdMixed = false;
        $('umNonBird').checked = false;
        $('umNonBird').indeterminate = false;
      }
      var v = e.target.value.trim();
      var u = maps.units.get(state.selectedUnit);
      var matchCand = u ? (u.candidates || []).find(function (c) { return c.common.toLowerCase() === v.toLowerCase(); }) : null;
      d.sci = matchCand ? (matchCand.sci || '') : (lookupSci(v) || '');
      renderSpeciesSuggest(e.target.value);
      updateCandSelection();
      updateUmSci();
      if (state.unitScope === 'photo') updateSelectionNote();
    });
    $('umSpecies').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); confirmUnitAndNext(); }
    });
    $('umConfidence').addEventListener('change', function (e) {
      var d = activeDraft();
      if (d) d.confidence = e.target.value;
    });
    $('umNotes').addEventListener('input', function (e) {
      var d = activeDraft();
      if (d) {
        d.notes = e.target.value;
        if ('notesDirty' in d) { d.notesDirty = true; d.notesMixed = false; }
      }
      if (state.unitScope === 'photo') updateSelectionNote();
    });
    $('umAlts').addEventListener('change', function (e) {
      if (!state.draft || e.target.name !== 'umAlt') return;
      var id = e.target.value;
      var u = maps.units.get(state.selectedUnit);
      if (!u) return;
      var ck = null;
      if (u.checklist && u.checklist.id === id) ck = u.checklist;
      if (!ck) {
        var a = (u.alternatives || []).find(function (x) { return x.id === id; });
        if (a) ck = {
          id: a.id, location: a.location, date: a.date, time: a.time, lat: a.lat, lon: a.lon,
          locationId: a.locationId || '', state: a.state || '', county: a.county || '',
          locationTags: Array.isArray(a.locationTags) ? a.locationTags : []
        };
      }
      state.draft.checklist = ck;
      state.draft.locLabel = ck ? (ck.location || '') : '';
      state.draft.checklistCustom = !!(u.checklist && ck && ck.id !== u.checklist.id);
      $('umChecklist').innerHTML = checklistHtml(ck, u, state.draft);
      $('umPendingNote').textContent = state.draft.checklistCustom ? 'Checklist changed — saved when you confirm.' : '';
    });
    $('umChecklist').addEventListener('input', function (e) {
      if (e.target && e.target.id === 'umLocInput' && state.draft) {
        state.draft.locLabel = e.target.value;
        $('umPendingNote').textContent = 'Location label saved when you confirm.';
      }
    });

    // lightbox events
    $('lbClose').addEventListener('click', closeLightbox);
    $('lbPrev').addEventListener('click', function () { stepLightbox(-1); });
    $('lbNext').addEventListener('click', function () { stepLightbox(1); });
    $('lbStars').addEventListener('click', function (e) {
      var b = e.target.closest('[data-lb-star]');
      if (!b) return;
      var pid = state.lbList[state.lbIndex];
      var n = parseInt(b.getAttribute('data-lb-star'), 10);
      var cur = (review.photos[pid] || {}).rating || 0;
      setPhotoPatch(pid, { rating: cur === n ? 0 : n });
    });
    $('lbPick').addEventListener('click', function () { toggleDecision(state.lbList[state.lbIndex], 'pick'); });
    $('lbReject').addEventListener('click', function () { toggleDecision(state.lbList[state.lbIndex], 'reject'); });
    $('lbClearDec').addEventListener('click', function () { setPhotoPatch(state.lbList[state.lbIndex], { decision: '' }); });
    $('lbNonBird').addEventListener('click', function () {
      var pid = state.lbList[state.lbIndex];
      var p = maps.photos.get(pid);
      if (!p) return;
      var rp = resolvedPhoto(p);
      setPhotoPatch(pid, { nonBird: !rp.noBird });
      toast(!rp.noBird ? 'Marked not a bird — skipped unless notes or photo tags are added' : 'Removed non-bird mark');
    });
    $('lbCompare').addEventListener('click', function () {
      var pid = state.lbList[state.lbIndex];
      toggleCompare(pid);
      toast(state.compare.indexOf(pid) !== -1 ? 'Added to compare (' + state.compare.length + '/2)' : 'Removed from compare');
    });
    $('lbIdentify').addEventListener('click', openInIdentifyFromLightbox);

    // shortlist events
    $('shortSpeciesSel').addEventListener('change', function (e) {
      state.shortSpecies = e.target.value;
      renderShortlist();
    });
    $('shortIncludeSuggested').addEventListener('change', function (e) {
      state.includeSuggested = e.target.checked;
      renderShortlist();
    });
    $('shortlistWrap').addEventListener('click', function (e) {
      var open = e.target.closest('[data-sl-open]');
      if (open) {
        var pid = open.getAttribute('data-sl-open');
        var rec = state.shortMap[pid];
        if (rec) openLightbox(rec.ids, rec.ids.indexOf(pid));
        else openLightbox([pid], 0);
        return;
      }
      var viewBtn = e.target.closest('[data-sl-view]');
      if (viewBtn) {
        var id = viewBtn.getAttribute('data-sl-view');
        var rec2 = state.shortMap[id];
        if (rec2) openLightbox(rec2.ids, rec2.ids.indexOf(id));
        else openLightbox([id], 0);
        return;
      }
      var rankBtn = e.target.closest('[data-sl-rank]');
      if (rankBtn) {
        var name = rankBtn.getAttribute('data-sl-rank');
        state.rankSpecies = name;
        state.rankFilter = 'all';
        state.rankSearch = '';
        $('rankSearch').value = '';
        state.rankLimit = 120;
        switchView('rank');
        renderRank();
      }
    });

    // checklist screenshots
    $('btnShot').addEventListener('click', function () { $('shotFile').click(); });
    $('shotFile').addEventListener('change', function (e) {
      if (e.target.files && e.target.files[0]) uploadShotFile(e.target.files[0]);
      e.target.value = '';
    });
    $('btnEbird').addEventListener('click', function () { $('ebirdFile').click(); });
    $('ebirdFile').addEventListener('change', function (e) {
      if (e.target.files && e.target.files[0]) uploadEbirdFile(e.target.files[0]);
      e.target.value = '';
    });
    $('btnShots').addEventListener('click', openShotsList);
    $('shotsClose').addEventListener('click', function () { $('shotsModal').hidden = true; });
    $('shotsList').addEventListener('click', function (e) {
      var b = e.target.closest('[data-shot-edit]');
      if (!b) return;
      var f = b.getAttribute('data-shot-edit');
      var entry = ((DATA && DATA.shotChecklists) || []).find(function (x) { return x.sourceFile === f; });
      if (entry) openShotModal(entry);
    });
    $('shotClose').addEventListener('click', closeShotModal);
    $('shotClose2').addEventListener('click', closeShotModal);
    $('shotSave').addEventListener('click', saveShot);
    $('shotDelete').addEventListener('click', deleteShot);

    // header actions
    $('btnCheck').addEventListener('click', runCheck);
    $('btnLibrary').addEventListener('click', openLibraryModal);
    $('libraryClose').addEventListener('click', function () { closeLibraryModal(true); });
    $('libraryContinue').addEventListener('click', function () { closeLibraryModal(true); });
    $('libraryChoose').addEventListener('click', chooseLibraryFolder);
    $('libraryChooseOutput').addEventListener('click', chooseLibraryOutputFolder);
    $('libraryOpenPath').addEventListener('click', openLibraryFromPath);
    $('libraryPathInput').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); openLibraryFromPath(); }
    });
    $('libraryRecent').addEventListener('click', function (e) {
      var item = e.target.closest('[data-lib-id]');
      if (item) openLibraryById(item.getAttribute('data-lib-id'));
    });
    $('btnTag').addEventListener('click', openTagModal);
    $('tagClose').addEventListener('click', closeTagModal);
    $('tagClose2').addEventListener('click', closeTagModal);
    $('tagRun').addEventListener('click', runTag);
    $('btnExportCsv').addEventListener('click', function () {
      window.location.href = '/api/export?format=csv&t=' + Date.now();
    });
    $('btnExportJson').addEventListener('click', function () {
      window.location.href = '/api/export?format=json&t=' + Date.now();
    });
    $('btnImport').addEventListener('click', function () { $('importFile').click(); });
    $('importFile').addEventListener('change', function (e) {
      if (e.target.files && e.target.files[0]) importFile(e.target.files[0]);
      e.target.value = '';
    });

    document.addEventListener('keydown', onKeyDown);
    document.addEventListener('error', function (e) {
      if (e.target && e.target.tagName === 'IMG') e.target.classList.add('img-error');
    }, true);
    document.addEventListener('load', function (e) {
      if (e.target && e.target.tagName === 'IMG') e.target.classList.remove('img-error');
    }, true);
    $('offlineRetry').addEventListener('click', function () { loadData(); });
    // click on backdrop closes modals (but not lightbox image area)
    ['unitModal', 'compareModal', 'tagModal', 'shotModal', 'shotsModal', 'libraryModal'].forEach(function (id) {
      $(id).addEventListener('mousedown', function (e) {
        if (e.target === $(id)) {
          if (id === 'unitModal') closeUnit();
          else if (id === 'shotModal') closeShotModal();
          else if (id === 'libraryModal') closeLibraryModal(true);
          else $(id).hidden = true;
        }
      });
    });
  }
  function stepUnitPhoto(delta) {
    var u = maps.units.get(state.selectedUnit);
    if (!u || !u.photoIds || u.photoIds.length < 2) return;
    state.unitIdx = (state.unitIdx + delta + u.photoIds.length) % u.photoIds.length;
    if (state.unitScope === 'photo') {
      var sel = selectedStripIndexes();
      if (sel.length === 1) state.stripSel = [state.unitIdx];
      loadPhotoDraft();
    }
    renderUnitModal();
  }
  function typingTarget(t) {
    if (!t) return false;
    var tag = (t.tagName || '').toLowerCase();
    return tag === 'input' || tag === 'textarea' || tag === 'select' || t.isContentEditable;
  }
  function onKeyDown(e) {
    if (!$('libraryModal').hidden) {
      if (e.key === 'Escape') closeLibraryModal(true);
      return;
    }
    // lightbox
    if (!$('lightbox').hidden) {
      if (e.key === 'Escape') { closeLightbox(); return; }
      if (typingTarget(e.target)) return;
      var pid = state.lbList[state.lbIndex];
      if (e.key === 'ArrowLeft') { e.preventDefault(); stepLightbox(-1); return; }
      if (e.key === 'ArrowRight') { e.preventDefault(); stepLightbox(1); return; }
      if (/^[1-5]$/.test(e.key)) { e.preventDefault(); var n = parseInt(e.key, 10); var cur = (review.photos[pid] || {}).rating || 0; setPhotoPatch(pid, { rating: cur === n ? 0 : n }); return; }
      if (e.key === '0') { e.preventDefault(); setPhotoPatch(pid, { rating: 0 }); return; }
      var k = e.key.toLowerCase();
      if (k === 'p') { e.preventDefault(); toggleDecision(pid, 'pick'); return; }
      if (k === 'x') { e.preventDefault(); toggleDecision(pid, 'reject'); return; }
      if (k === 'u') { e.preventDefault(); setPhotoPatch(pid, { decision: '' }); return; }
      if (k === 'c') { e.preventDefault(); toggleCompare(pid); toast(state.compare.indexOf(pid) !== -1 ? 'Added to compare (' + state.compare.length + '/2)' : 'Removed from compare'); return; }
      if (k === 'i') { e.preventDefault(); openInIdentifyFromLightbox(); return; }
      if (k === 'n') {
        e.preventDefault();
        var pN = maps.photos.get(pid);
        var rpN = pN ? resolvedPhoto(pN) : null;
        if (rpN) { setPhotoPatch(pid, { nonBird: !rpN.noBird }); toast(!rpN.noBird ? 'Marked not a bird — skipped unless notes or photo tags are added' : 'Removed non-bird mark'); }
        return;
      }
      return;
    }
    // checklist screenshot modals
    if (!$('shotModal').hidden) {
      if (e.key === 'Escape') closeShotModal();
      return;
    }
    if (!$('shotsModal').hidden) {
      if (e.key === 'Escape') $('shotsModal').hidden = true;
      return;
    }
    // unit modal
    if (!$('unitModal').hidden) {
      if (e.key === 'Escape') { closeUnit(); return; }
      if (typingTarget(e.target)) {
        if (e.target.id === 'umSpecies' && e.key === 'Enter') { /* handled on input */ }
        return;
      }
      if (e.key === 'ArrowLeft') { e.preventDefault(); stepUnitPhoto(-1); return; }
      if (e.key === 'ArrowRight') { e.preventDefault(); stepUnitPhoto(1); return; }
      if (/^[1-9]$/.test(e.key)) {
        e.preventDefault();
        var idx = parseInt(e.key, 10) - 1;
        var u = maps.units.get(state.selectedUnit);
        if (u && u.candidates && u.candidates[idx]) selectCandidate(idx);
        return;
      }
      if (e.key === 'Enter') { e.preventDefault(); confirmUnitAndNext(); return; }
      return;
    }
    // compare modal
    if (!$('compareModal').hidden) {
      if (e.key === 'Escape') { $('compareModal').hidden = true; return; }
      return;
    }
    if (!$('tagModal').hidden) {
      if (e.key === 'Escape') closeTagModal();
      return;
    }
    // global shortcuts when not typing
    if (typingTarget(e.target)) return;
    if (e.key === '/') {
      e.preventDefault();
      if (state.view === 'identify') $('identifySearch').focus();
      else if (state.view === 'rank') $('rankSearch').focus();
    }
  }

  // ---------------------------------------------------------------- boot
  bindEvents();
  loadData();
})();
