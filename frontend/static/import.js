const names = {name:'Название',cost:'Закупка, ₽',tax:'Налог, %',buyout:'Выкуп, %',price:'Цена до скидки, ₽',
  discount:'Скидка, %',promo:'План, %',commission:'Комиссия, %',logistics:'Логистика, ₽',returns:'Возврат, ₽'}
const slots = [
  ['goods','Весь ассортимент и себестоимость','Артикул, название, закупка, выкуп, налог и категория'],
  ['prices','Шаблон цен и акций','Артикул, цена, скидка продавца и плановая скидка'],
  ['fees','Тарифы логистики и комиссии','Артикул или категория, комиссия, логистика и возврат'],
  ['file','Таблица товаров','Артикулы, названия, расходы и цены в одном файле'],
]

export function importTools({dialog,modal,api,esc,icon,icons,refresh,getProducts}) {
  const find = sel => dialog.querySelector(sel)
  const all = sel => [...dialog.querySelectorAll(sel)]
  const open = (title,html,save)=>{
    const form = modal(title,html,save)
    dialog.classList.add('import-dialog')
    dialog.scrollTop = 0
    return form
  }
  dialog.addEventListener('close',()=>dialog.classList.remove('import-dialog'))

  function upload() {
    const chosen = new Map()
    let batch = true
    const form = open('Импорт товаров', `
      <div class="import-tabs" role="tablist" aria-label="Режим импорта">
        <button type="button" role="tab" data-tab="batch" aria-selected="true">${icon('layers')}Пакетный импорт из 3 выгрузок маркетплейса</button>
        <button type="button" role="tab" data-tab="single" aria-selected="false">${icon('file-spreadsheet')}Быстрый импорт 1 файлом</button>
      </div>
      <div class="market-picker">
        <b>Площадка</b>
        <div><label><input type="radio" name="market" value="WB" checked><span>Wildberries</span></label>
        <label><input type="radio" name="market" value="Ozon"><span>Ozon</span></label></div>
      </div>
      <p class="text-sm muted">Для прогноза склада добавьте в ассортимент колонки «Остаток, шт.» и при желании «Средние продажи в день, шт.».</p>
      <div class="drop-stack">${slots.map(([key,title,description],i)=>`
        <div class="drop-item" data-slot="${key}" ${i===3?'hidden':''}>
          <div class="relative"><label class="drop-zone">
            <input type="file" class="sr-only" accept=".xlsx,.csv" name="${key}" aria-label="${title}">
            <span class="step">${i===3?icon('file-up'):i+1}</span>
            <span class="drop-copy"><b>${title}</b><small>${description}</small><strong></strong></span>
            <span class="choose-file">${icon('upload')}Выбрать</span>
          </label>
          <button type="button" class="icon remove-file" hidden aria-label="Убрать файл">${icon('x')}</button></div>
          <div class="column-preview" aria-live="polite" hidden></div>
        </div>`).join('')}</div>
      <div id="quick-help" hidden class="text-sm muted">Если в файле есть столбец «Площадка», используем его. Для пустых значений берём выбранную площадку.
        <a class="link flex items-center gap-2 mt-2" href="./api/template.csv" download>${icon('download')}Скачать пример CSV</a></div>
      <div class="import-footer"><span class="muted text-sm">Перетащите файлы или нажмите на зону<br>Excel (.xlsx) и CSV · до 100 МБ на пакет</span>
      <button class="btn primary" type="submit">Импортировать ${icon('arrow-right')}</button></div>`, async data=>{
      const fields = batch ? slots.slice(0,3) : slots.slice(3)
      const payload = new FormData()
      payload.set('market',data.get('market'))
      for (const [key,label] of fields) {
        const entry = chosen.get(key)
        if (!entry) throw new Error('Добавьте файл «'+label+'»')
        if (entry.error) throw new Error(entry.error)
        if (!entry.select) throw new Error('Дождитесь проверки заголовков')
        if (entry.needsSku && !entry.select.value) {
          entry.select.focus()
          throw new Error('Выберите столбец с артикулом в файле «'+label+'»')
        }
        if (entry.select.value) payload.set(key+'_sku',entry.select.value)
        payload.set(key,entry.file)
      }
      const bytes=fields.reduce((sum,[key])=>sum+chosen.get(key).file.size,0)
      if(bytes>100*1024**2) throw new Error('Весь пакет должен быть не больше 100 МБ')
      const progress=document.createElement('div')
      progress.className='job-progress'
      progress.setAttribute('role','status')
      progress.innerHTML='<progress></progress><span>Читаем файлы, объединяем строки и сохраняем товары…</span>'
      form.querySelector('.import-footer').before(progress)
      const controls=[...form.querySelectorAll('button:not(:disabled),input:not(:disabled),select:not(:disabled)')]
      controls.forEach(el=>el.disabled=true)
      try{
        const result = await api('/products/import'+(batch?'/batch':''),'POST',payload)
        progress.lastChild.textContent='Обновляем показатели пульта…'
        await refresh(result)
        if (dialog.open && form.isConnected) summary(result)
      }finally{
        progress.remove()
        controls.forEach(el=>el.disabled=false)
      }
    })
    function checkProgress() {
      const current = batch ? slots.slice(0,3) : slots.slice(3)
      const pending = current.some(([key])=>chosen.get(key)?.pending)
      const submit = form.querySelector('[type=submit]')
      submit.disabled = pending
      submit.setAttribute('aria-busy',String(pending))
    }

    async function inspect(entry,key,preview) {
      const payload = new FormData()
      payload.set('file',entry.file)
      payload.set('kind',key==='file'?'single':key)
      try {
        const info = await api('/products/import/inspect','POST',payload)
        if (!form.isConnected || chosen.get(key)!==entry) return
        const caption = info.detected.map(i=>info.columns[i]).join(', ')
        const auto = info.needs_sku ? 'Выберите столбец с артикулом'
          : caption ? 'Авто · '+caption : 'По категории или предмету'
        const title = info.sheet ? esc(info.sheet)+' · ' : ''
        preview.innerHTML = `<span>${title}Шапка в строке ${info.header_row}</span>
          <label>Артикул<select name="${key}_sku" aria-label="Артикул · ${slots.find(s=>s[0]===key)[1]}">
            <option value="">${esc(auto)}</option>
            ${info.columns.map((col,i)=>`<option value="${i}">${i+1} · ${esc(col || 'Без названия')}</option>`).join('')}
          </select></label>`
        entry.select = preview.querySelector('select')
        entry.needsSku = info.needs_sku
        function mark(){
          preview.classList.toggle('needs-sku', entry.needsSku && !entry.select.value)
        }
        entry.select.onchange = ()=>{mark(); find('#error').textContent=''}
        mark()
      } catch (error) {
        if (chosen.get(key)!==entry) return
        entry.error = error.message
        preview.textContent = entry.error
        preview.classList.add('loss')
      } finally {
        entry.pending = false
        if (form.isConnected) checkProgress()
      }
    }

    for (const button of all('[data-tab]')) button.onclick = ()=>{
      batch = button.dataset.tab==='batch'
      for (const b of all('[data-tab]')) b.setAttribute('aria-selected',b===button)
      for (const el of all('[data-slot]')) el.hidden = (el.dataset.slot==='file')===batch
      find('#quick-help').hidden = batch
      checkProgress()
      find('#error').textContent = ''
    }
    for (const box of all('[data-slot]')) {
      const input = box.querySelector('input'), remove = box.querySelector('button')
      const setFile = file=>{
        find('#error').textContent = ''
        if (file && (!/\.(csv|xlsx)$/i.test(file.name) || !file.size || file.size>100*1024**2)) {
          find('#error').textContent = 'Нужен непустой CSV или XLSX размером до 100 МБ'
          file = null
        }
        const preview = box.querySelector('.column-preview')
        preview.hidden = !file
        preview.className = 'column-preview'
        preview.textContent = file ? 'Ищем заголовки…' : ''
        chosen.delete(input.name)
        if (file) {
          const entry = {file,pending:true}
          chosen.set(input.name,entry)
          inspect(entry,input.name,preview)
        }
        checkProgress()
        box.classList.toggle('ready',!!file)
        box.querySelector('strong').textContent = file ? file.name+' · '+Math.ceil(file.size/1024)+' КБ' : ''
        remove.hidden = !file
        if (!file) input.value = ''
      }
      input.onchange = ()=>setFile(input.files[0])
      remove.onclick = ()=>setFile(null)
      box.ondragover = e=>{e.preventDefault(); box.classList.add('dragging')}
      box.ondragleave = e=>{if (!box.contains(e.relatedTarget)) box.classList.remove('dragging')}
      box.ondrop = e=>{
        e.preventDefault()
        box.classList.remove('dragging')
        if (e.dataTransfer.files.length!==1) {
          find('#error').textContent = 'Перетащите по одному файлу в каждую зону'
          return
        }
        setFile(e.dataTransfer.files[0])
      }
    }
  }

  function summary(result=null,subset=null) {
    const rows = result ? result.incomplete.map(x=>({...x,details:{missing:x.missing}})) :
      (subset||getProducts()).filter(p=>p.details?.missing.length)
    const stats = result ? `<div class="import-stats">${[['Добавлено',result.added],['Обновлено',result.updated],
      ['Дублей убрано',result.duplicates],['По категории',result.category_matches]].map(([k,v])=>`<div><b>${v}</b>${k}</div>`).join('')}</div>
      ${result.campaign_size?`<p class="muted text-sm">В акции · ${result.campaign_size}. Ниже показаны пропуски только по позициям акции. Итоговые показатели доступны в каталоге.</p>`:''}
      ${result.skipped?`<div class="skip-notice" role="status"><b>Пропущено пустых или служебных строк · ${result.skipped}</b>
        ${result.warnings.map(w=>`<p>${esc(w.file)} · ${w.skipped} пропущено · № ${w.lines.join(', ')}${w.skipped>w.lines.length?'…':''}</p>`).join('')}
      </div>`:''}
      ${result.unmatched.length?`<details><summary>Без пары в ассортименте · ${result.unmatched.length}</summary>
        <p>Эти артикулы из цен или тарифов не загружены. Проверьте первый файл.</p><p class="break-words">${esc(result.unmatched.join(', '))}</p></details>`:''}` : ''
    const form = open(result?'Итоги импорта':'Дозаполнение товаров',`${stats}
      ${rows.length?`<div><h3 class="font-bold">Не хватает данных · ${rows.length}</h3>
        <p class="muted text-sm mt-1">Заполните пустые поля. Если скидки или возврата нет, укажите 0. Можно сохранить часть значений и вернуться из каталога.</p></div>
        <div id="fill-grid"></div><div class="flex justify-between items-center" id="fill-pages"></div>`:
        `<p class="gain flex gap-2 items-center">${icon('circle-check')}Все загруженные позиции заполнены</p>`}
      <div class="flex flex-wrap justify-end gap-3"><button type="button" id="finish" class="btn secondary">В каталог</button>
        ${rows.length?'<button class="btn primary">Сохранить значения</button>':''}</div>`, async()=>{
      const changes = {}
      for (const [id,fields] of Object.entries(draft)) {
        const filled = Object.entries(fields).filter(([,v])=>v.trim())
        if (filled.length) changes[id] = Object.fromEntries(filled)
      }
      if (!Object.keys(changes).length) throw new Error('Заполните хотя бы одну ячейку')
      await api('/products/import/complete','PATCH',changes)
      await refresh()
      if(result){
        for(const row of result.incomplete) if(changes[row.id]) row.missing=row.missing.filter(k=>!(k in changes[row.id]))
        result.incomplete=result.incomplete.filter(row=>row.missing.length)
      }
      if (form.isConnected && dialog.open) summary(result,subset?getProducts():null)
    })
    const draft = {}
    find('#finish').onclick = ()=>dialog.close()
    if (!rows.length) return
    const perPage=30
    function page(n) {
      const slice = rows.slice(n*perPage,(n+1)*perPage)
      find('#fill-grid').innerHTML = slice.map(p=>`<div class="fill-row">
        <div><b>${esc(p.sku)}</b> · ${p.market}<small>${esc(p.name)}</small></div>
        <div class="fill-fields">${p.details.missing.map(k=>`<label>${names[k]}
          <input data-pid="${p.id}" data-key="${k}" inputmode="${k==='name'?'text':'decimal'}" maxlength="${k==='name'?200:30}"
           value="${esc(draft[p.id]?.[k])}" placeholder="${k==='name'?'Название':'—'}"></label>`).join('')}</div></div>`).join('')
      const pages = Math.ceil(rows.length/perPage)
      find('#fill-pages').hidden = pages<2
      find('#fill-pages').innerHTML = `<button type="button" id="prev" class="link" ${n?'':'disabled'}>Назад</button>
        <span>${n+1} / ${pages}</span><button type="button" class="link" id="next" ${n+1===pages?'disabled':''}>Далее</button>`
      find('#prev').onclick = ()=>page(n-1)
      find('#next').onclick = ()=>page(n+1)
      find('#fill-grid').scrollTop = 0
    }
    find('#fill-grid').oninput = e=>{
      const {pid,key} = e.target.dataset
      ;(draft[pid] ??= {})[key] = e.target.value
    }
    page(0)
  }
  return {upload,summary}
}
