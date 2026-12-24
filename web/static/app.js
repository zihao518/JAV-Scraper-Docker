(() => {
  const $ = (id) => document.getElementById(id);
  let snapshot = { tasks: [], settings: {}, running: 0, queued: 0, cleanup_candidates: [] };
  let filter = 'all', selectedId = null, es = null, browseState = { root: 'media', path: '', selection: new Set() };

  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const fmtSize = (n) => n > 1073741824 ? (n / 1073741824).toFixed(2) + ' GB' : (n / 1048576).toFixed(1) + ' MB';

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
      ...opts,
    });
    let data = {};
    try { data = await res.json(); } catch (_) {}
    if (res.status === 401 && data.auth_required) { showLogin(); throw new Error('未登录'); }
    if (!res.ok) throw new Error(data.error || `请求失败 (${res.status})`);
    return data;
  }
  const post = (path, body) => api(path, { method: 'POST', body: JSON.stringify(body || {}) });
  const put = (path, body) => api(path, { method: 'PUT', body: JSON.stringify(body || {}) });

  let toastTimer;
  function toast(msg, isError = false) {
    const el = $('toast');
    el.textContent = msg;
    el.style.borderColor = isError ? 'var(--red)' : 'var(--gold)';
    el.classList.remove('hidden');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add('hidden'), 3200);
  }
  function run(fn, successMsg) {
    Promise.resolve().then(fn).then((r) => {
      if (successMsg) toast(typeof successMsg === 'function' ? successMsg(r) : successMsg);
    }).catch((e) => toast(e.message, true));
  }
  function showLogin() {
    if (es) { es.close(); es = null; }
    $('app').classList.add('hidden');
    $('login-overlay').classList.remove('hidden');
    $('login-password').focus();
  }
  function showApp(data) {
    $('login-overlay').classList.add('hidden');
    $('app').classList.remove('hidden');
    applySnapshot(data);
    connectSSE();
  }

  // ==================== 状态与 SSE ====================
  function applySnapshot(data) {
    if (!data || !data.tasks) return;
    snapshot = data;
    renderTable();
    renderPreview();
    $('task-count').textContent = `共 ${data.tasks.length} 项 · 运行 ${data.running} · 排队 ${data.queued}`;
  }
  function connectSSE() {
    if (es) es.close();
    es = new EventSource('/api/events');
    const dot = $('sse-status');
    es.onopen = () => { dot.textContent = '● 实时已连接'; dot.className = 'sse-dot on'; };
    es.onerror = () => { dot.textContent = '● 重连中'; dot.className = 'sse-dot off'; };
    const onData = (ev) => {
      try {
        const payload = JSON.parse(ev.data);
        applySnapshot(payload.snapshot || payload);
      } catch (_) {}
    };
    es.addEventListener('snapshot', (ev) => { try { applySnapshot(JSON.parse(ev.data)); } catch (_) {} });
    es.addEventListener('tasks_changed', onData);
    es.addEventListener('progress', onData);
  }

  // ==================== 任务列表 ====================
  function statusClass(status) {
    if (status.includes('已整理成功')) return 'st-ok';
    if (status.includes('失败') || status.includes('异常') || status.includes('找不到')) return 'st-fail';
    if (status.includes('刮削') || status.includes('整理') || status.includes('开始') || status.includes('准备')) return 'st-run';
    return '';
  }
  function matchesFilter(t) {
    const kw = $('search').value.trim().toUpperCase();
    if (kw && !t.code.toUpperCase().includes(kw) && !t.display_path.toUpperCase().includes(kw)) return false;
    const s = t.status;
    if (filter === 'pending') return ['等待中', '番号待补充', '已刮削(未整理)', '已取消'].includes(s);
    if (filter === 'running') return /正在|开始执行|准备中/.test(s);
    if (filter === 'success') return s === '已整理成功';
    if (filter === 'failed') return /失败|异常|找不到/.test(s);
    return true;
  }
  function renderTable() {
    const body = $('task-body');
    const list = snapshot.tasks.filter(matchesFilter);
    $('empty-hint').classList.toggle('hidden', list.length > 0);
    body.innerHTML = list.map((t, i) => {
      const running = /正在|开始执行|准备中/.test(t.status);
      const progress = t.progress_text ? `<div class="muted small">${esc(t.progress_text)}</div>` : '';
      return `<tr data-id="${esc(t.id)}" class="${selectedId === t.id ? 'selected' : ''}">
        <td class="muted">${String(i + 1).padStart(2, '0')}</td>
        <td class="path" title="${esc(t.display_path)}">${t.virtual ? '🎬 ' : ''}${esc(t.display_path)}${t.extra_count ? ` <span class="muted small">(+${t.extra_count} 分段)</span>` : ''}</td>
        <td class="code"><input type="text" value="${esc(t.code)}" data-code="${esc(t.id)}" placeholder="补充番号"></td>
        <td class="status-cell"><span class="${statusClass(t.status)}">${esc(t.status_text)}</span>${running ? '<div class="bar"><i></i></div>' : ''}${progress}</td>
        <td><div class="row-ops">
          <button class="btn" data-act="player" data-code="${esc(t.code)}" title="在线试看">▶</button>
          ${t.code ? `<button class="btn" data-act="undo" data-code="${esc(t.code)}" title="撤销整理">↩</button>` : ''}
          <button class="btn" data-act="delete" title="移除任务">✕</button>
        </div></td>
      </tr>`;
    }).join('');
  }
  function renderPreview() {
    const pane = $('preview-pane');
    const t = snapshot.tasks.find((x) => x.id === selectedId);
    if (!t || !t.detail) {
      pane.innerHTML = `<div class="preview-empty">${t ? '正在等待刮削数据...' : '选中左侧任务查看刮削详情'}</div>`;
      return;
    }
    const d = t.detail;
    const cover = d.cover_url ? `<img class="poster" src="/api/image?url=${encodeURIComponent(d.cover_url)}" alt="poster">` : '<div class="poster-missing">暂无封面</div>';
    const tags = (d.tags || []).slice(0, 12).map((x) => `<span class="tag">${esc(x)}</span>`).join('');
    const actors = (d.actors || []).map((x) => `<span class="tag">${esc(x)}</span>`).join('');
    const magnets = (d.magnets || []).slice(0, 5).map((m) => `<div class="preview-link">${esc(m)}</div>`).join('');
    pane.innerHTML = `${cover}
      <div class="preview-title">${esc(d.title || t.code)}</div>
      <div class="muted small">${esc(t.code)} · ${esc(d.date || '')} · ${esc(d.maker || d.publisher || '')} · 评分 ${esc(d.rating || '')}</div>
      <div class="preview-meta">${actors}${tags}</div>
      <div class="preview-plot">${esc(d.plot || '')}</div>
      ${t.organized_path ? `<div class="small muted">整理后路径：<code>${esc(t.organized_path)}</code></div>` : ''}
      ${magnets}
      <div class="preview-actions">
        <button class="btn gold" data-act="player" data-code="${esc(t.code)}">▶ 在线试看</button>
        ${t.code ? `<button class="btn" data-act="undo" data-code="${esc(t.code)}">↩ 撤销整理</button>` : ''}
      </div>`;
  }

  // ==================== 目录浏览 ====================
  async function loadBrowse() {
    const params = new URLSearchParams({ root: browseState.root, path: browseState.path });
    try {
      const data = await api('/api/browse?' + params);
      browseState.path = data.path;
      $('browse-path').innerHTML = `<button class="btn" id="btn-up" ${data.parent === null ? 'disabled' : ''}>⬆ 上级</button> &nbsp; /${browseState.root}/${esc(data.path === '.' ? '' : data.path)}`;
      const up = $('btn-up');
      if (up) up.onclick = () => { browseState.path = data.parent || ''; loadBrowse(); };
      const items = [
        ...data.dirs.map((d) => ({ ...d, dir: true })),
        ...data.files.map((f) => ({ ...f, dir: false })),
      ];
      $('browse-list').innerHTML = items.length ? items.map((it) => `
        <div class="browse-item">
          <input type="checkbox" data-path="${esc(it.path)}" ${browseState.selection.has(it.path) ? 'checked' : ''}>
          <span>${it.dir ? '📁' : '🎬'} ${esc(it.name)}</span>
          <span class="size">${it.dir ? '目录' : fmtSize(it.size)}</span>
          ${it.dir ? `<button class="btn" data-enter="${esc(it.path)}">进入</button>` : ''}
        </div>`).join('') : '<div class="empty-hint">此目录为空</div>';
      $('browse-list').querySelectorAll('[data-enter]').forEach((b) => {
        b.onclick = () => { browseState.path = b.dataset.enter; loadBrowse(); };
      });
      $('browse-list').querySelectorAll('input[type=checkbox]').forEach((cb) => {
        cb.onchange = () => {
          if (cb.checked) browseState.selection.add(cb.dataset.path);
          else browseState.selection.delete(cb.dataset.path);
          updateBrowseSelection();
        };
      });
      updateBrowseSelection();
    } catch (e) { toast(e.message, true); }
  }
  function updateBrowseSelection() {
    $('browse-selection').textContent = browseState.selection.size ? `已选择 ${browseState.selection.size} 项（目录将递归扫描视频）` : '未选择';
  }
  function openBrowse() {
    browseState.selection.clear();
    document.querySelectorAll('.browse-tabs .pill').forEach((p) => p.classList.toggle('active', p.dataset.root === browseState.root));
    $('browse-modal').classList.remove('hidden');
    loadBrowse();
  }


  // ==================== 输出目录选择 ====================
  let outputPickerPath = '';
  let outputPickerRoot = '';
  async function loadOutputPicker() {
    try {
      const data = await api('/api/browse?' + new URLSearchParams({ root: 'output', path: outputPickerPath }));
      outputPickerPath = data.path === '.' ? '' : data.path;
      outputPickerRoot = data.root_path || '';
      const abs = outputPickerPath ? `${outputPickerRoot}/${outputPickerPath}` : outputPickerRoot;
      $('output-picker-path').innerHTML = `<button class="btn" id="btn-output-up" ${data.parent === null ? 'disabled' : ''}>⬆ 上级</button> &nbsp; ${esc(abs)}`;
      const up = $('btn-output-up');
      if (up) up.onclick = () => { outputPickerPath = data.parent === '.' ? '' : (data.parent || ''); loadOutputPicker(); };
      $('output-picker-list').innerHTML = data.dirs.length ? data.dirs.map((d) => `
        <div class="browse-item">
          <span>📁 ${esc(d.name)}</span>
          <span class="size">目录</span>
          <button class="btn" data-enter-output="${esc(d.path)}">进入</button>
        </div>`).join('') : '<div class="empty-hint">此目录下没有子目录，可直接选择此目录</div>';
      $('output-picker-list').querySelectorAll('[data-enter-output]').forEach((b) => {
        b.onclick = () => { outputPickerPath = b.dataset.enterOutput; loadOutputPicker(); };
      });
    } catch (e) { toast(e.message, true); }
  }
  function openOutputPicker() {
    const picker = $('output-picker');
    if (!picker.classList.contains('hidden')) { picker.classList.add('hidden'); return; }
    outputPickerPath = '';
    // 浮层用 fixed 定位到浏览按钮上方，避免被设置弹窗的滚动区裁剪
    const row = document.querySelector('.output-dir-row').getBoundingClientRect();
    picker.style.left = row.left + 'px';
    picker.style.width = row.width + 'px';
    picker.style.bottom = (window.innerHeight - row.top + 8) + 'px';
    picker.classList.remove('hidden');
    loadOutputPicker();
  }

  // ==================== 设置 ====================
  function fillSettings(s) {
    $('set-output-dir').value = s.output_dir || '';
    $('set-template').value = s.rename_template || '';
    $('set-conflict').value = s.conflict_resolution || 'keep_both';
    $('set-concurrency').value = s.scrape_concurrency ?? 3;
    $('set-rate').value = s.rate_limit_interval ?? 1.0;
    $('set-samples').checked = !!s.download_samples;
    $('set-subtitle-tag').checked = !!s.write_subtitle_tag;
    const p = s.proxy || {};
    $('set-proxy-enabled').checked = !!p.enabled;
    $('set-proxy-scheme').value = p.scheme || 'http';
    $('set-proxy-host').value = p.host || '';
    $('set-proxy-port').value = p.port || '';
    $('set-proxy-user').value = p.username || '';
    $('set-proxy-pass').value = p.password || '';
    $('set-proxy-strict').checked = p.strict !== false;
  }
  function collectProxy() {
    return {
      enabled: $('set-proxy-enabled').checked,
      scheme: $('set-proxy-scheme').value,
      host: $('set-proxy-host').value.trim(),
      port: Number($('set-proxy-port').value || 0),
      username: $('set-proxy-user').value.trim(),
      password: $('set-proxy-pass').value,
      strict: $('set-proxy-strict').checked,
    };
  }
  async function openSettings() {
    const s = await api('/api/settings');
    fillSettings(s);
    const c = await api('/api/cookie');
    $('set-cookie').value = c.cookie || '';
    $('settings-modal').classList.remove('hidden');
  }
  function saveBasic() {
    return put('/api/settings', {
      output_dir: $('set-output-dir').value.trim(),
      rename_template: $('set-template').value.trim(),
      conflict_resolution: $('set-conflict').value,
      scrape_concurrency: Number($('set-concurrency').value),
      rate_limit_interval: Number($('set-rate').value),
      download_samples: $('set-samples').checked,
      write_subtitle_tag: $('set-subtitle-tag').checked,
      proxy: collectProxy(),
    });
  }

  // ==================== 清理空目录 ====================
  async function openCleanup() {
    const data = await api('/api/cleanup/candidates');
    const dirs = data.dirs || [];
    $('cleanup-body').innerHTML = dirs.length
      ? `<div class="proxy-note">以下原视频父目录在整理后已为空，勾选后将安全删除（只删真空目录，不递归）。</div>` +
        dirs.map((d) => `<label class="switch"><input type="checkbox" value="${esc(d)}" checked> <span><code>${esc(d)}</code></span></label>`).join('')
      : '<div class="muted">当前没有待清理的空目录（完成整理后自动盘点）。</div>';
    $('btn-confirm-cleanup').disabled = !dirs.length;
    $('cleanup-modal').classList.remove('hidden');
  }

  // ==================== 事件绑定 ====================
  $('login-form').onsubmit = async (e) => {
    e.preventDefault();
    $('login-error').textContent = '';
    try {
      await post('/api/login', { password: $('login-password').value });
      $('login-password').value = '';
      const s = await api('/api/auth/status');
      showApp(await api('/api/state'));
    } catch (err) { $('login-error').textContent = err.message; }
  };
  $('btn-logout').onclick = () => run(async () => { await post('/api/logout'); showLogin(); });
  $('btn-scrape').onclick = () => run(() => post('/api/scrape', { force: false }), (r) => `已投递 ${r.queued} 个刮削任务`);
  $('btn-organize').onclick = () => run(() => post('/api/organize', {}), (r) => `已投递 ${r.queued} 个整理任务`);
  $('btn-retry').onclick = () => run(() => post('/api/retry', {}), (r) => `已重试 ${r.queued} 个失败任务`);
  $('btn-clear').onclick = () => { if (confirm('确定清空任务列表？不会删除已归档文件。')) run(() => post('/api/clear'), '列表已清空'); };
  $('btn-browse').onclick = openBrowse;
  $('btn-browse-output').onclick = openOutputPicker;
  $('btn-pick-output').onclick = () => {
    $('set-output-dir').value = outputPickerPath ? `${outputPickerRoot}/${outputPickerPath}` : outputPickerRoot;
    $('output-picker').classList.add('hidden');
  };
  $('btn-close-output-picker').onclick = () => $('output-picker').classList.add('hidden');
  document.addEventListener('click', (e) => {
    const picker = $('output-picker');
    if (picker.classList.contains('hidden')) return;
    if (!e.target.closest('.output-dir-row')) picker.classList.add('hidden');
  });
  $('btn-settings').onclick = () => run(openSettings);
  $('btn-cleanup').onclick = () => run(openCleanup);

  $('btn-virtual').onclick = () => {
    const code = $('virtual-code').value.trim();
    if (!code) return toast('请输入番号', true);
    run(async () => { await post('/api/virtual', { code }); $('virtual-code').value = ''; }, '已添加虚拟任务并开始刮削');
  };
  $('virtual-code').onkeydown = (e) => { if (e.key === 'Enter') $('btn-virtual').click(); };
  $('search').oninput = renderTable;
  $('filter-pills').onclick = (e) => {
    if (!e.target.classList.contains('pill')) return;
    document.querySelectorAll('#filter-pills .pill').forEach((p) => p.classList.remove('active'));
    e.target.classList.add('active');
    filter = e.target.dataset.filter;
    renderTable();
  };

  // 表格行点击 / 双击编辑番号 / 操作按钮
  $('task-body').onclick = async (e) => {
    const btn = e.target.closest('[data-act]');
    if (btn) {
      e.stopPropagation();
      const act = btn.dataset.act;
      if (act === 'player') {
        const code = btn.dataset.code;
        if (!code) return toast('请先补充番号', true);
        window.open(`/player/?code=${encodeURIComponent(code)}`, '_blank');
      } else if (act === 'undo') {
        if (!confirm(`确定撤销番号 ${btn.dataset.code} 的整理落盘？`)) return;
        run(() => post('/api/undo', { code: btn.dataset.code }), (r) => r.message || '撤销完成');
      } else if (act === 'delete') {
        run(() => api('/api/task/' + encodeURIComponent(btn.closest('tr').dataset.id), { method: 'DELETE' }), '任务已移除');
      }
      return;
    }
    const tr = e.target.closest('tr');
    if (tr) { selectedId = tr.dataset.id; renderTable(); renderPreview(); }
  };
  $('task-body').ondblclick = (e) => {
    const input = e.target.closest('input[data-code]');
    if (input) { input.focus(); input.select(); }
  };
  $('task-body').onchange = (e) => {
    const input = e.target.closest('input[data-code]');
    if (!input) return;
    const code = input.value.trim().toUpperCase();
    run(() => api('/api/task/' + encodeURIComponent(input.dataset.code), { method: 'PATCH', body: JSON.stringify({ code }) }),
        code ? '已更新番号并重新刮削' : '已清空番号');
  };

  // 目录浏览
  document.querySelectorAll('.browse-tabs .pill').forEach((p) => {
    p.onclick = () => {
      browseState.root = p.dataset.root; browseState.path = ''; browseState.selection.clear();
      document.querySelectorAll('.browse-tabs .pill').forEach((x) => x.classList.remove('active'));
      p.classList.add('active'); loadBrowse();
    };
  });
  $('btn-import-selected').onclick = () => {
    const paths = [...browseState.selection];
    if (!paths.length) return toast('请先勾选文件或目录', true);
    run(async () => {
      const r = await post('/api/import', { paths });
      $('browse-modal').classList.add('hidden');
      browseState.selection.clear();
      toast(`已导入 ${r.added} 项，自动刮削 ${r.scraping} 项`);
    });
  };

  // 设置标签页与保存
  $('settings-tabs').onclick = (e) => {
    if (!e.target.classList.contains('pill')) return;
    document.querySelectorAll('#settings-tabs .pill').forEach((p) => p.classList.remove('active'));
    e.target.classList.add('active');
    document.querySelectorAll('.tab-panel').forEach((p) => p.classList.add('hidden'));
    $('tab-' + e.target.dataset.tab).classList.remove('hidden');
  };
  $('btn-browse-output').onclick = () => { browseState.root = 'output'; browseState.path = ''; browseState.selection.clear(); openBrowse(); };
  $('btn-save-basic').onclick = () => run(() => saveBasic(), '基础设置已保存');
  const testProxy = async () => {
    $('proxy-status').textContent = '正在测试...';
    const r = await post('/api/proxy/test', { proxy: collectProxy() });
    $('proxy-status').textContent = r.message;
    $('proxy-status').style.color = r.ok ? 'var(--green)' : 'var(--red)';
    return r;
  };
  $('btn-save-proxy').onclick = () => run(async () => {
    const cfg = collectProxy();
    await put('/api/settings', { proxy: cfg });
    if (cfg.enabled) {
      await testProxy();
      return '代理设置已保存并即时生效';
    }
    $('proxy-status').textContent = '代理已关闭';
    $('proxy-status').style.color = '';
    return '代理设置已保存并即时生效';
  });
  $('btn-test-proxy').onclick = () => run(testProxy, (r) => r.message);
  $('btn-save-cookie').onclick = () => run(() => put('/api/cookie', { cookie: $('set-cookie').value }), 'Cookie 已保存');
  $('btn-save-pw').onclick = () => run(() => post('/api/password', {
    old_password: $('set-old-pw').value, new_password: $('set-new-pw').value
  }), (r) => { $('set-old-pw').value = ''; $('set-new-pw').value = ''; return r.message; });
  $('btn-confirm-cleanup').onclick = () => {
    const dirs = [...document.querySelectorAll('#cleanup-body input:checked')].map((c) => c.value);
    run(async () => {
      const r = await post('/api/cleanup', { dirs });
      $('cleanup-modal').classList.add('hidden');
      toast(`已删除 ${r.removed} 个空目录`);
    });
  };
  document.querySelectorAll('[data-close]').forEach((b) => {
    b.onclick = () => $(b.dataset.close).classList.add('hidden');
  });

  // 启动：检查登录态
  (async () => {
    try {
      const s = await api('/api/auth/status');
      if (s.authenticated) showApp(await api('/api/state'));
      else showLogin();
    } catch (_) { showLogin(); }
  })();
})();
