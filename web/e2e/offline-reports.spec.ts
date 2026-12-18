import {expect,test,type Page} from '@playwright/test'
import {resolve} from 'node:path'
import {readFile} from 'node:fs/promises'
import {pathToFileURL} from 'node:url'

async function openLocal(page:Page, file:string) {
  const errors:string[]=[]
  page.on('pageerror',error=>errors.push(error.name))
  page.on('request',r=>{if(/^https?:/.test(r.url())) errors.push('external request')})
  await page.goto(pathToFileURL(resolve('../docs/'+file+'.html')).href)
  return errors
}
async function narrow(page:Page, width:number) {
  await page.setViewportSize({width,height:820})
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
}
test('offline report • switch metrics and inspect every held-out query',async({page})=>{
  const errors=await openLocal(page,'showcase')
  await expect(page.locator('#prompt')).toContainText('Q44')
  await expect(page.locator('#chart .value')).toHaveText(['0.4580','0.6705','0.8590'])
  await expect(page.locator('#evidence')).toContainText('E140')
  await expect(page.locator('#evidence')).toContainText('B 第 10 名')
  if (process.env.RENT_REVIEW_PREVIEW==='1') await page.screenshot({path:'../runtime/report-wide.png',fullPage:true})
  await page.getByRole('button',{name:'Recall@10'}).click()
  await expect(page.locator('#chart .value')).toHaveText(['0.3009','0.4285','0.5146'])
  await expect(page.locator('#method')).toContainText('平均理论上限为 0.5458')
  await expect(page.locator('#agentLink')).toHaveAttribute('href','../reports/verified/agent-delivery-http.json')
  await expect(page.getByRole('link',{name:'查看独立解析首测'})).toHaveAttribute('href','parsing.html#N014')
  await page.getByRole('button',{name:'P95 耗时'}).click()
  await expect(page.locator('#chart .value')).toHaveText(['517 ms','797 ms','1295 ms'])
  await page.getByRole('button',{name:'平均费用'}).click()
  await expect(page.locator('#chart .value').last()).toHaveText('¥0.00125750')
  await page.getByRole('button',{name:'退化最多'}).click()
  await expect(page.locator('#difference')).toHaveClass('down')
  await page.locator('#board .rank').filter({hasText:'E139'}).first().click()
  await expect(page.locator('#evidence')).toContainText('E139')
  for(const width of [1024,768,390,320]) await narrow(page,width)
  if (process.env.RENT_REVIEW_PREVIEW==='1') await page.screenshot({path:'../runtime/report-narrow.png',fullPage:true})
  for(let i=21;i<=60;i++){
    await page.locator('#choose').selectOption('Q'+i)
    await expect(page.locator('#prompt')).toContainText('Q'+i)
    await expect(page.locator('#evidence')).not.toBeEmpty()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  }
  await expect(page.locator('#board')).toContainText('没有通过硬条件')
  const turns=page.locator('#turns button')
  for(let i=0;i<5;i++) {
    await turns.nth(i).click()
    await expect(page.locator('#trace code')).toHaveText(/^run [a-f0-9]{32}$/)
  }
  await expect(page.locator('#reply')).toContainText('尚未提交')
  await page.locator('#status').click()
  await expect(page.locator('#cases li')).toHaveCount(26)
  await expect(page.locator('#cases .failed')).toHaveCount(0)
  await narrow(page,320)
  expect(errors).toEqual([])
})

test('human review • download and resume a temporary test label without network',async({page})=>{
  const errors=await openLocal(page,'review')
  await expect(page.locator('#total')).toContainText('0 / 2058')
  await narrow(page,320)
  await page.keyboard.press('2')
  await expect(page.locator('#index')).toContainText('第 2')
  await page.locator('#prev').click()
  await expect(page.locator('.grades button').last()).toHaveAttribute('aria-pressed','true')
  const pending=page.waitForEvent('download')
  await page.locator('#save').click()
  const download=await pending
  const buffer=await readFile(await download.path())
  await download.delete()
  await page.reload()
  await expect(page.locator('#total')).toContainText('0 / 2058')
  await page.locator('#file').setInputFiles({name:'trial.json',mimeType:'application/json',buffer})
  await expect(page.locator('#total')).toContainText('1 / 2058')
  await expect(page.locator('#index')).toContainText('第 2')
  await page.locator('#file').setInputFiles({name:'bad.json',mimeType:'application/json',buffer:Buffer.from('{}')})
  await expect(page.locator('#notice')).toContainText('无法导入')
  await expect(page.locator('#total')).toContainText('1 / 2058')
  await page.locator('#query').selectOption('Q33')
  await expect(page.locator('#index')).toContainText('/ 24 套')
  for(const w of [900,390,320]) await narrow(page,w)
  expect(errors).toEqual([])
})

test('architecture • offline diagrams have readable labels within the canvas',async({page})=>{
  for(const name of ['architecture','workflow']){
    await page.goto(pathToFileURL(resolve('../docs/'+name+'.svg')).href)
    await expect(page.locator('svg')).toHaveCount(1)
    const outside=await page.locator('svg').evaluate(svg=>{
      const bounds=(svg as SVGSVGElement).viewBox.baseVal
      return [...svg.querySelectorAll('text')].filter(label=>{
        const b=label.getBBox()
        return b.x<0||b.y<0||b.x+b.width>bounds.width||b.y+b.height>bounds.height
      }).map(label=>label.textContent)
    })
    expect(outside).toEqual([])
    if(process.env.RENT_REVIEW_PREVIEW==='1') await page.locator('svg').screenshot({path:'../runtime/'+name+'.png'})
  }
})

test('parsing review • compare each held-out result including missing outputs',async({page})=>{
  const errors=await openLocal(page,'parsing')
  await expect(page.locator('#overview')).toContainText('92 条（76.67%）')
  await expect(page.locator('#breakdown strong')).toHaveText(['120','77','15','15','13'])
  await expect(page.locator('#question')).toContainText('2500也不考虑')
  const edge=page.locator('tr[data-field="budgetExclusive"]')
  await expect(edge.locator('td').nth(3)).toHaveText('是')
  await expect(edge.locator('td').last()).toContainText('漏改')
  await page.locator('[data-group="combined"]').click()
  await expect(page.locator('#choice option')).toHaveCount(15)
  await page.locator('#cohort').selectOption('update')
  await expect(page.locator('#choice option')).toHaveCount(8)
  await expect(page.locator('#breakdown strong')).toHaveText(['60','36','10','8','6'])
  await page.locator('#next').click()
  await expect(page.locator('#position')).toHaveText('2 / 8')
  await page.locator('#back').click()
  await expect(page.locator('#position')).toHaveText('1 / 8')
  await page.getByRole('button',{name:'清空区间'}).click()
  await expect(page.locator('#outcome')).toContainText('4 处差异')
  await expect(page.locator('#values tr td:last-child.missed')).toHaveCount(4)
  await expect(page.locator('#choice option')).toHaveCount(120)
  if(process.env.RENT_REVIEW_PREVIEW==='1')await page.screenshot({path:'../runtime/parsing-wide.png',fullPage:true})
  await page.getByRole('button',{name:'提前追问'}).click()
  await expect(page.locator('#values .missed')).toHaveCount(0)
  await expect(page.locator('#usage')).toContainText('0 次调用')
  await page.locator('#allFields').check()
  await expect(page.locator('#values tr')).toHaveCount(23)
  await page.locator('#allFields').uncheck()
  for(const width of [1080,820,690,390,320])await narrow(page,width)
  const chooser=page.locator('#choice')
  for(let i=1;i<=120;i++){
    const id='N'+String(i).padStart(3,'0')
    await chooser.selectOption(id)
    await expect(page.locator('#outcome')).toContainText(id)
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  }
  await page.evaluate(()=>{window.location.hash='N119'})
  await expect(page.locator('#outcome')).toContainText('N119')
  await expect(page.locator('#values td.none')).toHaveCount(5)
  await expect(page.locator('#values tr td:last-child.missed')).toHaveCount(5)
  await page.getByRole('button',{name:'取消偏好'}).click()
  await expect(page.locator('#outcome')).toContainText('N090')
  if(process.env.RENT_REVIEW_PREVIEW==='1')await page.screenshot({path:'../runtime/parsing-narrow.png',fullPage:true})
  expect(errors).toEqual([])
})

