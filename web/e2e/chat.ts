import { expect, type Locator, type Page } from '@playwright/test'
import type { View } from '../src/api'

export const defaults = '滨江整租，月租不超 3500 元，到江陵路站通勤不超过 35 分钟，希望安静一点。'
export const button = (root: Page | Locator, name: string) => root.getByRole('button', { name, exact: true })
export const field = (p: Page) => p.getByRole('textbox', { name: '找房条件' })
export const answers = (p: Page) => p.locator('.ra-answer[data-msg]')
export const reply = (p: Page) => answers(p).last()
export const cards = (p: Page) => reply(p).locator('.ra-card')
export const pair = (p: Page) => p.locator('.ra-compare').last().locator('thead button')
export const receipt = (p: Page) => p.getByLabel('看房申请回执').last()
export const previewCard = (p: Page) => p.getByLabel('核对预约信息').last()
export const slotCard = (p: Page) => p.getByLabel('选择看房时间').last()
export const slots = (p: Page) => slotCard(p).locator('.ra-slots button')
export const closeDialog = async (p: Page) => button(p.getByRole('dialog'), '关闭').click()
export const startNew = async (p: Page) => {
  await button(p.locator('.ra-top'), '新对话').click()
  await expect(p.locator('.ra-ideas button')).toHaveCount(3)
  await expect(answers(p)).toHaveCount(0)
}
export async function send(p: Page, text: string) {
  const n = await answers(p).count()
  await expect(field(p)).toBeEnabled()
  await field(p).fill(text)
  await expect(button(p, '发送')).toBeEnabled()
  await field(p).press('Enter')
  await expect(answers(p)).toHaveCount(n + 1)
  await expect(p.locator('.ra-error,.ra-working')).toHaveCount(0)
  return reply(p)
}
export async function sidebar(p: Page) {
  if (!(await p.locator('.ra-side').count())) await button(p, '展开侧边栏').click()
  const side = p.locator('.ra-side')
  await expect(side).toBeVisible()
  return side
}
export async function menu(p: Page, name: string) {
  await button(await sidebar(p), name).click()
}
export async function profile(p: Page, person: '甲' | '乙') {
  await (await sidebar(p)).locator('select').selectOption(person)
  await expect(p.locator('.ra-demo-label')).toContainText('租客' + person)
  await expect(field(p)).toBeEnabled()
}
export async function start(p: Page, open = true) {
  if (open) await p.goto('/')
  await expect(p.locator('.ra-greeting')).toBeVisible()
  await expect(p.locator('.ra-demo-label')).toContainText('模拟房源与预约')
  await expect(p.locator('.ra-side,.ra-card,.ra-bubble,.ra-answer')).toHaveCount(0)
  await send(p, defaults)
  await expect(cards(p)).toHaveCount(3)
  await expect(cards(p).first()).toContainText('闻溪庭')
}
export async function visit(p: Page, name = '栖云里') {
  const target = p.locator('.ra-card').filter({ hasText: name }).last()
  const n = await answers(p).count()
  await button(target, '预约看房').click()
  await expect(answers(p)).toHaveCount(n + 1)
  await expect(slotCard(p)).toContainText(name)
}
export async function preview(p: Page, name = '栖云里') {
  await visit(p, name)
  const option = slots(p).first()
  const time = await option.innerText()
  await option.click()
  await button(slotCard(p), '预览申请').click()
  await expect(button(previewCard(p), '确认申请')).toBeEnabled()
  return time
}
export async function confirm(p: Page) {
  await button(previewCard(p), '确认申请').click()
  await expect(receipt(p)).toContainText('待房东确认')
}
export async function compare(p: Page, a: number, b: number) {
  const origin = answers(p).first()
  const n = await answers(p).count()
  for (const i of [a, b]) {
    await button(origin.locator('.ra-card').nth(i), '加入对比').click()
    if (i === a) await expect(p.locator('.ra-picked')).toBeVisible()
  }
  await expect(answers(p)).toHaveCount(n + 1)
  await expect(reply(p).locator('.ra-compare')).toBeVisible()
}
export async function facts(p: Page, pattern: RegExp | string) {
  await button(p, '补充找房条件').click()
  await expect(p.locator('.ra-active-filters')).toContainText(pattern)
  await closeDialog(p)
}
export async function currentPath(p: Page) {
  const id = await p.evaluate(() => sessionStorage.getItem('ra:demo:甲'))
  expect(id).toMatch(/^[a-f0-9]{32}$/)
  return '/api/agent/v1/sessions/' + id
}
export async function session(p: Page): Promise<View> {
  const result = await p.request.get(await currentPath(p))
  expect(result.ok()).toBeTruthy()
  return result.json()
}
