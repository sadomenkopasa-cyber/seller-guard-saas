let usage
export function updateUsage(data){
  usage=data
  for(const node of document.querySelectorAll('[data-ai-count]')){
    node.textContent='Текстов за месяц · '+data.ai_count
    node.title='Месяц по Москве · '+data.ai_month
  }
}

async function copyText(value,notify){
  try{
    await navigator.clipboard.writeText(value)
  }catch{
    const area=document.createElement('textarea')
    area.value=value
    area.style.position='fixed'
    area.style.opacity='0'
    document.body.append(area)
    area.select()
    let ok=false
    try{ok=document.execCommand('copy')}finally{area.remove()}
    if(!ok)throw new Error('Автокопирование недоступно. Выделите текст результата вручную.')
  }
  notify('Текст скопирован')
}

export function attachAssistant(box,p,ctx){
  const {esc,api,action,icon,notify}=ctx
  const root=box.querySelector('.assistant')
  const sim=box.querySelector('#simulation')
  const toggle=box.querySelector('.panel-modes')
  const category=p.details?.subject||p.details?.category||''
  const select=(name,values,selected)=>`<select name="${name}">${Object.entries(values).map(([v,label])=>
    `<option value="${v}" ${selected===v?'selected':''}>${label}</option>`).join('')}</select>`
  const generate=label=>`<button class="btn primary" type="submit">${icon('sparkles')}${label}</button>
    <div class="ai-result" role="status" aria-live="polite" hidden></div>`
  root.innerHTML=`<div class="ai-tools toggle"><button type="button" aria-pressed="true" data-tool="seo">SEO-карточка</button>
    <button type="button" aria-pressed="false" data-tool="review">Ответ на отзыв</button>
    <button type="button" aria-pressed="false" data-tool="feed">Свежие отзывы</button></div>
    <form data-kind="seo">
      <label>Площадка${select('market',{WB:'Wildberries',Ozon:'Ozon'},p.market)}</label>
      <label>Название товара<input name="name" maxlength="200" required value="${esc(p.name)}"></label>
      <label>Категория<input name="category" maxlength="200" value="${esc(category)}" placeholder="Например, городской рюкзак"></label>
      <label>Ключевые запросы через запятую<textarea name="keywords" rows="2" maxlength="800" placeholder="Рюкзак для ноутбука, для города"></textarea></label>
      <label>Подтверждённые характеристики<textarea name="features" rows="2" maxlength="1000" placeholder="20 л, карман для ключей, мягкие лямки"></textarea></label>
      <p class="hint" data-rules></p>
      ${generate('Сгенерировать SEO-текст')}
    </form>
    <form data-kind="review" hidden>
      <label>Отзыв покупателя<textarea name="review" rows="5" maxlength="5000" required placeholder="Вставьте отзыв без личных данных покупателя"></textarea></label>
      <label>Оценка${select('rating',{positive:'5★ Положительный',neutral:'3–4★ Нейтральный',negative:'1–2★ Негативный'})}</label>
      <label>Тональность${select('tone',{friendly:'Дружелюбный',business:'Деловой',care:'С заботой и решением проблемы'})}</label>
      ${generate('Сгенерировать ответ')}
    </form>
    <section class="review-feed" hidden></section>
    <div class="ai-footer"><a class="link" href="#settings" data-ai-count></a>
      <span class="hint" data-engine></span></div>
    <p class="hint">Проверьте факты перед публикацией. Публикация возможна только после вашего подтверждения.</p>`
  function info(){
    if(!usage)return
    root.querySelector('[data-ai-count]').textContent='Текстов за месяц · '+usage.ai_count
    root.querySelector('[data-engine]').textContent=usage.openai_saved||usage.openai_server?'OpenAI · gpt-4o-mini':'Локальный режим'
  }
  info()
  for(const b of toggle.children)b.onclick=()=>{
    sim.hidden=b.dataset.view!=='sim'
    root.hidden=!sim.hidden
    for(const node of toggle.children)node.setAttribute('aria-pressed',node===b)
    box.scrollTop=0
    info()
  }
  const feed=root.querySelector('.review-feed')
  attachFeed(feed,p,ctx,select)
  const seo=root.querySelector('[data-kind=seo]')
  const rules=()=>root.querySelector('[data-rules]').textContent=
    'Заголовок до '+(seo.elements.market.value==='WB'?60:200)+' символов. Используем только подходящие запросы без повторов.'
  seo.elements.market.onchange=rules
  rules()
  for(const b of root.querySelectorAll('[data-tool]'))b.onclick=()=>{
    for(const node of root.querySelectorAll('[data-tool]'))node.setAttribute('aria-pressed',node===b)
    feed.hidden=b.dataset.tool!=='feed'
    for(const f of root.querySelectorAll('form'))f.hidden=f.dataset.kind!==b.dataset.tool
  }
  for(const form of root.querySelectorAll('form')){
    const out=form.querySelector('.ai-result')
    form.onsubmit=e=>{
      e.preventDefault()
      const fields=Object.fromEntries(new FormData(form))
      const kind=form.dataset.kind
      out.hidden=false
      out.textContent='Готовим текст…'
      action(async()=>{
        let r
        try{
          r=await api('/ai/'+p.id+'/'+kind,'POST',fields)
        }catch(error){
          out.textContent=error.message
          throw error
        }
        updateUsage({...usage,...{ai_count:r.ai_count,ai_month:r.ai_month}})
        if(!root.isConnected)return
        const local={openai:'OpenAI · gpt-4o-mini',local:'Локальный генератор',fallback:'OpenAI недоступен · текст создан локально'}
        const parts=kind==='seo'?[['Заголовок',r.title],['Преимущества',r.benefits.map(v=>'• '+v).join('\n')],['SEO-описание',r.description]]:[['Ответ бренда',r.reply]]
        out.innerHTML=`<div class="hint">${local[r.provider]}</div>${parts.map(([k])=>`<h4>${k}</h4><p></p>`).join('')}
          <button type="button" class="btn secondary">${kind==='seo'?'Скопировать в 1 клик':'Скопировать ответ'}</button>`
        out.querySelectorAll('p').forEach((el,i)=>el.textContent=parts[i][1])
        out.querySelector('button').onclick=()=>action(()=>copyText(parts.map(([,v])=>v).join('\n\n'),notify))
        if(!root.hidden&&!form.hidden) box.scrollTop+=out.getBoundingClientRect().top-box.getBoundingClientRect().top-105
      },e.submitter)
    }
  }
}

function attachFeed(root,p,{api,action,esc,notify},select){
  const find=s=>root.querySelector(s)
  root.innerHTML=`<h3>Свежие отзывы с маркетплейса</h3>
    <div class="feed-controls"><label>Площадка${select('source',{WB:'Wildberries',Ozon:'Ozon'},p.market)}</label>
      <label>Отзывы магазина${select('filter',{new:'Без ответа',all:'Все последние'},'new')}</label></div>
    <button class="btn primary" data-load>Загрузить отзывы по API</button>
    <button class="btn secondary" data-sample>Загрузить 5 тестовых отзывов</button>
    <p class="hint" role="status">До 20 последних отзывов по всему магазину. На Ozon в выборку без ответа входят необработанные отзывы.</p>
    <div data-cards></div>`
  const source=find('[name=source]'), filter=find('[name=filter]'), list=find('[data-cards]'), hint=find('[role=status]')
  const demo=()=>[
    [5,'Удобный товар, всё как в описании. Спасибо!'],
    [2,'Пришло в мятой упаковке, обнаружил царапину. Что делать?'],
    [4,'Качество хорошее, но доставка задержалась на два дня.'],
    [1,'Получила другой цвет, хочу оформить возврат.'],
    [3,'В целом нормально, но по фото ожидал другой размер.']
  ].map(([rating,text],i)=>({rating,text,name:p.name,sku:p.sku,external:'demo-'+(i+1),published:Math.floor(Date.now()/1000)-3600*(i+1)}))
  source.onchange=filter.onchange=()=>{list.replaceChildren();hint.textContent='Загрузите отзывы для выбранного фильтра.'}
  function card(row,market,canSend){
    const sample=!row.proof
    const node=document.createElement('article')
    node.className='review-item'
    const state=row.status==='pending'?'Проверьте публикацию на площадке. Повтор заблокирован.':row.status==='sent'?'Ответ уже есть':''
    node.innerHTML=`<div class="review-meta"><span aria-label="${row.rating} из 5">${'★'.repeat(row.rating)}${'☆'.repeat(5-row.rating)}</span>
       ${market} · ${new Date(row.published*1000).toLocaleDateString('ru-RU')}</div>
      <strong data-name></strong><small data-code></small>
      <p data-review></p>
      ${state?`<small>${state}</small>`:`<label>Тон ответа${select('tone',{care:'С заботой',friendly:'Дружелюбный',business:'Деловой'},'care')}</label>
      <button class="btn secondary" data-generate>Сгенерировать ответ ИИ</button>
      <div class="reply-draft" hidden><label>Ответ бренда<textarea rows="6" maxlength="5000"></textarea></label>
        <button class="btn secondary" data-copy>Скопировать ответ</button>
        ${sample?'':canSend?`<button class="btn primary" data-send>Отправить ответ на ${market}</button>`:'<a href="#settings" class="link">Добавить ключ для публикации</a>'}
      </div>`}<small role="status"></small>`
    node.querySelector('[data-name]').textContent=row.name
    node.querySelector('[data-code]').textContent=row.sku+' · ID '+row.external
    node.querySelector('[data-review]').textContent=row.text||'Покупатель оставил только оценку'
    list.append(node)
    if(state)return
    const get=s=>node.querySelector(s), generate=get('[data-generate]'), draft=get('.reply-draft'), area=get('textarea'), status=get('[role=status]')
    generate.onclick=()=>action(async()=>{
      status.textContent='Готовим ответ…'
      const tone=get('select').value
      try{
        const r=sample?await api('/ai/'+p.id+'/review','POST',{tone,review:row.text,rating:row.rating===5?'positive':row.rating<=2?'negative':'neutral'}):
          await api('/reviews/'+market+'/generate','POST',{proof:row.proof,tone})
        updateUsage({...usage,ai_count:r.ai_count,ai_month:r.ai_month})
        area.value=r.reply
        draft.hidden=false
        status.textContent='Проверьте ответ. Его можно отредактировать.'
      }catch(e){status.textContent=e.message;throw e}
    },generate)
    get('[data-copy]').onclick=()=>action(()=>copyText(area.value,notify))
    const send=get('[data-send]')
    if(send)send.onclick=()=>{
      const text=area.value.trim()
      if(text.length<2){status.textContent='Введите текст ответа.';return}
      if(!confirm(`Опубликовать ответ на ${market} для «${row.name}» (${row.sku})?\n\n${text}`))return
      action(async()=>{
        area.readOnly=true
        generate.disabled=true
        status.textContent='Проверяем отзыв и отправляем…'
        try{
          await api('/reviews/'+market+'/send','POST',{proof:row.proof,text,confirmed:true})
          send.hidden=generate.hidden=true
          status.textContent='Ответ отправлен на '+market
        }catch(e){
          status.textContent=e.message
          generate.disabled=area.readOnly=false
          throw e
        }
      },send)
    }
  }
  find('[data-sample]').onclick=()=>{
    list.replaceChildren()
    hint.textContent='Демо · генерация учитывается в тарифе. Публикация отключена.'
    demo().forEach(r=>card(r,p.market,false))
  }
  find('[data-load]').onclick=()=>action(async()=>{
    const buttons=[source,filter,find('[data-sample]')]
    buttons.forEach(el=>el.disabled=true)
    list.replaceChildren()
    hint.textContent='Загружаем отзывы магазина…'
    try{
      const data=await api('/reviews/'+source.value+'?unanswered='+(filter.value==='new'))
      hint.textContent=data.items.length?'Отзывы магазина · '+data.items.length+' · каждая генерация списывает 1 текст. '+(usage?.openai_saved||usage?.openai_server?'При генерации текст отзыва передаётся в OpenAI.':''):'Для этого фильтра отзывов нет.'
      data.items.forEach(row=>card(row,source.value,data.can_send))
    }catch(e){hint.textContent=e.message;throw e}
    finally{buttons.forEach(el=>el.disabled=false)}
  },find('[data-load]'))
}
