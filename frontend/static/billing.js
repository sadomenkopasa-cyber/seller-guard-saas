export function subscriptions({api, action, modal, dialog, auth, notify, esc, workspace}) {
  const $ = sel => document.querySelector(sel)
  const number = n => n.toLocaleString('ru-RU')
  const date = stamp => new Date(stamp * 1000).toLocaleDateString('ru-RU')
  const symbols = {RUB:'₽', BYN:'BYN'}
  let plans, account, period = 'month', currency = 'RUB'
  const catalog = async () => plans ||= await api('/plans')
  const price = code => number(plans[code][currency] * (period==='year'? 9.6 : 1)) + ' ' + symbols[currency]
  const order = code => ({plan:code, period, currency})
  const describe = p => `№${p.id} · ${plans[p.plan].name} · ${p.period==='year'?'год':'месяц'} · ${number(p.amount)} ${symbols[p.currency]}`
  const label = a => (a.demo?'Демо · ':'')+plans[a.plan].name+(a.expires?' до '+date(a.expires):'')

  function badge(total) {
    if (!account) return
    if (total!=null) account.products=total
    $('#subscription').textContent=`Тариф: ${label(account)} · ${number(account.products)}/${number(plans[account.plan].products)} товаров`
    $('#admin-link').hidden=!account.is_admin
  }
  async function refresh() {
    const [data] = await Promise.all([api('/billing'),catalog()])
    account=data
    badge()
  }
  function paywall(detail) {
    dialog.classList.remove('import-dialog')
    const next=detail.plan && plans[detail.plan]
    modal(next?'Перейти на «'+next.name+'»?':'Лимит тарифа',`
      <p>${esc(detail.message)}</p>
      ${next?`<div class="plan-note">До ${number(next.products)} товаров · ${next.ai} ИИ-текстов в месяц<br>Мониторинг 24/7 и отчёты в Telegram<br><strong>${number(next.RUB)} ₽ / ${next.BYN} BYN в месяц</strong></div>`:''}
      <button class="btn primary">${next?'Сравнить тарифы':'Понятно'}</button>`,()=>{
        dialog.close()
        if(next) location.hash='plans'
      })
  }
  function cards(root, landing) {
    const me=landing?null:account
    const year=period==='year'
    const options=(key,values,selected)=>`<div class="plan-switch">${Object.entries(values).map(([v,name])=>
      `<button data-${key}="${v}" aria-pressed="${v===selected}">${name}</button>`).join('')}</div>`
    root.innerHTML=`<div class="plan-heading"><h2>${landing?'Тарифы SellerGuard':'Тарифы и подписка'}</h2>
      <div class="plan-controls">${options('period',{month:'Месяц',year:'Год −20%'},period)}${options('currency',symbols,currency)}</div></div>
      ${me?`<p class="muted">${label(me)} · ${number(me.products)} из ${number(plans[me.plan].products)} товаров${me.products>plans[me.plan].products?' · Товары сохранены. Для расширения каталога увеличьте лимит.':''}</p>`:''}
      <div class="plan-grid">${Object.entries(plans).map(([code,p])=>{
        const pro=code==='pro', free=code==='free', current=me?.plan===code
        const disabled=me && (free || me.pending || (pro && me.plan==='business' && !me.demo))
        const features=[p.stores===null?'Магазины без ограничений':p.stores===1?'1 магазин':'До 3 магазинов',`До ${number(p.products)} товаров`,`${p.ai} ИИ-генераций в месяц`,'Симулятор и импорт Excel/CSV',
          ...(free?['Ручная проверка маржи']:['Автосинхронизация WB и Ozon','Пожарный сторож 24/7 в Telegram','Еженедельный отчёт собственника']),
          ...(code==='business'?['Приоритетный аудит каждый час']:[])]
        return `<article class="plan-card ${pro?'featured':''}"><div><strong>${p.name}</strong>${pro?'<small>Популярный</small>':''}</div>
          <div class="plan-price">${price(code)} <span>/ ${year?'год':'мес.'}</span></div>
          <ul>${features.map(f=>`<li>${f}</li>`).join('')}</ul>
          <button data-order="${code}" class="btn ${pro?'primary':'secondary'}" ${disabled?'disabled':''}>${landing?(free?'Начать бесплатно':'Выбрать '+p.name):free?(current?'Ваш тариф':'Базовый тариф'):me.pending?'Заявка на рассмотрении':disabled?'Входит в Бизнес':current?'Продлить тариф':'Оформить'}</button>
          ${me?.demo_enabled && (me.plan==='free'||me.demo) && !free?`<button class="link" data-demo="${code}">Демо-оплата · без списания</button>`:''}</article>`
      }).join('')}</div>
      <p class="muted text-sm">Месяц — 30 дней, год — 365 дней. Без автосписаний. При смене тарифа новый срок начинается сразу, при продлении прибавляется к текущему.</p>
      ${me?`<div class="plan-footer">${me.pending?`<p class="plan-note">На рассмотрении · ${describe(me.pending)}</p>`:''}
        <form id="promo-form"><label>Промокод<input name="code" maxlength="64" required placeholder="Введите код"></label><button class="btn secondary">Активировать</button></form></div>`:''}`
    root.onclick=e=>{
      const btn=e.target.closest('button')
      if (!btn) return
      const d=btn.dataset
      if(d.period||d.currency){
        period=d.period||period
        currency=d.currency||currency
        cards(root,landing)
      } else if(d.order && landing) auth('register',d.order==='free'?'#products':'#plans')
      else if(d.order){
        const code=d.order
        modal('Заявка на оплату',`<p class="plan-note">${plans[code].name} · ${year?'365':'30'} дней · <strong>${price(code)}</strong></p>
          <p>Администратор свяжется с вами по адресу ${esc(me.email)}. Тариф активируется после подтверждения оплаты.</p>
          <button class="btn primary">Оставить заявку на оплату</button>`, async()=>{
            await api('/billing/request','POST',order(code))
            dialog.close()
            await show()
            notify('Заявка отправлена')
          })
      } else if(d.demo) action(async()=>{
        await api('/billing/demo','POST',order(d.demo))
        await show()
        notify('Демо-тариф подключён')
      },btn)
    }
    if(me) $('#promo-form').onsubmit=e=>{
      e.preventDefault()
      const code=e.target.elements.code.value
      action(async()=>{
        await api('/billing/promo','POST',{code})
        await show()
        notify('Профи активирован на 30 дней')
      },e.submitter)
    }
  }
  async function show(){
    await refresh()
    if(location.hash!=='#plans') return
    workspace.innerHTML='<section id="my-plans"></section>'
    cards($('#my-plans'),false)
  }
  async function admin(){
    const data=await api('/admin')
    if(location.hash!=='#admin') return
    const emails=new Map(data.users.map(u=>[u.id,esc(u.email)]))
    const button=(url,title)=>`<button class="btn secondary" data-admin="${url}">${title}</button>`
    workspace.innerHTML=`<section id="management"><h2>Админ-панель</h2>
      <h3>Заявки на оплату · ${data.pending.length}</h3>
      ${data.pending.map(p=>`<div class="admin-row"><div>${emails.get(p.user_id)} · ${date(p.created)}<br>${describe(p)}${p.notified?'':' · Telegram не доставлен'}</div>
        ${button('requests/'+p.id+'/approve','Подтвердить оплату')}${button('requests/'+p.id+'/reject','Отклонить')}</div>`).join('')}
      <h3>Пользователи · ${data.users.length}</h3>
      ${data.users.map(u=>`<div class="admin-row"><div><strong>${emails.get(u.id)}</strong> ${u.is_admin?'· Админ':''}<br>${label(u)} · ${number(u.products)} товаров</div>
        ${button('users/'+u.id,'Профи на 30 дней').replace('data-admin','data-plan="pro" data-admin')}
        ${button('users/'+u.id,'Бизнес на 30 дней').replace('data-admin','data-plan="business" data-admin')}
        ${button('users/'+u.id,'Сбросить на Старт').replace('data-admin','data-plan="free" data-admin')}</div>`).join('')}</section>`
    $('#management').onclick=e=>{
      const btn=e.target.closest('[data-admin]')
      if(!btn) return
      action(async()=>{
        await api('/admin/'+btn.dataset.admin,'POST',btn.dataset.plan?{plan:btn.dataset.plan}:undefined)
        await Promise.all([refresh(),admin()])
        notify('Изменения сохранены')
      },btn)
    }
  }
  return {badge, refresh, paywall, show, admin, landing:async()=>{await catalog();cards($('#pricing'),true)}}
}
