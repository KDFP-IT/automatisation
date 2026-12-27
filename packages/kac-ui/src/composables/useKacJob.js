import { ref } from 'vue'

const api = '/kac/api'
const pause = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds))

const chunkBytes = 512 * 1024

async function request(url, options) {
  const response = await fetch(url, options)
  const data = await response.json().catch(() => ({}))
  if (!response.ok) {
    const error = new Error(data.error ?? (response.status === 413
      ? 'Прокси отклонил часть загрузки.'
      : 'Портал не ответил. Попробуйте ещё раз.'))
    error.status = response.status
    throw error
  }
  return data
}

async function postPart(url, body) {
  // A lost acknowledgment must not append the same data or start a second job.
  for (let attempt = 0; ; attempt++) {
    try {
      return await request(url, { method: 'POST', body })
    } catch (error) {
      if (attempt >= 2 || (error.status && error.status < 500)) throw error
      await pause(500 * (attempt + 1))
    }
  }
}

async function upload({ docx, xlsx, offers = [], original = false, action = 'assemble', pages = '', insertion = 'auto', book, replacement, revision, sections, edits }, onProgress, onWarnings) {
  const files = offers.map(({ file, path }) => ({ file, path, kind: 'offer' }))
  if (xlsx) files.unshift({ file: xlsx, path: xlsx.name, kind: 'xlsx' })
  if (docx) files.unshift({ file: docx, path: docx.name, kind: 'docx' })
  if (book) files.push({ file: book, kind: 'book', path: book.name })
  if (replacement) files.push({ file: replacement, kind: 'replacement', path: replacement.name })
  for (const { file } of edits || []) {
    if (file) files.push({ file, kind: 'replacement', path: file.name })
  }
  const total = files.reduce((sum, entry) => sum + entry.file.size, 0)
  const { id } = await request(`${api}/uploads`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ files: files.length, original, action, pages, insertion, revision, sections, edits: edits?.map(({ action, pages, insertion }) => ({ action, pages, insertion })), workbook: Boolean(xlsx) })
  })
  const base = `${api}/uploads/${id}`
  let sent = 0
  for (const [index, { file, path, kind }] of files.entries()) {
    let offset = 0
    do {
      const chunk = file.slice(offset, offset + chunkBytes)
      const body = new FormData()
      body.append('kind', kind)
      body.append('index', String(index))
      body.append('offset', String(offset))
      body.append('total', String(file.size))
      body.append('chunk', chunk, path)
      const part = await postPart(`${base}/chunk`, body)
      if (part.warnings?.length) onWarnings(part.warnings)
      offset += chunk.size
      sent += chunk.size
      onProgress(total ? sent / total : 1)
    } while (offset < file.size)
  }
  return postPart(`${base}/finish`)
}

export function loadHealth() {
  return request(api + '/health')
}

export function useKacJob() {
  const busy = ref(false)
  const progress = ref(0)
  const stage = ref('')
  const job = ref(null)
  const earlyWarnings = ref([])

  async function run(options) {
    busy.value = true
    progress.value = 0
    stage.value = 'upload'
    job.value = null
    earlyWarnings.value = []
    try {
      const { id } = await upload(options, fraction => {
        progress.value = Math.round(fraction * 15)
      }, warnings => { earlyWarnings.value = warnings })
      stage.value = 'queued'
      progress.value = Math.max(progress.value, 15)
      let current = { status: 'queued', progress: 0.15 }
      do {
        await pause(1200)
        current = await request(`${api}/jobs/${id}`)
        if (current.status === 'error') throw new Error(current.error)
        if (current.warnings?.length) earlyWarnings.value = current.warnings
        job.value = current
        stage.value = current.stage ?? (current.status === 'queued' ? 'queued' : 'rendering')
        progress.value = Math.max(progress.value, Math.min(99, Math.round((current.progress ?? 0.15) * 100)))
      } while (current.status !== 'done')
      progress.value = 100
      stage.value = 'done'
      return { ...current, id }
    } finally {
      busy.value = false
    }
  }

  return { busy, progress, stage, job, run, earlyWarnings }
}
