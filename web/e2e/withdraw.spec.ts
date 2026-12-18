import {test,expect,type Page} from '@playwright/test'

import {button,confirm as submit,menu,preview,receipt,slotCard,slots,start,visit} from './chat'

const calendar=(page:Page)=>page.getByRole('dialog',{name:'模拟看房日历'})
const confirm=(page:Page)=>page.getByRole('dialog',{name:'撤回模拟看房申请'})
const endpoint='**/bookings/*/withdraw'

async function apply(page:Page){
  await start(page)
  const time=await preview(page)
  await submit(page)
  return time
}

test('mobile withdrawal requires confirmation, releases the slot and updates the current session',async({page},info)=>{
  const time=await apply(page)
  await visit(page)
  await expect(slots(page).first()).toBeVisible()
  await expect(slotCard(page)).not.toContainText(time)
  await page.setViewportSize({width:320,height:640})
  const writes:string[]=[]
  page.on('request',r=>{if(r.method()==='POST') writes.push(r.url())})
  await menu(page,'看房日历')
  await calendar(page).getByText('撤回申请').click()
  await expect(confirm(page)).toContainText('栖云里 · U101')
  await expect(confirm(page)).toContainText(time)
  expect(await confirm(page).evaluate(el=>el.scrollWidth<=el.clientWidth)).toBeTruthy()
  if(process.env.RENT_REVIEW_PREVIEW==='1') await page.screenshot({path:info.outputPath('withdraw.png')})
  await confirm(page).getByText('保留申请').click()
  await expect(calendar(page)).toContainText('待房东确认')
  expect(writes).toEqual([])
  await calendar(page).getByText('撤回申请').click()
  const posted=page.waitForRequest(r=>r.url().endsWith('/withdraw'))
  await confirm(page).getByText('确认撤回').dblclick()
  expect((await posted).postDataJSON()).toEqual({confirmed:true})
  await expect(calendar(page).locator('.booking')).toContainText('已撤回')
  await expect(calendar(page).getByText('撤回申请')).toHaveCount(0)
  expect(writes).toHaveLength(1)
  await calendar(page).getByRole('button',{name:'关闭'}).click()
  await expect(receipt(page)).toContainText('已撤回')
  await page.setViewportSize({width:1440,height:900})
  await visit(page)
  await expect(slots(page).first()).toBeVisible()
  await expect(slotCard(page)).toContainText(time)
  const entry=page.locator('textarea')
  await entry.fill('预算改为3200')
  const run=page.waitForResponse(r=>r.url().endsWith('/runs'))
  await entry.press('Enter')
  expect((await run).ok()).toBeTruthy()
})

test('lost withdrawal reply and calendar outage only trigger reads',async({page})=>{
  await apply(page)
  let attempts=0
  await page.route(endpoint,async route=>{
    attempts++
    const result=await route.fetch()
    expect(result.ok()).toBeTruthy()
    await route.abort()
  })
  await menu(page,'看房日历')
  await calendar(page).getByText('撤回申请').click()
  await page.route('**/calendar',route=>route.abort(),{times:1})
  await confirm(page).getByText('确认撤回').click()
  await expect(calendar(page)).toContainText('未收到撤回结果')
  await expect(receipt(page)).toContainText('已撤回')
  await calendar(page).getByText('重新查询').click()
  await expect(calendar(page).locator('.booking')).toContainText('已撤回')
  await calendar(page).getByRole('button',{name:'关闭'}).click()
  await expect(receipt(page)).toContainText('已撤回')
  expect(attempts).toBe(1)
})

test('only simulated pending requests with a valid request ID offer withdrawal',async({page})=>{
  await start(page)
  const row={simulated:true,status:'REQUESTED',slot:'2026-12-25T10:00:00+08:00',name:'栖云里',unitId:'U101',requestId:crypto.randomUUID()}
  await page.route('**/calendar',route=>route.fulfill({json:{bookings:[
    {...row,id:'1',status:'ACCEPTED'},{...row,id:'2',status:'WITHDRAWN'},
    {...row,id:'3',requestId:null},{...row,id:'4',requestId:'../unknown'},{...row,id:'5',simulated:false}
  ]}}))
  await menu(page,'看房日历')
  await expect(calendar(page).locator('.booking')).toHaveCount(5)
  await expect(calendar(page).getByText('撤回申请')).toHaveCount(0)
})

for(const code of [404,409]){
  test('withdrawal rechecks changed calendar after HTTP '+code,async({page})=>{
    await start(page)
    let attempts=0
    const row={id:'1',simulated:true,slot:'2026-12-25T10:00:00+08:00',name:'栖云里',unitId:'U101',requestId:crypto.randomUUID()}
    await page.route('**/calendar',route=>route.fulfill({json:{bookings:attempts && code===404?[]:[
      {...row,status:attempts?'ACCEPTED':'REQUESTED'}
    ]}}))
    await page.route(endpoint,route=>{attempts++;return route.fulfill({status:code,json:{}})})
    await menu(page,'看房日历')
    await calendar(page).getByText('撤回申请').click()
    await confirm(page).getByText('确认撤回').click()
    await expect(calendar(page)).toContainText(code===404?'找不到这条申请':'无法撤回')
    await expect(calendar(page)).toContainText(code===404?'暂无申请':'房东已接受')
    await expect(calendar(page).getByText('撤回申请')).toHaveCount(0)
    expect(attempts).toBe(1)
  })
}
