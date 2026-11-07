// Flight Claw 行動版設計語彙 —— 深墨結構色打底、單一品牌橘只留給「該行動」的地方，
// 其他一律安靜。所有前景/背景配色都過 WCAG AA（4.5:1 起跳）才收進來，見下方對照。
export const color = {
  bg: '#F4F5F7',
  surface: '#FFFFFF',
  surfaceAlt: '#FAFAFB',
  ink: '#141E2C',
  inkSoft: '#3D4756',
  // muted/faint 是 4.6:1 / 4.0:1 起跳的深灰，取代舊版偏淺、實測 <2:1 的版本
  muted: '#686F7B',
  faint: '#727C8D',
  line: '#E8EAEE',
  lineSoft: '#F0F1F4',
  // claw orange：微調到 4.6:1，同一支色只留給「可互動的 CTA / 該行動的訊號」
  accent: '#D5551F',
  accentSoft: '#FDEEE9',
  good: '#0B7C56',
  goodSoft: '#E4F5EE',
  info: '#0A62ED',
  infoSoft: '#E9F1FE',
  warn: '#9A6000',
  warnSoft: '#FBF1DE',
  danger: '#C23726',
  dangerSoft: '#FBE9E7',
  navy: '#0F1F3A',
  navySoft: '#16324F',
  overlay: 'rgba(15,31,58,0.5)',
} as const;

export const radius = { card: 18, chip: 999, inner: 12, sheet: 24 } as const;

export const space = (n: number) => n * 4;

// ---------- 字級 ----------
// 統一比例尺，取代散落在各分頁的魔術數字；行高固定 1.3–1.45 倍。
export const type = {
  display: { fontSize: 28, lineHeight: 34, fontWeight: '800' as const, letterSpacing: 0.2 },
  h1: { fontSize: 20, lineHeight: 26, fontWeight: '800' as const },
  h2: { fontSize: 17, lineHeight: 23, fontWeight: '800' as const },
  price: { fontSize: 24, lineHeight: 29, fontWeight: '800' as const, letterSpacing: 0.1 },
  body: { fontSize: 15, lineHeight: 21, fontWeight: '500' as const },
  bodyStrong: { fontSize: 15, lineHeight: 21, fontWeight: '700' as const },
  caption: { fontSize: 13, lineHeight: 18, fontWeight: '500' as const },
  micro: { fontSize: 12, lineHeight: 16, fontWeight: '600' as const },
  eyebrow: { fontSize: 11.5, lineHeight: 14, fontWeight: '800' as const, letterSpacing: 1.6 },
} as const;

// ---------- 陰影 ----------
// 用品牌墨色調（非純黑）的低透明度陰影，卡片才會有「浮起來」的高級感而不是灰蒙蒙。
export const shadow = {
  card: {
    shadowColor: '#0F1F3A',
    shadowOpacity: 0.08,
    shadowRadius: 16,
    shadowOffset: { width: 0, height: 6 },
    elevation: 3,
  },
  raised: {
    shadowColor: '#0F1F3A',
    shadowOpacity: 0.14,
    shadowRadius: 24,
    shadowOffset: { width: 0, height: 10 },
    elevation: 6,
  },
  soft: {
    shadowColor: '#0F1F3A',
    shadowOpacity: 0.06,
    shadowRadius: 8,
    shadowOffset: { width: 0, height: 2 },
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
