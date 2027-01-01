const number = v=>Number(v).toLocaleString('ru-RU',{maximumFractionDigits:2})
const pct = v=>v==null?'—':number(v)+'%'
const money = v=>v==null?'—':number(v)+' ₽'
const date = v=>v.split('-').reverse().join('.')
const source = {file:'Файл',api:'API',demo:'Демо'}
const flags = {loss:'Слив бюджета',ctr:'Низкий CTR',conversion:'Мало заказов',good:'Эффективные',unknown:'Нет маржи',empty:'Мало данных',even:'Без запаса'}

export function overview(data){
  const t=data.totals
  const kpi=(title,val,sub,cls='')=>`<article class="${cls}"><span>${title}</span><b>${val}</b><small>${sub}</small></article>`
  return `<div class="ad-kpi">
    ${kpi('Расход',money(t.spend),'Кампаний · '+data.campaigns)}
    ${kpi('Выручка с рекламы',money(t.revenue),'Заказов · '+number(t.orders))}
    ${kpi('Фактический ДРР',pct(t.drr),'Стоимость заказа · '+money(t.cpo))}
    ${kpi('Расход в зоне риска',money(t.loss_spend),'Позиции со сливом бюджета','ad-loss')}
  </div>
  <div class="ad-funnel">
    ${[['Показы',t.views,'Все показы карточки'],['Клики',t.clicks,'CTR · '+pct(t.ctr)],['В корзину',t.carts,'CR от кликов · '+pct(t.cart_cr)],['Заказы',t.orders,'CR от кликов · '+pct(t.order_cr)]].map(
    ([title,val,sub])=>`<div><span>${title}</span><b>${number(val)}</b><small>${sub}</small></div>`).join('')}
  </div>`
}

export function table(data,esc){
  const td=(k,v)=>`<td data-label="${k}">${v}</td>`
  return `<div class="ad-scroll"><table><thead><tr>
    <th>Кампания и артикул</th><th>Расход</th><th>Выручка</th><th>CTR</th><th>CPC</th>
    <th>CR корз.</th><th>CR заказ</th><th>CPO</th><th>ДРР</th><th>Маржа</th><th>Диагностика</th>
    </tr></thead><tbody>${data.rows.map(r=>`<tr class="ad-${r.status}">
      <td><strong>${esc(r.name)}</strong><small>№ ${esc(r.campaign_id)} · ${esc(r.kind)}</small><b>${esc(r.article)}</b></td>
      ${td('Расход',money(r.spend))}${td('Выручка',money(r.revenue))}
      ${td('CTR',pct(r.ctr))}${td('CPC',money(r.cpc))}${td('CR корзины',pct(r.cart_cr))}
      ${td('CR заказа',pct(r.order_cr))}${td('CPO',money(r.cpo))}
      ${td('ДРР','<b>'+pct(r.drr)+'</b>')}${td('Маржа',pct(r.margin))}
      <td><details><summary>${esc(r.label)}</summary><p>${esc(r.tip)}</p>
      <small>Показы · ${number(r.views)}<br>Клики · ${number(r.clicks)}<br>Корзины · ${number(r.carts)}<br>Заказы · ${number(r.orders)}</small></details></td>
    </tr>`).join('')}</tbody></table></div>`
}

export async function advertising(workspace,{store,api,action,modal,dialog,esc,icon,icons,notify}){
  const root=document.createElement('section')
  root.className='ad-page'
  root.textContent='Загружаем статистику…'
  workspace.replaceChildren(root)
  const $=s=>root.querySelector(s)
  let settings, data, seq=0, timer
  const state={demo:false,status:'',page:1,q:''}
  function reset(extra={}){
    clearTimeout(timer)
    Object.assign(state,{status:'',page:1,q:'',demo:false},extra)
    delete state.batch_id
    if(extra.batch_id)state.batch_id=extra.batch_id
    return load()
  }
  async function load(typing=false){
    const id=++seq
    const result=await api('/ads?'+new URLSearchParams(state))
    if(id!==seq||!root.isConnected)return
    data=result
    if(data.batch)state.batch_id=data.batch.id
    settings=data.connections
    if(!typing) frame()
    results()
  }
  const options=()=>Object.keys(settings).map(m=>`<option ${m===data.batch?.market?'selected':''}>${m}</option>`).join('')
  function frame(){
    root.innerHTML=`<div class="ad-top"><div><h1>Реклама и воронка конверсии</h1>
      <p class="muted">${esc(store.name)} · Анализ по кампаниям и артикулам</p></div>
      <button class="btn secondary" id="ad-keys">${icon('settings')}Ключи API</button>
      <button class="btn secondary" id="ad-file">${icon('upload')}Excel / CSV</button>
      <button class="btn primary" id="ad-sync">${icon('refresh-cw')}Получить по API</button></div>
      <div class="ad-tools">
      ${state.demo?'<b>Демо · условная маржа 25%, без уведомлений</b><button class="link" id="ad-real">К моим отчётам</button>':
        `${data.history.length?`<select aria-label="Рекламный отчёт" id="ad-history">${data.history.map(b=>
          `<option value="${b.id}" ${data.batch.id===b.id?'selected':''}>${b.market} · ${date(b.start)} — ${date(b.end)} · ${source[b.source]}</option>`).join('')}</select>`:''}
          <button class="link" id="ad-demo">Загрузить 8 тестовых рекламных кампаний</button>`}
      </div>
      ${Object.entries(settings).map(([m,c])=>c.error?`<p class="loss">${m} · ${esc(c.error)}</p>`:'').join('')}
      ${data.batch?`<div class="ad-tools">
        <input id="ad-find" type="search" value="${esc(state.q)}" placeholder="Кампания, ID или артикул" aria-label="Поиск по рекламе">
        <div class="ad-tools" id="ad-filters"></div></div>
        <div id="ad-results" aria-live="polite"></div>
        <details class="ad-method"><summary>Как считаются показатели и статусы</summary>
          <p>CTR — доля кликов от показов. CPC и CPO — расход на один клик и заказ. Обе конверсии считаем от кликов. ДРР — расход в процентах от рекламной выручки. Прочерк означает, что показатель нельзя вычислить.</p>
          <p>Сравниваем ДРР с чистой маржой по текущей цене в каталоге, включая заданные там расходы. Если ДРР выше маржи или есть расход без выручки, позиция в зоне риска. Низкий CTR — менее 2,5%. При хорошем CTR конверсия в заказ ниже 2% требует проверки.</p>
          <p>Итоги соответствуют фильтру. Нажмите на статус строки для совета и чисел по этапам воронки. Сторож проверяет свежие реальные отчёты, независимо от фильтра.</p>
        </details>`:`<div class="ad-placeholder">${icon('chart-column')}<h2>Загрузите первый отчёт</h2>
          <p>Выберите выгрузку с артикулами или подключите API. Чтобы посмотреть воронку на примере, загрузите тестовые кампании.</p></div>`}`
    $('#ad-file').onclick=()=>report(false)
    $('#ad-sync').onclick=()=>report(true)
    $('#ad-keys').onclick=keys
    if($('#ad-history'))$('#ad-history').onchange=e=>action(()=>reset({batch_id:e.target.value}))
    if($('#ad-demo'))$('#ad-demo').onclick=e=>action(async()=>{
      await api('/ads/demo?market='+(data.batch?.market||Object.keys(settings)[0]),'POST')
      if(root.isConnected)await reset({demo:true})
    },e.currentTarget)
    if($('#ad-real'))$('#ad-real').onclick=()=>action(()=>reset())
    if($('#ad-find'))$('#ad-find').oninput=e=>{
      clearTimeout(timer)
      seq++
      state.q=e.target.value
      state.page=1
      timer=setTimeout(()=>action(()=>load(true)),250)
    }
    icons()
  }
  function results(){
    if(!data.batch)return
    const entries=[['','Все'],...Object.entries(flags).filter(([k])=>data.counts[k]||state.status===k)]
    $('#ad-filters').innerHTML=entries.map(([k,label])=>`<button class="ad-${k}" data-flag="${k}" aria-pressed="${state.status===k}">${label} · ${k?data.counts[k]:Object.values(data.counts).reduce((a,b)=>a+b,0)}</button>`).join('')
    for(const b of root.querySelectorAll('[data-flag]'))b.onclick=()=>{
      state.status=b.dataset.flag
      state.page=1
      action(()=>load(true))
    }
    const pages=Math.ceil(data.found/50)
    $('#ad-results').innerHTML=data.found?overview(data)+table(data,esc)+(pages>1?
      `<div class="ad-tools"><button class="btn secondary" id="ad-back" ${state.page===1?'disabled':''}>Назад</button>
      ${state.page} из ${pages}<button class="btn secondary" id="ad-next" ${state.page===pages?'disabled':''}>Далее</button></div>`:''):
      '<p class="ad-placeholder">Нет позиций по этим условиям.</p>'
    for(const [id,delta] of [['#ad-back',-1],['#ad-next',1]]){
      if($(id))$(id).onclick=()=>{state.page+=delta;action(()=>load(true))}
    }
  }
  function report(sync){
    const form=modal(sync?'Получить рекламную статистику':'Загрузить отчёт рекламы',`
      <label>Площадка<select name="market">${options()}</select></label>
      <label>Период с<input type="date" name="start" required value="${data.start}" max="${data.end}"></label>
      <label>По<input type="date" name="end" required value="${data.end}" max="${data.end}"></label>
      ${sync?'<p class="muted">До 31 дня. Для WB нужно право «Продвижение», для Ozon — ключи Performance.</p>':
      `<label>Файл с итогами за выбранные даты<input type="file" name="file" accept=".xlsx,.csv" required></label>
      <a class="link" download href="./api/ads/template.csv?store_id=${store.id}">Скачать пример CSV</a>
      <p class="muted">Повторная загрузка за те же даты заменит отчёт файла. Строки одной кампании и артикула суммируются.</p>`}
      <button class="btn primary">${sync?'Запросить отчёт':'Загрузить'}</button>`,async fd=>{
      const {market,start,end}=Object.fromEntries(fd)
      const b=form.querySelector('button')
      const label=b.textContent
      b.textContent=sync?'Получаем данные площадки…':'Читаем отчёт…'
      try{
        const batch=await api(sync?'/ads/sync/'+market+'?'+new URLSearchParams({start,end}):'/ads/import','POST',sync?null:fd)
        if(form.isConnected)dialog.close()
        if(root.isConnected)await reset({batch_id:batch.id})
      }finally{b.textContent=label}
    })
  }
  function keys(){
    const form=modal('Ключи рекламных кабинетов',`<label>Площадка<select name="market">${options()}</select></label>
      <div id="ad-secret"></div><button class="btn primary">Сохранить</button>`,async fd=>{
      const market=fd.get('market')
      await api('/ads/connection/'+market,'PUT',{client:fd.get('client')||'',token:fd.get('token'),auto:fd.has('auto')})
      dialog.close()
      notify('Настройки рекламы сохранены')
      if(root.isConnected)await load()
    })
    const select=form.elements.market
    select.onchange=()=>{
      const m=select.value,c=settings[m]
      form.querySelector('#ad-secret').innerHTML=`<p class="muted">${m==='WB'?'Для чтения статистики выберите «Продвижение». '+(c.shared?'Можно использовать основной ключ WB.':''):'Понадобятся ключи Ozon Performance для статистики рекламы.'}</p>
        ${m==='Ozon'?'<label>Client ID<input name="client" autocomplete="off"></label>':''}
        <label>${m==='WB'?'Токен продвижения':'Client Secret'}<input type="password" name="token" autocomplete="new-password" placeholder="${c.saved?'Сохранён · оставьте пустым для сохранения':'Введите ключ'}"></label>
        <label class="ad-auto"><input type="checkbox" name="auto" ${c.auto?'checked':''}> Обновлять последние 7 дней при аудите</label>
        ${c.saved||c.auto?'<button type="button" class="link" id="ad-clear">Удалить рекламный ключ и отключить автообновление</button>':''}`
      const clear=form.querySelector('#ad-clear')
      if(clear)clear.onclick=()=>action(async()=>{
        if(!confirm('Сбросить подключение рекламы '+m+' в текущем магазине?'))return
        await api('/ads/connection/'+m,'PUT',{clear:true})
        dialog.close()
        if(root.isConnected)await load()
      },clear)
    }
    select.onchange()
  }
  await load()
}
