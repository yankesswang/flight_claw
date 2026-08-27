// Flight Claw 行動版設計語彙 —— 消費者導向：乾淨底色、單一強調色、
// 訊號色只用在「該行動」的地方，其他一律安靜。
export const color = {
  bg: '#F4F5F7',
  surface: '#FFFFFF',
  surfaceAlt: '#FAFAFB',
  ink: '#141E2C',
  inkSoft: '#3D4756',
  muted: '#79818E',
  faint: '#AEB4BE',
  line: '#E8EAEE',
  accent: '#E8552F', // claw orange
  accentSoft: '#FDEEE9',
  good: '#0E9F6E',
  goodSoft: '#E4F5EE',
  info: '#2E7CF6',
  infoSoft: '#E9F1FE',
  warn: '#C77D00',
  warnSoft: '#FBF1DE',
  danger: '#D6402E',
  dangerSoft: '#FBE9E7',
  navy: '#16324F',
} as const;

export const radius = { card: 18, chip: 999, inner: 12 } as const;

export const space = (n: number) => n * 4;

// 訊號 → 色彩。機票訊號與住宿建議共用一張表。
export const signalTone: Record<string, { fg: string; bg: string }> = {
  target: { fg: color.good, bg: color.goodSoft },
  new_low: { fg: color.accent, bg: color.accentSoft },
  drop: { fg: color.info, bg: color.infoSoft },
  BOOK_NOW: { fg: color.good, bg: color.goodSoft },
  FINAL_CALL: { fg: color.danger, bg: color.dangerSoft },
  REBOOK: { fg: color.accent, bg: color.accentSoft },
  HOLD: { fg: color.muted, bg: '#EFF1F4' },
  GOOD: { fg: color.good, bg: color.goodSoft },
  OK: { fg: color.info, bg: color.infoSoft },
  WAIT: { fg: color.muted, bg: '#EFF1F4' },
  BAD: { fg: color.danger, bg: color.dangerSoft },
};

export function toneFor(signal?: string | null) {
  return (signal && signalTone[signal]) || { fg: color.muted, bg: '#EFF1F4' };
}
