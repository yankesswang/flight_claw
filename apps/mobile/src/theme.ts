// Flight Claw 行動版極簡設計語彙 —— 與 Web（workbench-tokens.css）100% 同步：
// 純白畫布、極細 1px 隔線、沉穩純黑主互動色、只用柔和翠綠標示真正好價。
export const color = {
  bg: '#FFFFFF',
  surface: '#FFFFFF',
  surfaceAlt: '#F7F7F8',
  ink: '#111111',
  inkSoft: '#374151',
  muted: '#6B7280',
  faint: '#9CA3AF',
  line: '#EAECEF',
  lineSoft: '#F3F4F6',
  primary: '#111111',
  primarySoft: '#F3F4F6',
  accent: '#C2410C',
  accentSoft: '#FFF4ED',
  good: '#0D8A5E',
  goodSoft: '#ECFDF5',
  info: '#111111',
  infoSoft: '#F3F4F6',
  warn: '#B45309',
  warnSoft: '#FEF3C7',
  danger: '#C53030',
  dangerSoft: '#FEF2F2',
  navy: '#111111',
  navySoft: '#27272A',
  overlay: 'rgba(0,0,0,0.4)',
} as const;

export const radius = { card: 14, chip: 999, inner: 10, sheet: 22 } as const;

export const space = (n: number) => n * 4;

// ---------- 字級 ----------
// 統一比例尺，取代散落在各分頁的魔術數字；行高固定 1.3–1.45 倍。
export const type = {
  display: { fontSize: 26, lineHeight: 32, fontWeight: '800' as const, letterSpacing: -0.4 },
  h1: { fontSize: 20, lineHeight: 26, fontWeight: '700' as const, letterSpacing: -0.2 },
  h2: { fontSize: 16.5, lineHeight: 22, fontWeight: '700' as const, letterSpacing: -0.1 },
  price: { fontSize: 24, lineHeight: 29, fontWeight: '800' as const, letterSpacing: -0.2, fontVariant: ['tabular-nums'] as ('tabular-nums')[] },
  body: { fontSize: 14.5, lineHeight: 21, fontWeight: '500' as const },
  bodyStrong: { fontSize: 14.5, lineHeight: 21, fontWeight: '700' as const },
  caption: { fontSize: 13, lineHeight: 18, fontWeight: '500' as const },
  micro: { fontSize: 11.5, lineHeight: 16, fontWeight: '600' as const },
  eyebrow: { fontSize: 11, lineHeight: 14, fontWeight: '700' as const, letterSpacing: 1.2 },
} as const;

// ---------- 陰影 ----------
// 現代極簡工作台：以清晰 1px 邊框為主，陰影收斂輕盈不髒灰。
export const shadow = {
  card: {
    shadowColor: '#0F172A',
    shadowOpacity: 0.04,
    shadowRadius: 10,
    shadowOffset: { width: 0, height: 3 },
    elevation: 2,
  },
  raised: {
    shadowColor: '#0F172A',
    shadowOpacity: 0.1,
    shadowRadius: 20,
    shadowOffset: { width: 0, height: 8 },
    elevation: 5,
  },
  soft: {
    shadowColor: '#0F172A',
    shadowOpacity: 0.05,
    shadowRadius: 6,
    shadowOffset: { width: 0, height: 1 },
    elevation: 1,
  },
} as const;

// 訊號 → 色彩。機票訊號與住宿建議共用一張表。
export const signalTone: Record<string, { fg: string; bg: string }> = {
  target: { fg: color.good, bg: color.goodSoft },
  new_low: { fg: color.accent, bg: color.accentSoft },
  drop: { fg: color.info, bg: color.infoSoft },
  BOOK_NOW: { fg: color.good, bg: color.goodSoft },
  FINAL_CALL: { fg: color.danger, bg: color.dangerSoft },
  REBOOK: { fg: color.accent, bg: color.accentSoft },
  HOLD: { fg: color.muted, bg: color.lineSoft },
  GOOD: { fg: color.good, bg: color.goodSoft },
  OK: { fg: color.info, bg: color.infoSoft },
  WAIT: { fg: color.muted, bg: color.lineSoft },
  BAD: { fg: color.danger, bg: color.dangerSoft },
};

export function toneFor(signal?: string | null) {
  return (signal && signalTone[signal]) || { fg: color.muted, bg: color.lineSoft };
}
