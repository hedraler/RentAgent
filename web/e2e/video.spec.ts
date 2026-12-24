import {test,expect,type Locator} from '@playwright/test'
import {resolve} from 'node:path'
import {readFileSync,writeFileSync} from 'node:fs'
import {answers,button,menu,previewCard,receipt,reply,profile,slotCard,slots,startNew} from './chat'
import type {Run,View} from '../src/api'

// Run this spec alone so its local calendar starts empty. No intercepted API responses.
const live=process.env.RENT_VIDEO?.startsWith('cloud-')??false
const file = live ? 'rentagent-qwen.webm':'rentagent.webm'
const recording=process.env.RENT_VIDEO==='record'||process.env.RENT_VIDEO==='cloud-record'
if(recording || process.env.RENT_VIDEO==='rehearse'||process.env.RENT_VIDEO==='cloud-rehearse'){
  test('RentAgent • three-minute local walkthrough',async({browser,baseURL},testInfo)=>{
    test.setTimeout(240000)
    expect(baseURL).toBe(live?'http://127.0.0.1:18038':'http://127.0.0.1:18018')
    const viewport={width:1440,height:972}
    const context=await browser.newContext({
      baseURL,viewport,locale:'zh-CN',
      recordVideo:recording?{dir:testInfo.outputPath('capture'),size:viewport}:undefined
    })
    const page=await context.newPage()
    const runs:Pick<Run,'runId'|'usage'|'transport'|'ms'|'degraded'>[]=[]
    let sessionUrl=''
    page.on('response',async response=>{
      if(live && response.url().endsWith('/runs') && response.ok()) {
        sessionUrl=response.url().slice(0,-5)
      }
    })
    const inspectRun=async()=>{
      if(!live)return
      expect(sessionUrl).toMatch(/^http:\/\/127\.0\.0\.1:18038\/api\/agent\/v1\/sessions\/[a-f0-9]+$/)
      const v=await (await context.request.get(sessionUrl)).json() as View
      const r=v.lastRun!
      expect(r.degraded).toHaveLength(0)
      expect(r.transport).toBe('stdio')
      if(r.retrieval?.rankedIds?.length) {
        expect(r.retrieval.vectorBackend).toContain('milvus-standalone/text-embedding-v4')
        expect(r.retrieval.keywordBackend).toBe('mysql-ngram')
      }
      runs.push({runId:r.runId,usage:r.usage,transport:r.transport,ms:r.ms,degraded:r.degraded})
    }
    const clock=Date.now()
    const until=async(seconds:number)=>{
      if(recording) await page.waitForTimeout(Math.max(0,seconds*1000-(Date.now()-clock)))
    }
    const caption=async(at:number,chapter:string,text:string)=>{
      await until(at)
      await page.evaluate(({chapter,text})=>{
        document.getElementById('chapter')!.textContent=chapter
        document.getElementById('subtitle')!.textContent=text
      },{chapter,text})
    }
    const press=async(target:Locator)=>{
      await target.hover()
      if(recording) await page.waitForTimeout(480)
      await target.click()
    }
    const dialog=page.getByRole('dialog')
    const close=async()=>press(dialog.getByRole('button',{name:'关闭'}))
    const ask=async(text:string)=>{
      const entry=page.getByRole('textbox',{name:'找房条件'})
      await expect(entry).toBeEnabled()
      await entry.focus()
      if(recording){
        for(const char of text){
          await page.keyboard.insertText(char)
          await page.waitForTimeout(80)
        }
        await page.waitForTimeout(650)
      }else await entry.fill(text)
      await expect(entry).toHaveValue(text)
      const count=await answers(page).count()
      await entry.press('Enter')
      await expect(answers(page)).toHaveCount(count+1)
      await expect(page.locator('.failure')).toHaveCount(0)
      await inspectRun()
    }
    try{
      // Use a separate caption rail outside the application, including after reload.
      await page.addInitScript(()=>{
        document.addEventListener('DOMContentLoaded',()=>{
          const style=document.createElement('style')
          style.textContent=`
            .ra-app{height:calc(100dvh - 72px)!important}
            dialog::backdrop{clip-path:inset(0 0 72px 0)}
            #captions{position:fixed;inset:auto 0 0;height:72px;background:#123e38;color:white;
              display:flex;align-items:center;gap:28px;padding:0 48px;font:22px "Microsoft YaHei UI",sans-serif}
            #chapter{font-size:20px;font-weight:bold;color:#d5ecc5;border-right:1px solid #6f9c8c;padding-right:28px}
            #captions:after{content:"RentAgent";margin-left:auto;color:#bcdace;font:600 21px "Segoe UI"}
            button:hover{outline:2px solid #2f8e78;outline-offset:3px}
          `
          document.head.append(style)
          const rail=document.createElement('div')
          rail.id='captions'
          rail.innerHTML='<span id="chapter">杭州找房</span><span id="subtitle">本地演示采用模拟房源、路线和预约。</span>'
          document.body.append(rail)
        })
      })
      if(live) {
        const health=await (await context.request.get('/api/agent/v1/health')).json()
        expect(health).toMatchObject({mode:'demo',storage:'mysql',cache:'redis',mcp:'stdio',parser:'qwen',vectors:'cloud',index:{degraded:[]}})
      }
      await page.goto('/')
      if(live) {
        await caption(0,'Qwen 联调','真实模型、向量检索和重排，房源、路线与看房申请均为模拟。')
        await expect(page.locator('.ra-greeting')).toBeVisible()
        await expect(page.locator('article')).toHaveCount(0)
        expect(sessionUrl).toBe('') // No billable implicit example in cloud mode.
      } else {
        await expect(page.locator('.ra-greeting')).toBeVisible()
        await expect(page.locator('article')).toHaveCount(0)
        await until(5)
      }
      await caption(6,'找房条件','先说清区域、租法、预算和通勤上限，暂时不指定目的地。')
      await ask('杭州滨江整租，月租不超 3500 元，喜欢安静，地铁通勤最多 35 分钟。')
      await expect(reply(page)).toContainText('想通勤到哪里')
      await caption(14,'补充信息','还缺通勤终点。保留刚才的条件，继续补充到站要求。')
      await until(19)
      await ask('到江陵路地铁站，工作日早上九点前到。')
      await expect(page.locator('article')).toHaveCount(3)
      await caption(24,'房源筛选','核对三套房的月租与模拟通勤时间。养猫政策不明确的房源会单独标注。')
      await until(31)
      await press(page.locator('article').first().getByText('查看详情'))
      await expect(dialog).toContainText('U102')
      await expect(dialog).toContainText('查询于')
      await caption(32,'房源依据','闻溪庭的公开资料写明卧室向内院。现场噪声仍需看房时确认。')
      await until(39)
      await close()
      await caption(41,'调整预算','把预算上限改为 3200 元，同时比较前两套。')
      await until(45)
      await ask('上限改成 3200 元，比较前两套。')
      await expect(page.locator('.ra-compare')).toContainText('清川公寓')
      await expect(page.locator('.ra-compare')).toContainText('闻溪庭')
      await caption(50,'逐项比较','清川公寓月租低 100 元，但卧室临街。闻溪庭可养猫，通勤时间也稍短。')
      await until(59)
      await menu(page,'运行记录')
      await expect(dialog).toContainText('执行步骤')
      await caption(60,'调用记录',live?'Qwen 解析预算并选择核验工具。已有路线仍有效，只复核房源。':'查看本次调整涉及的执行步骤、工具调用与耗时。')
      if(recording) await page.waitForTimeout(3500)
      await dialog.evaluate(el=>el.scrollTop=el.scrollHeight)
      await until(67)
      await close()
      await caption(68,'规则问答','临时改变计划，能否取消看房申请？')
      await ask('如果临时有事，能取消吗？')
      await until(74)
      await press(reply(page).locator('.ra-cite'))
      await expect(dialog).toContainText('R01 v2')
      await caption(75,'查阅原文','模拟规则 R01 第 2 版允许撤回待确认的申请。房东接受后需另查条款。')
      await until(84)
      await close()
      await caption(86,'指代识别','沿用当前对比顺序，选择第二套房的周六下午时段。')
      await until(90)
      await ask('第二套周六下午帮我约一下。')
      await expect(slotCard(page)).toContainText('清川公寓 · U103')
      await caption(94,'选择时段','先选一个可用时间，再预览看房申请。')
      await until(98)
      await press(slots(page).first())
      await until(101)
      await press(button(slotCard(page),'预览申请'))
      await expect(previewCard(page)).toContainText('前确认')
      await caption(102,'确认草稿','核对单元、月租、北京时间和费用。此时还没有提交申请。')
      await until(110)
      await page.reload()
      await expect(button(page,'确认申请')).toBeVisible()
      await caption(111,'恢复会话','刷新后可以找回草稿，继续核对同一份申请。')
      await until(115)
      await expect(previewCard(page)).toContainText('U103')
      await until(119)
      await press(button(previewCard(page),'确认申请'))
      await expect(receipt(page)).toContainText('待房东确认')
      await caption(120,'模拟回执','申请已提交，接下来需要等待房东确认。')
      await until(126)
      await menu(page,'看房日历')
      await expect(dialog.locator('.booking')).toHaveCount(1)
      await caption(128,'看房日历','在租客甲的日历中查阅模拟申请编号和状态。')
      await until(134)
      await close()
      await menu(page,'长期偏好')
      await caption(136,'长期偏好','明确保存月租上限，留给下一次找房使用。')
      await press(dialog.getByRole('button',{name:'编辑月租上限'}))
      await dialog.getByRole('spinbutton').fill('3200')
      await until(141)
      await press(dialog.getByText('保存',{exact:true}))
      await expect(dialog).toContainText('已保存')
      await until(145)
      await close()
      await startNew(page)
      await menu(page,'长期偏好')
      await expect(dialog).toContainText('3200 元')
      await close()
      await caption(147,'跨会话记忆','新对话带入租客甲已保存的预算。')
      await until(152)
      await profile(page,'乙')
      await menu(page,'看房日历')
      await expect(dialog).toContainText('暂无申请')
      await caption(153,'身份隔离','切到租客乙，日历里看不到租客甲的申请。')
      await until(159)
      await close()
      await profile(page,'甲')
      await ask('滨江整租，到江陵路地铁站通勤不超过 35 分钟。')
      await expect(page.locator('article')).toHaveCount(2)
      await press(button(page,'补充找房条件'))
      await expect(page.locator('.ra-active-filters')).toContainText('3200')
      await close()
      await caption(164,'校验结果','沿用保存的预算，再补充区域、租法和通勤要求。')
      await until(168)
      await menu(page,'运行记录')
      await expect(dialog).toContainText('模型用量')
      await caption(169,'运行记录','用脱敏运行编号关联执行步骤，核对本轮调用耗时和模型用量。')
      await until(174)
      await dialog.evaluate(el=>el.scrollTop=el.scrollHeight)
      await until(180)
      if(live) {
        expect(runs).toHaveLength(6)
        expect(runs.filter(r=>r.usage.calls>0).length).toBeGreaterThanOrEqual(5)
        if(recording) writeFileSync('../reports/video-cloud.json',JSON.stringify({mode:'synthetic live Qwen',runs},null,2))
      }
    }finally{
      await context.close()
    }
    if(recording) await page.video()!.saveAs(resolve('../docs/demo/'+file))
  })
}

if(process.env.RENT_VIDEO==='check'||process.env.RENT_VIDEO==='cloud-check'){
  test('video • duration, resolution and seekable chapter frames',async({page})=>{
    const clip=readFileSync('../docs/demo/'+file)
    await page.route('**/walkthrough.webm',route=>{
      const range=route.request().headers().range?.match(/^bytes=(\d+)-(\d*)$/)
      const start=Number(range?.[1]||0)
      const end=Math.min(Number(range?.[2]||clip.length-1),clip.length-1)
      const headers:Record<string,string>={'Accept-Ranges':'bytes'}
      if(range) headers['Content-Range']='bytes '+start+'-'+end+'/'+clip.length
      return route.fulfill({status:range?206:200,contentType:'video/webm',headers,body:clip.subarray(start,end+1)})
    })
    await page.route('**/player',route=>route.fulfill({
      contentType:'text/html',body:'<body style="margin:0"><video src="./walkthrough.webm" preload="auto"></video></body>'
    }))
    await page.setViewportSize({width:1440,height:972})
    await page.goto('/player')
    const clipElement=page.locator('video')
    await expect.poll(()=>clipElement.evaluate((v:HTMLVideoElement)=>v.readyState)).toBeGreaterThan(1)
    const info=await clipElement.evaluate((v:HTMLVideoElement)=>({duration:v.duration,width:v.videoWidth,height:v.videoHeight}))
    console.log(info)
    expect(info.width).toBe(1440)
    expect(info.height).toBe(972)
    expect(info.duration).toBeGreaterThan(177)
    expect(info.duration).toBeLessThan(190)
    for(const seconds of [15,35,53,78,106,123,144,175]){
      await clipElement.evaluate((v:HTMLVideoElement,t)=>new Promise<void>(done=>{
        v.onseeked=()=>done()
        v.currentTime=t
      }),seconds)
      await page.screenshot({path:'../runtime/'+(live?'qwen-':'')+'chapter-'+seconds+'.png'})
    }
  })
}
