import {rub} from './calculator.js'
import {help} from './tips.js?v=stock1'

const labels = {low:'Дефицит', normal:'Норма', excess:'Затоваривание', unknown:'Нет данных'}
const spans = {low:'< 5 дней', normal:'5–60 дней', excess:'> 60 дней или нет продаж'}
const n = v => Number(v).toLocaleString('ru-RU',{maximumFractionDigits:4})
const coverage = s => {
  if(s?.quantity==null) return 'Нет остатка в данных'
  if(s.daily==null) return 'Нет данных о продажах'
  if(+s.daily===0) return 'Нет продаж'
  if(+s.days>0 && +s.days<0.1) return 'менее 0,1 дн.'
  if(s.level==='low' && +s.days>=4.95) return 'менее 5 дн.'
  if(s.level==='excess' && +s.days<=60.05) return 'более 60 дн.'
  return n(Math.round(+s.days*10)/10)+' дн.'
}

export function stockBadge(s, full=false) {
  const level=s?.level||'unknown'
  const qty=s?.quantity==null?'':n(s.quantity)+' шт.'
  const body=qty ? qty+' · '+(full&&s.days!=null?'хватит на ':'')+coverage(s) : 'нет данных'
  return `<span class="stock-badge sg-${level}" aria-label="${labels[level]} · Остаток ${body}">${full?'Остаток · ':qty?'':'Склад · '}${body}</span>`
}

export function lights(el, totals, current, select) {
  const btn = k => `<button type="button" class="sg-${k}" data-level="${k}" aria-pressed="${current===k}">
    <span>${labels[k]}${spans[k]?`<small>${spans[k]}</small>`:''}</span><b>${n(totals[k])}</b></button>`
  const hints=[]
  if(totals.low && (!current||current==='low')) hints.push(
    `<span class="sg-low">Срочно пополните склад. За 7 дней без товара под риском <b>${totals.unpriced===totals.low?'нет оценки':rub(totals.lost)}</b>${totals.unpriced?' · без цены '+totals.unpriced+' поз.':''}</span>`)
  if(totals.excess && (!current||current==='excess')) hints.push(
    `<span class="sg-excess">В закупке заморожено <b>${totals.uncosted===totals.excess?'нет оценки':rub(totals.frozen)}</b>${totals.uncosted?' · без закупки '+totals.uncosted+' поз.':''}. Включите мягкий режим и проверьте участие в акции.</span>`)
  if(current==='unknown'||(!current && totals.unknown && !hints.length)) hints.push(
    'Загрузите остатки и отчёт продаж или укажите значения вручную в панели товара.')
  el.innerHTML=`<div class="stock-strip"><strong>Светофор склада ${help('stockDays')}</strong>
    ${['low','normal','excess'].map(btn).join('')}${totals.unknown||current==='unknown'?btn('unknown'):''}
    ${current?'<button class="link" data-level="">Сбросить</button>':''}</div>
    ${hints.length?`<div class="stock-hints">${hints.join('')}</div>`:''}`
  for(const b of el.querySelectorAll('button[data-level]')){
    b.onclick=()=>select(b.dataset.level===current?'':b.dataset.level)
  }
}

export function stockPanel(s) {
  const source=s?.period ? `За ${s.period.days} дн. по ${s.period.end.split('-').reverse().join('.')}` :
    s?.manual!=null?'Задано вручную':'Нет свежих продаж'
  const risk=s?.lost!=null?`За неделю без товара под риском ${rub(s.lost)}.`:'Для оценки риска нужны цена и продажи.'
  return `<details class="stock-panel"><summary>${stockBadge(s,true)}<span>Настроить</span></summary>
    <div class="stock-info">${source}${s?.daily!=null?' · '+n(s.daily)+' шт./день':''}. ${risk}
    ${s?.frozen!=null?'В закупке заморожено '+rub(s.frozen)+'.':''}</div>
    <form class="stock-form">
      <label>Остаток, шт. ${help('stockQty')}<input type="number" min="0" max="999999999" step="1" name="quantity"
        value="${s?.override??''}" placeholder="${s?.quantity!=null && s?.override==null?'API · '+s.quantity:'Из API'}"></label>
      <label>Средние продажи в день, шт. ${help('stockDaily')}<input type="number" min="0" max="999999999" step="0.0001" name="daily"
        value="${s?.manual??''}" placeholder="Из отчёта"></label>
      <small>Пустые поля возвращают расчёт по API и отчётам. Ноль означает фактическое отсутствие остатка или продаж.</small>
      <button class="btn secondary" type="submit">Сохранить склад</button>
    </form></details>`
}

export function bindStock(box, row, {api,action,notify,switching,refresh}) {
  const form=box.querySelector('.stock-form')
  form.onsubmit=e=>{
    e.preventDefault()
    if(!switching())return
    const changes={}
    for(const input of form.querySelectorAll('input')){
      if(input.value!==input.defaultValue) changes[input.name]=input.value===''?null:Number(input.value)
    }
    if(!Object.keys(changes).length)return notify('Значения не изменились')
    action(async()=>{
      await api('/desk/'+row.id+'/stock','PATCH',changes)
      if(!form.isConnected)return
      notify('Остатки и прогноз обновлены')
      refresh()
    },e.submitter)
  }
}
