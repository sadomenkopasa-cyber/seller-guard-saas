import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
const src=await readFile(new URL('../frontend/static/ads.js',import.meta.url),'utf8')
const {overview,table}=await import('data:text/javascript;base64,'+Buffer.from(src).toString('base64'))
const ad={campaign_id:'1',article:'A',kind:'Поиск',name:'<b>foo</b>',tip:'<script>',status:'loss',label:'Слив бюджета',
  views:1000,clicks:50,carts:20,orders:0,spend:'555.00',revenue:0,loss_spend:555,cpo:null,ctr:5,cart_cr:40,order_cr:0,cpc:11.1,drr:null,margin:15}
const row=table({rows:[ad]},s=>s.replaceAll('<','&lt;'))
assert.ok(!row.includes('<script>')&&!row.includes('<b>foo'))
assert.match(row,/11,1 ₽/)
assert.match(row,/Слив бюджета/)
const funnel=overview({campaigns:1,totals:ad})
assert.ok(!/NaN|Infinity|undefined/.test(funnel+row))
assert.match(funnel,/40%/)
assert.match(funnel,/555 ₽/)
console.log('Ads UI checks passed')
