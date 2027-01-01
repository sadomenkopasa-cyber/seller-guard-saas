import {rub,percent} from './calculator.js'

let state, fixedMarket
export function resetOwner(market){
  fixedMarket=market!=='Оба'
  state={market:market==='Оба'?'':market,demo:false,page:1,q:'',losses:false}
}
const dt=s=>s.split('-').reverse().join('.')
const labels={purchase:'себестоимость',commission:'комиссия',logistics:'логистика',acquiring:'эквайринг',
  packaging:'упаковка',tax:'налог',ad_spend:'реклама',penalties_storage:'штрафы и хранение'}
const source={file:'файл',api:'API',demo:'пример'}
const pct=n=>n==null?'—':percent(n)
const color=n=>n==null?'muted':n<0?'loss':'gain'

export async function owner(el,{api,action,modal,dialog,esc,icon,icons,notify,showReport}){
  let seq=0, timer
  function select(period,extra={}){
    Object.assign(state,{page:1,demo:false,q:'',losses:false},period,extra)
    return render()
  }
  async function render(onlyRows=false){
    const id=++seq
    const params=new URLSearchParams(state)
    if(!state.market)params.delete('market')
    const data=await api('/sales?'+params)
    if(!el.isConnected||id!==seq)return
    const {totals:t,presets,start,end,history,rows,found,page}=data
    Object.assign(state,{start,end})
    const $=s=>el.querySelector(s)
    const days=Object.entries({week:'Прошлая неделя',7:'7 дней',30:'30 дней'})
    const same=k=>presets[k].start===start&&presets[k].end===end
    const ready=!!data.sources.length
    const card=(name,value,note,i,cls='')=>`<article class="owner-card ${cls}"><span>${icon(i)}${name}</span>
      <strong>${value}</strong><small>${note}</small></article>`
    if(!onlyRows){
      el.innerHTML=`<div class="owner-heading"><div><h1>Отчёт собственника</h1>
          <p>${dt(start)} — ${dt(end)} · ${state.demo?'Тестовые продажи':ready?data.sources.map(s=>s.split(' · ')[0]+' · '+source[s.split(' · ')[1]]).join(' / '):'Продажи за период'}</p></div>
          ${state.demo?'<button class="btn secondary" id="real">Вернуться к моим продажам</button>':''}
          <button class="btn primary" id="send-week" ${!ready||state.demo?'disabled':''}>${icon('send')}Отправить отчёт в Telegram сейчас</button></div>
        <div class="owner-panel">
        <div class="period-bar">
          <div class="toggle">${days.map(([k,label])=>`<button data-period="${k}" aria-pressed="${same(k)&&!state.demo}">${label}</button>`).join('')}</div>
          <select id="shop" aria-label="Площадка отчёта">${['','WB','Ozon'].map(m=>`<option value="${m}" ${m===state.market?'selected':''}>${m||'Все площадки'}</option>`).join('')}</select>
          ${history.length?`<select id="saved" aria-label="Сохранённые периоды"><option value="">История загрузок</option>${history.map((s,i)=>`<option value="${i}">${s.market} · ${dt(s.start)} — ${dt(s.end)} · ${source[s.source]}</option>`).join('')}</select>`:''}
          <form id="range"><input type="date" name="start" required aria-label="Начало" value="${start}"> — <input type="date" name="end" required aria-label="Конец" value="${end}">
          <button class="btn secondary">Показать</button></form>
        </div>
        <div class="period-bar actions-row">
          <button id="sales-file" class="btn secondary">${icon('upload')}Загрузить отчёт продаж за неделю (.xlsx/.csv)</button>
          <button id="sales-api" class="btn secondary">${icon('refresh-cw')}Получить из WB / Ozon</button>
          <button id="sales-demo" class="link">Загрузить тестовые продажи за неделю</button>
        </div></div>
        ${state.demo?'<p class="owner-note">Демонстрационные данные хранятся отдельно и не отправляются в Telegram.</p>':''}
        ${data.stock_warning?`<div class="owner-panel stock-report"><b>Склад сейчас</b><br>${esc(data.stock_warning)}</div>`:''}
        ${!ready?`<div class="owner-panel empty"><h2>За этот период нет полного отчёта</h2>
          <p>Выберите сохранённый период или загрузите продажи за указанные даты. Данные за соседние периоды объединяются без пересечений.</p></div>`:
        `<div class="owner-grid">
          ${card('Выручка от выкупов',rub(t.revenue),`Заказы ${t.orders_count} · Выкупы ${t.buyouts_count} · Возвраты ${t.returns_count}`,'wallet')}
          ${card('Себестоимость проданного',rub(t.purchase),'С учётом возвратов','package')}
          ${card('Комиссия, логистика и налог',rub(t.fees),'Включая эквайринг и упаковку','truck')}
          ${card('Реклама и хранение',rub(t.marketing),'Со штрафами · ДРР '+pct(t.drr),'megaphone')}
          ${card('Чистая прибыль на руки',rub(t.profit),data.skipped?'Не хватает данных':'После учтённых расходов','banknote',color(t.profit))}
          ${card('Чистая маржа',pct(t.margin),'Доля прибыли в выручке','percent',color(t.margin))}
        </div>
        ${data.skipped?`<p class="owner-note warn">Неполных строк · ${data.skipped}. Итоговая прибыль скрыта. Заполните недостающие данные и загрузите период заново.</p>`:''}
        <details class="owner-panel calc-note"><summary>Как получилась прибыль${data.estimated.length?' · есть расчётные расходы':''}</summary>
          ${Object.entries(labels).map(([k,name])=>`<div><span>${name}</span><b>${rub(t[k])}</b></div>`).join('')}
          <p>Выручка указана за вычетом возвратов. Из неё вычитаем перечисленные расходы. ДРР — фактические расходы на рекламу, делённые на выручку.</p>
          ${data.estimated.length?`<p>По параметрам на момент загрузки рассчитаны ${data.estimated.map(k=>labels[k]).join(', ')}. При отсутствии суммы логистики считаем прямую доставку на выкуп и обратную на возврат.</p>`:''}
        </details>
        ${data.notes.map(n=>`<p class="owner-note">${esc(n)}</p>`).join('')}
        <div class="owner-panel sales-table"><div class="period-bar"><h2>Прибыль по артикулам</h2>
          <input type="search" aria-label="Артикул в отчёте" id="sales-search" value="${esc(state.q)}" placeholder="Поиск по артикулу">
          <label><input id="sales-negative" type="checkbox" ${state.losses?'checked':''}> Только убытки</label></div>
          <div id="sales-list"></div></div>`}`
      for(const b of el.querySelectorAll('[data-period]'))b.onclick=()=>action(()=>select(presets[b.dataset.period]))
      $('#shop').disabled=fixedMarket
      $('#shop').onchange=e=>action(()=>select({market:e.target.value,demo:state.demo}))
      if($('#real'))$('#real').onclick=()=>action(()=>select({market:''}))
      if($('#saved'))$('#saved').onchange=e=>{
        if(e.target.value==='')return
        const {start,end,market}=history[+e.target.value]
        action(()=>select({start,end,market}))
      }
      $('#range').onsubmit=e=>{
        e.preventDefault()
        action(()=>select(Object.fromEntries(new FormData(e.target))),e.submitter)
      }
      $('#sales-demo').onclick=e=>action(async()=>{
        const {start,end}=await api('/sales/demo','POST')
        await select({start,end,demo:true,market:''})
      },e.currentTarget)
      $('#send-week').onclick=e=>action(async()=>{
        const query=new URLSearchParams({start,end})
        if(state.market)query.set('market',state.market)
        showReport(await api('/report?'+query,'POST'))
      },e.currentTarget)
      const shop=`<label>Площадка<select name="market"><option>WB</option><option ${state.market==='Ozon'?'selected':''}>Ozon</option></select></label>`
      const replace='<p class="muted text-sm">Загрузка заменит отчёт этой площадки за те же даты. Другие периоды сохранятся.</p>'
      async function receive(path,payload){
        const error=document.querySelector('#error')
        error.textContent='Получаем операции и считаем прибыль…'
        const r=await api(path,'POST',payload)
        dialog.close()
        await select({start:r.start,end:r.end,market:r.market})
        notify('Строк в отчёте · '+r.count)
      }
      $('#sales-api').onclick=()=>modal('Получить продажи из API',`${shop}<label>Период<select name="days">
        ${days.map(([k,l])=>`<option value="${k}" ${same(k)?'selected':''}>${l} · ${dt(presets[k].start)} — ${dt(presets[k].end)}</option>`).join('')}</select></label>
        <p class="muted text-sm">Нужны сохранённые ключи. Для WB разрешите статистику, финансы и продвижение. Для Ozon — аналитику, товары и финансы.</p>${replace}
        <button class="btn primary">Получить отчёт</button>`,f=>receive('/sales/sync/'+f.get('market')+'?days='+f.get('days')))
      $('#sales-file').onclick=()=>modal('Загрузить отчёт продаж',`${shop}
        <div class="grid grid-cols-2 gap-3"><label>С<input type="date" name="start" value="${start}" required></label>
        <label>По включительно<input type="date" name="end" value="${end}" required></label></div>
        <label>Файл Excel или CSV<input type="file" name="file" required accept=".xlsx,.csv"></label>
        <p class="muted text-sm">Укажите артикул, заказы, выкупы до возвратов, возвраты, выручку после возвратов, рекламу, штрафы и хранение. Суммы в рублях за период. Если расходов нет, укажите 0.</p>
        <a href="./api/sales/template.csv" class="link" download>Скачать пример CSV</a>${replace}
        <button class="btn primary">Загрузить и рассчитать</button>`,f=>receive('/sales/import',f))
      if(ready){
        $('#sales-search').oninput=e=>{
          clearTimeout(timer)
          state.q=e.target.value
          state.page=1
          timer=setTimeout(()=>action(()=>render(true)),220)
        }
        $('#sales-negative').onchange=e=>{
          state.losses=e.target.checked
          state.page=1
          action(()=>render(true))
        }
      }
      icons()
    }
    if(!ready||!$('#sales-list'))return
    const names=['Заказы','Выкупы','Возвраты','Выручка','Реклама','ДРР','Прибыль']
    $('#sales-list').innerHTML=`<div class="overflow-x-auto"><table><thead><tr><th>Артикул</th>${names.map(n=>`<th>${n}</th>`).join('')}</tr></thead>
       <tbody>${rows.map(r=>`<tr class="${r.profit<0?'negative':''}"><td><b>${esc(r.article)}</b><small>${r.market}</small>
       ${r.missing.length?`<small class="warn">Нет данных · ${r.missing.map(k=>labels[k]).join(', ')}</small>`:''}</td>
       ${[r.orders_count,r.buyouts_count,r.returns_count,rub(r.revenue),rub(r.ad_spend),pct(r.drr),rub(r.profit)].map((v,i)=>`<td data-label="${names[i]}" class="${i===6?color(r.profit):''}">${v}</td>`).join('')}</tr>`).join('')}</tbody></table></div>
       <div class="period-bar report-pages"><button class="link" id="back" ${page<=1?'disabled':''}>Назад</button>
       <span>${found} строк · ${page} / ${Math.max(1,Math.ceil(found/50))}</span><button class="link" id="forward" ${page*50>=found?'disabled':''}>Вперёд</button></div>`
    for(const id of ['back','forward'])$('#'+id).onclick=()=>action(async()=>{
      state.page+=id==='back'?-1:1
      await render(true)
      $('.sales-table').scrollIntoView()
    })
  }
  await render()
}
