import {test,expect,type Page} from '@playwright/test'
import {
  answers,button,cards,closeDialog,compare,confirm,defaults,facts,field,menu,pair,preview as makeDraft,
  previewCard,profile,receipt,reply,send as ask,session,sidebar,slotCard,slots,start,startNew,visit
} from './chat'

const preview = async (page:Page,name:string) => {
  if(process.env.RENT_PREVIEW==='1') await page.screenshot({path:'../runtime/'+name+'.png'})
}

test.beforeEach(async({page})=>{await start(page)})

test('desktop • change filters, compare and reset',async({page})=>{
  await preview(page,'desktop')
  await compare(page,1,2)
  await expect(pair(page)).toHaveText(['栖云里','清川公寓'])
  await ask(page,'预算改为 3200')
  await expect(cards(page)).toHaveCount(2)
  await ask(page,'一定要能养猫')
  await expect(cards(page)).toHaveCount(1)
  await page.reload()
  await expect(answers(page)).toHaveCount(4)
  await expect(cards(page)).toHaveCount(1)
  await expect(answers(page).first().locator('.ra-card')).toHaveCount(3)
  await expect(pair(page)).toHaveText(['栖云里','清川公寓'])
  await startNew(page)
  await ask(page,'滨江整租，地铁通勤 35 分钟以内')
  await expect(reply(page)).toContainText('想通勤到哪里')
  await ask(page,'到江陵路站')
  await expect(cards(page)).toHaveCount(3)
  await ask(page,'预算只有 2000')
  await expect(cards(page)).toHaveCount(0)
  await expect(reply(page)).toContainText('没有同时符合')
})

test('draft survives reload and explicit confirmation stays pending',async({page})=>{
  await makeDraft(page,'闻溪庭')
  await preview(page,'draft')
  await page.reload()
  await expect(button(previewCard(page),'确认申请')).toBeVisible()
  expect((await session(page)).booking).toBeNull()
  await confirm(page)
  await profile(page,'乙')
  await expect(page.locator('.ra-greeting')).toBeVisible()
  await expect(receipt(page)).toHaveCount(0)
  await profile(page,'甲')
  await expect(receipt(page)).toContainText('待房东确认')
})

test('mobile • navigation, comparison and input remain reachable',async({page})=>{
  await page.setViewportSize({width:390,height:844})
  await preview(page,'mobile-chat')
  await expect(cards(page).first()).toBeVisible()
  await compare(page,0,1)
  await expect(pair(page)).toHaveText(['闻溪庭','栖云里'])
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await expect(field(page)).toBeInViewport()
  await ask(page,'重新找，滨江分间，带独卫')
  await expect(cards(page)).toHaveCount(1)
  await expect(cards(page)).toContainText('东卧')
  await preview(page,'mobile-results')
})

test('multi-turn • combined request, evidence and appointment target',async({page})=>{
  await ask(page,'上限改成 3200 元，比较前两套。')
  await expect(pair(page)).toHaveText(['闻溪庭','清川公寓'])
  await preview(page,'compare')
  await ask(page,'如果临时有事，能取消吗？')
  await reply(page).locator('.ra-cite').click()
  await expect(page.getByRole('dialog')).toContainText('待房东确认的看房申请可撤回')
  await closeDialog(page)
  await ask(page,'第二套周六下午帮我约一下。')
  await expect(slotCard(page)).toContainText('清川公寓 · U103')
  await slots(page).first().click()
  await button(slotCard(page),'预览申请').click()
  await button(previewCard(page),'放弃申请').click()
  await expect(previewCard(page)).toContainText('已放弃，未提交')
  await expect(button(slotCard(page),'选择看房时间')).toBeVisible()
  await expect(receipt(page)).toHaveCount(0)
})

test('ranking • public evidence, unknowns and versioned rules',async({page})=>{
  await button(cards(page).first(),'查看详情').click()
  const dialog=page.getByRole('dialog')
  await expect(dialog).toContainText('U102')
  await expect(dialog).toContainText('30 分钟')
  await expect(dialog).toContainText('查询于')
  await preview(page,'evidence')
  await closeDialog(page)
  await button(page,'补充找房条件').click()
  await dialog.getByLabel('排序').selectOption('租金从低到高')
  await button(page,'填入对话框').click()
  await ask(page,await field(page).inputValue())
  await expect(cards(page).first()).toContainText('清川公寓')
  await expect(cards(page).first()).toContainText('待核实')
  await ask(page,'看房收费吗？')
  await reply(page).locator('.ra-cite').click()
  await expect(dialog).toContainText('R03')
  await expect(dialog).toContainText('不收取费用')
  await closeDialog(page)
  await ask(page,'如果临时有事，能取消吗？')
  await page.reload()
  await expect(answers(page)).toHaveCount(4)
  await reply(page).locator('.ra-cite').click()
  await expect(dialog).toContainText('R01 v2')
  await expect(dialog).not.toContainText('旧版')
})

test('memory • explicitly edit and forget across sessions and profiles',async({page})=>{
  const dialog=page.getByRole('dialog')
  await menu(page,'长期偏好')
  await button(dialog,'编辑月租上限').click()
  await dialog.getByRole('spinbutton').fill('3210')
  await button(dialog,'保存').click()
  await expect(dialog).toContainText('3210 元')
  await preview(page,'preferences')
  await closeDialog(page)
  await startNew(page)
  await ask(page,'滨江整租')
  await facts(page,'3210')
  await profile(page,'乙')
  await menu(page,'长期偏好')
  await expect(dialog).toContainText('未设置')
  await expect(dialog).not.toContainText('3210')
  await closeDialog(page)
  await profile(page,'甲')
  await menu(page,'长期偏好')
  await button(dialog,'清除月租上限').click()
  await button(dialog,'确认清除').click()
  await expect(dialog).toContainText('已清除')
  await closeDialog(page)
  await startNew(page)
  await ask(page,'滨江整租')
  expect((await session(page)).filters.budget).toBeNull()
})

async function interruptRuns(page:Page,afterProgress=false){
  const posts:string[]=[]
  page.on('request',request=>{
    if(request.method()==='POST') posts.push(new URL(request.url()).pathname.split('/').at(-1)!)
  })
  await page.route('**/runs',async route=>{
    const response=await route.fetch()
    const data=await response.text()
    const cut=afterProgress ? data.indexOf('\n\n')+2 : data.lastIndexOf('event: completed')
    expect(cut).toBeGreaterThan(1)
    await route.fulfill({response,body:data.slice(0,cut)})
  })
  return posts
}


test('dropped SSE • read committed result once without replaying the request',async({page})=>{
  const posts=await interruptRuns(page)
  await ask(page,'预算改为 3200')
  await expect(cards(page)).toHaveCount(2)
  expect(posts).toEqual(['runs'])
})

test('dropped SSE • normalized bedroom counts do not prompt a duplicate submission',async({page})=>{
  const posts=await interruptRuns(page)
  await ask(page,'重新找杭州整租，2室1厅')
  await expect(page.locator('.ra-bubble').last()).toContainText('二室1厅')
  await facts(page,'2 室1 厅')
  await expect(field(page)).toHaveValue('')
  expect(posts).toEqual(['runs'])
})

test('dropped SSE • recover comparison and its second viewing target from session evidence',async({page})=>{
  const posts=await interruptRuns(page,true)
  await ask(page,'比较后两套')
  await expect(pair(page)).toHaveText(['栖云里','清川公寓'])
  await ask(page,'第二套周六下午帮我约一下。')
  await expect(slotCard(page)).toContainText('清川公寓 · U103')
  await expect(slots(page).first()).toBeVisible()
  expect(posts).toEqual(['runs','runs'])
})

test('dropped SSE • newer session retains historical visit but does not open stale times',async({page})=>{
  const posts=await interruptRuns(page)
  await page.route(/\/sessions\/[a-f0-9]+$/,async route=>{
    const response=await route.fetch()
    const view=await response.json()
    expect(view.lastAction).toBe('slots/U101')
    const later={id:'later',role:'assistant',text:'会话已更新'}
    await route.fulfill({response,json:{...view,messages:[...view.messages,later],version:view.version+1}})
  })
  await field(page).fill('第二套周六看房')
  await field(page).press('Enter')
  await expect(reply(page)).toContainText('会话已更新')
  await expect(slotCard(page)).toContainText('栖云里')
  await expect(slots(page)).toHaveCount(0)
  await expect(field(page)).toHaveValue('')
  expect(posts).toEqual(['runs'])
})

test('calendar • clear stale selection after another tab changes the shared list',async({page,context})=>{
  await ask(page,'比较后两套')
  await expect(pair(page)).toHaveText(['栖云里','清川公寓'])
  await button(answers(page).first().locator('.ra-card').first(),'加入对比').click()
  await expect(page.locator('.ra-picked')).toBeVisible()
  const other=await context.newPage()
  await other.goto('/')
  await menu(other,'主对话')
  await expect(answers(other)).toHaveCount(2)
  await ask(other,'预算改为 3200')
  await expect(cards(other)).toHaveCount(2)
  await menu(page,'看房日历')
  await expect(page.getByRole('dialog')).toContainText('暂无申请')
  await closeDialog(page)
  await expect(cards(page).locator('strong')).toHaveText(['闻溪庭','清川公寓'])
  await expect(page.locator('.ra-picked')).toHaveCount(0)
  await ask(page,'比较前两套')
  await expect(pair(page)).toHaveText(['闻溪庭','清川公寓'])
  await expect(page.locator('.ra-compare')).toHaveCount(2)
})

test('connection failure • preserves input and permits an explicit retry',async({page})=>{
  await page.route('**/runs',route=>route.abort(),{times:1})
  await field(page).fill('预算改为 3200')
  await field(page).press('Enter')
  await expect(page.getByRole('alert')).toContainText('连接已中断')
  await expect(field(page)).toHaveValue('预算改为 3200')
  await button(page,'重试本轮').click()
  await expect(cards(page)).toHaveCount(2)
  await expect(answers(page)).toHaveCount(2)
})

test('lost booking receipt • reconcile original operation and show one calendar entry',async({page})=>{
  let confirmed=0,checked=0
  page.on('request',r=>{if(r.url().includes('/booking-operations/')) checked++})
  await page.route('**/booking-drafts/*/confirm',async route=>{
    confirmed++
    const response=await route.fetch()
    expect(response.ok()).toBeTruthy()
    await route.abort()
  })
  await makeDraft(page,'清川公寓')
  await expect(previewCard(page)).toContainText('提交时无需支付')
  await expect(previewCard(page)).toContainText('前确认')
  await confirm(page)
  expect(confirmed).toBe(1)
  expect(checked).toBe(1)
  await button(receipt(page),'看房日历').click()
  const dialog=page.getByRole('dialog')
  await expect(dialog.locator('.booking')).toHaveCount(1)
  await expect(dialog).toContainText('清川公寓')
  await closeDialog(page)
  await profile(page,'乙')
  await menu(page,'看房日历')
  await expect(dialog).toContainText('暂无申请')
})

test('trace • only sanitized metadata, usable at 320px',async({page})=>{
  await menu(page,'运行记录')
  const dialog=page.getByRole('dialog')
  await expect(dialog).toContainText('执行步骤')
  await expect(dialog).toContainText('模型用量')
  await expect(dialog).not.toContainText('江陵路')
  await expect(dialog).not.toContainText('confirmationToken')
  await preview(page,'trace')
  await closeDialog(page)
  await page.keyboard.press('Escape')
  await page.setViewportSize({width:320,height:640})
  await expect(cards(page).first()).toBeVisible()
  for(const selector of ['.ra-top','.ra-stream','.ra-card','.ra-actions','.ra-composer']){
    expect(await page.locator(selector).first().evaluate(el=>el.scrollWidth<=el.clientWidth+1),selector).toBeTruthy()
  }
  await preview(page,'small')
})

test('expired preview • never send an expired confirmation',async({page})=>{
  let confirms=0
  page.on('request',r=>{if(r.url().endsWith('/confirm')) confirms++})
  await page.clock.install()
  await makeDraft(page,'闻溪庭')
  await page.clock.fastForward('11:00')
  await expect(previewCard(page)).toContainText('确认卡已过期')
  await expect(button(page,'确认申请')).toHaveCount(0)
  await button(page,'重选时段').click()
  await expect(slots(page).first()).toBeVisible()
  expect(confirms).toBe(0)
})

test('conflicting bookings • two browsers race for the same time',async({page,browser,baseURL})=>{
  const other=await browser.newPage({baseURL})
  try{
    await other.goto('/')
    await profile(other,'乙')
    await ask(other,defaults)
    const time=await makeDraft(page,'闻溪庭')
    expect(await makeDraft(other,'闻溪庭')).toBe(time)
    await confirm(other)
    await button(page,'确认申请').click()
    await expect(previewCard(page)).toContainText('冲突')
    await expect(receipt(page)).toHaveCount(0)
    await button(page,'重选时段').click()
    await expect(slots(page).first()).toBeVisible()
    await expect(slotCard(page)).not.toContainText(time)
  }finally{await other.close()}
})

test('another tab changes identity • hide previous tenant data',async({page,context})=>{
  const other=await context.newPage()
  await other.goto('/')
  await expect(field(other)).toBeEnabled()
  await menu(page,'长期偏好')
  await expect(page.getByRole('dialog')).toContainText('租客甲')
  await profile(other,'乙')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.locator('.ra-card')).toHaveCount(0)
  await expect(page.locator('.ra-feed')).not.toContainText('江陵路')
  await expect(page.getByRole('alert')).toContainText('切换租客')
})

test('profile transition • wait for restored identity and apply preferences on the first turn',async({page})=>{
  await ask(page,'请记住我的预算 3200 元')
  await startNew(page)
  await profile(page,'乙')
  let unblock!:()=>void
  const hold=new Promise<void>(resolve=>{unblock=resolve})
  await page.route('**/profiles/activate',async route=>{
    await hold
    await route.continue()
  },{times:1})
  try{
    await (await sidebar(page)).locator('select').selectOption('甲')
    await expect(field(page)).toBeDisabled()
  }finally{unblock()}
  await expect(field(page)).toBeEnabled()
  await ask(page,'滨江整租，到江陵路地铁站通勤不超过 35 分钟。')
  await facts(page,'3200')
  await expect(cards(page)).toHaveCount(2)
  await expect(page.locator('.ra-feed')).toContainText('滨江整租，到江陵路地铁站通勤不超过 35 分钟。')
})
