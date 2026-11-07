const AIRPORT_NAMES = {
  TPE:'台北（桃園）', TSA:'台北（松山）', KHH:'高雄',
  // 北海道
  CTS:'札幌（新千歲）', HKD:'函館', AKJ:'旭川',
  // 東北
  SDJ:'仙台', HNA:'花卷', AXT:'秋田', FKS:'福島', AOJ:'青森',
  // 關東
  NRT:'東京（成田）', HND:'東京（羽田）', IBR:'茨城',
  // 中部／北陸
  NGO:'名古屋（中部）', KMQ:'小松（石川）', KIJ:'新潟',
  // 關西／中國／四國
  KIX:'大阪（關西）', ITM:'大阪（伊丹）', UKB:'神戶', OKJ:'岡山', KCZ:'高知',
  HIJ:'廣島', TAK:'高松', MYJ:'松山（愛媛）',
  YGJ:'米子（鳥取）', TKS:'德島', TTJ:'鳥取', IZO:'出雲',
  // 九州／沖繩
  FUK:'福岡', HSG:'佐賀', KMI:'宮崎', KMJ:'熊本',
  OIT:'大分', KOJ:'鹿兒島', KKJ:'北九州',
  OKA:'沖繩（那霸）', ISG:'石垣島', SHI:'宮古（下地島）',
  TOY:'富山',
  // 韓國
  ICN:'首爾（仁川）', GMP:'首爾（金浦）', PUS:'釜山', CJU:'濟州',
  TAE:'大邱', RSU:'麗水', KWJ:'光州', USN:'蔚山',
  // 歐洲：西歐／中歐
  LHR:'英國倫敦（Heathrow）', LGW:'英國倫敦（Gatwick）',
  MAN:'英國曼徹斯特', EDI:'英國愛丁堡', DUB:'愛爾蘭都柏林',
  CDG:'法國巴黎（戴高樂）', ORY:'法國巴黎（奧利）',
  NCE:'法國尼斯', LYS:'法國里昂',
  AMS:'荷蘭阿姆斯特丹', BRU:'比利時布魯塞爾', LUX:'盧森堡',
  FRA:'德國法蘭克福', MUC:'德國慕尼黑', BER:'德國柏林',
  DUS:'德國杜塞道夫', HAM:'德國漢堡', STR:'德國斯圖加特',
  NUE:'德國紐倫堡', ZRH:'瑞士蘇黎世', GVA:'瑞士日內瓦',
  VIE:'奧地利維也納',
  // 歐洲：北歐
  CPH:'丹麥哥本哈根', BLL:'丹麥比隆',
  ARN:'瑞典斯德哥爾摩', GOT:'瑞典哥德堡',
  OSL:'挪威奧斯陸', BGO:'挪威卑爾根', SVG:'挪威斯塔萬格',
  TRD:'挪威特隆赫姆', TOS:'挪威特羅姆瑟',
  HEL:'芬蘭赫爾辛基', KEF:'冰島雷克雅維克',
  // 歐洲：南歐
  MAD:'西班牙馬德里', BCN:'西班牙巴塞隆納', PMI:'西班牙馬略卡',
  LIS:'葡萄牙里斯本', OPO:'葡萄牙波多',
  FCO:'義大利羅馬', MXP:'義大利米蘭', VCE:'義大利威尼斯',
  ATH:'希臘雅典', SKG:'希臘塞薩洛尼基', HER:'希臘克里特',
  RHO:'希臘羅德島', MLA:'馬爾他', LCA:'賽普勒斯拉納卡',
  // 歐洲：東歐／中東歐
  PRG:'捷克布拉格', BUD:'匈牙利布達佩斯',
  WAW:'波蘭華沙', KRK:'波蘭克拉科夫',
  OTP:'羅馬尼亞布加勒斯特', SOF:'保加利亞索菲亞',
  RIX:'拉脫維亞里加', TLL:'愛沙尼亞塔林', VNO:'立陶宛維爾紐斯',
  // 歐洲：巴爾幹
  BEG:'塞爾維亞貝爾格勒', ZAG:'克羅埃西亞札格雷布',
  LJU:'斯洛維尼亞盧比安納', SKP:'北馬其頓斯科普里',
  TIA:'阿爾巴尼亞地拉那', SJJ:'波士尼亞塞拉耶佛',
  TGD:'蒙特內哥羅波德戈里察', PRN:'科索沃普里什蒂納',
  // 橫跨歐亞
  IST:'土耳其伊斯坦堡', SAW:'土耳其伊斯坦堡（Sabiha）',
  // 東北亞補充
  FSZ:'靜岡',
  // 東南亞
  BKK:'泰國曼谷', HKT:'泰國普吉', CNX:'泰國清邁', USM:'泰國蘇梅島', KBV:'泰國喀比',
  SIN:'新加坡', KUL:'馬來西亞吉隆坡', PEN:'馬來西亞檳城', LGK:'馬來西亞蘭卡威', BWN:'汶萊',
  CGK:'印尼雅加達', SUB:'印尼泗水', DPS:'印尼峇里島',
  HAN:'越南河內', SGN:'越南胡志明', DAD:'越南峴港',
  MNL:'菲律賓馬尼拉', CEB:'菲律賓宿霧', RGN:'緬甸仰光', VTE:'寮國永珍',
  // 南亞／中東
  DEL:'印度德里', BOM:'印度孟買', CMB:'斯里蘭卡可倫坡', MLE:'馬爾地夫', KTM:'尼泊爾加德滿都',
  DXB:'阿聯杜拜', DOH:'卡達多哈', AUH:'阿聯阿布達比', TLV:'以色列特拉維夫',
  // 北美
  LAX:'美國洛杉磯', SFO:'美國舊金山', JFK:'美國紐約', SEA:'美國西雅圖', HNL:'美國檀香山',
  YVR:'加拿大溫哥華', YYZ:'加拿大多倫多',
  // 大洋洲
  SYD:'澳洲雪梨', MEL:'澳洲墨爾本', BNE:'澳洲布里斯本', AKL:'紐西蘭奧克蘭',
  // 中南美洲
  GRU:'巴西聖保羅', GIG:'巴西里約熱內盧', SCL:'智利聖地牙哥', LIM:'秘魯利馬',
  MEX:'墨西哥城', CUN:'墨西哥坎昆', BOG:'哥倫比亞波哥大',
  EZE:'阿根廷布宜諾斯艾利斯', PTY:'巴拿馬城',
  // 非洲
  CAI:'埃及開羅', JNB:'南非約翰尼斯堡', CPT:'南非開普敦', NBO:'肯亞奈洛比',
  CMN:'摩洛哥卡薩布蘭加', ADD:'衣索比亞阿迪斯阿貝巴', LOS:'奈及利亞拉哥斯',
};

const AIRLINE_NAMES = {
  KL: '荷蘭皇家航空',
  BR: '長榮航空',
  CI: '中華航空',
  CX: '國泰航空',
  JL: '日本航空',
  NH: '全日空',
  SQ: '新加坡航空',
  EK: '阿聯酋航空',
  QR: '卡達航空',
  TK: '土耳其航空',
  MH: '馬來西亞航空',
  TG: '泰國國際航空',
  VN: '越南航空',
  KE: '大韓航空',
  OZ: '韓亞航空',
  MU: '中國東方航空',
  CZ: '中國南方航空',
  CA: '中國國際航空',
  BA: '英國航空',
  AF: '法國航空',
  LH: '德國漢莎航空',
  LX: '瑞士國際航空',
  OS: '奧地利航空',
  AY: '芬蘭航空',
  LO: '波蘭航空',
  SU: '俄羅斯航空',
  UA: '聯合航空',
  AA: '美國航空',
  DL: '達美航空',
  AC: '加拿大航空',
  NZ: '紐西蘭航空',
  QF: '澳洲航空',
  VJ: '越捷航空',
  TR: '酷航',
  MM: '樂桃航空',
  JX: '星宇航空',
  ZE: '易斯達航空',
};

// 廉價航空（LCC）。Key 是航班資料實際帶的英文顯示名（fli enum .value），
// 和後端 flightclaw/airlines.py 的 AIRLINE_LCC 同一份清單，維護時兩邊一起改。
const AIRLINE_LCC = new Set([
  'Tigerair Taiwan',
  'Peach Aviation', 'Jetstar Japan', 'Zipair', 'Spring Airlines Japan',
  'Skymark Airlines', 'Solaseed Air', 'Air Japan',
  'Jeju Air', 'Jin Air', "T'way Air", 'Air Busan', 'Air Seoul',
  'Eastar Jet', 'Air Premia',
  'Hong Kong Express Airways', 'Greater Bay Airlines',
  'Spring Airlines', 'China United Airlines',
  'Scoot', 'Jetstar Asia Airways', 'Jetstar', 'Jetstar Pacific Airlines',
  'VietJet Air', 'Thai Vietjet Air', 'Thai Lion Air', 'Lion Air',
  'Nok Air', 'NokScoot', 'AirAsia', 'AirAsia X', 'Thai AirAsia',
  'Thai AirAsia X', 'AirAsia Philippines', 'Indonesia AirAsia',
  'Batik Air', 'Cebu Pacific',
  'Norse Atlantic Airways', 'French Bee',
  'WestJet', 'Tigerair Australia',
  'IndiGo',
]);

function isLcc(raw) {
  return !!raw && AIRLINE_LCC.has(String(raw).trim());
}

function airportName(code) {
  return AIRPORT_NAMES[code] ? `${AIRPORT_NAMES[code]}（${code}）` : code;
}

function airlineLabel(raw) {
  if (!raw) return '—';
  const lccTag = isLcc(raw) ? ' <span class="tag lcc">廉航</span>' : '';
  const code = String(raw).toUpperCase().trim();
  if (AIRLINE_NAMES[code]) return `${AIRLINE_NAMES[code]}（${code}）${lccTag}`;
  return `${raw}${lccTag}`;
}

// ---- Shared region / month helpers ----
const REGION_JP_HOKKAIDO_TOHOKU = new Set(['CTS','HKD','AKJ','SDJ','HNA','AXT','FKS','AOJ']);
const REGION_JP_KANTO    = new Set(['NRT','HND','IBR']);
const REGION_JP_CHUBU    = new Set(['NGO','KMQ','KIJ','TOY','FSZ']);
const REGION_JP_KANSAI   = new Set(['KIX','ITM','UKB']);
const REGION_JP_CHUGOKU  = new Set(['HIJ','OKJ','KCZ','TAK','MYJ','YGJ','TKS','TTJ','IZO']);
const REGION_JP_KYUSHU   = new Set(['FUK','HSG','KMI','KMJ','OIT','KOJ','KKJ']);
const REGION_JP_OKINAWA  = new Set(['OKA','ISG','SHI']);
const REGION_KR = new Set(['ICN','GMP','PUS','CJU','TAE','RSU','WJU','KWJ','HIN','USN','MWX']);
const REGION_WEST_EU = new Set(['LHR','LGW','MAN','EDI','DUB','CDG','ORY','NCE','LYS','AMS','BRU','LUX','FRA','MUC','BER','DUS','HAM','STR','NUE','ZRH','GVA','VIE']);
const REGION_NORTH_EU = new Set(['CPH','BLL','ARN','GOT','OSL','BGO','SVG','TRD','TOS','HEL','KEF']);
const REGION_SOUTH_EU = new Set(['MAD','BCN','PMI','LIS','OPO','FCO','MXP','VCE','ATH','SKG','HER','RHO','MLA','LCA','IST','SAW']);
const REGION_EAST_EU = new Set(['PRG','BUD','WAW','KRK','OTP','SOF']);
const REGION_BALKANS = new Set(['BEG','ZAG','LJU','SKP','TIA','SJJ','TGD','PRN']);
const REGION_BALTICS = new Set(['RIX','TLL','VNO']);
const REGION_SEA = new Set(['BKK','HKT','CNX','USM','KBV','SIN','KUL','PEN','LGK','BWN','CGK','SUB','DPS','HAN','SGN','DAD','MNL','CEB','RGN','VTE']);
const REGION_SOUTH_ASIA = new Set(['DEL','BOM','CMB','MLE','KTM']);
const REGION_MIDEAST = new Set(['DXB','DOH','AUH','TLV']); // IST/SAW 已歸南歐／地中海
const REGION_NORTH_AMERICA = new Set(['LAX','SFO','JFK','SEA','HNL','YVR','YYZ']);
const REGION_OCEANIA = new Set(['SYD','MEL','BNE','AKL']);
const REGION_LATAM = new Set(['GRU','GIG','SCL','LIM','MEX','CUN','BOG','EZE','PTY']);
const REGION_AFRICA = new Set(['CAI','JNB','CPT','NBO','CMN','ADD','LOS']);

// 單一權威清單：細分類（label／所屬洲別／順序）只在這裡定義一次，getRegion()、
// getContinent() 都從這裡衍生。以前 label 字串在 getRegion() 和 getContinent()
// 各寫一份，兩邊各自增修機場很容易漏掉一邊而不同步（這正是新增青森／石垣島／
// 北九州／宮古下地島／神戶時發生的事）。
const REGION_DEFS = [
  { continent: '東北亞', codes: REGION_JP_HOKKAIDO_TOHOKU, label: '日本 北海道／東北' },
  { continent: '東北亞', codes: REGION_JP_KANTO,    label: '日本 關東（東京）' },
  { continent: '東北亞', codes: REGION_JP_CHUBU,    label: '日本 中部／北陸' },
  { continent: '東北亞', codes: REGION_JP_KANSAI,   label: '日本 關西（大阪／神戶）' },
  { continent: '東北亞', codes: REGION_JP_CHUGOKU,  label: '日本 中國・四國' },
  { continent: '東北亞', codes: REGION_JP_KYUSHU,   label: '日本 九州' },
  { continent: '東北亞', codes: REGION_JP_OKINAWA,  label: '日本 沖繩' },
  { continent: '東北亞', codes: REGION_KR,          label: '韓國' },
  { continent: '歐洲',   codes: REGION_WEST_EU,     label: '歐洲 西歐／中歐' },
  { continent: '歐洲',   codes: REGION_NORTH_EU,    label: '歐洲 北歐' },
  { continent: '歐洲',   codes: REGION_SOUTH_EU,    label: '歐洲 南歐／地中海' },
  { continent: '歐洲',   codes: REGION_EAST_EU,     label: '歐洲 東歐／中東歐' },
  { continent: '歐洲',   codes: REGION_BALKANS,     label: '歐洲 巴爾幹' },
  { continent: '歐洲',   codes: REGION_BALTICS,     label: '歐洲 波羅的海三國' },
  { continent: '東南亞', codes: REGION_SEA,         label: '東南亞' },
  { continent: '東南亞', codes: REGION_SOUTH_ASIA,  label: '南亞' },
  { continent: '東南亞', codes: REGION_MIDEAST,     label: '中東' },
  { continent: '美洲',   codes: REGION_NORTH_AMERICA, label: '北美' },
  { continent: '大洋洲', codes: REGION_OCEANIA,     label: '大洋洲' },
  { continent: '美洲',   codes: REGION_LATAM,       label: '中南美洲' },
  { continent: '非洲',   codes: REGION_AFRICA,      label: '非洲' },
];

function getRegion(dest) {
  const i = REGION_DEFS.findIndex(d => d.codes.has(dest));
  return i === -1 ? { label: '其他地區', order: 99 } : { label: REGION_DEFS[i].label, order: i + 1 };
}

function tripAirport(f) {
  const home = CONFIG.home_origin;
  if (f.origin !== home && f.destination === home) return f.origin;
  return f.destination;
}

function getMonth(dateStr) {
  const d = new Date(dateStr);
  return `${d.getFullYear()}年${d.getMonth() + 1}月`;
}

const CONTINENT_ORDER = ['東北亞','東南亞','歐洲','美洲','大洋洲','非洲','其他'];

function getContinent(dest) {
  const def = REGION_DEFS.find(d => d.codes.has(dest));
  return def ? def.continent : '其他';
}
