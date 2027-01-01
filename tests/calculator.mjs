import assert from 'node:assert/strict'
import {calculate} from '../frontend/static/calculator.js'

const product = {cost: 300, logistics: 50, tax: 5, buyout: 50}
const scenario = {price: 1000, discount: 20, spp: 10, commission: 10, ads: 5, target: 20}
const result = calculate(product, scenario)
assert.equal(result.revenue, 800)
assert.equal(result.buyerPrice, 720)
assert.equal(result.shipping, 50)
assert.equal(result.profit, 279.2)
assert.equal(result.margin, 34.9)
assert.equal(result.safe, 596.78)
assert.equal(result.base, 745.98)
const withSeller = calculate(product, {...scenario, sellerPays:true})
assert.equal(withSeller.revenue, 720)
assert.equal(withSeller.profit, 215.2)
assert.equal(calculate(product,{...scenario, discount: 100}).margin, null)
assert.equal(calculate(product,{...scenario, target: 80}).safe, null)
assert.ok(calculate(product,{...scenario, discount: 70}).profit < 0)
assert.equal(calculate(product,{...scenario,price:833.34}).revenue,666.67)
assert.equal(calculate(product,{...scenario,price:833.33}).revenue,666.66)
assert.equal(calculate(product,{...scenario,discount:100}).base,null)
assert.equal(calculate(product,{...scenario,spp:100}).profit,290)
assert.equal(calculate({...product,details:{returns:30}},scenario).shipping,80)
console.log('Calculator checks passed')
