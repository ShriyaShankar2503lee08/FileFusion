/* FileFusion frontend */
(function () {
  'use strict';

  var cfg = window.FF_CONFIG || { allowed: [], officeExts: [], maxFileMB: 50, maxFiles: 50, libreoffice: true };
  var $ = function (id) { return document.getElementById(id); };

  var state = {
    files: [],            // {id,name,ext,size,category,type_label,pages,exact,seq,file,thumb,error}
    sort: { key: 'order', dir: 1 },
    converting: false,
    uploading: false
  };

  var el = {
    dropzone: $('dropzone'), input: $('fileInput'), browse: $('browseBtn'), addMore: $('addMoreBtn'),
    workspace: $('workspace'), list: $('fileList'), clearAll: $('clearAllBtn'),
    statCount: $('statCount'), statSize: $('statSize'), statPages: $('statPages'),
    outName: $('outName'), pageSize: $('pageSize'), numbering: $('numbering'),
    convert: $('convertBtn'), reset: $('resetBtn'),
    progressSection: $('progressSection'), progressBar: $('progressBar'), progressMsg: $('progressMsg'),
    progressCount: $('progressCount'), progressTitle: $('progressTitle'),
    resultSection: $('resultSection'), resultMount: $('resultMount'),
    historySection: $('historySection'), historyList: $('historyList'),
    uploadProgress: $('uploadProgress'), uploadBar: $('uploadBar'), uploadText: $('uploadText'),
    modal: $('modal'), modalBody: $('modalBody'), modalTitle: $('modalTitle'), modalClose: $('modalClose'),
    toasts: $('toasts')
  };

  // ---------- helpers ----------
  function fmtSize(n) {
    if (n < 1024) return n + ' B';
    var units = ['KB', 'MB', 'GB'], i = -1;
    do { n /= 1024; i++; } while (n >= 1024 && i < units.length - 1);
    return n.toFixed(n >= 100 ? 0 : 1) + ' ' + units[i];
  }
  function extOf(name) { var i = name.lastIndexOf('.'); return i < 0 ? '' : name.slice(i + 1).toLowerCase(); }
  function h(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function toast(msg, type) {
    var t = h('div', 'toast ' + (type || ''), msg);
    el.toasts.appendChild(t);
    setTimeout(function () { t.remove(); }, type === 'error' ? 8000 : 4500);
  }
  function badgeColor(ext) {
    if (ext === 'pdf') return '#E5484D';
    if (['doc', 'docx', 'rtf', 'odt'].indexOf(ext) >= 0) return '#2F6FEB';
    if (['xls', 'xlsx', 'csv'].indexOf(ext) >= 0) return '#1F9D61';
    if (['ppt', 'pptx'].indexOf(ext) >= 0) return '#E8702A';
    if (cfgImage(ext)) return '#8B5CF6';
    return '#64748B';
  }
  function cfgImage(ext) { return ['jpg', 'jpeg', 'png', 'webp', 'bmp', 'tiff', 'tif'].indexOf(ext) >= 0; }
  function needsLO(ext) { return !cfg.libreoffice && cfg.officeExts.indexOf(ext) >= 0; }
  function post(url, body) {
    return fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: body ? { 'Content-Type': 'application/json' } : {},
      body: body ? JSON.stringify(body) : undefined
    });
  }
  function readError(res, fallback) {
    return res.json().then(function (d) { return d.error || fallback; }, function () { return fallback; });
  }

  // ---------- setup ----------
  document.getElementById('dzLimits').textContent =
    'Up to ' + cfg.maxFiles + ' files, ' + cfg.maxFileMB + ' MB each.';
  el.input.accept = cfg.allowed.map(function (e) { return '.' + e; }).join(',');
  if (!cfg.libreoffice) $('loBanner').hidden = false;
  post('/clear'); // a page refresh starts a clean batch; also removes orphaned server files
  loadHistory();

  // theme
  $('themeToggle').addEventListener('click', function () {
    var next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    try { localStorage.setItem('ff-theme', next); } catch (e) {}
  });
  // mobile nav
  var burger = $('navBurger'), links = $('navLinks');
  burger.addEventListener('click', function () {
    var open = links.classList.toggle('is-open');
    burger.setAttribute('aria-expanded', String(open));
  });
  links.addEventListener('click', function () { links.classList.remove('is-open'); burger.setAttribute('aria-expanded', 'false'); });

  // ---------- upload ----------
  el.browse.addEventListener('click', function (e) { e.stopPropagation(); el.input.click(); });
  el.addMore.addEventListener('click', function () { el.input.click(); });
  el.dropzone.addEventListener('click', function (e) { if (e.target !== el.input) el.input.click(); });
  el.dropzone.addEventListener('keydown', function (e) {
    if ((e.key === 'Enter' || e.key === ' ') && e.target === el.dropzone) { e.preventDefault(); el.input.click(); }
  });
  el.input.addEventListener('change', function () {
    if (el.input.files.length) uploadFiles(Array.prototype.slice.call(el.input.files));
    el.input.value = '';
  });
  function hasFiles(e) { return e.dataTransfer && Array.prototype.indexOf.call(e.dataTransfer.types || [], 'Files') >= 0; }
  ['dragenter', 'dragover'].forEach(function (t) {
    window.addEventListener(t, function (e) {
      if (!hasFiles(e)) return;
      e.preventDefault();
      el.dropzone.classList.add('is-over');
    });
  });
  ['dragleave', 'drop'].forEach(function (t) {
    window.addEventListener(t, function (e) {
      if (t === 'dragleave' && e.relatedTarget) return;
      el.dropzone.classList.remove('is-over');
    });
  });
  window.addEventListener('drop', function (e) {
    if (!hasFiles(e)) return;
    e.preventDefault();
    if (e.dataTransfer.files.length) uploadFiles(Array.prototype.slice.call(e.dataTransfer.files));
  });

  function uploadFiles(files) {
    if (state.converting) { toast('Wait for the current conversion to finish.', 'error'); return; }
    if (state.uploading) { toast('Another upload is still in progress.', 'error'); return; }
    var room = cfg.maxFiles - state.files.length;
    var valid = [];
    files.forEach(function (f) {
      var ext = extOf(f.name);
      if (cfg.allowed.indexOf(ext) < 0) { toast(f.name + ': .' + (ext || '?') + ' files are not supported.', 'error'); return; }
      if (f.size > cfg.maxFileMB * 1024 * 1024) { toast(f.name + ': larger than the ' + cfg.maxFileMB + ' MB limit.', 'error'); return; }
      if (f.size === 0) { toast(f.name + ': the file is empty.', 'error'); return; }
      if (valid.length >= room) { return; }
      valid.push(f);
    });
    if (valid.length < files.length && room <= 0) toast('You can add up to ' + cfg.maxFiles + ' files per batch.', 'error');
    if (!valid.length) return;

    var fd = new FormData();
    valid.forEach(function (f) { fd.append('files', f, f.name); });

    state.uploading = true;
    el.uploadProgress.hidden = false;
    el.uploadBar.style.width = '0%';
    el.uploadText.textContent = 'Uploading ' + valid.length + (valid.length === 1 ? ' file…' : ' files…');

    var xhr = new XMLHttpRequest();
    xhr.open('POST', '/upload');
    xhr.upload.onprogress = function (e) {
      if (!e.lengthComputable) return;
      var pct = Math.round(e.loaded / e.total * 100);
      el.uploadBar.style.width = pct + '%';
      el.uploadText.textContent = pct < 100 ? 'Uploading… ' + pct + '%' : 'Checking files…';
    };
    xhr.onload = function () {
      state.uploading = false;
      el.uploadProgress.hidden = true;
      var data = null;
      try { data = JSON.parse(xhr.responseText); } catch (e) {}
      if (xhr.status !== 200 || !data) {
        toast((data && data.error) || 'Upload failed. Please try again.', 'error');
        return;
      }
      data.files.forEach(function (m) {
        var f = valid[m.index];
        var entry = Object.assign({}, m, { file: f, error: null, thumb: null });
        if (['jpg', 'jpeg', 'png', 'webp', 'bmp'].indexOf(m.ext) >= 0) entry.thumb = URL.createObjectURL(f);
        state.files.push(entry);
      });
      data.rejected.forEach(function (r) { toast(r.name + ': ' + r.error, 'error'); });
      if (data.files.length) {
        toast(data.files.length + (data.files.length === 1 ? ' file added.' : ' files added.'), 'ok');
        var needs = data.files.filter(function (m) { return needsLO(m.ext); });
        if (needs.length) toast('LibreOffice is not installed, so ' + needs.length + ' of these files can\'t be converted yet.', 'error');
      }
      applySort();
      render();
      if (data.files.length) el.workspace.scrollIntoView({ behavior: 'smooth', block: 'start' });
    };
    xhr.onerror = function () {
      state.uploading = false;
      el.uploadProgress.hidden = true;
      toast('Could not reach the server. Is FileFusion still running?', 'error');
    };
    xhr.send(fd);
  }

  // ---------- list rendering ----------
  function pagesText(f) {
    if (f.pages == null) return 'pages unknown';
    var n = f.pages + (f.pages === 1 ? ' page' : ' pages');
    return f.exact ? n : '~' + n;
  }
  function svgIcon(path, size) {
    var s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    s.setAttribute('width', size || 18); s.setAttribute('height', size || 18);
    s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('fill', 'none');
    s.setAttribute('stroke', 'currentColor'); s.setAttribute('stroke-width', '2');
    s.setAttribute('stroke-linecap', 'round'); s.setAttribute('stroke-linejoin', 'round');
    s.setAttribute('aria-hidden', 'true');
    var p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    p.setAttribute('d', path); s.appendChild(p);
    return s;
  }
  var ICONS = {
    grip: 'M9 5h.01M9 12h.01M9 19h.01M15 5h.01M15 12h.01M15 19h.01',
    up: 'M6 15l6-6 6 6', down: 'M6 9l6 6 6-6', x: 'M6 6l12 12M18 6L6 18',
    eye: 'M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12zM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z'
  };
  function iconBtn(label, path, onClick, disabled) {
    var b = h('button', 'icon-btn sm');
    b.type = 'button'; b.setAttribute('aria-label', label); b.title = label;
    b.appendChild(svgIcon(path));
    b.disabled = !!disabled;
    b.addEventListener('click', onClick);
    return b;
  }
  function canPreview(f) {
    return ['pdf', 'jpg', 'jpeg', 'png', 'webp', 'bmp', 'txt', 'csv'].indexOf(f.ext) >= 0;
  }

  function render() {
    el.list.textContent = '';
    state.files.forEach(function (f, idx) {
      var li = h('li', 'file-row' + (f.error ? ' has-error' : ''));
      li.dataset.id = f.id;

      var handle = h('span', 'handle');
      handle.title = 'Drag to reorder';
      handle.appendChild(svgIcon(ICONS.grip, 20));
      handle.addEventListener('mousedown', function () { li.draggable = true; });
      handle.addEventListener('mouseup', function () { li.draggable = false; });

      var thumb = h('div', 'thumb');
      if (f.thumb) {
        var img = h('img'); img.alt = ''; img.src = f.thumb;
        img.onerror = function () { thumb.textContent = ''; thumb.appendChild(badge(f)); };
        thumb.appendChild(img);
      } else thumb.appendChild(badge(f));

      var info = h('div', 'file-info');
      info.appendChild(h('div', 'file-name', f.name)).title = f.name;
      var meta = h('div', 'file-meta');
      meta.appendChild(document.createTextNode('.' + f.ext.toUpperCase() + ' · ' + f.type_label + ' · ' + fmtSize(f.size) + ' · ' + pagesText(f)));
      if (needsLO(f.ext)) meta.appendChild(h('span', 'warn', ' · needs LibreOffice'));
      info.appendChild(meta);
      if (f.error) info.appendChild(h('div', 'file-err', f.error));

      var actions = h('div', 'file-actions');
      if (canPreview(f)) actions.appendChild(iconBtn('Preview ' + f.name, ICONS.eye, function () { openPreview(f); }));
      actions.appendChild(iconBtn('Move up', ICONS.up, function () { move(idx, -1); }, idx === 0));
      actions.appendChild(iconBtn('Move down', ICONS.down, function () { move(idx, 1); }, idx === state.files.length - 1));
      actions.appendChild(iconBtn('Remove ' + f.name, ICONS.x, function () { removeFile(f.id); }));

      li.appendChild(handle); li.appendChild(thumb); li.appendChild(info); li.appendChild(actions);
      attachDrag(li);
      el.list.appendChild(li);
    });
    updateStats();
    var any = state.files.length > 0;
    el.workspace.hidden = !any || !el.resultSection.hidden || state.converting;
    el.convert.disabled = !any || state.converting;
  }
  function badge(f) {
    var b = h('div', 'badge', f.ext.slice(0, 4));
    b.style.background = badgeColor(f.ext);
    return b;
  }
  function updateStats() {
    var total = 0, pages = 0, approx = false;
    state.files.forEach(function (f) {
      total += f.size;
      if (f.pages == null) approx = true; else pages += f.pages;
      if (!f.exact) approx = true;
    });
    el.statCount.textContent = state.files.length;
    el.statSize.textContent = fmtSize(total);
    el.statPages.textContent = (approx ? '~' : '') + pages;
  }

  // ---------- ordering ----------
  function move(i, d) {
    var j = i + d;
    if (j < 0 || j >= state.files.length) return;
    var t = state.files[i]; state.files[i] = state.files[j]; state.files[j] = t;
    setActiveSort(null);
    render();
  }
  function attachDrag(li) {
    li.addEventListener('dragstart', function (e) {
      li.classList.add('dragging');
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', li.dataset.id);
    });
    li.addEventListener('dragend', function () {
      li.classList.remove('dragging');
      li.draggable = false;
      var order = Array.prototype.map.call(el.list.children, function (n) { return n.dataset.id; });
      state.files.sort(function (a, b) { return order.indexOf(a.id) - order.indexOf(b.id); });
      setActiveSort(null);
      render();
    });
  }
  el.list.addEventListener('dragover', function (e) {
    var dragging = el.list.querySelector('.dragging');
    if (!dragging) return;
    e.preventDefault();
    var rows = Array.prototype.filter.call(el.list.children, function (n) { return n !== dragging; });
    var after = null, best = Number.NEGATIVE_INFINITY;
    rows.forEach(function (r) {
      var box = r.getBoundingClientRect();
      var offset = e.clientY - box.top - box.height / 2;
      if (offset < 0 && offset > best) { best = offset; after = r; }
    });
    if (after) el.list.insertBefore(dragging, after); else el.list.appendChild(dragging);
  });
  el.list.addEventListener('drop', function (e) { if (el.list.querySelector('.dragging')) e.preventDefault(); });

  var sortButtons = document.querySelectorAll('[data-sort]');
  function setActiveSort(key) {
    Array.prototype.forEach.call(sortButtons, function (b) {
      var on = b.dataset.sort === key;
      b.classList.toggle('is-active', on);
      b.setAttribute('aria-pressed', String(on));
      var base = b.dataset.label || (b.dataset.label = b.textContent.replace(/ [↑↓]$/, ''));
      b.textContent = on && key !== 'order' ? base + (state.sort.dir === 1 ? ' ↑' : ' ↓') : base;
    });
  }
  function applySort() {
    var k = state.sort.key, d = state.sort.dir;
    state.files.sort(function (a, b) {
      if (k === 'name') return d * a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' });
      if (k === 'size') return d * (a.size - b.size);
      return d * (a.seq - b.seq);
    });
    setActiveSort(k);
  }
  Array.prototype.forEach.call(sortButtons, function (b) {
    b.addEventListener('click', function () {
      var key = b.dataset.sort;
      state.sort.dir = state.sort.key === key && state.sort.dir === 1 ? -1 : 1;
      state.sort.key = key;
      applySort();
      render();
    });
  });

  // ---------- removing ----------
  function revoke(f) { if (f.thumb) URL.revokeObjectURL(f.thumb); }
  function removeFile(id) {
    var f = state.files.filter(function (x) { return x.id === id; })[0];
    if (!f) return;
    post('/remove/' + id);
    revoke(f);
    state.files = state.files.filter(function (x) { return x.id !== id; });
    render();
  }
  function clearAll(everything) {
    state.files.forEach(revoke);
    state.files = [];
    post('/clear', everything ? { everything: true } : undefined);
    render();
  }
  el.clearAll.addEventListener('click', function () { clearAll(false); });

  // ---------- settings ----------
  function resetSettings() {
    el.outName.value = 'Combined_Document.pdf';
    el.pageSize.value = 'a4';
    el.numbering.checked = false;
    document.querySelector('input[name="orientation"][value="auto"]').checked = true;
  }
  el.reset.addEventListener('click', resetSettings);
  el.outName.addEventListener('blur', function () {
    var v = el.outName.value.replace(/[<>:"\/\\|?*\x00-\x1f]/g, '').trim();
    if (!v) v = 'Combined_Document';
    if (!/\.pdf$/i.test(v)) v += '.pdf';
    el.outName.value = v;
  });

  // ---------- preview ----------
  var previewUrl = null;
  function openModal(title) {
    el.modalTitle.textContent = title;
    el.modalBody.textContent = '';
    el.modal.hidden = false;
    document.body.style.overflow = 'hidden';
    el.modalClose.focus();
  }
  function closeModal() {
    el.modal.hidden = true;
    el.modalBody.textContent = '';
    document.body.style.overflow = '';
    if (previewUrl) { URL.revokeObjectURL(previewUrl); previewUrl = null; }
  }
  function openPreview(f) {
    openModal(f.name);
    if (f.ext === 'pdf') {
      var fr = h('iframe'); fr.title = 'Preview of ' + f.name; fr.src = '/preview/' + f.id;
      el.modalBody.appendChild(fr);
    } else if (['jpg', 'jpeg', 'png', 'webp', 'bmp'].indexOf(f.ext) >= 0) {
      previewUrl = URL.createObjectURL(f.file);
      var im = h('img'); im.alt = f.name; im.src = previewUrl;
      el.modalBody.appendChild(im);
    } else if (f.ext === 'txt' || f.ext === 'csv') {
      f.file.slice(0, 30000).text().then(function (t) {
        var pre = h('pre', null, t + (f.size > 30000 ? '\n\n… preview shows the first part only' : ''));
        el.modalBody.appendChild(pre);
      });
    } else {
      el.modalBody.appendChild(h('div', 'nopreview', 'Preview isn\'t available for this format. It will still be converted and included.'));
    }
  }
  function openResultPreview(url) {
    openModal('Combined PDF');
    var fr = h('iframe'); fr.title = 'Preview of the combined PDF'; fr.src = url;
    el.modalBody.appendChild(fr);
  }
  el.modalClose.addEventListener('click', closeModal);
  el.modal.addEventListener('click', function (e) { if (e.target === el.modal) closeModal(); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !el.modal.hidden) closeModal(); });

  // ---------- conversion ----------
  el.convert.addEventListener('click', startConversion);

  function setBusy(busy) {
    state.converting = busy;
    el.convert.disabled = busy || !state.files.length;
    el.convert.textContent = busy ? 'CONVERTING…' : 'CONVERT TO PDF';
    el.addMore.disabled = busy; el.clearAll.disabled = busy; el.reset.disabled = busy;
  }
  function showProgress(show) {
    el.progressSection.hidden = !show;
    if (show) {
      el.workspace.hidden = true;
      el.progressSection.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  }
  function updateProgress(s) {
    el.progressBar.style.width = (s.percent || 0) + '%';
    el.progressMsg.textContent = s.message || '';
    el.progressCount.textContent = s.total ? Math.min(s.done + (s.state === 'running' && s.done < s.total ? 1 : 0), s.total) + ' of ' + s.total + ' files' : '';
  }

  function startConversion() {
    if (state.converting || !state.files.length) return;
    state.files.forEach(function (f) { f.error = null; });
    el.outName.dispatchEvent(new Event('blur'));
    setBusy(true);
    updateProgress({ percent: 2, message: 'Starting…', total: state.files.length, done: 0, state: 'running' });
    showProgress(true);

    post('/convert', {
      order: state.files.map(function (f) { return f.id; }),
      filename: el.outName.value,
      orientation: document.querySelector('input[name="orientation"]:checked').value,
      page_size: el.pageSize.value,
      numbering: el.numbering.checked
    }).then(function (res) {
      if (!res.ok) return readError(res, 'Could not start the conversion.').then(function (m) { throw new Error(m); });
      return res.json();
    }).then(function (d) { poll(d.job_id); })
      .catch(function (err) { failConversion(err.message || 'Could not start the conversion.', []); });
  }

  function poll(jobId) {
    fetch('/status/' + jobId, { credentials: 'same-origin' }).then(function (r) {
      if (!r.ok) throw new Error('Lost contact with the server.');
      return r.json();
    }).then(function (s) {
      updateProgress(s);
      if (s.state === 'running') return setTimeout(function () { poll(jobId); }, 500);
      if (s.state === 'done') return showResult(s.token);
      failConversion(s.message || 'The conversion failed.', s.errors || []);
    }).catch(function (err) { failConversion(err.message, []); });
  }

  function failConversion(message, errors) {
    errors.forEach(function (e) {
      var f = state.files.filter(function (x) { return x.id === e.id; })[0];
      if (f) f.error = e.message;
    });
    setBusy(false);
    showProgress(false);
    render();
    toast(message, 'error');
    var firstBad = el.list.querySelector('.has-error');
    if (firstBad) firstBad.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  function showResult(token) {
    fetch('/result/' + token + '?fragment=1', { credentials: 'same-origin' })
      .then(function (r) { if (!r.ok) throw new Error('Could not load the result.'); return r.text(); })
      .then(function (markup) {
        el.resultMount.innerHTML = markup;   // server-rendered, auto-escaped template
        state.files.forEach(revoke);
        state.files = [];
        setBusy(false);
        showProgress(false);
        el.workspace.hidden = true;
        el.resultSection.hidden = false;
        el.resultSection.scrollIntoView({ behavior: 'smooth', block: 'start' });
        loadHistory();
      })
      .catch(function (err) { failConversion(err.message, []); });
  }

  // result actions (buttons live in the server-rendered fragment)
  el.resultMount.addEventListener('click', function (e) {
    var a = e.target.closest('[data-action]');
    if (!a) return;
    var action = a.dataset.action;
    if (action === 'preview-result') { e.preventDefault(); openResultPreview(a.getAttribute('href')); }
    if (action === 'new-batch') {
      e.preventDefault();
      el.resultSection.hidden = true;
      el.resultMount.textContent = '';
      clearAll(false);
      resetSettings();
      document.getElementById('home').scrollIntoView({ behavior: 'smooth' });
    }
  });

  // ---------- history ----------
  function loadHistory() {
    fetch('/history', { credentials: 'same-origin' }).then(function (r) { return r.json(); }).then(function (d) {
      el.historyList.textContent = '';
      el.historySection.hidden = !d.items.length;
      d.items.forEach(function (it) {
        var li = h('li');
        li.appendChild(h('span', 'h-name', it.download_name));
        li.appendChild(h('span', 'h-meta', it.files + ' files · ' + it.pages + ' pages · ' + it.size_text));
        var a = h('a', 'btn btn-ghost', 'Download');
        a.href = '/download/' + it.filename; a.setAttribute('download', '');
        li.appendChild(a);
        el.historyList.appendChild(li);
      });
    }).catch(function () {});
  }

  render();
})();
