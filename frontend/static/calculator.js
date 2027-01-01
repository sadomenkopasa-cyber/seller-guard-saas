// Monetary inputs use kopecks, percentage inputs use basis points.
// Round operating amounts to nearest kopeck and price floors upward.
const units = n => BigInt(Math.round(Number(n) * 100))
const money = n => Number(n) / 100
const BP = 10000n
const nearest = (a,b) => (a + b / 2n) / b
const ceil = (a,b) => (a + b - 1n) / b

export function calculate(product, scenario) {
  const {price, discount, spp, ads, commission, target, sellerPays} = scenario
  const promo = BP - units(discount)
  const sellerFactor = sellerPays ? BP - units(spp) : BP
  const factor = promo * sellerFactor
  const revenue = nearest(units(price) * factor, BP ** 2n)
  const storefront = sale => sellerPays ? sale : nearest(sale * (BP-units(spp)), BP)
  const buyerPrice = storefront(revenue)
  const buyout = units(product.buyout)
  const returns = units(product.details?.returns ?? 0)
  const shipping = units(product.logistics) + nearest(returns * (BP-buyout), buyout)
  const fixed = units(product.cost) + shipping
  const rates = [product.tax, commission, ads].map(units)
  const acquiring = units(1.5)
  const charges = sale => rates.reduce((sum,k)=>sum+nearest(sale*k,BP), nearest(storefront(sale)*acquiring,BP))
  const fees = charges(revenue)
  const profit = revenue - fees - fixed
  const margin = revenue > 0n ? Number(profit * 100n) / Number(revenue) : null
  const kept = BP - units(target)
  const remainder = (kept - rates.reduce((a,b)=>a+b)) * BP - acquiring*(sellerPays?BP:BP-units(spp))
  let safe = null
  if (remainder>0n) {
    let candidate = fixed>3n ? ceil((fixed-3n)*BP*BP,remainder) : 1n
    while (candidate<1000000000000n) {
      const required = ceil((fixed+charges(candidate))*BP,kept)
      if (required<=candidate) { safe=candidate; break }
      candidate=required
    }
  }
  const base = safe && factor ? ceil(safe * BP ** 2n, factor) : null
  return {
    buyerPrice: money(buyerPrice), revenue: money(revenue), shipping: money(shipping),
    profit: money(profit), fees: money(fees), margin,
    safe: safe ? money(safe) : null, base: base ? money(base) : null,
  }
}

export const percent = n => n === null ? '—' : number(n) + ' %'
const formatter = new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 2})
export const number = n => formatter.format(Number(n))
export const rub = n => n == null ? '—' : number(n) + ' ₽'

export function simulator(el, product, onSave, offer=null, threshold=20) {
  const sliders = [['discount','Скидка в акции',offer?.discount ?? product.details?.promo ?? 15], ['spp','СПП',offer?0:10], ['ads','ДРР (реклама)',offer?0:8]]
  el.innerHTML = `<div class="sim grid lg:grid-cols-2 gap-5">
    <form class="panel grid gap-5" autocomplete="off">
      <div class="grid grid-cols-2 gap-3">
        <label>Цена до акции, ₽<input type="number" step=".01" min=".01" max="9999999999.99" required name="price" placeholder="Укажите цену" value="${offer?.base ?? product.price ?? ''}"></label>
        <label>Комиссия, %<input type="number" step=".01" min="0" max="100" required name="commission" placeholder="Укажите ставку" value="${product.commission ?? ''}"></label>
      </div>
      ${sliders.map(([key,title,value]) => `<label class="slider"><span>${title}<output data-value="${key}"></output></span>
        <input type="range" min="0" max="100" step="${key==='discount' && product.details?.promo!=null?'.01':'1'}" value="${value}" name="${key}" aria-label="${title}"></label>`).join('')}
      <label class="flex items-center gap-2"><input type="checkbox" name="sellerPays">СПП за счёт продавца</label>
      <label class="flex items-center justify-between gap-3">Целевая маржа, %
        <input name="target" type="number" min="0" max="100" step="0.01" value="${threshold}" required></label>
      ${onSave ? '<button class="btn secondary">Сохранить цену и комиссию</button>' : ''}
    </form>
    <div class="panel result">
      <h3 class="flex gap-2 items-center"><i data-lucide="calculator"></i>Расчёт на единицу</h3>
       ${offer?.exact_price?`<p class="mt-3 text-sm muted">Цена из акции · ${rub(offer.price)} при скидке ${percent(offer.discount)}. При изменении цены или скидки показываем сценарий.</p>`:''}
      <div class="grid grid-cols-2 gap-3 my-5" data-metrics>
        <div>Чистая прибыль<strong data-res="profit"></strong></div>
        <div>Маржинальность<strong data-res="margin"></strong></div>
      </div>
      <div class="safe"><span>Минимальная безопасная цена</span><strong data-res="safe"></strong>
        <div>До скидок <b data-res="base"></b></div></div>
      <dl class="mt-4">
        ${[['buyerPrice','Цена для покупателя'],['revenue','Выручка продавца'],['cost','Закупка'],['shipping','Логистика с учётом выкупа'],['fees','Комиссия, налог, эквайринг и реклама']].map(([key,title])=>`<div><dt>${title}</dt><dd data-res="${key}"></dd></div>`).join('')}
      </dl>
      <p class="text-sm mt-4 muted" data-note></p>
    </div></div>
    <details class="mt-4"><summary>Как устроен расчёт?</summary>
      <p>По умолчанию СПП оплачивает площадка. Она меняет цену покупателя. Включите флажок, если СПП уменьшает вашу выручку. Скидки применяются последовательно.</p>
      <p>Из выручки вычитаем закупку, прямую логистику, возвраты с учётом выкупа, эквайринг 1,5% от цены покупателя и проценты от выручки за комиссию, налог и рекламу. Маржа равна прибыли, делённой на выручку. Минимальная цена продажи покрывает эти расходы и целевую маржу. Сумма до скидок учитывает выбранную акцию.</p>
      <p>Это демоверсия. В кабинете можно задать упаковку, хранение, возвраты, базу налога и лимит просадки прибыли.</p>
    </details>`
  const form = el.querySelector('form')
  const field = key => form.elements.namedItem(key)
  function render() {
    const s = {offer}
    for (const input of form.querySelectorAll('input')) {
      s[input.name] = input.type === 'checkbox' ? input.checked : input.valueAsNumber
      if (input.type === 'range') {
        el.querySelector(`[data-value="${input.name}"]`).textContent = percent(input.valueAsNumber)
        input.style.setProperty('--pos', input.value + '%')
      }
    }
    const valid = !form.querySelector(':invalid')
    const r = valid ? calculate(product, s) : {}
    r.cost = product.cost
    el.querySelectorAll('[data-res]').forEach(node => {
      const key = node.dataset.res
      node.textContent = !valid ? '—' : key === 'margin' ? percent(r.margin) : rub(r[key])
    })
    const below = r.margin + 1e-9 < s.target
    el.querySelector('[data-metrics]').className = 'grid grid-cols-2 gap-3 my-5 ' +
      (!valid ? '' : r.profit < 0 ? 'loss' : r.margin == null || below ? 'warn' : 'gain')
    el.querySelector('[data-note]').textContent = !valid ? 'Заполните цену, комиссию и целевую маржу в допустимом диапазоне.' :
      r.safe == null ? 'Целевая маржа недостижима при текущих процентных расходах.' :
      r.base == null ? 'При скидке 100 % нет выручки. Уменьшите скидку.' :
      r.profit < 0 ? 'Продажа убыточна. Уменьшите скидку или повысьте цену.' :
      below ? 'Маржа ниже цели. Проверьте цену до скидок.' : 'Целевая маржа достигнута.'
  }
  form.oninput = render
  form.onsubmit = e => {
    e.preventDefault()
    if (onSave) onSave(field('price').value,field('commission').value,form)
  }
  render()
}
