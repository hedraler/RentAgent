/** Compose ordinary tenant language. This form grants no access to maps or inventory. */
const MINUTE = 60_000
const DAY = 24 * 60 * MINUTE
const ZONE = 8 * 60 * MINUTE
const local = (instant: number) => new Date(instant + ZONE).toISOString().slice(0, 16)

export function travelDates(now = Date.now()) {
  return {
    today: local(now).slice(0, 10),
    tomorrow: local(now + DAY).slice(0, 10),
    last: local(now + 15 * DAY).slice(0, 10),
  }
}

export function checkDeparture(day: string, time: string, now = Date.now()): string {
  const invalid = '请填写有效的出发日期和北京时间。'
  if (!/^\d{4}-\d\d-\d\d$/.test(day) || !/^\d\d:\d\d$/.test(time)) return invalid
  const value = day + 'T' + time
  const t = Date.parse(value + ':00+08:00')
  if (!Number.isFinite(t) || local(t) !== value) return invalid
  if (t < Math.floor(now / MINUTE) * MINUTE) return '这个出发时间已过，请重新选择。'
  if (t > now + 15 * DAY) return '请将出发时间选在未来 15 天内。'
  return ''
}

export const publicName = (input: string) => input.normalize('NFKC').replace(/\s+/gu, '')

export function checkPlace(input: string) {
  const name = publicName(input)
  if (!name) return '请填写杭州的公共目的地。'
  if (
    /(?:住址|地址|我家|家住|单元|门牌|栋|幢|号楼|经度|纬度|坐标|电话|手机号|[0-9]{6}|[0-9零一二三四五六七八九十百]+(?:室|楼|号(?!线)|弄))/.test(
      name,
    )
  )
    return '请改用附近的车站或公共地标，避免填写住址、门牌号或联系方式。'
  if (!/^[一-龥a-zA-Z0-9()·-]{2,26}$/.test(name) || !/[一-龥a-zA-Z]/.test(name))
    return '请输入 2 至 26 个字的公共地点名称，例如杭州东站。'
  if (/^(?:公司|单位|学校|上班|办公室|目的地|不确定|没想好|待定)$/.test(name))
    return '请填写具体的公共地点名称。'
  return ''
}

export const preferences = {
  fast: '时间最短',
  changes: '少换乘',
  walk: '少走路',
  subway: '地铁优先',
}
export interface TravelDraft {
  destination: string
  day: string
  time: string
  limit: number | ''
  metro: boolean
  preference: keyof typeof preferences | ''
}

export function travelDraft(now = Date.now()): TravelDraft {
  return {
    destination: '',
    day: travelDates(now).tomorrow,
    time: '08:00',
    limit: '',
    metro: false,
    preference: '',
  }
}

export function travelRequest(input: TravelDraft, now = Date.now()) {
  const { destination, day, time, limit, metro, preference } = input
  let error = checkPlace(destination) || checkDeparture(day, time, now)
  if (!error && limit !== '' && (!Number.isSafeInteger(limit) || limit < 1 || limit > 500))
    error = '全程上限可留空，或填写 1 至 500 之间的整数分钟。'
  if (error) return { error, text: '' }
  const segments = [
    '找房',
    day + ' ' + time + ' 出发到' + publicName(destination),
    (metro ? '必须含地铁' : '公共交通') + '通勤' + (limit === '' ? '' : limit + '分钟以内'),
    preference ? preferences[preference] : '',
  ]
  return { error: '', text: segments.filter(Boolean).join('，') }
}
