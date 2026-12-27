import type { Trip, TripCriteria } from './api'

export const minutes = (seconds: number) => Math.ceil(seconds / 60)
export function tripStatus(item?: Trip) {
  if (!item) return '重新查询通勤'
  if (item.seconds != null)
    return '约 ' + minutes(item.seconds) + ' 分钟' + (item.status === 'OVER_LIMIT' ? '（超出上限）' : '')
  switch (item.status) {
    case 'NO_ENTRANCE':
      return '小区入口待核实'
    case 'NO_VERIFIED_ROUTE':
      return '未核实到符合要求的路线'
    case 'DESTINATION_CHANGED':
      return '请重新确认目的地'
    case 'BUSY':
      return '路线查询繁忙，请稍后重试'
    default:
      return '通勤暂未核实'
  }
}

/** The caller matches immutable card IDs and revisions before comparing raw seconds. */
export function journeyDifference(first?: Trip, second?: Trip): string {
  if (!first || !second || first.unitId === second.unitId) return ''
  if (
    ![first, second].every(
      (v) => ['OK', 'OVER_LIMIT'].includes(v.status) && Number.isSafeInteger(v.seconds) && v.seconds! > 0,
    )
  )
    return '路线证据不全，暂时无法比较通勤时长'
  const gap = second.seconds! - first.seconds!
  if (gap === 0) return '两套预计通勤时间相同'
  const absolute = Math.abs(gap)
  const min = Math.floor(absolute / 60),
    sec = absolute % 60
  const duration = [min ? min + ' 分钟' : '', sec ? sec + ' 秒' : ''].filter(Boolean).join(' ')
  return (gap > 0 ? '左侧房源' : '右侧房源') + '预计快 ' + duration
}

/** Display tenant constraints even when ephemeral map evidence has expired. */
export function journeyRequirements(trip: TripCriteria) {
  const parts: string[] = []
  const time = (seconds: number) => {
    if (seconds % 60 === 59) return '少于 ' + (seconds + 1) / 60 + ' 分钟'
    if (seconds % 60 === 0) return '不超过 ' + seconds / 60 + ' 分钟'
    return '不超过 ' + seconds + ' 秒'
  }
  if (trip.limit != null) parts.push('全程' + time(trip.limit))
  if (trip.metroLine != null) parts.push('含地铁 ' + trip.metroLine + ' 号线')
  else if (trip.metro) parts.push('含地铁')
  if (trip.maxTransfers != null)
    parts.push(trip.maxTransfers === 0 ? '无需换乘' : '最多换乘 ' + trip.maxTransfers + ' 次')
  if (trip.maxWalkMeters != null) parts.push('步行不超过 ' + trip.maxWalkMeters + ' 米')
  if (trip.maxWalkSeconds != null) parts.push('步行' + time(trip.maxWalkSeconds))
  return parts.join(' · ')
}
