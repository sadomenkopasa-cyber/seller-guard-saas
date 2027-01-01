const tips={
  stockQty:'Число единиц в наличии. Следующая синхронизация с известным остатком или импорт с этой колонкой обновит значение.',
  stockDaily:'Сколько штук уходит за день. Вручную можно указать дробное значение. Очистите поле для расчёта по свежему отчёту за 7–30 дней. Берём заказы, при их отсутствии — выкупы.',
  stockDays:'Делим остаток на продажи в день. Красный означает менее 5 дней запаса. Жёлтый — более 60 дней или запас без продаж. Оценка риска равна продажам за 7 дней по текущей цене. Нажмите на статус ещё раз, чтобы снять фильтр.',
  target:'Минимальный процент чистой прибыли от цены продажи, который вы хотите получать. Всё, что ниже этого порога, система пометит как невыгодное.',
  mode:'Мягкий режим подходит для распродажи остатков. Достаточно достичь целевой маржи. Строгий режим дополнительно защищает прибыль с одной штуки. По сравнению с обычной ценой она может снизиться только в пределах лимита.',
  limit:'Сколько процентов чистой прибыли с одной штуки вы готовы потерять ради участия в акции. Работает в строгом режиме. При лимите 15% от прежних 100 ₽ должно остаться хотя бы 85 ₽.',
  price:'Цена без скидок. От неё отдельно считаются обычная скидка продавца и итоговая скидка в акции.',
  discount:'Ваша обычная скидка от базовой цены. По ней считаем прибыль до акции, с которой сравниваем результат распродажи.',
  promo:'Итоговая скидка для участия в распродаже от цены до скидок. Если обычная скидка 20%, а в акции 30%, товар за 1 000 ₽ будет стоить 700 ₽ вместо 800 ₽. Для шаблона WB берём плановую цену.',
  spp:'СПП или соинвест — скидка покупателю за счёт площадки. Снижает цену на витрине и эквайринг. Ваша выплата остаётся прежней. База УСН уменьшается, только если выбрана цена с СПП.',
  ads:'ДРР — доля выручки, которая уходит на рекламу внутри площадки, включая авторекламу, поиск и полки. При ДРР 10% с продажи на 1 000 ₽ на рекламу уйдёт 100 ₽.',
  buyout:'Какая доля заказанных товаров остаётся у покупателей. Чем ниже выкуп, тем больше возвратов приходится на одну продажу и тем дороже обходится логистика.',
  acquiring:'Комиссия банка или платёжной системы за приём оплаты. Считаем от цены с учётом СПП. При ставке 1,5% с оплаты 1 000 ₽ это 15 ₽.',
  tax:'Ваша ставка налога, например 6% для УСН «Доходы». Рядом можно выбрать, считать налог от выплаты продавцу или от цены покупателя.',
  basis:'Выплата продавца — сумма после вашей скидки до удержаний. Цена на витрине дополнительно учитывает скидку площадки. Выбор меняет сумму налога и прибыль.',
  cost:'Сколько вы заплатили за одну единицу товара при закупке. Это основной расход и база для расчёта ROI.',
  storage:'Расход на хранение одной штуки на складе до продажи. Если хранение бесплатно, поставьте 0.',
  packaging:'Стоимость упаковки и подготовки одной штуки к отправке. Включите сюда фулфилмент, если платите за него отдельно.',
  commission:'Доля цены продажи, которую площадка удерживает за свои услуги. Например, комиссия 12% с 1 000 ₽ составит 120 ₽.',
  logistics:'Стоимость доставки одной штуки до покупателя. Обратная доставка задаётся отдельно.',
  returns:'Стоимость одного возврата на склад. Для расчёта расходов на продажу умножаем её на ожидаемое число возвратов с учётом выкупа.',
  roi:'Окупаемость закупки. Показывает, сколько копеек чистой прибыли приносит каждый вложенный в товар рубль. При нулевой закупке ROI не определён.',
  safe:'Минимальная цена в акции, при которой вы достигаете целевой маржи. В строгом режиме она также защищает от превышения лимита просадки прибыли.',
  maximum:'Самая большая скидка от базовой цены, при которой достигнута цель. Если подходящей скидки нет, товар лучше исключить из акции.',
  scope:'Выберите товары из последней акции или весь каталог. Выбор определяет состав таблицы и файла Excel.',
  market:'Оставляет в таблице товары одной площадки. Массовое изменение по фильтру учитывает этот выбор.',
  search:'Поиск по названию, артикулу или номеру WB на всех страницах. Достаточно ввести часть слова или кода.',
  select:'Отмечает все товары на текущей странице. Чтобы изменить весь результат фильтра, снимите галочки и нажмите «Применить к отфильтрованным».'
}

export function help(key){
  const text=tips[key]
  if(!text) throw new Error('Нет подсказки для '+key)
  const value=text.replaceAll('&','&amp;').replaceAll('"','&quot;').replaceAll('<','&lt;')
  return '<span role="button" tabindex="0" class="ask" data-tip="'+key+'" data-tooltip="'+value+'" aria-label="Подсказка" aria-expanded="false">?</span>'
}

const box=document.getElementById('desk-hint')
const icon=target=>target?.closest?.('.ask[data-tooltip]')
let active=null, clicked=false

function hide(){
  if(!active)return
  active.removeAttribute('aria-describedby')
  active.setAttribute('aria-expanded','false')
  active=null
  clicked=false
  box.setAttribute('aria-hidden','true')
}

function place(){
  if(!active)return
  if(!active.isConnected || !active.getClientRects().length)return hide()
  const r=active.getBoundingClientRect()
  const view=window.visualViewport
  const x=view?.offsetLeft||0, y=view?.offsetTop||0
  const width=view?.width||document.documentElement.clientWidth
  const height=view?.height||document.documentElement.clientHeight
  const edge=10, gap=9
  box.style.maxWidth=Math.max(1,width-2*edge)+'px'
  box.style.maxHeight=Math.max(1,height-2*edge)+'px'
  const w=box.offsetWidth,h=box.offsetHeight
  const below=y+height-r.bottom, above=r.top-y
  const top=below>=h+gap+edge || below>=above ? r.bottom+gap : r.top-h-gap
  const left=r.left+(r.width-w)/2
  box.style.left=Math.max(x+edge,Math.min(x+width-edge-w,left))+'px'
  box.style.top=Math.max(y+edge,Math.min(y+height-edge-h,top))+'px'
}

function show(node, click=false){
  if(node!==active){
    hide()
    active=node
    box.textContent=node.dataset.tooltip
    node.setAttribute('aria-describedby',box.id)
    node.setAttribute('aria-expanded','true')
  }
  clicked ||= click
  place()
  if(active)box.setAttribute('aria-hidden','false')
}

// Capture events even inside forms and freshly rendered table rows.
document.addEventListener('mouseover',event=>{
  const node=icon(event.target)
  if(node && node!==icon(event.relatedTarget))show(node)
},true)
document.addEventListener('mouseout',event=>{
  if(active && icon(event.target)===active && icon(event.relatedTarget)!==active)hide()
},true)
document.addEventListener('click',event=>{
  const node=icon(event.target)
  if(!node)return hide()
  // Suppress label activation so a tap does not open the numeric keyboard.
  event.preventDefault()
  event.stopPropagation()
  if(active===node && clicked)hide()
  else show(node,true)
},true)
document.addEventListener('focusin',event=>{
  const node=icon(event.target)
  if(node)show(node)
  else hide()
},true)
document.addEventListener('focusout',event=>{
  if(active && icon(event.target)===active)hide()
},true)
document.addEventListener('keydown',event=>{
  if(event.key==='Escape')hide()
  const node=icon(event.target)
  if(node && ['Enter',' '].includes(event.key)){
    event.preventDefault()
    if(!event.repeat)node.click()
  }
},true)
window.addEventListener('resize',place)
window.visualViewport?.addEventListener('resize',place)
window.addEventListener('scroll',()=>{
  if(!active)return
  const r=active.getBoundingClientRect()
  if(icon(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2))!==active)hide()
  else place()
},true)
new MutationObserver(()=>{
  if(active && !active.isConnected)hide()
}).observe(document.getElementById('workspace'),{childList:true,subtree:true})
