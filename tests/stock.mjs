import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
const src=await readFile(new URL('../frontend/static/stock.js',import.meta.url),'utf8')
const moduleText=src.replace(/^import .+$/gm,'')+'\nconst rub=n=>n+" ₽", help=k=>k'
const {stockBadge, lights, stockPanel, bindStock}=await import('data:text/javascript;base64,'+Buffer.from(moduleText).toString('base64'))
const info={quantity:14,daily:4,days:3.5,level:'low',manual:4,override:14,lost:2800}
assert.match(stockBadge(info,true),/14 шт. · хватит на 3,5 дн./)
assert.match(stockBadge({level:'unknown',quantity:0}),/Нет данных о продажах/)
assert.match(stockPanel(info),/2800 ₽/)
const low={dataset:{level:'low'}}
const strip={querySelectorAll:()=>[low]}
const totals={low:1,normal:0,excess:1,lost:2800,frozen:120,unknown:0}
let filter,call,job,changed=false
lights(strip,totals,'',v=>filter=v)
assert.match(strip.innerHTML,/2800 ₽/)
assert.match(strip.innerHTML,/120 ₽/)
low.onclick()
assert.equal(filter,'low')
lights(strip,totals,filter,v=>filter=v)
low.onclick()
assert.equal(filter,'')
const form={isConnected:true,querySelectorAll:()=>[
  {name:'quantity',value:'14',defaultValue:'14'},
  {name:'daily',value:'',defaultValue:'4'}]}
bindStock({querySelector:()=>form},{id:7},{api:async(...args)=>call=args,action:fn=>job=fn(),
  switching:()=>true,refresh:()=>changed=true,notify:()=>{}})
form.onsubmit({preventDefault:()=>{}})
await job
assert.deepEqual(call,['/desk/7/stock','PATCH',{daily:null}])
assert.ok(changed)
console.log('Stock UI checks passed')
