// Standalone login keeps the HttpOnly cookie. The embedded dashboard can
// authenticate even if the browser blocks third-party cookies or storage.
const key='sellerguard.access_token'
const embedded=window.self!==window.top || location.pathname.startsWith('/seller/')
let transient=null

export function read(storage,name) {
  try {return window[storage].getItem(name)} catch {return null}
}

export function write(storage,name,value) {
  try {
    if(value==null)window[storage].removeItem(name)
    else window[storage].setItem(name,value)
    return true
  } catch {return false}
}

export function remember(token) {
  transient=write('localStorage',key,token)?null:token
}

export function sessionFetch(path,options={}) {
  const url=new URL(path,location.href)
  if(url.origin!==location.origin || !url.pathname.startsWith(new URL('./api/',location.href).pathname)){
    throw new Error('Недопустимый адрес API')
  }
  const headers=new Headers(options.headers)
  const login=/\/auth\/(register|login)$/.test(url.pathname)
  if(embedded && login)headers.set('X-SellerGuard-Auth','bearer')
  const token=transient||read('localStorage',key)
  if(token && !login)headers.set('Authorization','Bearer '+token)
  return fetch(url,{...options,headers,credentials:'same-origin',mode:'same-origin',redirect:'error'})
}

export async function downloadTemplate(link){
  const res=await sessionFetch(link.href)
  if(!res.ok) throw new Error('Не удалось скачать шаблон. Проверьте авторизацию.')
  const a=document.createElement('a')
  a.href=URL.createObjectURL(await res.blob())
  a.download=res.headers.get('content-disposition')?.match(/filename="?([\w.-]+)/i)?.[1]||'template.csv'
  a.click()
  setTimeout(()=>URL.revokeObjectURL(a.href),60000)
}
