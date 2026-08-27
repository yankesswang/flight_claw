/* Background scan progress — the client half of the job queue.
 *
 * 刷新所有價格 used to be one long POST: the button spun, the page was hostage
 * to 273 sequential Google Flights round-trips, and a second click quietly
 * started a second scan. Now the POST returns a job id in milliseconds and this
 * module polls it, so the UI can show 完成數 / 失敗數 / 目前路線 and offer a
 * cancel — and a duplicate press just attaches to the running job.
 */

const JOB_POLL_MS = 1500;

let _jobTimer = null;
let _jobId = null;
let _jobListeners = [];

function onJobUpdate(fn) { _jobListeners.push(fn); }

function emitJob(job) { _jobListeners.forEach(fn => { try { fn(job); } catch (_) {} }); }

async function startRefresh(board = null) {
  const url = board && board !== '全部'
    ? `${API}/api/flights/check?board=${encodeURIComponent(board)}`
    : `${API}/api/flights/check`;
  try {
    const res = await fetch(url, { method: 'POST' });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || '排入掃描失敗');
    if (data.duplicate) {
      toast('已有掃描在執行中，改為顯示該任務進度', 'info');
    } else {
      toast('已排入背景掃描，可以繼續操作', 'success');
    }
    watchJob(data.job.id);
    return data.job;
  } catch (e) {
    toast(`排入掃描失敗：${e.message}`, 'error');
    return null;
  }
}

function watchJob(jobId) {
  _jobId = jobId;
  stopJobPolling();
  pollJob();
  _jobTimer = setInterval(pollJob, JOB_POLL_MS);
}

function stopJobPolling() {
  if (_jobTimer) { clearInterval(_jobTimer); _jobTimer = null; }
}

async function pollJob() {
  if (!_jobId) return;
  try {
    const res = await fetch(`${API}/api/jobs/${encodeURIComponent(_jobId)}`);
    if (!res.ok) { stopJobPolling(); return; }
    const job = await res.json();
    renderJobBar(job);
    emitJob(job);
    if (!job.active) {
      stopJobPolling();
      announceJobDone(job);
      // Tracked prices just changed underneath whatever is on screen.
      if (typeof loadTracked === 'function' && typeof _trackedLoadedOnce !== 'undefined' && _trackedLoadedOnce) {
        loadTracked();
      }
      if (typeof loadToday === 'function') loadToday();
    }
  } catch (_) {
    stopJobPolling();
  }
}

function announceJobDone(job) {
  if (job.status === 'cancelled') {
    toast(`掃描已取消（已完成 ${job.done} 筆）`, 'info');
    return;
  }
  if (job.failed) {
    toast(`掃描結束：成功 ${job.done} 筆、失敗 ${job.failed} 筆`, 'error', {
      timeout: 9000,
      action: { label: '看失敗原因', onClick: () => showJobErrors(job) },
    });
    return;
  }
  const skipped = job.skipped ? `，${job.skipped} 筆查無班次` : '';
  toast(`掃描完成：更新 ${job.done} 筆${skipped}`, 'success');
}

async function cancelCurrentJob() {
  if (!_jobId) return;
  try {
    await fetch(`${API}/api/jobs/${encodeURIComponent(_jobId)}/cancel`, { method: 'POST' });
    toast('已送出取消，目前這筆查完就會停下', 'info');
  } catch (e) {
    toast(`取消失敗：${e.message}`, 'error');
  }
}

function jobBarHost() {
  let host = document.getElementById('job-bar');
  if (!host) {
    host = document.createElement('div');
    host.id = 'job-bar';
    document.body.appendChild(host);
  }
  return host;
}

function renderJobBar(job) {
  const host = jobBarHost();
  if (!job || !job.active) {
    host.classList.remove('open');
    setTimeout(() => { if (!host.classList.contains('open')) host.innerHTML = ''; }, 250);
    return;
  }
  const failedChip = job.failed
    ? `<span class="job-chip job-chip-bad">失敗 ${job.failed}</span>` : '';
  const skippedChip = job.skipped
    ? `<span class="job-chip">查無 ${job.skipped}</span>` : '';
  host.innerHTML = `
    <div class="job-bar-inner">
      <div class="job-bar-head">
        <span class="spinner"></span>
        <strong>背景掃描中</strong>
        <span class="job-chip job-chip-ok">完成 ${job.done}</span>
        ${failedChip}${skippedChip}
        <span class="job-count">${job.processed}/${job.total}</span>
        <button class="btn btn-ghost btn-sm" onclick="cancelCurrentJob()">取消</button>
      </div>
      <div class="job-progress"><div class="job-progress-fill" style="width:${job.percent}%"></div></div>
      <div class="job-current">${job.current ? escapeHtml(job.current) : '準備中…'}</div>
    </div>`;
  host.classList.add('open');
}

function showJobErrors(job) {
  const rows = (job.errors || []).map(e => `
    <tr>
      <td>${escapeHtml(e.route || e.flight_id)}</td>
      <td><span class="cat-chip cat-${e.category}">${escapeHtml(e.category_label || e.category)}</span></td>
      <td class="muted-cell">${escapeHtml(e.message || '')}</td>
    </tr>`).join('');
  openModal({
    title: `掃描失敗項目（${(job.errors || []).length}）`,
    bodyHtml: `<div class="modal-scroll"><table class="mini-table">
        <thead><tr><th>路線</th><th>原因</th><th>細節</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="3">沒有失敗項目</td></tr>'}</tbody>
      </table></div>`,
    confirmLabel: '重跑失敗項目',
    cancelLabel: '關閉',
    onConfirm: () => { closeModal(true); retryFailedItems(); },
  });
}

async function retryFailedItems() {
  try {
    const res = await fetch(`${API}/api/jobs/retry-failed`, { method: 'POST' });
    const data = await res.json();
    if (!data.job) { toast(data.message || '沒有需要重跑的項目', 'info'); return; }
    toast(`已排入重跑 ${data.count} 條路線`, 'success');
    watchJob(data.job.id);
  } catch (e) {
    toast(`重跑失敗：${e.message}`, 'error');
  }
}

/* Reattach to a scan that is already running — a page reload mid-scan should
 * pick the progress bar back up rather than looking idle. */
async function resumeActiveJob() {
  try {
    const res = await fetch(`${API}/api/jobs/active`);
    const data = await res.json();
    if (data.job) watchJob(data.job.id);
  } catch (_) { /* status page will surface a dead API */ }
}
