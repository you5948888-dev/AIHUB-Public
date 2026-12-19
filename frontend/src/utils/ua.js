/**
 * 从 User-Agent 里认出「浏览器 / 操作系统」。
 * 后端审计日志早就存了 user_agent（app/api/auth_api.py 登录时就传），
 * 参考站「登录日志」表也有这两列 —— 之前前端没解析，所以一直显示「—」。
 * 只做展示用的粗分类，认不出来就原样回退，不猜。
 */
const BROWSERS = [
  [/Edg\//i, 'Edge'],
  [/OPR\/|Opera/i, 'Opera'],
  [/Firefox\//i, 'Firefox'],
  [/Chrome\//i, 'Chrome'],
  [/Safari\//i, 'Safari'],
  [/MSIE |Trident\//i, 'IE'],
  [/Python-urllib/i, 'Python 脚本'],
  [/curl\//i, 'curl'],
  [/PostmanRuntime/i, 'Postman'],
]

const SYSTEMS = [
  [/Windows NT 10\.0/i, 'Windows 10/11'],
  [/Windows NT 6\.3/i, 'Windows 8.1'],
  [/Windows NT 6\.1/i, 'Windows 7'],
  [/Windows/i, 'Windows'],
  [/iPhone|iPad|iPod/i, 'iOS'],
  [/Android/i, 'Android'],
  [/Mac OS X/i, 'macOS'],
  [/Linux/i, 'Linux'],
]

export function browserOf(ua) {
  const s = String(ua || '')
  if (!s) return ''
  const hit = BROWSERS.find(([re]) => re.test(s))
  return hit ? hit[1] : '—'
}

export function osOf(ua) {
  const s = String(ua || '')
  if (!s) return ''
  const hit = SYSTEMS.find(([re]) => re.test(s))
  return hit ? hit[1] : '—'
}
