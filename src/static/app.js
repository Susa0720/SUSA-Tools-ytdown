/* bilidown — S3-2 解析接入
   真实链路：POST /api/parse → 渲染骨架 → 分批 GET /api/quality 渐进填充
   画质、编码、码率、大小都要等 quality 回来才有值。 */

(function () {
  'use strict';

  var root = document.documentElement;

  /* ── 主题 ──────────────────────────────────────────
     箱子切日夜时用 runJavaScript 改 documentElement 的 data-theme
     和 --susa-* 三个变量。箱子自己那边有 800ms 过渡，工具是独立
     文档收不到那条规则，所以这里自己挂一份等长的过渡：切色瞬间
     给 body 加 .theming，800ms 后摘掉。常驻 transition 会让 hover
     也跟着变慢，所以只在切换的那一下挂。 */
  var THEME_MS = 800;
  var themeTimer = 0;
  function applyTheme(t, animate) {
    t = t || 'dark';
    if (document.body.dataset.theme === t) return;
    if (animate) {
      document.body.classList.add('theming');
      if (themeTimer) clearTimeout(themeTimer);
      themeTimer = setTimeout(function () {
        document.body.classList.remove('theming');
        themeTimer = 0;
      }, THEME_MS);
    }
    document.body.dataset.theme = t;
  }
  applyTheme(root.dataset.theme, false);
  new MutationObserver(function () {
    applyTheme(root.dataset.theme, true);
  }).observe(root, { attributes: true, attributeFilter: ['data-theme'] });

  /* ── DOM ──────────────────────────────────────────── */
  var $ = function (id) { return document.getElementById(id); };
  var el = {
    empty: $('empty'), head: $('lhead'), thead: $('thead'), body: $('tbody'),
    selAll: $('selall'), pstat: $('pstat'), psel: $('psel'),
    pfill: $('pfill'), ppct: $('ppct'), down: $('bdown'), stop: $('bstop'),
    cancel: $('bcancel'), parse: $('bparse'), url: $('iurl'),
    extra: $('bcancel'), out: $('ipath'), box: $('ddfmt'),
    ckcover: $('ckcover'), ckproxy: $('ckproxy'), fol: $('bfol'),
    title: $('htitle'), count: $('hcount'), max: $('hmax'), up: $('hup'),
    vip: $('hvip'), cover: $('cover'), hload: $('hload'),
    fade: $('fade'), qall: $('qall'),
    depbar: $('depbar'), deptxt: $('deptxt'), depretry: $('depretry'),
    mdir: $('mdir'), dpath: $('dpath'), dtree: $('dtree'), dtip: $('dtip'), dmenu: $('dmenu'),
    dmkdir: $('dmkdir'), drename: $('drename'), dok: $('dok'), dcancel: $('dcancel')
  };

  /* ── 状态 ─────────────────────────────────────────── */
  var S = {
    model: null,
    kind: '',
    rows: [],          // 每项：{it, q(quality结果), chosenId, custom}
    sel: new Set(),
    loading: false,
    token: 0,
    dl: { on: false, paused: false, rows: {}, timer: 0 }
  };

  /* ── 格式化 ───────────────────────────────────────── */
  function fmtSize(b) {
    if (!b) return '--';
    if (b >= 1 << 30) return (b / (1 << 30)).toFixed(2) + ' GB';
    if (b >= 1 << 20) return (b / (1 << 20)).toFixed(0) + ' MB';
    return (b / (1 << 10)).toFixed(0) + ' KB';
  }
  function fmtBr(bw) {
    if (!bw) return '--';
    return Math.round(bw / 1000) + 'k';
  }
  function fmtFps(f) {
    if (!f) return '--';
    var v = Math.round(f * 10) / 10;
    return String(v);
  }
  function fmtDur(s) {
    if (!s) return '--';
    var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
    return (h ? h + ':' : '') + (h ? String(m).padStart(2, '0') : m) + ':' + String(sec).padStart(2, '0');
  }

  /* ── 请求 ─────────────────────────────────────────── */
  function post(url, data) {
    return fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data)
    }).then(function (r) { return r.json(); });
  }
  function getJSON(url) {
    return fetch(url).then(function (r) { return r.json(); });
  }

  /* ── 解析 ─────────────────────────────────────────── */
  function doParse() {
    var url = (el.url.value || '').trim();
    if (!url) { flash('先把链接粘进来'); return; }
    if (S.loading) return;

    S.loading = true;
    S.token++;
    el.parse.disabled = true;
    el.parse.textContent = '解析中';
    el.pstat.textContent = '正在解析…';

    var myToken = S.token;
    post('/api/parse', { url: url }).then(function (res) {
      if (myToken !== S.token) return;
      el.parse.disabled = false;
      el.parse.textContent = '解析';
      if (!res.ok) {
        S.loading = false;
        el.pstat.textContent = '解析失败：' + (res.error || '未知错误');
        return;
      }
      S.loading = false;
      applyModel(res.model);
    }).catch(function (err) {
      S.loading = false;
      el.parse.disabled = false;
      el.parse.textContent = '解析';
      el.pstat.textContent = '解析失败：' + err;
    });
  }

  function applyModel(model) {
    S.loading = false;
    S.model = model;
    S.kind = model.kind;
    S.sel = new Set();
    S.dl.on = false;
    S.dl.paused = false;
    S.dl.rows = {};
    stopPoll();
    el.down.disabled = true;
    el.stop.disabled = true;
    el.stop.textContent = '停止';
    el.extra.hidden = true;
    el.pfill.style.width = '0%';
    el.ppct.textContent = '';
    S.rows = model.items.map(function (it) {
      return { it: it, q: null, chosenId: null, custom: false };
    });

    el.empty.hidden = true;
    el.head.hidden = false; el.thead.hidden = false; el.body.hidden = false;
    el.fade.hidden = false;

    el.title.textContent = model.title || '—';
    el.title.title = model.title || '';
    el.count.textContent = '共 ' + model.total + (model.kind === 'playlist' || model.kind === 'shorts' ? ' 个' : ' 集');
    el.max.textContent = '读取中';
    el.up.textContent = model.up || '—';

    if (model.vipCount > 0) {
      el.vip.hidden = false;
      el.vip.textContent = model.vipCount + ' 集需大会员';
    } else {
      el.vip.hidden = true;
    }

    if (model.cover) {
      var cv = String(model.cover).replace(/^http:\/\//, 'https://');
      el.cover.style.backgroundImage = 'url("/api/img?u=' + encodeURIComponent(cv) + '")';
      el.cover.classList.add('has-cover');
    } else {
      el.cover.style.backgroundImage = '';
      el.cover.classList.remove('has-cover');
    }

    renderRows();
    el.pstat.textContent = model.kind === 'playlist' ? '播放列表 · 共 ' + model.total + ' 个'
      : model.kind === 'shorts' ? 'Shorts · 共 ' + model.total + ' 个'
      : '单视频';

    el.hload.hidden = false;
    loadQuality(0);
  }

  /* ── 渐进拉画质 ───────────────────────────────────── */
  var CHUNK = 8;

  function loadQuality(start) {
    var my = S.token;
    if (start >= S.rows.length) {
      el.hload.hidden = true;
      updateMax();
      syncSummary();
      return;
    }
    var to = Math.min(start + CHUNK, S.rows.length);

    getJSON('/api/quality?from=' + start + '&to=' + to).then(function (res) {
      if (my !== S.token) return;
      if (!res.ok) { el.hload.hidden = true; return; }
      el.hload.textContent = '正在读取画质 ' + res.done + '/' + res.total;
      var ready = res.rows || [];
      var got = 0;
      ready.forEach(function (r) {
        var row = S.rows[r.i];
        if (!row || row.q) return;
        row.q = r;
        row.chosenId = r.best;
        got++;
      });
      if (got) { renderRows(); updateMax(); }
      if (ready.length >= to - start) {
        loadQuality(to);                        /* 这一段全好了，往后推 */
      } else {
        setTimeout(function () {                /* 后台还在解析，稍后再来看 */
          if (my === S.token) loadQuality(start);
        }, 900);
      }
    }).catch(function () {
      el.hload.textContent = '画质读取中断';
    });
  }

  function updateMax() {
    var best = null;
    S.rows.forEach(function (row) {
      if (!row.q || row.q.locked) return;
      (row.q.qualities || []).forEach(function (q) {
        if (!best || q.id > best.id) best = q;
      });
    });
    el.max.textContent = best ? best.label : '—';
  }

  /* ── 渲染 ─────────────────────────────────────────── */
  function dlOf(i) {
    var d = S.dl.rows[i];
    return (S.dl.on && d) ? d : null;
  }

  function stateOf(row, i) {
    var d = dlOf(i);
    if (d) return 'dl-' + d.state;
    if (!row.q) return 'loading';
    if (row.q.locked) return 'lock';
    return 'wait';
  }

  function lockText(note) {
    var n = String(note || '');
    if (!n) return '不可选';
    if (n.indexOf('机器人') >= 0) return '请求太密';
    if (n.indexOf('没有 1080p') >= 0) return '无 1080/720';
    if (n.indexOf('地区') >= 0) return '地区限制';
    if (n.indexOf('登录') >= 0 || n.indexOf('不公开') >= 0) return '需登录';
    if (n.indexOf('链接') >= 0) return '无链接';
    return '解析失败';
  }

  function renderRows() {
    var keep = el.body.scrollTop;
    var frag = document.createDocumentFragment();
    S.rows.forEach(function (row, i) {
      var it = row.it;
      var st = stateOf(row, i);
      var busy = st.indexOf('dl-') === 0;
      var r = document.createElement('div');
      r.className = 'row';
      r.dataset.i = i;

      var sel = document.createElement('span');
      sel.className = 'c-sel';
      var chk = document.createElement('i');
      chk.className = 'chk' + (S.sel.has(i) ? ' on' : '') + (st === 'lock' ? ' dis' : '');
      chk.dataset.act = 'sel';
      sel.appendChild(chk);

      var idx = document.createElement('span');
      idx.className = 'c-idx' + (it.cur ? ' cur' : '');
      idx.textContent = it.idx;
      if (it.cur) idx.title = '当前播放';

      var title = document.createElement('span');
      title.className = 'c-title' + (it.cur ? ' cur' : '');
      title.textContent = it.title;
      title.title = it.title + (it.duration ? '\n时长 ' + fmtDur(it.duration) : '');

      var qc = document.createElement('span');
      qc.className = 'c-q';
      var qbtn = document.createElement('button');
      qbtn.type = 'button';
      if (st === 'loading') {
        qbtn.className = 'qsel loading';
        qbtn.innerHTML = '<span class="qv">加载中…</span>';
      } else if (st === 'lock') {
        qbtn.className = 'qsel lock';
        qbtn.innerHTML = '<span class="qv">--</span>';
        qbtn.title = (row.q && row.q.note) || '';
      } else {
        var cur0 = pickQ(row);
        qbtn.className = 'qsel' + (row.custom ? ' custom' : '') + (busy ? ' frozen' : '');
        qbtn.innerHTML = '<span class="qv">' + (cur0 ? cur0.label : '--') + '</span><u>▾</u>';
        if (!busy) qbtn.dataset.act = 'q';
      }
      qc.appendChild(qbtn);

      var cur = (row.q && !row.q.locked) ? pickQ(row) : null;

      var code = document.createElement('span');
      code.className = 'c-code';
      code.textContent = cur ? cur.code : '--';

      var br = document.createElement('span');
      br.className = 'c-br';
      br.textContent = cur ? fmtBr(cur.bandwidth) : '--';

      var size = document.createElement('span');
      size.className = 'c-size';
      size.textContent = (st === 'lock') ? '--' : (cur ? fmtSize(curSize(row)) : '--');

      var stc = document.createElement('span');
      var map = {
        loading: ['st-wait', '加载中'],
        lock: ['st-lock', lockText(row.q && row.q.note)],
        wait: ['st-wait', '未下载'],
        'dl-queued': ['st-wait', '排队中'],
        'dl-run': ['st-run', (dlOf(i) ? dlOf(i).pct : 0) + '%'],
        'dl-merge': ['st-run', '合并中'],
        'dl-done': ['st-done', '已完成'],
        'dl-fail': ['st-fail', '失败']
      };
      var m = map[st] || map.wait;
      stc.className = 'c-st ' + m[0];
      stc.textContent = m[1];
      var di = dlOf(i);
      if (di && di.err) stc.title = di.err;

      [sel, idx, title, qc, code, br, size, stc].forEach(function (n) { r.appendChild(n); });
      frag.appendChild(r);
    });
    el.body.textContent = '';
    el.body.appendChild(frag);
    el.body.scrollTop = keep;
    syncSelAll();
  }

  function pickQ(row) {
    if (!row.q || !row.q.qualities) return null;
    var id = row.chosenId;
    for (var i = 0; i < row.q.qualities.length; i++) {
      if (+row.q.qualities[i].id === +id) return row.q.qualities[i];
    }
    return row.q.qualities[row.q.qualities.length - 1] || null;
  }

  function curSize(row) {
    var q = pickQ(row);
    if (!q) return 0;
    /* 服务端给了每档的实际字节数（视频）+ 共用的音轨字节数，直接相加最准 */
    if (q.size) return q.size + (row.q.asize || 0);
    var base = row.q.size || 0;
    var best = row.q.qualities[row.q.qualities.length - 1];
    if (!best || !best.bandwidth) return base;
    return base * (q.bandwidth / best.bandwidth);
  }

  /* ── 勾选 ─────────────────────────────────────────── */
  function syncSelAll() {
    var n = S.sel.size, all = S.rows.length;
    el.selAll.className = 'chk' + (n === 0 ? '' : (n === all ? ' on' : ' part'));
  }

  function syncSummary() {
    var n = S.sel.size, bytes = 0, unknown = false;
    S.sel.forEach(function (i) {
      var row = S.rows[i];
      if (!row) return;
      if (!row.q) { unknown = true; return; }
      if (row.q.locked) return;
      bytes += curSize(row);
    });
    el.psel.innerHTML = '已选 <b>' + n + '</b> 集 · 预估 ' +
      (n === 0 ? '—' : (unknown && bytes === 0 ? '计算中' : fmtSize(bytes)));
    el.down.disabled = n === 0;
  }

  /* ── 浮层 ─────────────────────────────────────────── */
  var pop = null;
  function closePop() {
    if (pop) { pop.remove(); pop = null; document.removeEventListener('mousedown', onDocDown, true); }
  }
  function onDocDown(e) { if (pop && !pop.contains(e.target)) closePop(); }

  function openPop(anchor, items, curId, onPick) {
    closePop();
    pop = document.createElement('div');
    pop.className = 'pop';
    items.forEach(function (it) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'popitem' + (it.v === curId ? ' on' : '');
      b.textContent = it.t;
      b.addEventListener('click', function () { onPick(it.v); closePop(); });
      pop.appendChild(b);
    });
    /* 挂到 #app 内、用 absolute：箱子若对页面做了缩放/裁剪，
       fixed 会以整页视口为基准，位置就会全跑到左边。 */
    var host = document.getElementById('app') || document.body;
    host.appendChild(pop);
    var hr = host.getBoundingClientRect();
    var rect = anchor.getBoundingClientRect();
    var w = pop.offsetWidth, h = pop.offsetHeight;
    var left = rect.left - hr.left;
    var top = rect.bottom - hr.top + 4;
    if (left + w > hr.width - 4) left = Math.max(4, hr.width - w - 4);
    if (top + h > hr.height - 4) top = rect.top - hr.top - h - 4;
    pop.style.position = 'absolute';
    pop.style.left = Math.max(4, left) + 'px';
    pop.style.top = Math.max(4, top) + 'px';
    setTimeout(function () { document.addEventListener('mousedown', onDocDown, true); }, 0);
  }

  /* ── 事件 ─────────────────────────────────────────── */
  el.body.addEventListener('click', function (e) {
    var rowEl = e.target.closest('.row');
    if (!rowEl) return;
    var i = +rowEl.dataset.i;
    var act = e.target.closest('[data-act]');
    if (!act) return;

    if (act.dataset.act === 'sel') {
      if (act.classList.contains('dis')) return;
      if (drag && drag.moved) return;
      S.sel.has(i) ? S.sel.delete(i) : S.sel.add(i);
      act.classList.toggle('on', S.sel.has(i));
      syncSelAll(); syncSummary();
      return;
    }

    if (act.dataset.act === 'q') {
      var row = S.rows[i];
      if (!row.q || !row.q.qualities) return;
      var items = row.q.qualities.slice().reverse().map(function (q) {
        return { v: q.id, t: q.label + '  ' + q.code + '  ' + q.w + '×' + q.h };
      });
      openPop(act, items, row.chosenId, function (v) {
        row.chosenId = +v;
        row.custom = true;
        renderRows(); syncSummary();
      });
    }
  });

  el.selAll.addEventListener('click', function () {
    if (!S.rows.length) return;
    var free = 0;
    S.rows.forEach(function (row) { if (!row.q || !row.q.locked) free++; });
    if (free && S.sel.size >= free) S.sel.clear();
    else S.rows.forEach(function (row, i) {
      if (!row.q || !row.q.locked) S.sel.add(i);
    });
    renderRows(); syncSummary();
  });

  /* 按住圆圈拖动批量选择：区间法，已选中的不会被反选 */
  var drag = null;

  function setSelRange(a, b, want) {
    var lo = Math.min(a, b), hi = Math.max(a, b), hit = false;
    for (var i = lo; i <= hi; i++) {
      var row = S.rows[i];
      if (!row || (row.q && row.q.locked)) continue;
      if (want ? !S.sel.has(i) : S.sel.has(i)) { hit = true; }
      if (want) S.sel.add(i); else S.sel.delete(i);
    }
    if (!hit) return false;
    var nodes = el.body.querySelectorAll('.row');
    for (var k = 0; k < nodes.length; k++) {
      var idx = +nodes[k].dataset.i;
      var c = nodes[k].querySelector('.chk');
      if (c) c.classList.toggle('on', S.sel.has(idx));
    }
    syncSelAll(); syncSummary();
    return true;
  }

  function autoScroll() {
    if (!drag || !drag.edge) return;
    el.body.scrollTop += drag.edge;
    var rowEl = document.elementFromPoint(drag.x, drag.y);
    var r = rowEl && rowEl.closest ? rowEl.closest('.row') : null;
    if (r) setSelRange(drag.anchor, +r.dataset.i, drag.want);
    drag.raf = requestAnimationFrame(autoScroll);
  }

  el.body.addEventListener('mousedown', function (e) {
    var chk = e.target.closest('.chk[data-act="sel"]');
    if (!chk) { drag = null; return; }
    var i = +chk.closest('.row').dataset.i;
    if (chk.classList.contains('dis')) { drag = null; return; }
    drag = { anchor: i, want: !S.sel.has(i), moved: false, dx: e.clientX, dy: e.clientY, x: e.clientX, y: e.clientY, edge: 0, raf: 0 };
  });

  document.addEventListener('mousemove', function (e) {
    if (!drag) return;
    drag.x = e.clientX; drag.y = e.clientY;
    if (!drag.moved) {
      if (Math.abs(e.clientX - drag.dx) < 4 && Math.abs(e.clientY - drag.dy) < 4) return;
      drag.moved = true;
    }
    var rowEl = document.elementFromPoint(e.clientX, e.clientY);
    var r = rowEl && rowEl.closest ? rowEl.closest('.row') : null;
    if (r) setSelRange(drag.anchor, +r.dataset.i, drag.want);

    var box = el.body.getBoundingClientRect();
    var near = e.clientY < box.top + 26 ? -14 : (e.clientY > box.bottom - 26 ? 14 : 0);
    if (near && !drag.edge) {
      drag.edge = near;
      drag.raf = requestAnimationFrame(autoScroll);
    } else if (!near && drag.edge) {
      drag.edge = 0;
      cancelAnimationFrame(drag.raf);
    }
  });

  document.addEventListener('mouseup', function () {
    if (drag && drag.raf) cancelAnimationFrame(drag.raf);    setTimeout(function () { drag = null; }, 0);
  });

  el.parse.addEventListener('click', doParse);
  el.url.addEventListener('keydown', function (e) { if (e.key === 'Enter') doParse(); });

  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape') return;
    closePop();
  });
  el.down.addEventListener('click', doDownload);

  /* 输出选项：保存封面 / 代理 / 封装格式 / 打开目录 */
  function toggleChk(node) {
    if (!node) return;
    node.className = (node.className.indexOf('on') >= 0) ? 'sw' : 'sw on';
  }
  el.ckcover.addEventListener('click', function () { toggleChk(el.ckcover); });
  el.ckproxy.addEventListener('click', function () {
    var on = el.ckproxy.className.indexOf('on') < 0;
    post('/api/proxy', { on: on }).then(function (r) {
      if (r && r.ok) {
        el.ckproxy.className = on ? 'sw on' : 'sw';
        el.ckproxy.title = '';
        flash(on ? '代理已启用' : '代理已关闭');
        return;
      }
      /* 失败就现问一次环境：用户可能刚在工具箱里把代理打开 */
      return fetch('/api/health').then(function (x) { return x.json(); }).then(function (h) {
        var have = !!(h && h.proxyHave);
        el.ckproxy.className = have ? 'sw' : 'sw dis';
        el.ckproxy.title = have ? '' : '工具箱里没开代理，这个开关用不了';
        flash(have ? '代理已就绪，再点一次开启' : ((r && r.error) || '代理不可用'));
      });
    }).catch(function () {
      flash('代理开关请求失败');
    });
  });

  el.box.addEventListener('click', function () {
    openPop(el.box, [{ v: 'mp4', t: 'mp4（推荐）' }, { v: 'mkv', t: 'mkv' }], boxFmt(), function (v) {
      el.box.innerHTML = (v === 'mkv' ? 'mkv' : 'mp4（推荐）') + '<u>▾</u>';
    });
  });

  /* 选文件夹：树形逐级展开，像资源管理器的目录树 */
  var DIR = { cur: '', drives: [], nodes: {}, open: {}, edit: null };

  var TRI_R = '<svg width="9" height="10.39" viewBox="0 0 9 10.39"><polygon points="0,0 9,5.195 0,10.39"/></svg>';
  var TRI_D = '<svg width="10.39" height="9" viewBox="0 0 10.39 9"><polygon points="0,0 10.39,0 5.195,9"/></svg>';

  function dirTalk(msg, bad) {
    el.dtip.textContent = msg || '可直接改路径，回车跳转';
    el.dtip.className = 'dtip' + (bad ? ' bad' : '');
  }

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function byId(id) { return document.getElementById(id); }

  /* 记住某个目录的子节点；已经加载过就不再请求 */
  function ensureLoaded(p) {
    if (!p) return Promise.resolve();
    var n = DIR.nodes[p];
    if (n && n.loaded) return Promise.resolve();
    if (n && n.loading) return n.loading;
    var rec = { dirs: [], loaded: false, loading: true, err: '' };
    DIR.nodes[p] = rec;
    rec.loading = post('/api/pickdir', { path: p }).then(function (r) {
      var ok = r && r.ok;
      rec.dirs = ok ? (r.dirs || []) : [];
      rec.err = ok ? '' : ((r && r.error) || '读不了这个文件夹');
      rec.loaded = true;
      rec.loading = false;
      if (ok && r.drives && !DIR.drives.length) DIR.drives = r.drives;
      paintTree();
    }).catch(function () {
      rec.loaded = true;
      rec.loading = false;
      rec.err = '读不了这个文件夹';
      paintTree();
    });
    return rec.loading;
  }

  function rowHtml(path, name, depth) {
    var on = path === DIR.cur ? ' on' : '';
    var open = !!DIR.open[path];
    var cls = 'dtw' + (open ? ' open' : '');
    return '<div class="dn' + on + '" data-d="' + depth + '" style="padding-left:' + (8 + depth * 16) + 'px" data-p="' + esc(path) + '">' +
      '<i class="' + cls + '" data-t="1">' + (open ? TRI_D : TRI_R) + '</i>' +
      '<span class="dnm">' + esc(name) + '</span></div>';
  }

  function noteHtml(text, depth, faint) {
    return '<div class="dn" data-d="' + depth + '" style="padding-left:' + (8 + depth * 16) + 'px">' +
      '<i class="dtw leaf">' + TRI_R + '</i>' +
      '<span class="dnm' + (faint ? ' faint' : '') + '">' + esc(text) + '</span></div>';
  }

  function editHtml(depth) {
    return '<div class="dn" data-d="' + depth + '" style="padding-left:' + (8 + depth * 16) + 'px">' +
      '<i class="dtw leaf">' + TRI_R + '</i>' +
      '<input class="dedit" id="dedit" value="' + esc(DIR.edit.name) + '" spellcheck="false" autocomplete="off"></div>';
  }

  function renderKids(out, p, depth) {
    if (DIR.edit && DIR.edit.kind === 'new' && DIR.edit.parent === p) out.push(editHtml(depth));
    var n = DIR.nodes[p];
    if (!n || (n.loading && !n.loaded)) { out.push(noteHtml('读取中…', depth, true)); return; }
    if (n.err) { out.push(noteHtml(n.err, depth, true)); return; }
    var kids = n.dirs || [];
    if (!kids.length) { out.push(noteHtml('（没有子文件夹）', depth, true)); return; }
    kids.forEach(function (c) {
      if (DIR.edit && DIR.edit.kind === 'rename' && DIR.edit.path === c.path) {
        out.push(editHtml(depth));
      } else {
        out.push(rowHtml(c.path, c.name, depth));
      }
      if (DIR.open[c.path]) renderKids(out, c.path, depth + 1);
    });
  }

  function paintTree() {
    var out = [];
    (DIR.drives || []).forEach(function (d) {
      out.push(rowHtml(d.path, d.name, 0));
      if (DIR.open[d.path]) renderKids(out, d.path, 1);
    });
    el.dtree.innerHTML = out.join('') || noteHtml('没有可用的磁盘', 0, true);
    el.dtree.style.paddingBottom = '';
    lastStick = [];
    var inp = byId('dedit');
    if (inp) setTimeout(function () { inp.focus(); inp.select(); }, 0);
    syncSticky();
  }

  /* 父级吸顶：滚动时顶层所在分支的祖先链各自粘在 depth×行高 处，
     滚到它本来该在的位置就自动归位（sticky 的默认行为） */
  var stickyRaf = 0;
  var lastStick = [];
  var smooth = { target: 0, anim: 0 };

  function syncSticky() {
    var list = el.dtree.children;
    var n = list.length;
    if (!n) { lastStick = []; return; }
    var st = el.dtree.scrollTop;
    /* 不能用 offsetTop：粘住的行 offsetTop 会变成"粘住之后"的位置，整列不再单调。
       行高固定，用序号算。 */
    var ROW = list[0].offsetHeight || 28;

    /* ends[i] = 这一行子树的结束行号（下一个层级不比它深的行）。
       用来判断"同级的上一块内容翻完了没有"。 */
    var ends = new Array(n);
    var stack = [];
    for (var i = 0; i < n; i++) {
      ends[i] = n;
      var di = parseInt(list[i].dataset.d, 10) || 0;
      while (stack.length && stack[stack.length - 1].d >= di) ends[stack.pop().i] = i;
      stack.push({ d: di, i: i });
    }

    /* 同名层已经被前面几个展开的兄弟占了几行，这一行就得往下让几行。 */
    var shift = new Array(n);
    var used = {};
    for (var s0 = 0; s0 < n; s0++) {
      var sd = parseInt(list[s0].dataset.d, 10) || 0;
      shift[s0] = Math.min(used[sd] || 0, 3);
      var sp = list[s0].dataset.p;
      if (sp && DIR.open[sp]) used[sd] = (used[sd] || 0) + 1;
    }

    var viewH = el.dtree.clientHeight;

    /* 算一遍整条链：谁是当前行、谁是祖先、谁在旁边陪锁、各自落在第几行。
       触发点由 wantOf(k) 给，两轮迭代收敛——先按层级估，再按真实落点校正。 */
    function solve(wantOf) {
      var picked = [];
      var idx = -1;
      if (st > 0) {
        for (var k = 0; k < n; k++) {
          if (st + wantOf(k) >= k * ROW) idx = k;
          else break;
        }
        if (idx >= 0) {
          var need = parseInt(list[idx].dataset.d, 10) || 0;
          for (var j = idx; j >= 0 && need >= 0; j--) {
            var row = list[j];
            var d = parseInt(row.dataset.d, 10) || 0;
            if (d !== need) continue;
            var p = row.dataset.p;
            if (p && DIR.open[p]) picked.push({ row: row, i: j, d: d });
            need = d - 1;
          }
        }
      }

      /* 陪锁：当前行往上，凡是展开着的文件夹都一起钉住，一个都不许让位。
         钉多了会把内容挤没——那是用户自己该关的事，不是程序该替他挤掉的事。
         上限只留一个防爆值，避免几十层全开时 DOM 爆掉。 */
      var extras = [];
      var maxPin = 40;
      if (idx >= 0) {
        for (var e = idx - 1; e >= 0 && picked.length + extras.length < maxPin; e--) {
          var ep = list[e].dataset.p;
          if (!ep || !DIR.open[ep]) continue;
          var ed = parseInt(list[e].dataset.d, 10) || 0;
          var dup = false;
          for (var b0 = 0; b0 < picked.length; b0++) if (picked[b0].i === e) { dup = true; break; }
          if (dup) continue;
          extras.push({ row: list[e], i: e, d: ed });
        }
      }

      /* 退出期：上一帧还钉着、这一帧掉出链，但还没滚出视口的，继续钉在原位。 */
      var items = picked.concat(extras);
      for (var a = 0; a < lastStick.length; a++) {
        var lo = lastStick[a];
        if (list[lo.i] !== lo.row) continue;
        var known = false;
        for (var b = 0; b < items.length; b++) if (items[b].i === lo.i) { known = true; break; }
        if (known) continue;
        var pos = lo.i * ROW - st;
        if (pos > -ROW && pos < viewH) items.push({ row: lo.row, i: lo.i, d: lo.d });
      }

      /* 落点贪心分配：按文档顺序从上往下，每行至少占一行，谁也别压谁。
         先剔掉已经被 paintTree 重建掉的老节点，它们还占着位会把后面的行挤到半空。 */
      items = items.filter(function (x) { return list[x.i] === x.row; });
      items.sort(function (x, y) { return x.i - y.i; });
      var next = 0, endAt = 0;
      for (var c = 0; c < items.length; c++) {
        var it = items[c];
        var want = (it.d + (shift[it.i] || 0)) * ROW;
        it.top = want < next ? next : want;
        next = it.top + ROW;
        if (it.top + ROW <= viewH + 1) endAt = c;   /* 分隔线只画在看得见的那行下面 */
      }
      return { items: items, endAt: endAt, idx: idx };
    }

    var r1 = solve(function (k) { return ((parseInt(list[k].dataset.d, 10) || 0) + shift[k]) * ROW; });

    /* 把第一轮的链排好序，数出"这一行前面已经有几行钉住了"，那就是它真正的落点。
       用落点当触发点，吸住的那一刻位置刚好对上，不会先吸住再往上挪。 */
    var ahead = new Array(n);
    var sorted1 = r1.items.slice().sort(function (x, y) { return x.i - y.i; });
    var cnt = 0, pp = 0;
    for (var kk = 0; kk < n; kk++) {
      while (pp < sorted1.length && sorted1[pp].i < kk) { cnt++; pp++; }
      ahead[kk] = cnt;
    }
    var r2 = solve(function (k) { return ahead[k] * ROW; });
    var items = r2.items;
    var endAt = r2.endAt;

    /* 增量更新：只动进出的那一两行，链没变就一行 DOM 都不写。
       整表清空再加会在拖动滚动条时反复触发布局，肉眼就是闪。 */
    for (var m = lastStick.length - 1; m >= 0; m--) {
      var old = lastStick[m];
      var still = false;
      for (var w = 0; w < items.length; w++) if (items[w].i === old.i) { still = true; break; }
      if (!still) {
        old.row.classList.remove('stick', 'stick-end');
        old.row.style.top = '';
        old.row.style.zIndex = '';
      }
    }
    /* 落点超出树区高度的行不挂 sticky：sticky 的 top 大过容器高会全部被压在底部叠成一坨，
       反正它们在视口外看不见，留在流里由 overflow 裁掉即可。 */
    for (var q = 0; q < items.length; q++) {
      var cur = items[q].row;
      var vis = items[q].top + ROW <= viewH + 1;
      if (!vis) {
        if (cur.classList.contains('stick')) {
          cur.classList.remove('stick', 'stick-end');
          cur.style.top = '';
          cur.style.zIndex = '';
        }
        continue;
      }
      if (!cur.classList.contains('stick')) {
        cur.classList.add('stick');
        cur.style.zIndex = String(20 - items[q].d);
      }
      var tv = items[q].top + 'px';
      if (cur.style.top !== tv) cur.style.top = tv;
      cur.classList.toggle('stick-end', q === endAt);
    }
    lastStick = items;
  }

  el.dtree.addEventListener('scroll', function () {
    if (stickyRaf) return;
    stickyRaf = requestAnimationFrame(function () {
      stickyRaf = 0;
      syncSticky();
    });
  });

  /* 滚轮平滑：接管 wheel，用缓动逼近目标位置，滚起来不再一卡一卡 */


  function smoothTick() {
    var cur = el.dtree.scrollTop;
    var diff = smooth.target - cur;
    if (Math.abs(diff) < 0.6) {
      el.dtree.scrollTop = smooth.target;
      syncSticky();
      smooth.anim = 0;
      return;
    }
    el.dtree.scrollTop = cur + diff * 0.42;
    syncSticky();   /* 同一帧内就把吸顶位置修正掉，等 scroll 事件会晚一帧，肉眼就是"弹一下" */
    smooth.anim = requestAnimationFrame(smoothTick);
  }

  el.dtree.addEventListener('wheel', function (e) {
    var dy = e.deltaY;
    if (e.deltaMode === 1) dy *= 28;
    else if (e.deltaMode === 2) dy *= el.dtree.clientHeight;
    e.preventDefault();
    if (!smooth.anim) smooth.target = el.dtree.scrollTop;
    var max = el.dtree.scrollHeight - el.dtree.clientHeight;
    smooth.target = Math.max(0, Math.min(max, smooth.target + dy));
    if (!smooth.anim) smooth.anim = requestAnimationFrame(smoothTick);
  }, { passive: false });

  function scrollToCur() {
    /* 不走 scrollIntoView：它会跟滚轮缓动打架，也会被上一次的滚动位置残留带偏 */
    if (smooth.anim) { cancelAnimationFrame(smooth.anim); smooth.anim = 0; }
    var rows = el.dtree.children;
    var ROW = rows.length ? (rows[0].offsetHeight || 28) : 28;
    for (var i = 0; i < rows.length; i++) {
      if (!rows[i].classList.contains('on')) continue;
      var viewH = el.dtree.clientHeight;
      var want = i * ROW - Math.round(viewH / 2) + Math.round(ROW / 2);
      var max = el.dtree.scrollHeight - viewH;
      want = Math.max(0, Math.min(max, want));
      smooth.target = want;
      el.dtree.scrollTop = want;
      syncSticky();
      return;
    }
    smooth.target = 0;
    el.dtree.scrollTop = 0;
    syncSticky();
  }

  /* 把一条完整路径逐级展开，让当前目录能看见 */
  function revealPath(p) {
    var parts = String(p || '').split('\\').filter(Boolean);
    if (!parts.length) return Promise.resolve();
    var acc = parts[0] + '\\';
    DIR.open[acc] = true;
    var jobs = [ensureLoaded(acc)];
    for (var i = 1; i < parts.length; i++) {
      acc = acc.replace(/\\$/, '') + '\\' + parts[i];
      DIR.open[acc] = true;
      jobs.push(ensureLoaded(acc));
    }
    return Promise.all(jobs).then(paintTree);
  }

  function parentOf(p) {
    var i = String(p).lastIndexOf('\\');
    return i > 0 ? String(p).slice(0, i) : '';
  }

  function nameOf(p) {
    var s = String(p).replace(/\\+$/, '');
    var i = s.lastIndexOf('\\');
    return i >= 0 ? s.slice(i + 1) : s;
  }

  function commitEdit() {
    var inp = byId('dedit');
    if (!inp || !DIR.edit) return;
    var ed = DIR.edit;
    var name = inp.value.trim();
    var url = ed.kind === 'new' ? '/api/mkdir' : '/api/rename';
    var body = ed.kind === 'new'
      ? { parent: ed.parent, name: name }
      : { path: ed.path, name: name };
    post(url, body).then(function (r) {
      if (!r || !r.ok) {
        dirTalk((r && r.error) || '操作失败', true);
        var again = byId('dedit');
        if (again) { again.focus(); again.select(); }
        return;
      }
      DIR.edit = null;
      if (ed.kind === 'rename' && DIR.open[ed.path]) {
        DIR.open[r.path] = true;
        delete DIR.open[ed.path];
      }
      if (ed.kind === 'new') DIR.open[ed.parent] = true;
      DIR.cur = r.path;
      el.dpath.value = r.path;
      el.dpath.classList.remove('bad');
      dirTalk(ed.kind === 'new' ? '已新建' : '已改名');
      delete DIR.nodes[ed.parent];
      ensureLoaded(ed.parent).then(function () { paintTree(); scrollToCur(); });
      paintTree();
    }).catch(function () { dirTalk('操作失败', true); });
  }

  function cancelEdit() {
    DIR.edit = null;
    dirTalk('');
    paintTree();
  }

  /* 展开/收起。
     收起时如果这一行正被吸顶钉着，它一失去吸顶资格就会回到静态位置（多半在视口上方），
     视觉上等于凭空消失。所以收起后按新序号把 scrollTop 补偿回去，让这一行原地不动，
     分隔线自然落到它的上一级。 */
  function toggleOpen(path) {
    /* 滚轮缓动正在跑就直接停下，否则刚算好的位置会被动画拽回去 */
    if (smooth.anim) { cancelAnimationFrame(smooth.anim); smooth.anim = 0; }
    smooth.target = el.dtree.scrollTop;
    var rows = el.dtree.children;
    var savedTop = null;
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].dataset.p === path) {
        savedTop = rows[i].getBoundingClientRect().top - el.dtree.getBoundingClientRect().top;
        break;
      }
    }
    if (DIR.open[path]) {
      delete DIR.open[path];
      paintTree();
      if (savedTop !== null) {
        var rows2 = el.dtree.children;
        var ROW = rows2.length ? (rows2[0].offsetHeight || 28) : 28;
        for (var k = 0; k < rows2.length; k++) {
          if (rows2[k].dataset.p === path) {
            /* 位置严格不变：想让这一行停在 savedTop，滚动位置就得是 k*ROW - savedTop。
               内容不够长时浏览器会把 scrollTop 夹到上限，那就先把尾部垫高，再设。 */
            var want = k * ROW - savedTop;
            var viewH = el.dtree.clientHeight;
            var pad = parseFloat(el.dtree.style.paddingBottom) || 0;
            var maxScroll = el.dtree.scrollHeight - viewH;
            if (want > maxScroll) {
              el.dtree.style.paddingBottom = (pad + (want - maxScroll)) + 'px';
            }
            el.dtree.scrollTop = Math.max(0, want);
            break;
          }
        }
      }
    } else {
      DIR.open[path] = true;
      ensureLoaded(path);
      paintTree();
    }
    syncSticky();
  }

  el.dtree.addEventListener('click', function (e) {
    var row = e.target.closest ? e.target.closest('.dn') : null;
    if (!row || row.querySelector('.dedit')) return;
    var p = row.dataset.p;
    if (!p) return;
    if (e.target.closest('.dtw')) {
      toggleOpen(p);
      return;
    }
    DIR.cur = p;
    el.dpath.value = p;
    el.dpath.classList.remove('bad');
    dirTalk('');
    paintTree();
  });

  /* 双击文件夹 = 直接采用它当下载路径，省一次点确认 */
  el.dtree.addEventListener('dblclick', function (e) {
    var row = e.target.closest ? e.target.closest('.dn') : null;
    if (!row || !row.dataset.p) return;
    DIR.cur = row.dataset.p;
    applyDir();
  });

  /* 编辑框回车提交、Esc 放弃；点外面也算提交 */
  el.dtree.addEventListener('keydown', function (e) {
    if (!e.target.classList || !e.target.classList.contains('dedit')) return;
    if (e.key === 'Enter') { e.preventDefault(); commitEdit(); }
    else if (e.key === 'Escape') { e.preventDefault(); cancelEdit(); }
  });

  /* 点编辑框以外的地方就算提交 */
  el.dtree.addEventListener('mousedown', function (e) {
    if (!DIR.edit) return;
    if (e.target.closest && e.target.closest('.dedit')) return;
    e.preventDefault();
    commitEdit();
  });

  /* 路径栏：可编辑，回车跳转 */
  el.dpath.addEventListener('keydown', function (e) {
    if (e.key !== 'Enter') return;
    e.preventDefault();
    var p = el.dpath.value.trim();
    post('/api/pickdir', { path: p }).then(function (r) {
      if (!r || !r.ok) {
        el.dpath.classList.add('bad');
        dirTalk((r && r.error) || '这个位置不存在', true);
        return;
      }
      el.dpath.classList.remove('bad');
      dirTalk('');
      DIR.cur = r.path;
      el.dpath.value = r.path;
      DIR.drives = r.drives && r.drives.length ? r.drives : DIR.drives;
      DIR.nodes[r.path] = { dirs: r.dirs || [], loaded: true, loading: false, err: '' };
      revealPath(r.path).then(function () { paintTree(); scrollToCur(); });
      paintTree();
    }).catch(function () {
      el.dpath.classList.add('bad');
      dirTalk('读不了这个位置', true);
    });
  });

  el.dmkdir.addEventListener('click', function () {
    if (!DIR.cur) { dirTalk('先选一个文件夹', true); return; }
    DIR.open[DIR.cur] = true;
    DIR.edit = { kind: 'new', parent: DIR.cur, name: '新建文件夹' };
    dirTalk('');
    ensureLoaded(DIR.cur).then(paintTree);
    paintTree();
  });

  el.drename.addEventListener('click', function () {
    if (!DIR.cur) { dirTalk('先选一个文件夹', true); return; }
    var parent = parentOf(DIR.cur);
    if (!parent) { dirTalk('盘符不能改名', true); return; }
    DIR.open[parent] = true;
    DIR.edit = { kind: 'rename', path: DIR.cur, parent: parent, name: nameOf(DIR.cur) };
    dirTalk('');
    ensureLoaded(parent).then(paintTree);
    paintTree();
  });

  el.fol.addEventListener('click', function () {
    var p = (el.out && el.out.value.trim()) || '';
    el.fol.classList.add('busy');
    post('/api/pickdir', { path: p }).then(function (r) {
      el.fol.classList.remove('busy');
      if (!r || !r.ok) { flash((r && r.error) || '这个位置不存在'); return; }
      DIR = { cur: r.path, drives: r.drives || [], nodes: {}, open: {}, edit: null };
      DIR.nodes[r.path] = { dirs: r.dirs || [], loaded: true, loading: false, err: '' };
      el.dpath.value = r.path;
      el.dpath.classList.remove('bad');
      dirTalk('');
      el.mdir.hidden = false;
      paintTree();
      revealPath(r.path).then(function () { paintTree(); scrollToCur(); });
    }).catch(function () {
      el.fol.classList.remove('busy');
      flash('读目录失败');
    });
  });

  el.dok.addEventListener('click', applyDir);
  el.dcancel.addEventListener('click', function () {
    DIR.edit = null;
    hideMenu();
    el.mdir.hidden = true;
  });
  el.mdir.addEventListener('mousedown', function (e) {
    if (e.target === el.mdir) { DIR.edit = null; hideMenu(); el.mdir.hidden = true; }
  });

  /* 采用当前目录并关窗：确认按钮和双击文件夹走同一条路 */
  function applyDir() {
    if (!DIR.cur) return;
    el.out.value = DIR.cur;
    rememberOut(DIR.cur);
    DIR.edit = null;
    hideMenu();
    el.mdir.hidden = true;
  }

  /* 右键菜单：重命名 / 删除（删除再点一次才执行） */
  var MENU = { path: '', mode: 'main', x: 0, y: 0 };

  function paintMenu() {
    var html;
    if (MENU.mode === 'del') {
      html = '<div class="mi" data-m="cancel">取消</div>' +
        '<div class="mi danger" data-m="delyes">确定删除</div>';
    } else {
      html = '<div class="mi" data-m="rename">重命名</div>' +
        '<div class="mi danger" data-m="del">删除</div>';
    }
    el.dmenu.innerHTML = html;
    el.dmenu.hidden = false;
    var box = el.mdir.querySelector('.mbox').getBoundingClientRect();
    var tree = el.dtree.getBoundingClientRect();
    var w = el.dmenu.offsetWidth;
    var h = el.dmenu.offsetHeight;
    var minTop = tree.top - box.top;
    var minLeft = tree.left - box.left;
    var maxLeft = tree.right - box.left - w - 4;
    var maxTop = tree.bottom - box.top - h - 4;
    var left = MENU.x - box.left;
    var top = MENU.y - box.top;
    if (left > maxLeft) left = maxLeft;
    if (left < minLeft) left = minLeft;
    if (top + h > tree.bottom - box.top - 4) top = top - h;
    if (top < minTop) top = minTop;
    if (top > maxTop) top = Math.max(minTop, maxTop);
    el.dmenu.style.left = Math.max(4, left) + 'px';
    el.dmenu.style.top = Math.max(4, top) + 'px';
  }

  function showMenu(x, y, path) {
    MENU.path = path;
    MENU.mode = 'main';
    MENU.x = x;
    MENU.y = y;
    paintMenu();
  }

  function hideMenu() {
    el.dmenu.hidden = true;
    MENU.path = '';
  }

  el.dtree.addEventListener('contextmenu', function (e) {
    var row = e.target.closest ? e.target.closest('.dn') : null;
    if (!row || !row.dataset.p) return;
    e.preventDefault();
    var p = row.dataset.p;
    DIR.cur = p;
    el.dpath.value = p;
    el.dpath.classList.remove('bad');
    DIR.edit = null;
    dirTalk('');
    paintTree();
    showMenu(e.clientX, e.clientY, p);
  });

  el.dmenu.addEventListener('click', function (e) {
    var mi = e.target.closest ? e.target.closest('.mi') : null;
    if (!mi) return;
    var act = mi.dataset.m;
    var p = MENU.path;
    if (act === 'cancel') { hideMenu(); return; }
    if (act === 'del') { MENU.mode = 'del'; paintMenu(); return; }
    if (act === 'rename') {
      hideMenu();
      var par = parentOf(p);
      if (!par) { dirTalk('盘符不能改名', true); paintTree(); return; }
      DIR.open[par] = true;
      DIR.edit = { kind: 'rename', path: p, parent: par, name: nameOf(p) };
      ensureLoaded(par).then(paintTree);
      paintTree();
      return;
    }
    if (act === 'delyes') {
      hideMenu();
      post('/api/rmdir', { path: p }).then(function (r) {
        if (!r || !r.ok) { dirTalk((r && r.error) || '删不掉', true); return; }
        var par = parentOf(p);
        delete DIR.nodes[par];
        delete DIR.open[p];
        if (DIR.cur === p) { DIR.cur = par; el.dpath.value = par; }
        dirTalk('已删除');
        ensureLoaded(par).then(function () { paintTree(); scrollToCur(); });
        paintTree();
      }).catch(function () { dirTalk('删不掉', true); });
    }
  });

  document.addEventListener('mousedown', function (e) {
    if (el.dmenu.hidden) return;
    if (e.target.closest && e.target.closest('#dmenu')) return;
    hideMenu();
  });

  /* 保存路径记忆：存后端（%LOCALAPPDATA%\bilidown\settings.json）。
     放 localStorage 没用——箱子每次给随机端口，origin 变了存储就是空的。 */
  function rememberOut(p) {
    p = (p || '').trim();
    if (!p) return;
    post('/api/settings', { out: p }).catch(function () { });
  }

  (function () {
    function useDefault() {
      post('/api/pickdir', { path: '' }).then(function (r) {
        if (r && r.ok && !el.out.value) {
          el.out.value = r.path;
          rememberOut(r.path);
        }
      }).catch(function () { });
    }
    getJSON('/api/settings').then(function (r) {
      var saved = (r && r.settings && r.settings.out) || '';
      if (!saved) return useDefault();
      // 上次的目录可能已经被删了，先校验再填
      return post('/api/pickdir', { path: saved }).then(function (v) {
        if (v && v.ok) {
          el.out.value = v.path;
        } else {
          useDefault();
        }
      });
    }).catch(useDefault);

    el.out.addEventListener('change', function () { rememberOut(el.out.value); });
    el.out.addEventListener('blur', function () { rememberOut(el.out.value); });
  })();

  /* 统一画质：作用于已选行 */
  el.qall.addEventListener('click', function () {
    var sel = Array.from(S.sel);
    var pool = (sel.length ? sel : S.rows.map(function (_, i) { return i; }));
    var seen = {}, order = [];
    pool.forEach(function (i) {
      var row = S.rows[i];
      if (!row.q || row.q.locked) return;
      row.q.qualities.forEach(function (q) {
        if (!seen[q.id]) { seen[q.id] = q; order.push(q); }
      });
    });
    if (!order.length) { flash('还没有可用的画质信息'); return; }
    order.sort(function (a, b) { return b.id - a.id; });
    var items = order.map(function (q) { return { v: q.id, t: q.label + '  ' + q.code + '  ' + q.w + '×' + q.h }; });
    openPop(el.qall, items, null, function (v) {
      pool.forEach(function (i) {
        var row = S.rows[i];
        if (!row.q || row.q.locked) return;
        var hit = null;
        row.q.qualities.forEach(function (q) { if (+q.id === +v) hit = q; });
        if (hit) { row.chosenId = hit.id; row.custom = false; }
      });
      renderRows(); syncSummary();
    });
  });

  /* ── 下载 ─────────────────────────────────────────── */
  function fmtSpeed(bps) {
    if (!bps || bps < 1) return '0 KB/s';
    if (bps >= 1048576) return (bps / 1048576).toFixed(1) + 'M/s';
    return Math.round(bps / 1024) + 'K/s';
  }

  function fmtNum(b) {
    b = b || 0;
    if (b >= 1073741824) return (b / 1073741824).toFixed(2) + 'G';
    if (b >= 1048576) return (b / 1048576).toFixed(0) + 'M';
    return Math.round(b / 1024) + 'K';
  }

  function collectSel() {
    var out = [];
    S.sel.forEach(function (i) {
      var row = S.rows[i];
      if (!row || !row.q || row.q.locked) return;
      var q = pickQ(row);
      out.push({
        i: i,
        title: row.it.title,
        qn: q ? q.id : (row.q.best || 0),
        size: Math.round(curSize(row))
      });
    });
    out.sort(function (a, b) { return a.i - b.i; });
    return out;
  }

  function boxFmt() {
    var t = (el.box && el.box.textContent) || '';
    return t.indexOf('mkv') >= 0 ? 'mkv' : 'mp4';
  }

  function coverOn() {
    return !!(el.ckcover && el.ckcover.className.indexOf('on') >= 0);
  }

  function doDownload() {
    if (S.dl.on) return;
    var items = collectSel();
    if (!items.length) return flash('没有可下载的集');
    var body = {
      items: items,
      out: (el.out && el.out.value.trim()) || '',
      box: boxFmt(),
      cover: coverOn(),
      coverUrl: (S.model && S.model.cover) || '',
      season: (S.model && S.model.title) || ''
    };
    el.down.disabled = true;
    post('/api/dl/start', body).then(function (res) {
      if (!res || !res.ok) {
        el.down.disabled = false;
        return flash((res && res.error) || '启动失败');
      }
      S.dl.on = true;
      S.dl.paused = false;
      S.dl.rows = {};
      el.stop.disabled = false;
      el.stop.textContent = '停止';
      el.extra.hidden = true;
      applyStatus(res.st);
      startPoll();
    }).catch(function (err) {
      el.down.disabled = false;
      flash('启动失败：' + err);
    });
  }

  function applyStatus(st) {
    if (!st) return;
    if (st.rows) {
      st.rows.forEach(function (r) { S.dl.rows[r.i] = r; });
      renderRows();
    }
    var pct = st.size ? Math.min(100, Math.round(st.got * 100 / st.size)) : 0;
    el.pfill.style.width = pct + '%';
    el.ppct.textContent = st.total ? (st.done >= st.total ? '完成' : pct + '%') : '';
    if (st.paused) {
      el.pstat.textContent = '已暂停 · 第 ' + (st.cur ? st.cur.i + 1 : (st.done || 0) + 1) + ' 集';
      el.pstat.style.color = 'var(--muted)';
    } else if (st.total && st.done >= st.total) {
      el.pstat.textContent = '下载完成';
      el.pstat.style.color = '';
    } else if (st.cur) {
      el.pstat.textContent = '第 ' + (st.done + 1) + '/' + st.total + ' 集 · ' +
        fmtNum(st.got) + '/' + (st.size ? fmtNum(st.size) : '--') + ' · ' + fmtSpeed(st.speed);
      el.pstat.style.color = '';
    } else {
      el.pstat.textContent = st.msg || '等待开始';
      el.pstat.style.color = '';
    }
    if (st.total && st.done >= st.total) {
      el.down.disabled = false;
      el.stop.disabled = true;
      el.extra.hidden = true;
      stopPoll();
      S.dl.on = false;
      S.dl.paused = false;
    }
  }

  function startPoll() {
    stopPoll();
    S.dl.timer = setInterval(function () {
      getJSON('/api/dl/status').then(function (r) {
        if (r && r.ok) applyStatus(r.st);
      }).catch(function () { });
    }, 500);
  }

  function stopPoll() {
    if (S.dl.timer) { clearInterval(S.dl.timer); S.dl.timer = 0; }
  }

  /* 停止 ⇄ 继续 */
  el.stop.addEventListener('click', function () {
    var to = S.dl.paused ? 'resume' : 'pause';
    post('/api/dl/' + to, {}).then(function (r) {
      if (!r || !r.ok) return;
      S.dl.paused = (to === 'pause');
      el.stop.textContent = S.dl.paused ? '继续' : '停止';
      el.extra.hidden = !S.dl.paused;
      applyStatus(r.st);
    });
  });

  el.extra.addEventListener('click', function () {
    post('/api/dl/cancel', {}).then(function (r) {
      stopPoll();
      S.dl.on = false;
      S.dl.paused = false;
      S.dl.rows = {};
      el.stop.textContent = '停止';
      el.stop.disabled = true;
      el.extra.hidden = true;
      el.down.disabled = S.sel.size === 0;
      el.pfill.style.width = '0%';
      el.ppct.textContent = '';
      el.pstat.textContent = '已取消';
      el.pstat.style.color = 'var(--muted)';
      renderRows();
    });
  });

  function flash(msg) {
    el.pstat.textContent = msg;
    el.pstat.style.color = 'var(--err)';
    setTimeout(function () { el.pstat.style.color = ''; }, 1800);
  }

  /* 依赖三件套：缺什么就说缺什么，补进 bin\ 之后点重试 */
  function applyDeps(j) {
    var d = (j && j.deps) || {};
    var miss = d.missing || [];
    if (!miss.length) {
      el.deptxt.textContent = '';
      el.depbar.hidden = true;
      return;
    }
    el.deptxt.textContent = '缺少 ' + miss.join('、') + '，把对应文件放进 bin\\ 目录后点重试';
    el.depbar.hidden = false;
  }

  function checkDeps(hit) {
    var req = hit ? post('/api/deps', {}) : fetch('/api/deps').then(function (r) {
      return r.json();
    });
    return req.then(applyDeps).catch(function () { /* 忽略 */ });
  }

  el.depretry.addEventListener('click', function () {
    el.deptxt.textContent = '正在重新检测…';
    checkDeps(true);
  });

  /* 开机问一次环境：有没有代理、有没有 ffmpeg */
  fetch('/api/health').then(function (r) { return r.json(); }).then(function (h) {
    if (!h) return;
    if (!h.proxyHave) {
      el.ckproxy.className = 'sw dis';
      el.ckproxy.title = '工具箱里没开代理，这个开关用不了';
    } else {
      /* 有代理地址就默认开着：YouTube 直连拿不到东西 */
      el.ckproxy.className = h.proxyOn ? 'sw on' : 'sw';
    }
  }).catch(function () { /* 忽略 */ });

  /* 初始：空态 */
  el.pstat.textContent = '等待开始';
  checkDeps();
})();
