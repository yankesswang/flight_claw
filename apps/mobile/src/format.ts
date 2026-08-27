export function twd(n?: number | null): string {
  if (n == null || Number.isNaN(n)) return '—';
  return `NT$${Math.round(n).toLocaleString('en-US')}`;
}

export function num(n?: number | null, digits = 0): string {
  if (n == null || Number.isNaN(n)) return '—';
  return n.toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export function pct(n?: number | null, digits = 1): string {
  if (n == null || Number.isNaN(n)) return '—';
  const sign = n > 0 ? '+' : '';
  return `${sign}${n.toFixed(digits)}%`;
}

// "2027-02-11" → "2/11 (四)"
const WEEK = ['日', '一', '二', '三', '四', '五', '六'];
export function shortDate(iso?: string | null): string {
  if (!iso) return '—';
  const d = new Date(`${iso}T00:00:00`);
  if (Number.isNaN(d.getTime())) return iso;
  return `${d.getMonth() + 1}/${d.getDate()} (${WEEK[d.getDay()]})`;
}

export function dateRange(a?: string | null, b?: string | null): string {
  if (!a) return '—';
  if (!b) return shortDate(a);
  return `${shortDate(a)} → ${shortDate(b)}`;
}

export function relTime(iso?: string | null): string {
  if (!iso) return '';
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return '';
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 90) return '剛剛';
  if (s < 3600) return `${Math.round(s / 60)} 分鐘前`;
  if (s < 86400) return `${Math.round(s / 3600)} 小時前`;
  return `${Math.round(s / 86400)} 天前`;
}
