import {sessionFetch} from './session.js'
import {lights,stockBadge,stockPanel,bindStock} from './stock.js?v=stock1'
import {priceTools} from './price-tools.js'
import {attachAssistant} from './assistant.js'
import {help} from './tips.js?v=stock1'
import {rub, percent} from './calculator.js'

const labels = {
  price:'Цена до скидки, ₽', discount:'Текущая скидка продавца, %', promo:'Скидка в акции, %',
  spp:'СПП, %', cost:'Закупка, ₽', packaging:'Упаковка, ₽', storage:'Хранение, ₽',
  commission:'Комиссия МП, %', logistics:'Прямая логистика, ₽', returns:'Обратная логистика, ₽',
  buyout:'Выкуп, %', acquiring:'Эквайринг, %', tax:'Налог УСН, %', ads:'Реклама (ДРР), %',
  target:'Целевая маржа, %', basis:'База УСН'
}
const bulkKeys = ['target','tax','basis','buyout','acquiring','ads','packaging']
const charges = {purchase:'Закупка и упаковка',commission:'Комиссия маркетплейса',logistics:'Логистика с учётом выкупа',
  storage:'Хранение',acquiring:'Эквайринг',tax:'Налог УСН',ads:'Реклама (ДРР)'}
const cards = [
  ['total','Всего товаров','layers'],['good','Выгодно','trending-up'],
  ['bad','Невыгодно','trending-down'],['missing','Без себестоимости','circle-help']
]
const priceFields = ['price','discount','promo','spp']
const costFields = ['cost','packaging','storage','commission','logistics','returns','buyout','acquiring','tax','ads','target','basis']
const title = {missing:'Нет закупки',incomplete:'Нет данных',good:'Выгодно',bad:'Невыгодно',loss:'Минус'}
const tone = r => r.status==='bad' && r.profit<0 ? 'loss' : r.status
const badge = r => `<span class="verdict v-${tone(r)}">${title[tone(r)]}</span>`
const field = (k,v,slide=false) => {
  const max = ['price','cost','packaging','storage','logistics','returns'].includes(k) ? 9999999999.99 :
    ['promo','discount','target'].includes(k)?99.99:100
  const control = k==='basis' ? `<select name="basis"><option value="seller">Выплата продавца</option>
    <option value="buyer" ${v==='buyer'?'selected':''}>Цена с СПП</option></select>` :
    `<input type="number" step=".01" min="${['price','buyout'].includes(k)?.01:0}" max="${max}" required
      name="${k}" placeholder="Укажите" value="${v==null?'':Number(v)}">`
  const range = slide && ['promo','spp','ads'].includes(k)
    ? `<input type="range" min="0" max="${max}" step=".01" value="${Number(v)}" data-for="${k}" aria-label="${labels[k]} · ползунок">` : ''
  return `<div class="setting"><label><span>${labels[k]} ${help(k)}</span>${control}</label>${range}</div>`
}

export const initialDesk = campaign => ({
  campaign,stock:'',filter:'total',query:'',market:'',page:1,selected:null,checked:new Set()
})

const editable = ['cost','promo','logistics']
const cellLabels = ['Закупка ₽','Скидка в акции %','Логистика ₽']
function cells(row,esc){
  return editable.map((k,i)=>{
    const value=row.values[k]==null?'':Number(row.values[k])
    return `<td class="quick-cell" data-label="${cellLabels[i]}"><input type="text" inputmode="decimal"
      autocomplete="off" data-cell="${k}" aria-label="${cellLabels[i]} · ${esc(row.sku)}"
      value="${value}" placeholder="—"></td>`
  }).join('')
}

let saveMode = Promise.resolve()
let edits = Promise.resolve()
export const waitForCells = () => edits
export function renderDesk({store,workspace,products,desk,state,icon,icons,esc,api,action,notify,reload,editor,remove,upload,
  summary,syncModal,demoButton,bindDemo}) {
  const $ = sel => workspace.querySelector(sel)
  const map = new Map(products.map(p=>[p.id,p]))
  const hasCampaign = desk.campaigns>0
  if (!hasCampaign) state.campaign=false
  const source = desk.lines.filter(r=>map.has(r.id) && (!state.campaign||r.campaign))
  if (!state.campaign) source.sort((a,b)=>b.id-a.id)
  const incomplete = products.filter(p=>p.details?.missing.length)
  const defaults = {target:desk.threshold, tax:6, basis:'seller', buyout:100, acquiring:1.5, ads:0, packaging:0}
  for (const k of bulkKeys) {
    const v = source[0]?.values[k]
    if (v!=null && source.every(r=>r.values[k]===v)) defaults[k]=v
  }
  workspace.innerHTML = `<div class="desk">
    <div class="desk-head flexline"><h1>Пульт управления</h1>
      ${hasCampaign?`<select id="scope" aria-label="Товары для анализа">
      <option value="campaign">Последняя акция</option><option value="catalog">Весь каталог</option></select>${help("scope")}`:''}
      <div class="flexline push">
        <button class="btn secondary" id="sync">${icon('refresh-cw')}Синхронизация</button>
        <button class="btn secondary" id="upload">${icon('upload')}Excel / CSV</button>
        <button class="btn primary" id="add">${icon('plus')}Добавить товар</button>
      </div>
    </div>
    <div class="promo-cards">${cards.map(([k,label,i])=>`<button class="promo-card" data-filter="${k}">
      <strong>0</strong>${icon(i)}<span>${label}</span></button>`).join('')}</div>
    <section class="stock-box" aria-label="Светофор склада"></section>
    <section class="bulk box">
      <div class="flexline policy">
        <h2>Оценка акции ${help('mode')}</h2>
        <div class="toggle"><button id="soft">Мягкий · оборот</button><button id="strict">Строгий · защита прибыли</button></div>
        <label>Макс. просадка прибыли, % ${help('limit')} <input id="limit" type="number" required min="0" max="100" step=".01" value="${Number(desk.limit)}"></label>
        <span class="hint push" id="rule"></span>
      </div>
      <form id="bulk">
        <div class="bulk-fields">${bulkKeys.map(k=>field(k,defaults[k])).join('')}</div>
        <div class="flexline apply">
          <span class="hint" id="changed">Сохраняются только изменённые поля</span><button type="reset" id="reset-bulk" class="link" hidden>Сбросить</button>
          <button type="submit" class="btn secondary push" id="all">Применить ко всем товарам · ${desk.total}</button>
          <button type="submit" class="btn primary" id="subset"></button>
        </div>
      </form>
    </section>
    <div class="split">
      <div class="box tablebox">
        <div class="table-head flexline"><h2>${state.campaign?'Товары в акции':'Мои товары'}</h2><span class="hint" id="count"></span>
        <button id="safe-price" type="button" class="btn">${icon('sparkles')}Поставить безопасную цену всем невыгодным</button>
        <button class="link" id="undo-prices" type="button" hidden>Отменить подбор</button>
        <a id="download" class="btn secondary push" download>
          ${icon('download')}Скачать исправленный файл (.xlsx)</a>
        <span id="export-info" class="hint push" style="width:100%;text-align:right"></span></div>
        <p id="safe-result" role="status" hidden></p>
        <div class="tools flexline"><label class="search">${icon('search')}<input type="search" value="${esc(state.query)}" placeholder="Название или артикул" aria-label="Поиск товара"></label>${help("search")}
          <select id="market" aria-label="Площадка"><option value="">Все площадки</option><option>WB</option><option>Ozon</option></select>${help("market")}
          <button class="link" id="incomplete" ${incomplete.length?'':'hidden'}>Дозаполнить · ${incomplete.length}</button></div>
        <div class="cell-tools"><label><input type="checkbox" id="check-all"> Выбрать страницу</label><div class="edit-note hint" role="status">Закупку, скидку и логистику можно менять в таблице · Enter — сохранить, Esc — отменить</div></div>
        <div id="rows"></div><div id="paging" class="flexline"></div>
        <div class="desk-end">${demoButton}</div>
      </div>
      <aside class="box" id="detail"></aside>
    </div></div>`
  const root = $('.desk')
  $('#sync').onclick = ()=>action(syncModal)
  $('#add').onclick = ()=>editor()
  $('#upload').onclick = upload
  bindDemo()
  if ($('#incomplete')) $('#incomplete').onclick = ()=>summary(null,incomplete)
  if (hasCampaign) {
    $('#scope').value=state.campaign?'campaign':'catalog'
    $('#scope').onchange=e=>{
      if(!switching()){e.target.value=state.campaign?'campaign':'catalog';return}
      Object.assign(state,initialDesk(e.target.value==='campaign'))
      action(()=>reload('Область анализа изменена'))
    }
  }
  let list=[], current, preview=()=>{}, pending=false, sequence=0, debounce
  const filters=()=>({scope:state.campaign?'campaign':'catalog',category:state.filter,stock:state.stock,market:state.market,q:state.query})
  function refreshPage(delay=0, inline=false){
    const seq=++sequence
    clearTimeout(debounce)
    if(!inline) $('#rows').setAttribute('aria-busy','true')
    $('#subset').disabled=true
    debounce=setTimeout(()=>action(async()=>{
      try{
        await Promise.all([saveMode,edits])
        if(seq!==sequence||!root.isConnected)return
        const data=await api('/desk?'+new URLSearchParams({...filters(),page:state.page}))
        if(seq!==sequence||!root.isConnected)return
        Object.assign(desk,data)
        state.page=data.page
        products.splice(0,products.length,...data.items)
        map.clear()
        for(const p of products) map.set(p.id,p)
        const button=$('#incomplete')
        const gaps=products.filter(p=>p.details?.missing.length)
        button.hidden=!gaps.length
        button.textContent='Дозаполнить · '+gaps.length
        button.onclick=()=>summary(null,gaps)
        if(current && $('#simulation')?.dataset.dirty && data.lines.some(r=>r.id===current.id))
          data.lines[data.lines.findIndex(r=>r.id===current.id)]=Object.assign(current,data.lines.find(r=>r.id===current.id))
        draw()
      }finally{
        if(seq===sequence && root.isConnected) $('#rows').removeAttribute('aria-busy')
      }
    }),delay)
  }
  function switching(){
    if(!$('#simulation')?.dataset.dirty)return true
    notify('Сохраните изменения симулятора или нажмите «Сбросить»')
    return false
  }
  function reset(delay=0) {
    state.page=1
    state.selected=null
    state.checked.clear()
    refreshPage(delay)
  }
  for(const b of root.querySelectorAll('.promo-card')) b.onclick=()=>{
    if(!switching())return
    state.filter=b.dataset.filter
    reset()
  }
  if(store.marketplace!=='Оба'){
    $('#market').options[0].textContent=store.marketplace
    $('#market').disabled=true
  }
  $('#market').value=state.market
  $('#market').onchange=e=>{if(!switching()){e.target.value=state.market;return}state.market=e.target.value;reset()}
  $('.search input').oninput=e=>{if(!switching()){e.target.value=state.query;return}state.query=e.target.value;reset(180)}
  function mode(strict,persist=true) {
    desk.strict=strict
    $('#soft').setAttribute('aria-pressed',!strict)
    $('#strict').setAttribute('aria-pressed',strict)
    $('#limit').disabled=!strict
    $('#rule').textContent=strict?'Маржа ≥ цели и просадка в пределах лимита':'Маржа в акции ≥ цели'
    if (persist) {
      const body={strict,limit:desk.limit}
      pending=true
      const request=saveMode.catch(()=>{}).then(()=>api('/desk/mode','PUT',body))
      saveMode=request
      request.then(()=>{if(request===saveMode) pending=false}).catch(()=>notify('Режим не сохранён. Повторите выбор.'))
      preview()
      state.checked.clear()
      refreshPage()
    }else draw()
  }
  $('#soft').onclick=()=>mode(false)
  $('#strict').onclick=()=>mode(true)
  $('#limit').oninput=e=>{
    if (!e.target.validity.valid) return
    desk.limit=Number(e.target.value)
    mode(true)
  }
  $('#limit').onchange=e=>{if(!e.target.validity.valid)e.target.value=desk.limit}
  $('#download').onclick=e=>{
    e.preventDefault()
    const link=e.currentTarget
    if(link.hasAttribute('aria-busy'))return
    if (dirty.size) { e.preventDefault(); return notify("Сначала примените массовые изменения или сбросьте их") }
    if($('#rows').hasAttribute('aria-busy'))return notify('Дождитесь обновления списка')
    if (!desk.found || pending || $('#simulation')?.dataset.dirty) {
      e.preventDefault()
      notify(!desk.found?'Нет товаров для выгрузки':pending?'Дождитесь сохранения режима':'Сохраните изменения товара перед выгрузкой')
      return
    }
    const urlForSelection='./api/desk/export.xlsx?'+new URLSearchParams({...filters(),store_id:store.id})
    const original=link.innerHTML
    link.setAttribute('aria-busy','true')
    link.textContent='Формируем Excel по фильтру…'
    action(async()=>{
      try{
        await Promise.all([saveMode,edits])
        if(cellFailed)throw new Error('Последняя правка не сохранена. Проверьте ячейку перед выгрузкой.')
        const response=await sessionFetch(urlForSelection)
        if(!response.ok) throw new Error(response.status===404?'Нет товаров по выбранным условиям':'Выгрузка не удалась. Проверьте доступ и повторите.')
        const url=URL.createObjectURL(await response.blob())
        const a=document.createElement('a')
        a.href=url
        a.download='SellerGuard.xlsx'
        a.click()
        setTimeout(()=>URL.revokeObjectURL(url),60000)
        notify('Excel готов')
      }finally{
        link.innerHTML=original
        link.removeAttribute('aria-busy')
      }
    })
  }
  const dirty=new Set()
  $('#bulk').onreset=()=>{
    dirty.clear()
    $('#reset-bulk').hidden=true
    $('#changed').textContent='Сохраняются только изменённые поля'
    for(const label of root.querySelectorAll('.changed')) label.classList.remove('changed')
  }
  $('#bulk').oninput=e=>{
    $('#reset-bulk').hidden=false
    dirty.add(e.target.name)
    e.target.closest('label').classList.add('changed')
    $('#changed').textContent='Изменено полей · '+dirty.size
  }
  function updateSelection() {
    const all=$('#check-all')
    all.checked=!!list.length && list.every(r=>state.checked.has(r.id))
    all.indeterminate=list.some(r=>state.checked.has(r.id)) && !all.checked
    $('#subset').textContent=`Применить к ${state.checked.size?'выбранным':'отфильтрованным'} · ${state.checked.size||desk.found}`
    $('#subset').disabled=!list.length
    $('#all').disabled=!desk.total
  }
  $('#bulk').onsubmit=e=>{
    e.preventDefault()
    if($('#simulation')?.dataset.dirty) return notify('Сначала сохраните параметры выбранного товара или сбросьте изменения')
    if($('#rows').hasAttribute('aria-busy'))return notify('Дождитесь обновления списка')
    if(!dirty.size) return notify('Измените нужные поля в панели над таблицей')
    const scope=e.submitter?.id==='all'?{}:state.checked.size?{ids:[...state.checked]}:{selection:filters()}
    const body={...scope,fields:[...dirty],values:Object.fromEntries(new FormData(e.target))}
    action(async()=>{
      await Promise.all([saveMode,edits])
      const result=await api('/desk/bulk','PATCH',body)
      state.checked.clear()
      await reload('Пересчитано товаров · '+result.updated)
    },e.submitter)
  }
  function draw() {
    $('#undo-prices').hidden=!desk.undo
    $('#safe-price').disabled=!desk.total
    lights($('.stock-box'),desk.stock_summary,state.stock,k=>{
      if(!switching())return
      state.stock=k
      reset()
    })
    const counts=desk.counts
    list=desk.lines
    for(const b of root.querySelectorAll('.promo-card')) {
      b.setAttribute('aria-pressed',state.filter===b.dataset.filter)
      b.querySelector('strong').textContent=counts[b.dataset.filter]
    }
    $('#count').textContent='Найдено · '+desk.found
    $('#download').href='./api/desk/export.xlsx?'+new URLSearchParams({...filters(),store_id:store.id})
    $('#export-info').textContent='В Excel · '+desk.found+' товаров по фильтру со всех страниц. Итоги и исключения — на листе «Решения».'
    const pages=Math.max(1,Math.ceil(desk.found/desk.size))
    state.page=Math.min(pages,state.page)
    const visible=list
    const row=visible.find(r=>r.id===state.selected)||visible[0]
    state.selected=row?.id
    const rows=$('#rows')
    const template=document.createElement('template')
    template.innerHTML=`<table><thead><tr><th aria-label="Выбор"></th>
      <th>Товар / Артикул ${help("select")}</th><th>Статус</th>${cellLabels.map(label=>`<th class="quick-head">${label}</th>`).join('')}<th>В акции</th><th>Прибыль</th><th>Маржа</th></tr></thead>
      <tbody>${visible.map(r=>{
        const p=map.get(r.id)
        return `<tr data-id="${p.id}" aria-selected="${p.id===state.selected}">
          <td><input type="checkbox" aria-label="Выбрать ${esc(p.sku)}" ${state.checked.has(p.id)?'checked':''}></td>
          <td><button class="product-name" data-do="calc" ></button>
          <div class="sku"><b>${p.market}</b><small></small></div>${stockBadge(r.stock)}</td>
          <td>${badge(r)}${r.outside?'<div class="over-plan">Выше плана WB</div>':''}</td>${cells(r,esc)}<td data-label="В акции">${rub(r.price)}</td><td data-label="Прибыль" class="${r.profit<0?'loss':''}">${rub(r.profit)}</td>
          <td data-label="Маржа" class="v-${tone(r)}">${percent(r.margin??null)}</td></tr>`
      }).join('')}</tbody></table>
      ${!list.length?`<p class="empty muted">${desk.total?'Нет товаров по этим условиям':'Добавьте первый товар или загрузите примеры'}</p>`:''}`
    // Keep an active editor and its caret intact while a previous cell finishes saving.
    template.content.querySelectorAll('tbody tr').forEach((tr,i)=>{
      const name=tr.querySelector('.product-name')
      name.title=name.textContent=map.get(visible[i].id).name
      tr.querySelector('.sku small').textContent=visible[i].sku
    })
    const active=document.activeElement
    const focused=active?.dataset.cell && rows.contains(active) && active.closest('tr')
    const updated=focused && template.content.querySelector('tr[data-id="'+focused.dataset.id+'"]')
    if(updated){
      const body=rows.querySelector('tbody')
      for(const tr of [...body.children])if(tr!==focused)tr.remove()
      let before=true
      for(const tr of [...template.content.querySelectorAll('tbody tr')]){
        if(tr===updated){
          before=false
          focused.setAttribute('aria-selected',tr.getAttribute('aria-selected'))
          for(const [i,td] of [...tr.cells].entries()){
            if(!focused.cells[i].contains(active))focused.cells[i].replaceWith(td)
          }
        }else if(before) body.insertBefore(tr,focused)
        else body.append(tr)
      }
    }else rows.replaceChildren(template.content)
    const start=Math.max(1,Math.min(state.page-2,pages-4))
    const nums=[...new Set([1,...Array.from({length:Math.min(5,pages)},(_,i)=>start+i),pages])]
    $('#paging').innerHTML=pages>1?nums.map((n,i)=>`${i&&n>nums[i-1]+1?'…':''}<button class="icon" data-page="${n}" aria-current="${n===state.page?'page':'false'}">${n}</button>`).join(''):''
    $('#paging').onclick=e=>{
      if(!e.target.dataset.page||!switching())return
      state.selected=null
      state.page=Number(e.target.dataset.page)
      refreshPage()
      $('.tablebox').scrollIntoView()
    }
    $('#check-all').onchange=e=>{
      for(const row of list) e.target.checked?state.checked.add(row.id):state.checked.delete(row.id)
      draw()
    }
    updateSelection()
    if(current!==row || !row) panel(row)
    icons()
  }
  let cellFailed=false
  const grid=$('#rows')
  const note=$('.edit-note')
  function status(message,error=false){
    note.textContent=message
    note.classList.toggle('loss',error)
  }
  grid.addEventListener('focusin',e=>{
    const field=e.target
    if(!field.dataset.cell)return
    if($('#simulation')?.dataset.dirty){
      field.blur()
      return notify('Сохраните изменения симулятора или нажмите «Сбросить»')
    }
    const tr=field.closest('tr')
    state.selected=Number(tr.dataset.id)
    grid.querySelector('[aria-selected=true]')?.setAttribute('aria-selected','false')
    tr.setAttribute('aria-selected','true')
    if(current?.id!==state.selected || !$('#simulation') || $('#simulation').hidden){
      panel(list.find(r=>r.id===state.selected))
      icons()
    }
    field.select()
  })
  grid.addEventListener('keydown',e=>{
    if(!e.target.dataset.cell || e.isComposing)return
    if(e.key==='Escape'||e.key==='Enter'){
      e.preventDefault()
      if(e.key==='Escape') e.target.value=e.target.defaultValue
      e.target.blur()
    }
  })
  grid.addEventListener('focusout',e=>{
    const input=e.target, field=input.dataset.cell
    if(!field||input.value===input.defaultValue)return
    const raw=input.value.trim().replace(',','.')
    const value=Number(raw)
    if(!/^\d+(?:\.\d{1,2})?$/.test(raw)||value>=(field==='promo'?100:1e10)){
      input.value=input.defaultValue
      const msg=field==='promo'?'Введите скидку от 0 до 99,99%.':'Введите сумму от 0 до 9 999 999 999,99 ₽.'
      status(msg,true)
      notify(msg)
      return
    }
    input.value=String(value)
    if(input.value===input.defaultValue)return
    const id=Number(input.closest('tr').dataset.id)
    input.defaultValue=input.value
    input.setAttribute('aria-busy','true')
    status('Сохраняем изменения…')
    const task=edits.then(()=>api('/desk/'+id+'/cell','PATCH',{field,value:raw}))
    edits=task.catch(()=>{})
    const last=edits
    const revision=++sequence
    clearTimeout(debounce)
    task.then(()=>{
      if(!root.isConnected||last!==edits)return
      cellFailed=false
      status('Сохранено · '+labels[field]+' · '+input.defaultValue)
      if(revision===sequence)refreshPage(0,true)
    }).catch(error=>{
      if(!root.isConnected)return
      cellFailed=true
      status('Не сохранено · '+error.message,true)
      notify(error.message)
      if(last===edits&&revision===sequence) refreshPage(0,true)
    }).finally(()=>input.removeAttribute('aria-busy'))
  })
  $('#rows').onclick=e=>{
    if(e.target.matches('[data-cell]'))return
    const tr=e.target.closest('tr[data-id]')
    if(!tr) return
    const id=Number(tr.dataset.id)
    if(e.target.type==='checkbox'){
      if(e.target.checked) state.checked.add(id)
      else state.checked.delete(id)
      updateSelection()
      return
    }
    if (state.selected!==id && $('#simulation')?.dataset.dirty)
      return notify('Сохраните параметры товара или нажмите «Сбросить»')
    state.selected=id
    draw()
    $('#detail').classList.toggle('open',matchMedia('(max-width:980px)').matches)
  }

  function panel(row) {
    current=row
    const box=$('#detail')
    if(!row){
      box.classList.remove('open')
      box.innerHTML='<p class="empty muted">Нет товаров для расчёта</p>'
      preview=()=>{}
      return
    }
    const p=map.get(row.id)
    box.scrollTop=0
    box.innerHTML=`<div class="detail-head flexline"><div class="min-w-0 flex-1">
      <div class="kicker">Товар · ${p.market}</div><h2></h2>
      <span class="hint">${esc(row.sku)}${row.nm_id?' · '+esc(row.nm_id):''}
      </span></div>
      <button class="icon" data-do="edit" aria-label="Изменить карточку">${icon('pencil')}</button>
      <button class="icon" data-do="remove" aria-label="Удалить товар">${icon('trash-2')}</button>
      <button class="icon" id="close-panel" aria-label="К таблице">${icon('x')}</button></div>
      ${stockPanel(row.stock)}
      <div class="toggle panel-modes">
        <button type="button" data-view="sim" aria-pressed="true">Симулятор</button>
        <button type="button" data-view="ai" aria-pressed="false">ИИ-помощник селлера</button>
      </div>
      <section class="assistant" hidden></section>
      <form id="simulation">
        <div id="comparison" aria-live="polite"></div>
        ${row.adjusted?'<p class="auto-note">Подобрана цена акции. Скидка округлена для отображения.'+(row.outside?' Выше плана WB · позиция исключена из загрузки.':'')+'</p>':''}
        <h3>Цены и скидки</h3>
        <div class="detail-fields prices">${priceFields.map(k=>field(k,row.values[k],true)).join('')}</div>
        <div id="price-line" class="price-line"></div>
        <h3>Параметры на 1 шт.</h3>
        <div class="detail-fields">${costFields.map(k=>field(k,row.values[k],true)).join('')}</div>
        <div class="hint explainer">Выплата продавца — цена после скидки продавца до удержаний. Эквайринг считаем от цены с СПП. Комиссию и ДРР — от выплаты.</div>
        <h3>Детализация расходов на 1 шт.</h3>
        <div id="breakdown"></div>
        <div class="save-line"><div id="running" class="hint"></div><button class="btn primary">${icon('check')}Сохранить для этого товара</button><button type="button" class="link" id="undo" hidden>Сбросить</button></div>
      </form>`
    box.querySelector(".detail-head h2").textContent=p.name
    bindStock(box,row,{api,action,notify,switching,refresh:refreshPage})
    attachAssistant(box,p,{esc,api,action,icon,notify})
    $('#close-panel').onclick=()=>{
      if ($('#simulation').dataset.dirty) return notify('Сохраните параметры или нажмите «Сбросить»')
      box.classList.remove('open')
    }
    $('[data-do=edit]').onclick=()=>editor(p)
    $('[data-do=remove]').onclick=()=>remove(p)
    const form=$('#simulation')
    let timer, revision=0
    const valid=()=>form.isConnected && current===row
    const result = r=>{
      const ok=r.parts!=null
      $('#running').textContent=ok?'Прибыль в акции  '+rub(r.profit)+'   ·   Маржа  '+percent(r.margin):''
      const gap=r.status==='missing'?'Укажите закупку для расчёта':'Заполните параметры и проверьте цены'
      const stat=(label,n,k)=>`<div><span>${label} ${["safe","maximum"].includes(k)?help(k):""}</span><b data-res="${k}">${n}</b></div>`
      $('#comparison').innerHTML=`<div class="compare">
        <div><span>До акции</span><strong>${rub(r.before_profit)}</strong><small>${percent(r.before_margin??null)}</small></div>
        <div class="v-${tone(r)}"><span>В акции</span><strong data-res="profit">${rub(r.profit)}</strong><small data-res="margin">${percent(r.margin??null)}</small></div>
        <div class="${r.delta<0?'loss':r.delta>0?'gain':''}"><span>Разница</span><strong>${r.delta>0?'+':''}${rub(r.delta)}</strong>
          <small>ROI ${percent(r.roi??null)} ${help("roi")}</small></div>
        </div><div class="decision flexline">${badge(r)}<span>${!ok?gap:r.meets?
          (desk.strict?'Просадка '+percent(r.drop)+' из '+percent(desk.limit):'Маржа достигла цели'):'Маржа ниже '+percent(form.elements.target.value)}</span></div>
        <div class="caps">${stat('Мин. безопасная цена',ok && r.safe==null?'Недостижима':rub(r.safe),'safe')}
          ${stat('Макс. скидка',ok && r.maximum==null?'Исключить':percent(r.maximum??null),'maximum')}</div>`
      const val=k=>Number(form.elements[k].value)
      const calc=key=>row.whole?Math.floor(val('price')*(10000-Math.round(val(key)*100))/10000):val('price')*(1-val(key)/100)
      const promo=r.price??calc('promo')
      $('#price-line').innerHTML=stat('До акции',rub(r.current??calc('discount')),'current')+stat('Цена в акции',rub(promo),'price')+
        stat('На витрине',rub(r.buyer??promo*(1-val('spp')/100)),'buyer')
      $('#breakdown').innerHTML=ok?`${Object.entries(charges).map(([k,label])=>
        `<div><span>${label}</span><b>${rub(r.parts[k])}</b><span>${percent(100*r.parts[k]/r.price)}</span></div>`).join('')}
        <div><b>Итого</b><b>${rub(r.price-r.profit)}</b><b>${percent(100-r.margin)}</b></div>
        <p class="hint">Доли от цены в акции. Логистика = прямая + (100 − выкуп) / выкуп × обратная.
        ${r.whole?'Для шаблона WB цены после скидок округлены вниз до рубля.':''}</p>`:`<p class="hint">${gap}</p>`
    }
    preview=(delay=0)=>{
      const seq=++revision
      clearTimeout(timer)
      if(!form.checkValidity()){
        result({status:form.elements.cost.value?'incomplete':'missing'})
        return
      }
      const values=Object.fromEntries(new FormData(form))
      timer=setTimeout(async()=>{
        if(!valid()) return
        try{
          const r=await api('/desk/'+row.id+'/preview','POST',{values,strict:desk.strict,limit:desk.limit})
          if(valid() && seq===revision) result(r)
        }catch(e){if(valid() && seq===revision){result({status:'incomplete'}); notify(e.message)}}
      },delay)
    }
    $('#undo').onclick=()=>{panel(row);icons()}
    form.oninput=({target})=>{
      const key=target.dataset.for
      if(key) form.elements[key].value=target.value
      else if(['promo','ads','spp'].includes(target.name)) form.querySelector('[data-for="'+target.name+'"]').value=target.value
      $('#undo').hidden=false
      form.dataset.dirty='1'
      preview(70)
    }
    form.onsubmit=e=>{
      e.preventDefault()
      if(dirty.size && !confirm('При сохранении товара несохранённые массовые изменения будут сброшены. Продолжить?')) return
      const values=Object.fromEntries(new FormData(form))
      action(async()=>{
        await Promise.all([saveMode,edits])
        await api('/desk/'+row.id,'PUT',values)
        await reload('Параметры товара сохранены')
      },e.submitter)
    }
    preview()
  }
  priceTools({$,store,api,action,notify,desk,state,reload,dirty,wait:()=>Promise.all([saveMode,edits])})
  mode(desk.strict,false)
}
