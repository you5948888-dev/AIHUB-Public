import http from '../api/http'
import { ElMessage, ElMessageBox } from 'element-plus'

/**
 * 文件类页面的通用动作（上传 / 下载）。
 * 上传接口实测：POST /api/analysis/files/upload（multipart，字段名 files + task_name）。
 * 下载接口实测：GET /api/analysis/files/{id}/download（FileResponse，带 Authorization 头取回后落盘）。
 */

/** 弹出系统选文件框，返回选中的 File[]；用户取消则返回空数组 */
export function pickFiles({ accept = '', multiple = true } = {}) {
  return new Promise((resolve) => {
    const el = document.createElement('input')
    el.type = 'file'
    el.accept = accept
    el.multiple = multiple
    el.onchange = () => resolve([...el.files])
    // 取消选择时 change 不触发；窗口重新聚焦后兜底收敛，避免 Promise 悬空
    window.addEventListener(
      'focus',
      () => setTimeout(() => resolve([]), 500),
      { once: true },
    )
    el.click()
  })
}

/**
 * 上传若干文件。
 * 后端 upload 接口的可选 Form 字段（实测）：task_name / business_id / tag_ids(JSON 数组)。
 */
export async function uploadFiles(files, { taskName, businessId, tagIds } = {}) {
  const fd = new FormData()
  for (const f of files) fd.append('files', f)
  if (taskName) fd.append('task_name', taskName)
  if (businessId) fd.append('business_id', String(businessId))
  if (tagIds?.length) fd.append('tag_ids', JSON.stringify(tagIds))
  const res = await http.post('/analysis/files/upload', fd, { timeout: 120000 })
  return res?.data?.data
}

/** 按 id 下载原件：二进制拿回来后用 <a download> 落盘，文件名沿用列表里的原文件名 */
export async function downloadFile(id, fileName = 'download') {
  const res = await http.get(`/analysis/files/${id}/download`, {
    responseType: 'blob',
    timeout: 120000,
  })
  const url = URL.createObjectURL(res.data)
  const a = document.createElement('a')
  a.href = url
  a.download = fileName || 'download'
  a.click()
  URL.revokeObjectURL(url)
}

/** 删除一份分析文件（先二次确认；用户取消返回 false，不当成错误） */
export async function deleteFile(id, fileName = '') {
  try {
    await ElMessageBox.confirm(
      `确认删除「${fileName || id}」？删除后不可恢复。`,
      '提示',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return false
  }
  await http.delete(`/analysis/files/${id}`)
  ElMessage.success('已删除')
  return true
}

/** 批量下载（勾选的多行）：逐个取回原件落盘 */
export async function downloadMany(rows) {
  if (!rows?.length) {
    ElMessage.warning('请先勾选文件')
    return false
  }
  for (const r of rows) await downloadFile(r.id, r.file_name)
  ElMessage.success(`已下载 ${rows.length} 个文件`)
  return false
}

/** 批量删除（勾选的多行）：二次确认后逐个删，删完刷新列表 */
export async function deleteMany(rows) {
  if (!rows?.length) {
    ElMessage.warning('请先勾选文件')
    return false
  }
  try {
    await ElMessageBox.confirm(
      `确认删除选中的 ${rows.length} 个文件？删除后不可恢复。`,
      '提示',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return false
  }
  for (const r of rows) await http.delete(`/analysis/files/${r.id}`)
  ElMessage.success(`已删除 ${rows.length} 个文件`)
  return true
}

/** 上传动作的完整流程：选文件 → 上传 → 报结果；返回 true 表示有文件上传成功 */
export async function uploadFromPicker({ taskName } = {}) {
  const files = await pickFiles()
  if (!files.length) return false
  const d = await uploadFiles(files, { taskName })
  const n = Array.isArray(d) ? d.length : d?.count ?? files.length
  ElMessage.success(`已上传 ${n} 个文件`)
  return true
}
