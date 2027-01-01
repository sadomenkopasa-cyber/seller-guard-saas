import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
const source=await readFile(new URL('../frontend/static/price-tools.js',import.meta.url),'utf8')
const {priceTools}=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'))
const dom={'#safe-price':{},'#undo-prices':{},'#safe-result':{}}
let job, url, reloads=0
const state={filter:'bad',page:3,checked:new Set([1])}
priceTools({$:k=>dom[k],store:{name:'Магазин'},desk:{strict:true,limit:10,undo:'token'},
  state,dirty:new Set(),wait:async()=>{},action:f=>job=f(),notify:()=>{},
  api:async path=>{url=path;return {updated:2,outside:1}},reload:async()=>{
    dom['#safe-result']={}
    reloads++
  }})
globalThis.confirm=()=>false
dom['#safe-price'].onclick()
assert.equal(job,undefined)
globalThis.confirm=()=>true
dom['#safe-price'].onclick()
await job
assert.equal(url,'/desk/safe-prices')
assert.equal(state.filter,'total')
assert.equal(state.page,1)
assert.match(dom['#safe-result'].textContent,/Выше плана WB/)
dom['#undo-prices'].onclick()
await job
assert.equal(url,'/desk/safe-prices/token/undo')
assert.equal(reloads,2)
console.log('Price UI checks passed')
