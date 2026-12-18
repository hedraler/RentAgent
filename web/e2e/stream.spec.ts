import {test,expect} from '@playwright/test'
import {readFileSync} from 'node:fs'

test('SSE • progress, partial UTF-8 and repeated sequence numbers',async({page})=>{
  const fixture=JSON.parse(readFileSync('../fixtures/units.json','utf8'))
  const units=['U102','U101','U103'].map(id=>{
    const u=fixture.find((unit:{unitId:string})=>unit.unitId===id)
    return {...u,minutes:u.routes.江陵路}
  })
  const view={profile:'甲',sessionId:'stream',version:0,listVersion:0,messages:[],units:[],filters:{}}
  await page.route('**/api/agent/v1/**',route=>route.fulfill({json:
    route.request().url().endsWith('/health')?{parser:'local',mode:'demo'}:view
  }))
  // Control stream boundaries independently of browser/network buffering.
  await page.addInitScript(({view,units})=>{
    const original=window.fetch
    window.fetch=async(url,init)=>{
      if(!String(url).endsWith('/runs')) return original(url,init)
      const text=JSON.parse(String(init?.body)).text
      const answer='找到 3 套。先看闻溪庭，月租 3100 元。卧室向内院，远离主路。'
      const messages=[{id:'question',role:'user',text},{id:'answer',role:'assistant',text:answer,units}]
      const filters={district:'滨江区',mode:'WHOLE',budget:3500,minutes:35,station:'江陵路',order:'match',quiet:true}
      return new Response(new ReadableStream({start(controller){
        const push=(seq:number,type:string,data:object)=>{
          const json=JSON.stringify({seq,type,data,runId:'stream-test'})
          const bytes=new TextEncoder().encode('id: '+seq+'\r\nevent: '+type+'\r\ndata: '+json+'\r\n\r\n')
          for(const byte of bytes) controller.enqueue(new Uint8Array([byte]))
        }
        push(1,'progress',{message:'核对中'})
        window.addEventListener('partial',()=>{
          push(2,'answer_delta',{text:'找到 '})
          push(2,'answer_delta',{text:'找到 '})
          push(3,'answer_delta',{text:'3 套。'})
        },{once:true})
        window.addEventListener('finish',()=>{
          push(4,'completed',{view:{...view,units,filters,messages,version:1,listVersion:1},action:'search'})
          controller.close()
        },{once:true})
      }}),{headers:{'Content-Type':'text/event-stream'}})
    }
  },{view,units})
  await page.goto('/')
  await page.locator('textarea').fill('杭州滨江整租')
  await page.getByRole('button',{name:'发送'}).click()
  await expect(page.locator('.ra-working')).toContainText('核对中')
  await page.evaluate(()=>window.dispatchEvent(new Event('partial')))
  await expect(page.locator('.ra-answer .ra-prose')).toHaveText('找到 3 套。')
  await page.evaluate(()=>window.dispatchEvent(new Event('finish')))
  await expect(page.locator('.ra-answer .ra-prose')).toContainText('卧室向内院')
  await expect(page.locator('article')).toHaveCount(3)
  if(process.env.RENT_PREVIEW==='1'){
    await page.screenshot({path:'test-results/stream.png'})
    for(const width of [390,320]){
      await page.setViewportSize({width,height:width===390?844:640})
      await page.screenshot({path:'test-results/chat-'+width+'.png'})
      await page.locator('.ra-card').last().scrollIntoViewIfNeeded()
      await page.screenshot({path:'test-results/results-'+width+'.png'})
    }
  }
})
