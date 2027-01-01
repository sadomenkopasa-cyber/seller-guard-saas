import {sessionFetch,remember,read,write,downloadTemplate} from './session.js'
import {advertising} from './ads.js?v=embed1'
import {subscriptions} from './billing.js?v=stores1'
import {updateUsage} from './assistant.js'
import {owner,resetOwner} from './owner.js?v=embed1'
import {initialDesk,renderDesk,waitForCells} from './campaign.js?v=embed1'
import {importTools} from './import.js?v=embed1'
import {simulator, rub, percent} from './calculator.js'

const $ = (sel, scope=document) => scope.querySelector(sel)
const icons = () => window.lucide?.createIcons()
const icon = name => `<i data-lucide="${name}"></i>`
const esc = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;')
  .replaceAll('>', '&gt;').replaceAll('"','&quot;').replaceAll("'", '&#39;')
const dialog = $('#dialog'), workspace = $('#workspace')
let email, products = [], timer, activeStore, writes=0, switching=false

async function api(path, method = 'GET', body) {
  const store=activeStore
  if(method!=='GET')writes++
  try{
    return await requestApi(store,path,method,body)
  }finally{if(method!=='GET')writes--}
}

async function requestApi(store,path,method,body){
  const headers = {'X-SellerGuard':'1'}
  if(store)headers['X-Store-Id']=String(store.id)
  if (body && !(body instanceof FormData)) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(body)
  }
  const res = await sessionFetch('./api' + path, {method, headers, body})
  if (res.status === 401 && email) {
    remember(null)
    location.replace('./')
    throw new Error('Войдите снова')
  }
  const data = await res.json().catch(() => ({}))
  if(store!==activeStore)throw Object.assign(new Error('Магазин изменился'),{cancelled:true})
  if(res.status===402){
    billing.paywall(data.detail)
    throw Object.assign(new Error(data.detail.message),{paywall:true})
  }
  if (!res.ok) throw new Error(data.detail || 'Ошибка сервера. Попробуйте ещё раз.')
  if(path==='/auth/login'||path==='/auth/register') remember(data.access_token||null)
  if(path==='/auth/logout'||(path==='/auth/me'&&!data.email))remember(null)
  return data
}

document.addEventListener('click',e=>{
  const link=e.target.closest('a[download]')
  if(!link||e.defaultPrevented||!link.pathname.endsWith('/template.csv'))return
  e.preventDefault()
  action(()=>downloadTemplate(link))
})

function notify(text) {
  const el = $('#toast')
  el.textContent = text
  el.hidden = false
  clearTimeout(timer)
  timer = setTimeout(()=>el.hidden = true, 4000)
}

function action(fn, button) {
  if (button) button.disabled = true
  const error = $('#error', dialog)
  if (error) error.textContent = ''
  return Promise.resolve().then(fn).catch(e => {
    if(e.paywall||e.cancelled) return
    const message = e instanceof TypeError && e.message.includes('fetch') ? 'Нет связи с сервером' : e.message
    if (dialog.open && error) error.textContent = message
    else notify(message)
  }).finally(()=>{if (button) button.disabled=false})
}

function modal(title, content, submit, wide=false) {
  dialog.classList.toggle('wide', wide)
  $('#modal').innerHTML = `<h2 id="modal-title">${title}</h2><form>
    ${content}<p role="alert" id="error" class="loss text-sm"></p></form>`
  dialog.setAttribute('aria-labelledby','modal-title')
  const form = $('form', dialog)
  form.onsubmit = e => {
    e.preventDefault()
    action(()=>submit(new FormData(form)),e.submitter)
  }
  if(activeStore && activeStore.marketplace!=='Оба'){
    const market=activeStore.marketplace
    const select=form.querySelector('select[name=market]')
    if(select){
      select.value=market
      for(const o of select.options)o.disabled=o.value!==market
    }
    for(const input of form.querySelectorAll('input[type=radio][name=market]')){
      input.checked=input.value===market
      input.disabled=!input.checked
    }
  }
  icons()
  if (!dialog.open) dialog.showModal()
  return form
}
$('#close').onclick = () => dialog.close()
dialog.onclose = () => $('#modal').replaceChildren()

const billing=subscriptions({api, action, modal, dialog, auth, notify, esc, workspace})
function auth(mode, destination='#products') {
  const join = mode === 'register'
  modal(join ? 'Создать аккаунт' : 'Вход в SellerGuard', `
    <label>Email<input type="email" name="email" autocomplete="email" required placeholder="seller@example.ru" maxlength="320"></label>
    <label>Пароль<div class="password"><input type="password" name="password" required autocomplete="${join?'new':'current'}-password" minlength="8" maxlength="128" placeholder="Минимум 8 символов">
    <button class="icon" type="button" aria-label="Показать пароль">${icon('eye')}</button></div></label>
    <button class="btn primary">${join?'Зарегистрироваться':'Войти'} ${icon('arrow-right')}</button>
    <p class="text-center text-sm">${join?'Уже есть аккаунт?':'Нет аккаунта?'} <button class="link" id="switch" type="button">${join?'Войти':'Зарегистрироваться'}</button></p>`,
    async data => {
      const account = await api('/auth/' + mode, 'POST', Object.fromEntries(data))
      dialog.close()
      history.replaceState(null,'',destination)
      await dashboard(account.email)
    })
  $('#switch').onclick = ()=>auth(join ? 'login':'register',destination)
  $('.password button').onclick = e => {
    const input = $('.password input')
    input.type = input.type === 'password' ? 'text' : 'password'
    e.currentTarget.setAttribute('aria-label', input.type === 'text' ? 'Скрыть пароль':'Показать пароль')
    e.currentTarget.innerHTML = icon(input.type === 'text' ? 'eye-off':'eye')
    icons()
  }
}

function theme(dark) {
  document.documentElement.classList.toggle('dark',dark)
  $('#theme').innerHTML = icon(dark?'sun':'moon')
  icons()
}
$('#theme').onclick = () => {
  const dark = !document.documentElement.classList.contains('dark')
  write('localStorage','sg-theme',dark?'dark':'light')
  theme(dark)
}
$('#logout').onclick = e => action(async () => {
  await api('/auth/logout','POST')
  location.replace('./')
}, e.currentTarget)

let desk, state
const storeList=$('#store-list')
const storeCache=()=>'sg-store-'+email
let stores=[]
function fillStores(){
  storeList.replaceChildren(...stores.map(s=>new Option(s.name+' · '+s.marketplace,s.id)))
  storeList.value=activeStore.id
}
function readyToSwitch(){
  if(switching||writes){
    notify('Дождитесь сохранения изменений')
    return false
  }
  return !workspace.querySelector('[data-dirty="1"], #bulk .changed') ||
    confirm('При смене магазина несохранённые изменения будут сброшены. Продолжить?')
}
async function activate(store){
  switching=storeList.disabled=true
  try{
    await waitForCells()
    activeStore=store
    write('sessionStorage',storeCache(),store.id)
    fillStores()
    resetOwner(store.marketplace)
    openOnly=false
    products=[]
    state=desk=null
    workspace.textContent='Загружаем магазин…'
    await Promise.all([loadCatalog(),api('/ai/usage').then(updateUsage),billing.refresh()])
    state=initialDesk(desk.scope==='campaign')
    route()
  }finally{switching=storeList.disabled=false}
}
storeList.onchange=()=>{
  const selected=stores.find(s=>s.id===Number(storeList.value))
  storeList.value=activeStore.id
  if(selected&&readyToSwitch())action(()=>activate(selected))
}
$('#new-store').onclick=()=>{
  if(!activeStore||!readyToSwitch())return
  modal('Добавить магазин',`<label>Название магазина или ИП<input name="name" required maxlength="100" placeholder="Например, ИП Иванова"></label>
    <label>Площадка<select name="marketplace"><option value="Оба">WB и Ozon</option><option value="WB">Wildberries</option><option>Ozon</option></select></label>
    <p class="muted text-sm">У магазина будут свои товары, ключи, отчёты и настройки. Лимиты товаров и ИИ общие для аккаунта.</p>
    <button class="btn primary">Создать и переключиться</button>`,async data=>{
      const created=await api('/stores','POST',Object.fromEntries(data))
      stores.push(created)
      dialog.close()
      await activate(created)
      notify('Магазин создан')
    })
}
async function loadCatalog() {
  await waitForCells()
  const args=state?{scope:state.campaign?'campaign':'catalog',page:state.page,market:state.market,q:state.query,stock:state.stock,category:state.filter}:{scope:'auto'}
  desk=await api('/desk?'+new URLSearchParams(args))
  billing.badge(desk.account_total)
  products=desk.items.slice()
  if(state) state.page=desk.page
}

async function dashboard(address) {
  email = address
  $('#email').textContent = email
  $('#landing').hidden = true
  $('#cabinet').hidden = false
  theme(read('localStorage','sg-theme') === 'dark')
  window.scrollTo(0,0)
  workspace.textContent = 'Загрузка каталога…'
  stores=(await api('/stores')).items
  await activate(stores.find(s=>s.id===Number(read('sessionStorage',storeCache())))||stores[0])
}

function route() {
  if (!email || !state) return
  $('#toast').hidden = true
  const tab = ['#ads','#settings','#alerts','#plans','#admin'].includes(location.hash) ? location.hash : '#products'
  for (const a of $('#tabs').children) a.classList.toggle('active',a.hash===tab)
  if(tab==='#plans') action(billing.show)
  else if(tab==='#admin') action(billing.admin)
  else if (tab==='#settings') action(settings)
  else if (tab==='#ads') action(()=>advertising(workspace,{store:activeStore,api,action,modal,dialog,esc,icon,icons,notify}))
  else if (tab==='#alerts') action(journal)
  else catalog()
  icons()
}
window.addEventListener('hashchange',()=>{
  if(email && state && location.hash==='#products'){
    state.selected=null
    action(async()=>{
      await loadCatalog()
      if(location.hash==='#products')route()
    })
  }else route()
})

const demoButton = `<button class="btn secondary" id="seed">${icon('sparkles')}Загрузить тестовые 15 товаров</button>`
function bindDemo() {
  $('#seed').onclick = e => action(async () => {
    const {added} = await api('/products/demo','POST')
    state=initialDesk(false)
    await reload(added ? 'Добавлено товаров · ' + added : 'Все тестовые товары уже в каталоге')
  }, e.currentTarget)
}
async function reload(message) {
  await loadCatalog()
  dialog.close()
  route()
  notify(message)
}
const badge = market => `<span class="badge ${market==='WB'?'wb':'ozon'}">${esc(market)}</span>`

function catalog() {
  renderDesk({store:activeStore,workspace,products,desk,state,icon,icons,esc,api,action,notify,reload,editor,upload,
    summary,syncModal,demoButton,bindDemo,remove:p=>modal('Удалить товар?', `<p>${esc(p.name)} · ${esc(p.sku)} (${p.market})</p><button class="btn danger">Удалить из каталога</button>`,async()=>{
      await api('/products/'+p.id,'DELETE')
      await reload('Товар удалён')
    })})
}

function editor(item = {}) {
  const numeric = (k,title,value='',min=0,max=100,optional=false) =>
    `<label>${title}<input type="number" step=".01" min="${min}" max="${max}" name="${k}" value="${item.details?.missing.includes(k)?'':item[k] ?? value}" ${optional?'placeholder="Необязательно"':'required'}></label>`
  const details = item.details
  if (details) item = {...item,...details}
  modal(item.id ? 'Изменить товар':'Новый товар', `
    ${item.live?.synced?`<p class="muted text-sm">Сейчас ${rub(item.live.current)} · Скидка ${percent(item.live.discount)} · Остаток ${item.live.stock} шт. · Базовая комиссия ${percent(item.live.tariff)}</p>`:''}
    <div class="grid grid-cols-2 gap-4">
      <label>Площадка<select name="market"><option>WB</option><option ${item.market==='Ozon'?'selected':''}>Ozon</option></select></label>
      <label>Артикул<input name="sku" required maxlength="80" value="${esc(item.sku)}"></label>
      <label class="col-span-2">Название<input name="name" required maxlength="200" value="${item.details?.missing.includes('name')?'':esc(item.name)}"></label>
      ${numeric('cost','Закупка, ₽','',0,9999999999.99)}
      ${numeric('tax','Налог, %',6)}
      ${numeric('logistics','Базовая логистика, ₽','',0,9999999999.99)}
      ${numeric('buyout','Процент выкупа, %',100,.01)}
      ${numeric('price','Цена до скидки, ₽','',.01,9999999999.99,true)}
      ${numeric('commission','Комиссия, %','',0,100,true)}
      ${details?`<label>Категория<input name="category" maxlength="200" value="${esc(details.category)}"></label>
        <label>Предмет<input name="subject" maxlength="200" value="${esc(details.subject)}"></label>
        ${numeric('discount','Скидка продавца, %','',0,100,true)}
        ${numeric('promo','Плановая скидка, %','',0,100,true)}
        ${numeric('returns','Возврат, ₽','',0,9999999999.99,true)}
        ${numeric('current','Цена после скидки, ₽','',.01,9999999999.99,true)}
        <p class="col-span-2 text-sm muted">Если цена после скидки пустая, она рассчитывается по цене до акции и скидке продавца. При подключённом API приоритет у цены площадки.</p>`:''}
    </div><button class="btn primary">Сохранить товар</button>`, async data=>{
    const body = Object.fromEntries(data)
    for (const k of ['price','commission']) if (body[k]==='') body[k]=null
    if (details) {
      body.details = {}
      for (const k of ['category','subject','discount','promo','returns','current']) {
        body.details[k] = body[k] || null
        delete body[k]
      }
    }
    await api('/products'+(item.id?'/'+item.id:''),item.id?'PUT':'POST',body)
    if (!item.id) state=initialDesk(false)
    await reload('Товар сохранён')
  }, true)
}

const {upload,summary} = importTools({dialog,modal,api,esc,icon,icons,getProducts:()=>products,
  refresh:async result=>{
    if(result) state=initialDesk(!!result.campaign_size)
    await loadCatalog()
    route()
  },
})

const when = t => t ? new Date(t*1000).toLocaleString('ru-RU',{dateStyle:'short',timeStyle:'short'}) : '—'
const toolsBar = () => `<div class="flex flex-wrap gap-3">
  <button type="button" class="btn primary" data-job="audit">${icon('scan-line')}Запустить аудит сейчас</button>
  <a class="btn secondary" href="#alerts">${icon("chart-column")}Отчёт собственника</a>
</div>`

function syncBox(market,log) {
  if(activeStore.marketplace!=='Оба'&&activeStore.marketplace!==market)return ''
  return `<div class="sync-box"><button type="button" class="btn secondary" data-job="sync/${market}">${icon('refresh-cw')}Синхронизировать с ${market}</button>
    <p class="text-sm ${log ? log.ok ? 'gain':'loss' : 'muted'}">${log ? when(log.at)+' · '+esc(log.message) : 'Ещё не синхронизировано'}</p></div>`
}

async function syncModal() {
  const logs = await api('/sync')
  modal('Синхронизация',`<p class="muted text-sm">Используются сохранённые ключи. Закупочные цены останутся без изменений.</p>
    ${syncBox('WB',logs[0])}${syncBox('Ozon',logs[1])}<a href="#settings" id="keys" class="link">Настроить интеграции</a>`,()=>{})
  $('#keys').onclick = ()=>dialog.close()
}

function showReport(r) {
  modal('Отчёт собственника',`<div class="whitespace-pre-line text-sm leading-7">${esc(r.text)}</div>
    <p class="text-sm ${r.sent?'gain':'warn'}">${esc(r.message)}</p>
    <button class="btn secondary">Закрыть</button>`,()=>dialog.close(),true)
}

document.addEventListener('click', e=>{
  const button = e.target.closest('[data-job]')
  if (!button || button.disabled) return
  const job = button.dataset.job
  const label = button.innerHTML
  const origin = location.hash
  const form = $('.settings')
  if (form?.dataset.dirty) return notify('Сначала сохраните изменения в настройках')
  button.textContent = 'Выполняется…'
  action(async ()=>{
    try {
      const result = await api('/'+job,'POST')
      if (job.startsWith('sync/') || job==='audit') await loadCatalog()
      if (location.hash!==origin) return notify(result.message)
      if (dialog.open) dialog.close()
      if (job!=='telegram/test') route()
      notify(result.message)
    } catch (error) {
      if (job.startsWith('sync/') && !dialog.open && location.hash==='#settings') await settings()
      throw error
    } finally {button.innerHTML = label}
  },button)
})

function watchInfo(s) {
  return `<div class="panel watch-info">
    <div><h2>${icon('shield-check')} Пожарный сторож</h2>
      <p class="muted text-sm mt-2">Порог ${percent(s.threshold)} · ${!s.worker?'Воркер отключён':s.hours?'Следующий аудит '+when(s.next_audit):'Автопроверка отключена'}</p></div>
    ${toolsBar()}
    <div class="muted text-sm"><p>${s.last_audit?'Аудит '+when(s.last_audit)+' · '+esc(s.audit_status):'Аудит ещё не проводился'}</p>
    <p>${s.last_report?'Сводка '+when(s.last_report)+' · '+esc(s.report_status):'Сводка ещё не формировалась'}</p></div>
  </div>`
}

let openOnly = false
async function journal() {
  workspace.innerHTML = '<section id="owner"></section><div class="page-head"><h1>Журнал алертов</h1></div>'
  const s = await api('/settings')
  if (location.hash!=='#alerts') return
  workspace.innerHTML += `${watchInfo(s)}
    <div class="flex justify-between items-center my-5 gap-2">
      <label class="flex gap-2 items-center"><input type="checkbox" id="only-open" ${openOnly?'checked':''}>Только открытые</label>
      <button class="link" id="refresh">Обновить</button>
    </div>
    <div id="events" class="grid gap-3"></div><button id="older" hidden class="btn secondary mt-4">Показать ещё</button>`
  $('#only-open').onchange = e=>{openOnly=e.target.checked; action(journal)}
  $('#refresh').onclick = ()=>action(journal)
  const list = $('#events'), more = $('#older')
  async function page(before='') {
    const rows = await api('/alerts?opened='+openOnly+(before?'&before='+before:''))
    if (!list.isConnected) return
    if (!before && !rows.length) list.innerHTML = '<div class="panel empty"><div class="tile">'+icon('shield-check')+'</div><h2>Алертов пока нет</h2><p class="muted">Здесь появятся товары с низкой маржой или резким изменением цены и скидки.</p></div>'
    for (const r of rows) {
      list.insertAdjacentHTML('beforeend',`<article class="panel incident">
        <div class="flex items-center flex-wrap gap-3">${badge(r.market)}<b>${esc(r.name)}</b><span class="muted text-sm">${esc(r.sku)}</span>
        <span class="ml-auto text-sm ${r.resolved?'gain':'warn'}">${r.resolved?'Закрыт '+when(r.resolved):'Открыт '+when(r.opened)}</span></div>
        <p class="font-bold mt-3 ${r.resolved?'muted':Number(r.profit)<0?'loss':'warn'}">${esc(r.reason)}</p>
        <div class="grid grid-cols-2 md:grid-cols-4 gap-3 my-4 text-sm">
          <div>Цена<b>${rub(r.price)}</b></div><div>Прибыль<b>${rub(r.profit)}</b></div>
          <div>Маржа<b>${percent(r.margin)}</b></div><div>Безопасная цена<b>${rub(r.safe)}</b></div>
        </div><p class="text-sm muted">Проверено ${when(r.checked)} · Telegram · ${esc(r.delivery)} ${r.sent?when(r.sent):''}</p></article>`)
    }
    more.hidden = rows.length<50
    more.onclick = ()=>action(()=>page(rows.at(-1).id),more)
    icons()
  }
  await Promise.all([page(),owner($('#owner'),{api,action,modal,dialog,esc,icon,icons,notify,showReport})])
}

async function settings() {
  workspace.innerHTML = '<div class="page-head"><h1>Настройки интеграций</h1><a class="link" href="#ads">Реклама · Ключи API</a></div>'
  const [s,logs] = await Promise.all([api('/settings'),api('/sync')])
  if (location.hash!=='#settings') return
  const key = (name, saved) => `<label>API-ключ<input type="password" maxlength="8192" autocomplete="off" name="${name}" placeholder="${saved?esc(s[name.replace('_key','_mask')])+' · введите для замены':'Только на чтение'}"></label>
    ${saved ? `<label class="flex items-center gap-2"><input type="checkbox" name="remove_${name}">Удалить сохранённый ключ</label>`:''}`
  const replyKey=(market,saved)=>`<label>Ключ для ответов · ${market==='wb'?'WB':'Ozon'}
    <input type="password" maxlength="8192" autocomplete="off" name="${market}_reply_key" placeholder="${saved?esc(s[market+'_reply_mask'])+' · введите для замены':'Необязательно'}"></label>
    ${saved?`<label class="flex items-center gap-2"><input type="checkbox" name="remove_${market}_reply_key">Удалить ключ ответов</label>`:''}`
  workspace.innerHTML += `<aside class="panel access-guide"><h2>${icon('shield-check')} Безопасное подключение: какие права выбрать при создании токена</h2>
    <div><section><strong>Обязательно · только чтение</strong><p>WB — Статистика, Контент, Цены и скидки, Аналитика. Ozon — Read-only / Просмотр. С правами только на чтение нельзя менять цены, удалять товары или управлять поставками.</p></section>
    <section><strong>По желанию · Вопросы и отзывы</strong><p>Для загрузки дайте доступ на чтение отзывов. На Ozon проверьте доступность API по подписке. Без права записи можно читать отзывы и копировать ответы. Для отправки добавьте отдельный ключ ниже.</p></section>
    <section><strong>Не включайте</strong><p>Финансы, Поставки, Управление ценами (запись). Не давайте полный доступ к магазину. Для ответов разрешите запись только в разделе отзывов.</p></section></div></aside>
    <form class="settings grid gap-5">
      <div class="grid md:grid-cols-2 gap-5">
        <section class="panel"><h2>${badge('WB')} Wildberries</h2>${key('wb_key',s.wb_saved)}${syncBox('WB',logs[0])}</section>
        <section class="panel"><h2>${badge('Ozon')} Ozon</h2>
          <label>Client ID<input name="ozon_client" pattern="[0-9]{1,24}" inputmode="numeric" value="${esc(s.ozon_client)}"></label>${key('ozon_key',s.ozon_saved)}${syncBox('Ozon',logs[1])}</section>
      </div>
      <details class="panel reply-settings"><summary>Публикация ответов на отзывы · необязательно</summary>
        <p class="muted text-sm">Используйте отдельный ключ того же магазина с чтением отзывов и правом ответа. Для Ozon нужен Client ID выше. Каждый ответ вы подтверждаете вручную.</p>
        <div class="grid md:grid-cols-2 gap-4"><div>${replyKey('wb',s.wb_reply_saved)}</div><div>${replyKey('ozon',s.ozon_reply_saved)}</div></div>
        <label class="flex gap-2 items-center"><input type="checkbox" name="reply_confirmed">Разрешаю публиковать ответы с новыми ключами отзывов</label>
      </details>
      <section class="panel"><h2>${icon('sparkles')} ИИ-помощник селлера</h2>
        <p class="muted text-sm"><b data-ai-count></b> · ${s.openai_saved?'Личный ключ':s.openai_server?'Ключ сервера':'Локальный режим'}</p>
        <div class="grid md:grid-cols-2 gap-4">
          <label>OPENAI_API_KEY · необязательно<input name="openai_key" type="password" maxlength="8192" autocomplete="off" placeholder="${s.openai_saved?esc(s.openai_mask)+' · введите для замены':'sk-…'}"></label>
          <label>Базовый URL API<input name="openai_base_url" type="url" list="ai-urls" maxlength="512" value="${esc(s.openai_base_url)}"></label>
          <datalist id="ai-urls">${s.openai_urls.map(u=>`<option value="${esc(u)}"></option>`).join('')}</datalist>
        </div>
        ${s.openai_saved?'<label class="flex items-center gap-2"><input type="checkbox" name="remove_openai_key">Удалить личный ключ</label>':''}
        <p class="muted text-sm">С ключом отправляем название, площадку и поля выбранного инструмента в gpt-4o-mini. Использование API может быть платным. Без ключей тексты создаются локально. Адрес прокси должен быть разрешён на сервере. При смене адреса укажите ключ заново.</p>
      </section>
      <section class="panel"><h2>${icon('shield-check')} Пожарный сторож</h2>
        <div class="grid sm:grid-cols-2 gap-4">
          <p class="muted text-sm">Целевую маржу можно изменить на <a class="link" href="#products">пульте</a> для всего каталога или отдельных товаров.</p>
          <label>Частота автопроверки<select name="hours">${[0,1,2,4,6,8,12,24].map(h=>`<option value="${h}" ${s.hours===h?'selected':''}>${h?'Интервал, ч · '+h:'Только вручную'}</option>`).join('')}</select></label>
        </div><p class="muted text-sm">При аудите обновляются подключённые площадки. Сторож проверяет маржу, изменения цены от 10% и скидки от 5 п. п. Для новых карточек заполните закупку и расходы.</p>
        <label class="flex items-center gap-2"><input type="checkbox" name="weekly" ${s.weekly?'checked':''}>Отчёт собственника по понедельникам в 09:00 МСК</label>
      </section>
      <section class="panel"><h2>${icon('send')} Telegram</h2>
        <p class="muted text-sm">${s.bot?'Бот настроен. Отправьте ему /start и сохраните Chat ID.':'На сервере нужен TELEGRAM_BOT_TOKEN в файле .env.'}</p>
        <label>Chat ID<input name="telegram" value="${esc(s.telegram)}" placeholder="Например, -1001234567890"></label><button type="button" class="btn secondary justify-self-start" data-job="telegram/test">${icon("send")}Отправить тестовый пуш в Telegram</button></section>
      <label class="flex gap-2 items-center"><input type="checkbox" name="readonly_confirmed">Подтверждаю, что основные ключи WB и Ozon имеют права только на чтение</label>
      <button class="btn primary justify-self-start">Сохранить настройки</button>
    </form><div class="mt-5">${watchInfo(s)}</div>`
  if(activeStore.marketplace!=='Оба'){
    const other=activeStore.marketplace==='WB'?'ozon':'wb'
    $('.settings [name='+other+'_key]').closest('section').hidden=true
    $('.settings [name='+other+'_reply_key]').closest('div').hidden=true
  }
  icons()
  updateUsage(s)
  $('.settings').oninput = e=>e.currentTarget.dataset.dirty='1'
  $('.settings').onsubmit = e => {
    e.preventDefault()
    const f = new FormData(e.target)
    action(async ()=>{
      const body = {hours:Number(f.get('hours')), weekly:f.has('weekly'), telegram:f.get('telegram') || null,ozon_client:f.get('ozon_client') || null,
        readonly_confirmed:f.has('readonly_confirmed'),reply_confirmed:f.has('reply_confirmed')}
      for (const k of ['wb_key','ozon_key','wb_reply_key','ozon_reply_key']) {
        if (f.has('remove_'+k)) body[k] = null
        else if (f.get(k)) body[k] = f.get(k)
      }
      if(f.has('remove_openai_key'))body.openai_key=null
      else if(f.get('openai_key')||f.get('openai_base_url')!==s.openai_base_url){
        if(f.get('openai_key'))body.openai_key=f.get('openai_key')
        body.openai_base_url=f.get('openai_base_url')
      }
      await api('/settings','PATCH',body)
      await loadCatalog()
      notify('Настройки сохранены')
      if (location.hash==='#settings') await settings()
    }, e.submitter)
  }
}

document.querySelectorAll('[data-auth]').forEach(button=>button.onclick=()=>auth(button.dataset.auth))
$('#menu-btn').onclick = () => {
  $('#menu').hidden = !$('#menu').hidden
  $('#menu-btn').setAttribute('aria-expanded',!$('#menu').hidden)
}
$('#menu').onclick = () => $('#menu-btn').click()
simulator($('#preview'),{price:3490,cost:1190,tax:6,buyout:87,logistics:125,commission:18})
icons()
window.addEventListener('load', icons)
action(async () => {
  const me = await api('/auth/me')
  if (me.email) await dashboard(me.email)
  else await billing.landing()
})
