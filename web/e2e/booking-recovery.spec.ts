import {test,expect,type Page} from '@playwright/test'
import type {View} from '../src/api'
import {button,closeDialog,confirm,currentPath,menu,preview,previewCard,receipt,session,slotCard,slots,start,visit} from './chat'

const dialog = (page:Page)=>page.getByRole('dialog')
const sessions = /\/api\/agent\/v1\/sessions\/[0-9a-f]+$/
const submit = '**/booking-drafts/*/confirm'
test.beforeEach(async({page})=>{await start(page)})

test('an empty schedule and an unavailable schedule both offer a read-only retry',async({page})=>{
  let lookups=0,previews=0
  page.on('request',request=>{if(request.url().endsWith('/drafts')) previews++})
  await page.route('**/slots/U101?*',async route=>{
    lookups++
    if(lookups===1) return route.fulfill({json:{simulated:true,slots:[]}})
    if(lookups===2) return route.fulfill({status:503,json:{detail:'时段暂时无法核验，请稍后重试。'}})
    await route.continue()
  })
  await visit(page)
  await expect(slotCard(page)).toContainText('暂无可选时段')
  await expect(button(slotCard(page),'预览申请')).toHaveCount(0)
  await button(slotCard(page),'重新查询').click()
  await expect(slotCard(page).getByRole('alert')).toContainText('暂时无法核验')
  await expect(slotCard(page)).not.toContainText('暂无可选时段')
  await button(slotCard(page),'重新查询').click()
  await expect(slots(page).first()).toBeVisible()
  expect(lookups).toBe(3)
  expect(previews).toBe(0)
})

test('losing preview and dismissal replies reloads the committed draft without new writes',async({page})=>{
  const posts:string[]=[]
  await page.route(/\/(?:drafts|booking-drafts\/[^/]+\/dismiss)$/,async route=>{
    posts.push(route.request().url().split('/').at(-1)!)
    const response=await route.fetch()
    expect(response.ok()).toBeTruthy()
    await route.abort()
  })
  await preview(page)
  await button(previewCard(page),'放弃申请').click()
  await expect(previewCard(page)).toContainText('已放弃')
  await button(slotCard(page),'选择看房时间').click()
  await expect(slots(page).first()).toBeVisible()
  await page.reload()
  await expect(page.locator('.ra-card')).toHaveCount(3)
  await expect(previewCard(page)).toContainText('已放弃')
  await expect(receipt(page)).toHaveCount(0)
  expect(posts).toEqual(['drafts','dismiss'])
})

test('an interrupted confirmation and status lookup never trigger another submit',async({page})=>{
  let posts=0
  await page.route(submit,route=>{posts++;return route.abort()})
  await page.route('**/booking-operations/*',route=>route.abort(),{times:1})
  await preview(page)
  await button(page,'确认申请').click()
  await expect(previewCard(page).getByRole('alert')).toContainText('未收到确认结果')
  await expect(button(page,'确认申请')).toHaveCount(0)
  await button(page,'查询进度').click()
  await expect(button(page,'确认申请')).toBeVisible()
  await page.reload()
  await expect(previewCard(page)).toContainText('栖云里 · U101')
  expect(posts).toBe(1)
})

test('retryable operation survives a changed result list and resumes only the original draft',async({page},testInfo)=>{
  let previewCount=0,confirmCount=0
  page.on('request',r=>{if(r.url().endsWith('/drafts')) previewCount++})
  const originalTime=await preview(page)
  const d=(await session(page)).draft!
  await page.route(sessions,async route=>{
    const response=await route.fetch()
    const view:View=await response.json()
    if(!view.draft) return route.fulfill({response})
    await route.fulfill({response,json:{...view,units:[],bookingOperation:{
      operationId:view.draft.operationId,status:'VERIFYING',retryable:true,booking:null,
      message:'已核实当前无申请，可使用原确认卡重试。'
    }}})
  })
  await page.route(submit,async route=>{
    confirmCount++
    expect(route.request().url().endsWith('/'+d.draftId+'/confirm')).toBeTruthy()
    expect(route.request().postDataJSON().draftVersion).toBe(d.draftVersion)
    await route.continue()
  })
  await page.setViewportSize({width:320,height:640})
  await page.reload()
  const retry=button(previewCard(page),'按原号重试')
  await expect(retry).toBeVisible()
  // The old recommendation remains visible even if View.units is now empty.
  await expect(page.locator('.ra-card')).toHaveCount(3)
  await expect(previewCard(page)).toContainText('已核实当前无申请')
  await expect(previewCard(page)).toContainText(originalTime)
  await expect(button(page,'放弃申请')).toHaveCount(0)
  expect(await previewCard(page).evaluate(el=>el.scrollWidth<=el.clientWidth)).toBeTruthy()
  if(process.env.RENT_REVIEW_PREVIEW==='1') await page.screenshot({path:testInfo.outputPath('retry.png')})
  expect(confirmCount).toBe(0)
  await retry.click()
  await expect(receipt(page)).toContainText('待房东确认')
  expect(confirmCount).toBe(1)
  expect(previewCount).toBe(1)
})

test('receipt state can be refreshed and transient lookup failure preserves the receipt',async({page},testInfo)=>{
  await preview(page)
  await confirm(page)
  const notice=receipt(page)
  const update=button(notice,'更新状态')
  let lookups=0
  await page.route('**/booking-operations/*',async route=>{
    lookups++
    if(lookups===1) return route.abort()
    const response=await route.fetch()
    const op=await response.json()
    await route.fulfill({response,json:{...op,booking:{...op.booking,status:lookups===2?'ACCEPTED':'CANCELLED'}}})
  })
  await update.click()
  await expect(page.getByRole('alert')).toContainText('连接已中断')
  await expect(notice).toContainText('待房东确认')
  await update.click()
  await expect(notice).toContainText('房东已接受')
  await page.reload()
  await expect(notice).toContainText('已取消')
  await expect(notice).not.toContainText('待房东确认')
  expect(lookups).toBe(3)
  if(process.env.RENT_REVIEW_PREVIEW==='1') await page.screenshot({path:testInfo.outputPath('updated.png')})
  let calendarCalls=0
  await page.route('**/calendar',async route=>{
    calendarCalls++
    if(calendarCalls===1) return route.abort()
    const response=await route.fetch()
    const data=await response.json()
    data.bookings[0].status=calendarCalls===2?'ACCEPTED':'REJECTED'
    await route.fulfill({response,json:data})
  })
  await button(receipt(page),'看房日历').click()
  await expect(dialog(page).getByRole('alert')).toContainText('连接已中断')
  await dialog(page).getByText('重新查询').click()
  await expect(dialog(page)).toContainText('房东已接受')
  await dialog(page).getByText('刷新日历').click()
  await expect(dialog(page)).toContainText('房东已拒绝')
  await closeDialog(page)
  await expect(notice).toContainText('房东已拒绝')
})

test('unresolved result stays protected through refresh and a failed lookup',async({page})=>{
  await preview(page)
  let confirms=0
  page.on('request',r=>{if(r.url().endsWith('/confirm')) confirms++})
  await page.route(sessions,async route=>{
    const response=await route.fetch()
    const view=await response.json()
    view.bookingOperation={operationId:view.draft.operationId,status:'VERIFYING',retryable:false}
    await route.fulfill({response,json:view})
  })
  await page.route('**/booking-operations/*',route=>route.abort(),{times:1})
  await page.reload()
  const query=button(previewCard(page),'查询进度')
  await expect(query).toBeVisible()
  await expect(button(page,'放弃申请')).toHaveCount(0)
  await query.click()
  await expect(previewCard(page).getByRole('alert')).toContainText('连接已中断')
  await expect(query).toBeEnabled()
  await expect(button(page,'按原号重试')).toHaveCount(0)
  await expect(button(page,'确认申请')).toHaveCount(0)
  expect(confirms).toBe(0)
})

test('a replayed old confirmation cannot replace the active operation in another tab',async({page})=>{
  await preview(page)
  const path=await currentPath(page)
  const initial:View=await (await page.request.get(path)).json()
  const {draftId,draftVersion,confirmationToken,requestId}=initial.draft!
  const first=await page.request.post(path+'/drafts/confirm',{data:{draftId,draftVersion,confirmationToken}})
  expect(first.ok()).toBeTruthy()
  const released=await page.request.post(path+'/bookings/'+requestId+'/withdraw',{data:{confirmed:true}})
  expect(released.ok()).toBeTruthy()
  const current:View=await (await page.request.get(path)).json()
  const unitId=current.units.find(unit=>unit.unitId!=='U101')!.unitId
  const {slots}=await (await page.request.get(path+'/slots/'+unitId)).json()
  const next=await page.request.post(path+'/drafts',{data:{unitId,slot:slots[0],version:current.version}})
  expect(next.ok()).toBeTruthy()
  const latest:View=await next.json()
  // Simulate the second tab's pending lookup. The old tab still has the first
  // real confirmation card and its POST must replay only the original receipt.
  await page.route(sessions,route=>route.fulfill({json:{...latest,bookingOperation:{
    operationId:latest.draft!.operationId,status:'VERIFYING',retryable:false,booking:null
  }}}))

  await button(page,'确认申请').click()
  await expect(page.getByRole('alert')).toContainText('确认卡已更新')
  await expect(button(previewCard(page),'查询进度')).toBeVisible()
  await expect(button(page,'确认申请')).toHaveCount(0)
  const {bookings}=await (await page.request.get(path+'/calendar')).json()
  expect(bookings).toHaveLength(1)
  expect(bookings[0]).toMatchObject({requestId,status:'WITHDRAWN'})
})
