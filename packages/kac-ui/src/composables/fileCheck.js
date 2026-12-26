// Read only the signature of each file, before sending anything to the portal.
export async function checkInput(file, path = file.name) {
  if (!file.size) return '«' + path + '» — пустой файл. Выберите сохранённую копию с содержимым.'
  try {
    const bytes = new Uint8Array(await file.slice(0, 1024).arrayBuffer())
    const header = String.fromCharCode(...bytes)
    if (/\.pdf$/i.test(file.name)) {
      if (!header.includes('%PDF-')) return '«' + path + '» — не найден заголовок PDF. Откройте оригинал и сохраните его в PDF.'
    } else if (!header.startsWith('PK\x03\x04')) {
      const kind = /\.xlsx$/i.test(file.name) ? 'XLSX' : 'DOCX'
      return '«' + path + '» — не удалось распознать ' + kind + '. Проверьте формат и сохраните копию без пароля.'
    }
  } catch {
    return '«' + path + '» — файл недоступен. Проверьте доступ к папке и выберите файл заново.'
  }
  return ''
}
