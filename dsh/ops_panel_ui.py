"""Self-contained zero-CDN HTML view for the SOAI Ops Panel (Superagent-style attention + live lanes)."""

PANEL_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>SOAI Ops Panel · 大飞运行态看板</title>
<style>
  :root { --bg:#0d1117; --card:#161b22; --border:#30363d; --text:#e6edf3; --muted:#8b949e;
          --ok:#3fb950; --warn:#d29922; --err:#f85149; --accent:#58a6ff; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
         background:var(--bg); color:var(--text); line-height:1.5; }
  header { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:12px;
           padding:16px 24px; border-bottom:1px solid var(--border); background:#0b0f14; }
  header h1 { margin:0; font-size:18px; font-weight:600; }
  .meta { font-size:12px; color:var(--muted); display:flex; gap:12px; flex-wrap:wrap; align-items:center; }
  .pill { display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; border:1px solid var(--border); }
  .pill.ok { color:var(--ok); border-color:rgba(63,185,80,.4); }
  .pill.warn { color:var(--warn); border-color:rgba(210,153,34,.4); }
  .pill.err { color:var(--err); border-color:rgba(248,81,73,.4); }
  main { max-width:1320px; margin:0 auto; padding:20px 24px 48px; display:grid; gap:20px; }
  .grid-4 { display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:14px; }
  .card { background:var(--card); border:1px solid var(--border); border-radius:10px; padding:14px 16px; }
  .card h2 { margin:0 0 10px; font-size:14px; color:var(--muted); font-weight:600; display:flex; justify-content:space-between; }
  .big { font-size:28px; font-weight:700; }
  .sub { font-size:12px; color:var(--muted); margin-top:4px; }
  .bar { height:6px; background:#21262d; border-radius:4px; overflow:hidden; margin-top:8px; }
  .bar > i { display:block; height:100%; background:var(--accent); transition:width .25s; }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th, td { text-align:left; padding:8px 10px; border-bottom:1px solid var(--border); vertical-align:top; }
  th { color:var(--muted); font-weight:500; font-size:12px; }
  code { font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-size:12px; color:#c9d1d9; }
  .empty { color:var(--muted); font-size:13px; padding:10px 0; }
  .btn { background:#21262d; color:var(--text); border:1px solid var(--border); border-radius:6px;
         padding:4px 10px; font-size:12px; cursor:pointer; }
  .btn:hover { border-color:var(--accent); }
</style>
</head>
<body>
<header>
  <h1>SOAI Ops Panel · 大飞运行态看板</h1>
  <div class="meta">
    <span id="versions">加载中...</span>
    <span id="dirBadge" class="pill">目录</span>
    <span id="quotaBadge" class="pill">额度</span>
    <span id="updatedAt">--</span>
    <button class="btn" onclick="refresh()">立即刷新</button>
  </div>
</header>
<main>
  <section class="grid-4" id="lanes"></section>
  <section class="grid-4" id="attentionCounts"></section>
  <section class="card">
    <h2><span>运行中任务 (Running Jobs)</span><span id="runningCount">0</span></h2>
    <div id="runningTable"></div>
  </section>
  <section class="card">
    <h2><span>待人介入 · 未核销回执 (Pending Effects)</span><span id="effectsCount">0</span></h2>
    <div id="effectsTable"></div>
  </section>
  <section class="card">
    <h2><span>阻塞事项 (Blocked ERP Tasks)</span><span id="blockedCount">0</span></h2>
    <div id="blockedTable"></div>
  </section>
  <section class="card">
    <h2><span>待办 / 异常邮件台账 (Open Mail Work)</span><span id="mailCount">0</span></h2>
    <div id="mailTable"></div>
  </section>
  <section class="card">
    <h2><span>等待中事项 (Waiting ERP Tasks)</span><span id="waitingCount">0</span></h2>
    <div id="waitingTable"></div>
  </section>
  <section class="card">
    <h2><span>近期失败任务 (Recent Failed Jobs)</span><span id="failedCount">0</span></h2>
    <div id="failedTable"></div>
  </section>
</main>
<script>
const params = new URLSearchParams(location.search);
const key = params.get('key') || '';
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmtTime = ms => ms ? new Date(ms).toLocaleString('zh-CN', {hour12:false}) : '-';
function table(cols, rows, emptyText) {
  if (!rows || !rows.length) return `<div class="empty">${emptyText}</div>`;
  return `<table><thead><tr>${cols.map(c=>`<th>${c[0]}</th>`).join('')}</tr></thead><tbody>` +
    rows.map(r => `<tr>${cols.map(c=>`<td>${c[1](r)}</td>`).join('')}</tr>`).join('') + `</tbody></table>`;
}
async function refresh() {
  try {
    const url = '/work/ops/summary' + (key ? '?key=' + encodeURIComponent(key) : '');
    const res = await fetch(url, {headers: key ? {'X-COO-Key': key} : {}});
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const d = await res.json();
    const rt = d.runtime || {};
    document.getElementById('versions').textContent =
      `Node ${rt.node||'-'} · dsh ${rt.dsh_agent||'-'} · Cordis ${rt.cordis||'-'} · ${rt.model||'-'} · Subagent:${rt.subagents_enabled?'ON':'OFF'} · Py:${rt.python_exec_enabled?'ON':'OFF'}`;
    const dir = d.directory || {};
    const db = document.getElementById('dirBadge');
    db.textContent = dir.fresh ? `目录正常 (${Math.round((dir.age_ms||0)/1000)}s)` : '目录过期';
    db.className = 'pill ' + (dir.fresh ? 'ok' : 'err');
    const qb = document.getElementById('quotaBadge');
    qb.textContent = d.health?.quota_paused ? '模型额度暂停' : '模型正常';
    qb.className = 'pill ' + (d.health?.quota_paused ? 'err' : 'ok');
    document.getElementById('updatedAt').textContent = '更新于 ' + fmtTime(d.generated_at);

    const laneMeta = [['chat','交互优先池 (Chat)'],['mail','专属邮箱池 (Mail)'],['background','后台续办池 (Background)'],['review','整点统筹池 (Review)']];
    document.getElementById('lanes').innerHTML = laneMeta.map(([k,label]) => {
      const l = d.lanes?.[k] || {active:0,slots:0,queued:0};
      const pct = l.slots ? Math.min(100, Math.round(l.active / l.slots * 100)) : 0;
      const w = d.start_waits?.[k];
      const sec = ms => Math.round((ms||0)/1000) + 's';
      const wait = w ? `近24h 开始 ${w.count} 件 · 等待中位 ${sec(w.p50_ms)} · 95% ${sec(w.p95_ms)} · 最长 ${sec(w.max_ms)} · 超30s ${w.over_30s} 件` : '近24h 无记录';
      const mode = k === 'review' && d.review_mode === 'observe' ? ' · 观察模式' : '';
      return `<div class="card"><h2><span>${label}${mode}</span><span>排队 ${l.queued}</span></h2>
        <div class="big">${l.active} / ${l.slots}</div>
        <div class="bar"><i style="width:${pct}%"></i></div>
        <div style="margin-top:8px;font-size:12px;opacity:.75">${wait}</div></div>`;
    }).join('');

    const att = d.attention || {};
    const counts = [
      ['未核销回执', (att.pending_effects||[]).length, 'err'],
      ['阻塞事项', (att.blocked_tasks||[]).length, 'warn'],
      ['待办邮件', (att.open_mail_work||[]).length, 'warn'],
      ['等待事项 / 打开总数', `${(att.waiting_tasks||[]).length} / ${d.health?.open_tasks_total ?? 0}`, 'ok'],
    ];
    document.getElementById('attentionCounts').innerHTML = counts.map(([t,v,cls]) =>
      `<div class="card"><h2><span>${t}</span></h2><div class="big" style="color:var(--${(typeof v==='number'&&v===0)?'ok':cls})">${v}</div></div>`
    ).join('');

    document.getElementById('runningCount').textContent = (d.running_jobs||[]).length;
    document.getElementById('runningTable').innerHTML = table([
      ['车道', r=>`<span class="pill">${esc(r.lane)}</span>`],
      ['来源', r=>esc(r.source)],
      ['事件', r=>`<code>${esc(r.event_id)}</code>`],
      ['尝试', r=>esc(r.attempts)],
      ['租约剩余', r=>Math.round((r.lease_remaining_ms||0)/1000)+'s'],
    ], d.running_jobs, '当前无运行中任务');

    document.getElementById('effectsCount').textContent = (att.pending_effects||[]).length;
    document.getElementById('effectsTable').innerHTML = table([
      ['操作 ID', r=>`<code>${esc((r.operation_id||'').slice(0,12))}</code>`],
      ['工具', r=>`<code>${esc(r.tool)}</code>`],
      ['事项', r=>esc(r.task_no||'-')],
      ['Job 状态', r=>esc(r.job_state||'-')],
      ['持续时长', r=>Math.round((r.age_ms||0)/1000)+'s'],
    ], att.pending_effects, '无未核销回执（健康）');

    document.getElementById('blockedCount').textContent = (att.blocked_tasks||[]).length;
    document.getElementById('blockedTable').innerHTML = table([
      ['任务号', r=>`<code>${esc(r.task_no)}</code>`],
      ['标题', r=>esc(r.title)],
      ['负责人', r=>esc(r.owner)],
      ['下一步/障碍', r=>esc(r.next_step)],
      ['连续阻塞轮次', r=>esc(r.blocked_rounds)],
    ], att.blocked_tasks, '无阻塞事项');

    document.getElementById('mailCount').textContent = (att.open_mail_work||[]).length;
    document.getElementById('mailTable').innerHTML = table([
      ['状态', r=>`<span class="pill ${r.state==='failed'?'err':'warn'}">${esc(r.state)}</span>`],
      ['主题', r=>esc(r.subject)],
      ['关联编号', r=>`<code>${esc((r.business_refs||[]).join(', ')||'-')}</code>`],
      ['摘要', r=>esc(r.summary)],
      ['更新时间', r=>fmtTime(r.updated_at)],
    ], att.open_mail_work, '无待办或异常邮件');

    document.getElementById('waitingCount').textContent = (att.waiting_tasks||[]).length;
    document.getElementById('waitingTable').innerHTML = table([
      ['任务号', r=>`<code>${esc(r.task_no)}</code>`],
      ['标题', r=>esc(r.title)],
      ['负责人', r=>esc(r.owner)],
      ['等待对象', r=>esc(r.waiting_on)],
      ['下次跟进', r=>fmtTime(r.next_run)],
    ], att.waiting_tasks, '无等待中事项');

    document.getElementById('failedCount').textContent = (att.recent_failed_jobs||[]).length;
    document.getElementById('failedTable').innerHTML = table([
      ['车道', r=>esc(r.lane)],
      ['来源', r=>esc(r.source)],
      ['事件', r=>`<code>${esc(r.event_id)}</code>`],
      ['原因', r=>esc(r.error)],
      ['时间', r=>fmtTime(r.run_at)],
    ], att.recent_failed_jobs, '无失败任务');
  } catch (e) {
    document.getElementById('updatedAt').textContent = '刷新失败: ' + e.message;
  }
}
refresh();
setInterval(refresh, 10000);
</script>
</body>
</html>
"""
