import type { Unit } from './api'
const date = new Intl.DateTimeFormat('zh-CN', {
  month: 'long',
  day: 'numeric',
  weekday: 'short',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
  timeZone: 'Asia/Shanghai',
})
export const when = (value: string) => date.format(new Date(value))
export const rent = (fen: number) => (fen / 100).toLocaleString('zh-CN', { maximumFractionDigits: 2 })
export const mode = (u: Unit) => (u.rentalMode === 'WHOLE' ? '整租' : '分间')
export const pet = (u: Unit) =>
  u.petPolicy === 'CAT_ALLOWED'
    ? '可养猫'
    : u.petPolicy === 'NO_PETS'
      ? '禁止养宠'
      : u.petPolicy === 'NO_CATS'
        ? '禁止养猫'
        : '养猫政策待核实'
export const bath = (u: Unit) => (u.bath == null ? '未注明' : u.bath ? '独用卫生间' : '无独卫')
export const stamp = (value: string) =>
  new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric',
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
    timeZone: 'Asia/Shanghai',
  }).format(new Date(value))
export const status = (key: string) =>
  ({
    REQUESTED: '已提交，待房东确认',
    ACCEPTED: '房东已接受',
    REJECTED: '房东已拒绝',
    CANCELLED: '已取消',
    WITHDRAWN: '已撤回',
    PAID: '已支付预约款',
    ARRIVED: '已到场',
    REVIEW: '平台核查中',
    EXPIRED: '已过期',
    NO_SHOW: '未到场',
  })[key] || '状态待核实'
export const pendingOperation = (key?: string) => key === 'SUBMITTING' || key === 'VERIFYING'
