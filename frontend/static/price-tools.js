export function priceTools({$,store,api,action,notify,desk,state,reload,dirty,wait}){
  function run(undo){
    if(dirty.size||$('#simulation')?.dataset.dirty)return notify('Сохраните изменения или сбросьте их перед подбором')
    const message=undo?'Отменить последний подбор цен в магазине «'+store.name+'»?':
      `Пересчитать все невыгодные товары магазина «${store.name}»?\n\nРежим: ${desk.strict?'строгий, просадка до '+desk.limit+'%':'мягкий'}. Учитывается целевая маржа каждого товара. Поиск, фильтры и галочки не ограничивают подбор.\n\nИзменятся только цены акции в SellerGuard. Цены выше плана WB будут исключены из загрузки. Можно отменить последний подбор.`
    if(!confirm(message))return
    const btn=$('#safe-price')
    const cancel=$('#undo-prices')
    btn.disabled=cancel.disabled=true
    const out=$('#safe-result')
    out.hidden=false
    out.textContent=undo?'Возвращаем цены…':'Подбираем безопасные цены по всему магазину…'
    action(async()=>{
      try{
        await wait()
        const res=await api('/desk/safe-prices'+(undo?'/'+desk.undo+'/undo':''),'POST')
        let text=undo?'Возвращены предыдущие цены · '+res.updated:'Обновлено товаров · '+res.updated+'. '
        if(!undo){
          if(res.skipped)text+='Недостижимая маржа · '+res.skipped+'. '
          else if(res.updated)text+='Все невыгодные позиции с полными данными выведены в целевую маржу. '
          else text+='Товаров для пересчёта нет. '
          if(res.outside)text+='Выше плана WB · '+res.outside+'. Эти позиции исключены из загрузки. '
          if(res.updated)text+='Можно скачать Excel и проверить лист «Решения».'
        }
        state.checked.clear()
        if(state.filter==='bad'){state.filter='total';state.page=1}
        await reload(undo?'Подбор отменён':text)
        const result=$('#safe-result')
        if(result){result.hidden=false;result.textContent=text}
      }catch(error){
        out.textContent=error.message
        throw error
      }finally{
        btn.disabled=cancel.disabled=false
        if(out.isConnected)out.hidden=!out.textContent
      }
    })
  }
  $('#safe-price').onclick=()=>run(false)
  $('#undo-prices').onclick=()=>run(true)
}
