<script setup>
import { computed, nextTick, onMounted, ref, watch } from 'vue'
// useToast, UApp, UIcon и остальные Nuxt-компоненты резолвит хост через auto-import.
import { analyse, collectDrop, emptyAnalysis, filesFromInput } from './composables/useOffers'
import { checkInput } from './composables/fileCheck'
import { loadHealth, useKacJob } from './composables/useKacJob'

const foldersInput = ref()
const docxInput = ref()

const docxFile = ref()
const xlsxFile = ref()
const original = ref(false)
const editing = ref(false)
const book = ref()
const catalog = ref()
const customNumbering = ref(false)
const firstSheet = ref(3)
const firstNumber = ref(2)
const inspecting = ref(false)
let editId = 0
const newEdit = () => ({ id: ++editId, summary: false, original: false, action: 'replace', insertion: 'new', range: '', offer: '', file: undefined })
const edits = ref([newEdit()])
const plan = computed(() => edits.value.map(row => ({
  action: row.action, insertion: row.insertion, summary: row.summary, original: row.original,
  pages: row.range.trim().replace(/\s*[-–—]\s*/g, '-'),
  file: row.action === 'delete' ? undefined : row.file
})))
const sheetFile = computed(() => editing.value ? edits.value.find(row => row.summary)?.file : xlsxFile.value)
const caption = ref('')
const manualCaption = ref(false)
const captionHint = ref('')
watch(sheetFile, async (file, previous, onCleanup) => {
  caption.value = ''
  manualCaption.value = false
  captionHint.value = ''
  if (!file) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  const body = new FormData()
  body.append('file', file)
  captionHint.value = 'Читаю нижний колонтитул Excel…'
  try {
    const response = await fetch('/kac/api/sheet-caption', { method: 'POST', body, signal: controller.signal })
    const data = await response.json()
    if (!response.ok || !data.title) throw new Error()
    if (controller.signal.aborted) return
    if (!manualCaption.value) caption.value = data.title
    captionHint.value = data.fallback ? 'В Excel нет названия. Подставлена стандартная подпись.' : 'Из нижнего колонтитула Excel'
  } catch {
    if (!controller.signal.aborted) captionHint.value = 'Предпросмотр недоступен. Название будет проверено при сборке.'
  }
})
const operations = [
  { id: 'replace', label: 'Заменить', icon: 'i-lucide-replace' },
  { id: 'insert', label: 'Добавить', icon: 'i-lucide-file-plus-2' },
  { id: 'delete', label: 'Удалить', icon: 'i-lucide-trash-2' },
  { id: 'summary', label: 'Сводная таблица Excel', icon: 'i-lucide-file-spreadsheet' }
]
async function inspectBook() {
  error.value = ''
  inspecting.value = true
  const selected = book.value
  try {
    const data = await run({ action: 'inspect', book: selected })
    if (selected === book.value) catalog.value = data
  } catch (problem) {
    error.value = problem.message
  } finally {
    inspecting.value = false
  }
}

function chooseOffer(row, value) {
  row.offer = value
  const item = catalog.value?.offers[value]
  row.range = !item ? '' : row.action === 'insert' || item.first === item.last
    ? String(item.last) : item.first + '-' + item.last
  error.value = ''
}

const sheets = computed(() => catalog.value?.summaryPages || [])
const sheetRange = computed(() => {
  const values = sheets.value
  if (!values.length || values.at(-1) - values[0] + 1 !== values.length) return ''
  return values.length === 1 ? String(values[0]) : values[0] + '-' + values.at(-1)
})

function sheetAction(row, action) {
  row.action = action
  row.range = action === 'replace' ? sheetRange.value : String(catalog.value.summaryAfter || '')
  error.value = ''
}

function changeAction(row, action) {
  if (row.summary !== (action === 'summary')) {
    row.file = undefined
    row.range = row.offer = ''
    row.summary = action === 'summary'
  }
  if (row.summary) return sheetAction(row, sheets.value.length ? 'replace' : 'insert')
  row.action = action
  if (row.offer !== '') chooseOffer(row, row.offer)
  if (action === 'delete') row.file = undefined
  error.value = ''
}

const summary = computed(() => {
  const data = result.value
  if (!data) return ''
  return editing.value
    ? `Страниц в результате: ${data.pages} · удалено: ${data.removed} · вставлено: ${data.added}`
    : `Разделов: ${data.sections} · страниц КП: ${data.pages}`
})

function selectMode(value) {
  editing.value = value
  error.value = ''
}

function choosePdf(file, row) {
  const isBook = !row
  if (!file || inspecting.value) return
  if (isBook) {
    catalog.value = undefined
    edits.value = [newEdit()]
  }
  if (!(isBook ? /\.(pdf|docx)$/i : row.summary ? /\.xlsx$/i : /\.pdf$/i).test(file.name) || !file.size) {
    if (isBook) book.value = undefined
    else row.file = undefined
    error.value = isBook ? 'Выберите заполненный DOCX или PDF.' : row.summary ? 'Выберите непустую таблицу XLSX.' : 'Выберите непустой файл PDF.'
    return
  }
  error.value = ''
  if (isBook) book.value = file
  else row.file = file
  if (isBook) inspectBook()
}

function clearEdit() {
  customNumbering.value = false
  catalog.value = book.value = undefined
  edits.value = [newEdit()]
  error.value = ''
}
const xlsxInput = ref()
const xlsxDragActive = ref(false)
const analysis = ref(emptyAnalysis())
const configuredTemplate = ref()
const available = ref(true)
const dragActive = ref(false)
const docxDragActive = ref(false)
const structureOpen = ref(false)
const compositionOpen = ref(false)
const excludeUnnumbered = ref(false)
const error = ref('')
const alertBox = ref()
watch(error, async value => {
  if (!value) return
  await nextTick()
  alertBox.value?.$el?.scrollIntoView?.({ block: 'center' })
})
const phase = ref('form')
const result = ref()

const toast = useToast()
const { active, stopping, stop, pending, progress, stage, job, run, earlyWarnings } = useKacJob()
const fileErrors = ref([])
const checking = ref(false)
const inputs = computed(() => {
  if (editing.value) return plan.value.filter(edit => edit.file)
  return [
    ...[docxFile.value, xlsxFile.value].filter(Boolean).map(file => ({ file })),
    ...analysis.value.sections.flatMap(section => section.files)
  ]
})
watch(inputs, async (files, previous, onCleanup) => {
  let cancelled = false
  onCleanup(() => { cancelled = true })
  checking.value = true
  fileErrors.value = []
  const errors = []
  for (let i = 0; i < files.length; i += 12) {
    const batch = await Promise.all(files.slice(i, i + 12).map(({ file, path }) => checkInput(file, path)))
    if (cancelled) return
    errors.push(...batch.filter(Boolean))
    fileErrors.value = errors.slice(0, 10)
  }
  if (errors.length > 10) fileErrors.value.push('Ещё файлов с ошибками: ' + (errors.length - 10))
  checking.value = false
}, { flush: 'sync' })

const started = ref(0)
const now = ref(Date.now())
watch(phase, (value, _, cleanup) => {
  if (value !== 'progress') return
  now.value = Date.now()
  const timer = setInterval(() => { now.value = Date.now() }, 1000)
  cleanup(() => clearInterval(timer))
})
const elapsed = computed(() => {
  const secs = Math.max(0, Math.floor((now.value - started.value) / 1000))
  return Math.floor(secs / 60) + ' мин ' + String(secs % 60).padStart(2, '0') + ' с'
})
const steps = computed(() => editing.value
  ? ['Загрузка', 'Изменения', 'Сборка PDF', 'Проверка']
  : ['Загрузка', 'Проверка', 'Подготовка', 'Сборка книги', 'Содержание', 'Контроль'])
const step = computed(() => {
  const stages = editing.value ? { editing: 1, writing: 2, checking: 3 }
    : { preparing: 1, preflight: 1, spreadsheet: 2, rendering: 2, writing: 3, exporting: 4, checking: 5 }
  return stages[stage.value] ?? 0
})

const sourceDocx = computed(() => docxFile.value)
const hasSelection = computed(() => Boolean(analysis.value.totals.pdfs))
const problems = computed(validate)
const canSubmit = computed(() => problems.value.length === 0)
const ignoredTotal = computed(() => (
  analysis.value.ignored.reduce((sum, group) => sum + group.count, 0)
  + analysis.value.letters.length
))

const stageLabel = computed(() => {
  if (stopping.value) return 'Останавливаю обработку…'
  if (stage.value === 'writing') return editing.value ? 'Обновляю страницы и нумерацию' : 'Размещаю листы в книге'
  if (stage.value === 'checking') return 'Проверяю страницы и закладки'
  if (stage.value === 'preparing' || stage.value === 'preflight') return 'Проверяю Word, Excel и все PDF перед сборкой'
  if (stage.value === 'spreadsheet') return 'Проверяю печать сводной таблицы'
  if (stage.value === 'upload') return 'Загружаю файлы'
  if (stage.value === 'queued') return 'Задача в очереди'
  if (stage.value === 'editing' && plan.value.some(row => row.summary)) return 'Вставляю сводную таблицу и обновляю нумерацию'
  if (stage.value === 'editing') return 'Сверяю КП и обновляю страницы PDF'
  if (stage.value === 'exporting') return 'Собираю PDF и оглавление'
  if (stage.value === 'rendering') {
    return job.value?.section ? 'Готовлю КП · раздел ' + job.value.section : 'Подготавливаю предложения'
  }
  return 'Собираю комплект'
})

const treeItems = computed(() => analysis.value.sections.map(node => ({
  key: `section-${node.number}`,
  label: node.folder,
  icon: 'i-lucide-folder',
  defaultExpanded: false,
  children: node.files.map(file => ({
    key: `${node.number}:${file.path}`,
    label: `${file.name} · ${formatSize(file.size)}`,
    icon: 'i-lucide-file-text'
  }))
})))

function formatSize(bytes) {
  if (!bytes) return ''
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} МБ`
  return `${Math.max(1, Math.ceil(bytes / 1024))} КБ`
}

function onFolders(event) {
  apply(filesFromInput(event.target))
}

function onDocx(event) {
  const file = event.target.files?.[0]
  if (file) {
    error.value = ''
    docxFile.value = file
  }
  event.target.value = ''
}

function selectXlsx(files) {
  const file = files?.[0]
  if (!file) return
  if (!/\.xlsx$/i.test(file.name)) {
    error.value = 'Выберите сводную таблицу в формате XLSX.'
    return
  }
  original.value = false
  xlsxFile.value = file
  error.value = ''
}

function onDocxDrop(event) {
  docxDragActive.value = false
  const file = Array.from(event.dataTransfer?.files ?? []).find(entry => /\.docx$/i.test(entry.name))
  if (file) {
    docxFile.value = file
    error.value = ''
  } else {
    error.value = 'Перетащите файл проекта в формате DOCX.'
  }
}

function clearDocx() {
  error.value = ''
  docxFile.value = undefined
  result.value = undefined
}

function apply(files) {
  error.value = ''
  analysis.value = files.length ? analyse(files) : emptyAnalysis()
  excludeUnnumbered.value = false
  if (analysis.value.docx && !docxFile.value) docxFile.value = analysis.value.docx
  result.value = undefined
}

function clearSelection() {
  analysis.value = emptyAnalysis()
  docxFile.value = undefined
  xlsxFile.value = undefined
  excludeUnnumbered.value = false
  result.value = undefined
  error.value = ''
}

async function onDrop(event) {
  dragActive.value = false
  try {
    apply(await collectDrop(event.dataTransfer))
  } catch {
    error.value = 'Не удалось прочитать папки. Выберите их через кнопку загрузки.'
  }
}

function validate() {
  const found = [...fileErrors.value]
  if (checking.value) found.push("Проверяю выбранные файлы…")
  if (!available.value) found.push('Обработчик КАЦ недоступен.')
  if (editing.value) {
    if (inspecting.value) found.push('Читаю страницы и ищу КП…')
    else if (!catalog.value) found.push('Загрузите готовый КАЦ в PDF или заполненный Word.')
    if (!catalog.value) return found
    if (plan.value.filter(row => row.summary).length > 1) found.push('За один запуск можно изменить одну сводную таблицу.')
    const spans = []
    let removed = 0
    for (const [i, row] of plan.value.entries()) {
      const prefix = 'Действие ' + (i + 1) + '. '
      const parts = row.pages.split(',')
      if (row.action !== 'delete' && parts.length > 1) {
        found.push(prefix + 'Для каждой вставки или замены добавьте отдельное действие.')
        continue
      }
      for (const part of parts) {
        const match = /^([1-9]\d{0,5})(?:-([1-9]\d{0,5}))?$/.exec(part.trim())
        if (!match || (row.action === 'insert' && match[2])) {
          found.push(prefix + (row.action === 'insert' ? 'Укажите один лист для вставки.' : 'Проверьте номера страниц.'))
          break
        }
        const first = Number(match[1])
        const last = Number(match[2] || first)
        if (first > last || last > catalog.value.pages) {
          found.push(prefix + 'Укажите страницы от 1 до ' + catalog.value.pages + ' в порядке возрастания.')
          break
        }
        spans.push({ first, last, index: i + 1 })
        if (row.action === 'delete') removed += last - first + 1
        if (row.summary && row.action === 'replace') {
          if (sheets.value.some(n => n < first || n > last)) found.push(prefix + 'Укажите весь диапазон сводной таблицы.')
          if (catalog.value.offers.some(item => item.first <= last && item.last >= first))
            found.push(prefix + 'В диапазон таблицы попали страницы КП.')
        }
        if (row.action === 'insert' && row.insertion === 'new' && catalog.value.offers.some(item => item.first <= first && item.last > first))
          found.push(prefix + (row.summary ? 'Таблица не должна разделять страницы одного КП.' : 'Для нового КП выберите последний лист предложения или режим продолжения.'))
      }
      if (row.action !== 'delete' && !row.file) found.push(prefix + (row.summary ? 'Загрузите сводную таблицу XLSX.' : 'Загрузите PDF с новыми страницами.'))
    }
    spans.sort((a,b) => a.first - b.first)
    for (let i = 1; i < spans.length; i++) {
      if (spans[i].first <= spans[i-1].last) {
        found.unshift('Страница ' + spans[i].first + ' указана дважды. Проверьте действия ' + spans[i-1].index + ' и ' + spans[i].index + '.')
        break
      }
    }
    if (removed === catalog.value.pages) found.push('Оставьте хотя бы одну страницу КАЦ.')
    return found
  }
  if (!sourceDocx.value && !configuredTemplate.value) found.push('Выберите основной документ DOCX.')
  if (!analysis.value.totals.pdfs) found.push('В выбранных папках нет PDF в папках вида «Раздел 1 - Название».')
  found.push(...analysis.value.issues)
  if (!excludeUnnumbered.value) found.push(...analysis.value.unnumbered.map(file => file.message))
  return found
}

function download(kind, id = result.value.id) {
  window.location.assign(`/kac/api/jobs/${id}/${kind}`)
}

function openPdf(id = result.value.id) {
  window.open(`/kac/api/jobs/${id}/pdf?inline=1`, '_blank', 'noopener')
}

const hasWarnings = computed(() => Boolean(result.value?.warnings?.length))
const noticeGroups = [
  { key: 'warnings', title: 'Предупреждения', color: 'warning', icon: 'i-lucide-triangle-alert', hint: 'Проверьте перед выдачей документа.' },
  { key: 'remarks', title: 'Замечания', color: 'info', icon: 'i-lucide-info', hint: 'Сверьте с запланированными изменениями.' }
]
const visibleGroups = computed(() => {
  const data = phase.value === 'done' ? result.value : { warnings: earlyWarnings.value, remarks: job.value?.remarks }
  return noticeGroups.map(group => ({ ...group, items: data?.[group.key] || [] })).filter(group => group.items.length)
})

function notifyDone() {
  const { id, has_xlsx } = result.value
  toast.add({
    title: hasWarnings.value ? 'Проверьте предупреждения перед выдачей' : editing.value ? 'Страницы обновлены' : 'КАЦ собран',
    description: summary.value,
    color: hasWarnings.value ? 'warning' : 'success',
    icon: hasWarnings.value ? 'i-lucide-triangle-alert' : 'i-lucide-circle-check',
    duration: 15000,
    actions: [
      { label: 'Скачать PDF', icon: 'i-lucide-download', onClick: () => download('pdf', id) },
      ...(has_xlsx ? [
        { label: 'Скачать XLSX', icon: 'i-lucide-download', onClick: () => download('xlsx', id) }
      ] : [])
    ]
  })
}

async function submit(event, refresh = false) {
  if (inspecting.value || (!refresh && problems.value.length)) return
  error.value = ''
  started.value = Date.now()
  phase.value = 'progress'
  try {
    const override = manualCaption.value && sheetFile.value ? caption.value.trim() : ''
    result.value = await run(editing.value ? {
      start: started.value, caption: override,
      action: refresh ? 'refresh' : 'batch',
      revision: catalog.value.id,
      pages: refresh && customNumbering.value ? { start: firstSheet.value, number: firstNumber.value } : {},
      edits: refresh ? [] : plan.value
    } : {
      sections: analysis.value.sections.map(node => Number(node.number)),
      start: started.value, caption: override,
      original: Boolean(xlsxFile.value && original.value),
      docx: sourceDocx.value,
      xlsx: xlsxFile.value,
      offers: analysis.value.sections.flatMap(node => node.files)
    })
    phase.value = 'done'
    notifyDone()
  } catch (problem) {
    error.value = problem.message
    phase.value = 'form'
  }
}

function reset() {
  if (editing.value) clearEdit()
  result.value = undefined
  error.value = ''
  phase.value = 'form'
}

onMounted(async () => {
  const saved = pending()
  if (saved?.id) {
    started.value = saved.start || Date.now()
    editing.value = saved.editing
    phase.value = 'progress'
    try {
      result.value = await run({ resume: saved, start: started.value, action: saved.editing ? 'batch' : 'assemble' })
      phase.value = 'done'
      notifyDone()
    } catch (problem) {
      phase.value = 'form'
      error.value = problem.message
      if (problem.status === 404) sessionStorage.removeItem('kac.pending.v1')
    }
  }
  try {
    const health = await loadHealth()
    available.value = health.available
    configuredTemplate.value = health.template ?? undefined
    if (!health.available) error.value = 'Обработчик КАЦ недоступен. Обратитесь к администратору портала.'
  } catch (problem) {
    error.value = problem.message
  }
})
</script>

<template>
    <main class="mx-auto w-full max-w-[1440px] px-4 py-8 sm:px-8 sm:py-10 xl:px-12">
      <div class="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 class="text-3xl font-bold tracking-[-0.035em] text-highlighted sm:text-4xl">Собрать КАЦ</h1>
          <p class="mt-2 max-w-3xl text-muted">
            {{ editing ? 'Загрузите заполненный Word или готовый PDF. Проверьте страницы в предпросмотре и выберите, что изменить.' : 'Загрузите основной документ и коммерческие предложения по разделам.' }}
          </p>
        </div>
        <UButton
          type="button"
          color="neutral"
          variant="outline"
          size="lg"
          icon="i-lucide-info"
          label="Как это работает?"
          @click="structureOpen = true"
        />
      </div>

      <template v-if="phase === 'form'">
        <div class="mt-6 flex flex-wrap gap-2">
          <UButton icon="i-lucide-folder-open" label="Собрать из исходников" :disabled="inspecting" :aria-pressed="!editing"
            :color="editing ? 'neutral' : 'primary'" :variant="editing ? 'outline' : 'solid'" @click="selectMode(false)" />
          <UButton icon="i-lucide-file-pen-line" label="Изменить существующий КАЦ" :aria-pressed="editing"
            :color="editing ? 'primary' : 'neutral'" :variant="editing ? 'solid' : 'outline'" @click="selectMode(true)" />
        </div>
        <UAlert
          v-if="error"
          ref="alertBox"
          role="alert"
          class="mt-6"
          color="error"
          variant="subtle"
          icon="i-lucide-triangle-alert"
          title="Не удалось обработать документы"
          :description="error"
        />

        <form v-if="editing" class="mt-6 grid gap-6 rounded-2xl border border-default bg-default p-5 sm:p-7" @submit.prevent="submit">
          <label class="grid cursor-pointer justify-items-center gap-2 rounded-xl border-2 border-dashed border-default p-5 text-center hover:border-primary focus-within:border-primary"
            @dragover.prevent @drop.prevent="choosePdf($event.dataTransfer.files[0])">
            <UIcon name="i-lucide-book-open" class="size-7 text-primary" />
            <strong>Готовый КАЦ</strong>
            <span class="max-w-full break-all text-sm text-muted">{{ book?.name || 'Выберите или перетащите PDF или DOCX' }}</span>
            <input type="file" :disabled="inspecting" accept=".pdf,.docx" class="sr-only" @change="choosePdf($event.target.files[0]); $event.target.value = ''">
          </label>
          <p v-if="inspecting" role="status" class="text-sm text-muted">Читаю КАЦ и ищу предложения… {{ progress }}%</p>
          <div v-if="catalog" class="grid gap-3">
            <div class="flex flex-wrap items-center gap-3">
              <strong>В документе {{ catalog.pages }} стр.</strong>
              <UButton type="button" color="neutral" variant="outline" icon="i-lucide-file-text" label="Открыть перед правкой" @click="openPdf(catalog.id)" />
            </div>
            <details class="rounded-xl border border-default p-4">
              <summary class="cursor-pointer font-semibold">Обновить содержание и номера страниц</summary>
              <p class="my-3 text-sm text-muted">Используются переходы в содержании и нумерация исходной книги. Если номеров нет, укажите начало вручную. Действия из списка ниже не применяются.</p>
              <label class="flex items-center gap-2"><input v-model="customNumbering" type="checkbox"> Задать начало нумерации</label>
              <div v-if="customNumbering" class="mt-3 flex flex-wrap gap-4">
                <label>Первый нумеруемый лист PDF <input v-model.number="firstSheet" type="number" class="w-20 rounded border p-1"></label>
                <label>Номер на этом листе <input v-model.number="firstNumber" type="number" class="w-20 rounded border p-1"></label>
              </div>
              <UButton type="button" class="mt-3" icon="i-lucide-refresh-cw" label="Обновить содержание и нумерацию" @click="submit($event, true)" />
            </details>
            <p v-if="catalog.word" class="text-sm text-muted">Word переведён в PDF. {{ catalog.normalized ? 'В разделах прайс-листов восстановлена сквозная нумерация.' : 'Номера страниц могут отличаться от Word.' }} Сверьтесь с предпросмотром.</p>
            <p class="text-sm text-muted">Все номера берите из исходного PDF, включая обложку. При добавлении действий пересчитывать страницы не нужно.</p>
            <fieldset v-for="(row, i) in edits" :key="row.id" class="grid min-w-0 gap-4 rounded-xl border border-default p-4">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <strong>Действие {{ i + 1 }}</strong>
                <UButton v-if="edits.length > 1" type="button" color="neutral" variant="ghost" icon="i-lucide-x" label="Убрать действие" @click="edits.splice(i, 1); error = ''" />
              </div>
              <div class="flex flex-wrap gap-2">
                <UButton v-for="mode in operations" :key="mode.id" type="button" :label="mode.label" :icon="mode.icon"
                  :aria-pressed="(row.summary ? 'summary' : row.action) === mode.id" :variant="(row.summary ? 'summary' : row.action) === mode.id ? 'solid' : 'outline'"
                  :color="(row.summary ? 'summary' : row.action) === mode.id ? 'primary' : 'neutral'" @click="changeAction(row, mode.id)" />
              </div>
              <div v-if="row.summary" class="grid gap-3 rounded-xl bg-elevated/50 p-4 text-sm">
                <div class="flex flex-wrap gap-4">
                  <label><input type="radio" :checked="row.action === 'replace'" @change="sheetAction(row, 'replace')"> Заменить таблицу</label>
                  <label v-if="!sheets.length"><input type="radio" :checked="row.action === 'insert'" @change="sheetAction(row, 'insert')"> Добавить таблицу</label>
                </div>
                <p class="text-muted">{{ sheetRange ? 'Найдены листы таблицы в PDF: ' + sheetRange + '. Проверьте диапазон перед заменой.' :
                  sheets.length ? 'Листы таблицы идут не подряд. Сверьте диапазон с предпросмотром.' :
                  row.action === 'replace' ? 'Метки таблицы не найдены. Укажите её страницы вручную.' :
                  'Проверьте место вставки в предпросмотре. Обычно таблица идёт перед разделами с КП.' }}</p>
                <UCheckbox v-model="row.original" label="Сохранить оформление Excel"
                  :description="row.original ? 'Останутся поля, масштаб и разбиение из Excel. Оставьте место справа внизу под номер страницы.' : 'Автооформление для альбомного А3. Нумерация продолжится по порядку книги.'" />
              <div v-if="row.file" class="mt-4 grid gap-2 text-sm">
                <label class="grid gap-1">Название проекта внизу каждого листа
                  <UInput v-model="caption" :disabled="!manualCaption" maxlength="255" class="w-full" />
                </label>
                <span class="text-muted">{{ manualCaption ? 'Оставьте поле пустым для автоматической подписи.' : captionHint }}</span>
                <UCheckbox v-model="manualCaption" label="Изменить название" />
              </div>
              </div>
              <div class="grid gap-3 sm:grid-cols-2">
                <label class="grid gap-2 text-sm">{{ row.action === 'insert' ? 'После какой страницы' : row.action === 'delete' ? 'Страницы и диапазоны через запятую' : 'Страница или диапазон' }}
                  <UInput v-model="row.range" :placeholder="row.action === 'insert' ? '40' : row.action === 'delete' ? '10, 20, 25–27' : '41 или 41–43'" class="w-full" @input="error = ''; row.offer = ''" />
                </label>
                <label v-if="!row.summary && catalog.offers.length" class="grid min-w-0 gap-2 text-sm">Выбрать КП целиком
                  <select :value="row.offer" class="w-full min-w-0 rounded-lg border border-default bg-default p-2" @change="chooseOffer(row, $event.target.value)">
                    <option value="">Указать страницы вручную</option>
                    <option v-for="(offer, j) in catalog.offers" :key="j" :value="j">{{ offer.first }}–{{ offer.last }} · {{ offer.name }}</option>
                  </select>
                </label>
              </div>
              <div v-if="!row.summary && row.action === 'insert'" class="flex flex-wrap gap-4 text-sm">
                <label><input v-model="row.insertion" type="radio" value="new"> Новое КП с отдельной закладкой</label>
                <label><input v-model="row.insertion" type="radio" value="continue"> Продолжение выбранного КП</label>
              </div>
              <label v-if="row.action !== 'delete'" class="flex cursor-pointer items-center justify-center gap-2 rounded-xl border border-dashed border-default p-4 text-sm hover:border-primary focus-within:border-primary"
                @dragover.prevent @drop.prevent="choosePdf($event.dataTransfer.files[0], row)">
                <UIcon name="i-lucide-file-plus-2" class="size-5 shrink-0 text-primary" />
                <span class="break-all">{{ row.file?.name || (row.summary ? 'Выберите или перетащите таблицу XLSX' : 'Выберите или перетащите PDF с новыми страницами') }}</span>
                <input type="file" class="sr-only" :accept="row.summary ? '.xlsx' : '.pdf'" @change="choosePdf($event.target.files[0], row); $event.target.value = ''">
              </label>
            </fieldset>
            <UButton type="button" class="justify-self-start" variant="outline" icon="i-lucide-plus" label="Добавить действие" :disabled="edits.length >= 100" @click="edits.push(newEdit()); error = ''" />
          </div>
          <UAlert color="info" variant="subtle" icon="i-lucide-info" title="Результат сохранится в новом PDF"
            description="Все листы нового файла вставятся по порядку. Программа пересчитает сквозные номера и проверит переходы в содержании. У похожих листов программа сравнит текст. Сверьте отмеченные различия с оригиналом. Для изменения названий и состава разделов используйте исходный Word." />
          <div class="flex flex-wrap items-center justify-between gap-3">
            <p class="text-sm text-muted" aria-live="polite">{{ problems[0] || 'Готово к обработке' }}</p>
            <div class="flex gap-2">
              <UButton type="button" color="neutral" variant="ghost" label="Очистить" :disabled="inspecting" @click="clearEdit" />
              <UButton type="submit" icon="i-lucide-file-check" :disabled="!canSubmit" label="Применить изменения" />
            </div>
          </div>
        </form>

        <form v-else
          class="mt-7 rounded-2xl border border-default bg-default p-5 sm:p-7"
          @submit.prevent="submit"
        >
          <div class="grid gap-7 lg:grid-cols-2">
            <section>
              <h2 class="flex items-center gap-3 text-xl font-semibold text-highlighted">
                <span class="flex size-8 shrink-0 items-center justify-center rounded-full bg-elevated text-sm font-semibold ring-1 ring-default">1</span>
                Основной документ
              </h2>
              <p class="ml-11 mt-1 text-sm text-muted">Подойдёт Word с КП или без них. Если текст заканчивается на 7-й странице, пустую 8-ю добавлять не нужно.</p>

              <div v-if="sourceDocx" class="mt-5 flex min-h-28 items-center justify-between gap-4 rounded-xl border border-default px-5 py-4">
                <div class="flex min-w-0 items-center gap-4">
                  <span class="flex size-14 shrink-0 items-center justify-center rounded-xl border border-blue-200 bg-blue-50">
                    <UIcon name="vscode-icons:file-type-word" class="size-9" />
                  </span>
                  <div class="min-w-0">
                    <p class="truncate font-medium text-highlighted">{{ sourceDocx.name }}</p>
                    <p class="mt-2 flex items-center gap-2 text-sm font-medium text-highlighted">
                      <UIcon name="i-lucide-circle-check" class="size-5 text-success" />
                      Загружен
                    </p>
                  </div>
                </div>
                <UButton type="button" color="neutral" variant="ghost" icon="i-lucide-x" aria-label="Удалить основной документ" @click="clearDocx" />
              </div>
              <div
                v-else
                class="mt-5 flex min-h-64 items-center justify-center rounded-xl border-2 border-dashed px-6 py-8 transition-colors"
                :class="docxDragActive ? 'border-primary bg-primary/5' : 'border-default hover:border-accented hover:bg-zinc-50'"
                @dragenter.prevent="docxDragActive = true"
                @dragover.prevent="docxDragActive = true"
                @dragleave.prevent="docxDragActive = false"
                @drop.prevent="onDocxDrop"
              >
                <div class="grid justify-items-center text-center">
                  <span class="flex size-14 items-center justify-center rounded-xl border border-blue-200 bg-blue-50">
                    <UIcon name="vscode-icons:file-type-word" class="size-9" />
                  </span>
                  <p class="mt-4 text-xl font-semibold text-highlighted">Перетащите DOCX сюда</p>
                  <UButton type="button" color="neutral" variant="outline" icon="i-lucide-file-text" label="Выбрать файл" class="mt-4" @click="docxInput?.click()" />
                  <p class="mt-4 text-sm text-muted">DOCX, не более 50 МБ</p>
                </div>
                <input ref="docxInput" type="file" accept=".docx" class="sr-only" @change="onDocx">
              </div>
              <p v-if="configuredTemplate && !sourceDocx" class="mt-2 text-sm text-muted">
                Без выбранного файла будет использован серверный шаблон «{{ configuredTemplate }}».
              </p>
            </section>

            <section>
              <h2 class="flex items-center gap-3 text-xl font-semibold text-highlighted">
                <span class="flex size-8 shrink-0 items-center justify-center rounded-full bg-elevated text-sm font-semibold ring-1 ring-default">2</span>
                Сводная таблица результатов
              </h2>
              <p v-if="!xlsxFile" class="ml-11 mt-1 text-sm text-muted">Загрузите книгу XLSX, если она входит в комплект</p>
              <div v-if="xlsxFile" class="mt-5 flex min-h-28 items-center justify-between gap-4 rounded-xl border border-default px-5 py-4">
                <div class="flex min-w-0 items-center gap-4">
                  <span class="flex size-14 shrink-0 items-center justify-center rounded-xl border border-green-200 bg-green-50">
                    <UIcon name="vscode-icons:file-type-excel" class="size-9" />
                  </span>
                  <div class="min-w-0">
                    <p class="truncate font-medium text-highlighted" :title="xlsxFile.name">{{ xlsxFile.name }}</p>
                    <p class="mt-2 flex items-center gap-2 text-sm font-medium">
                      <UIcon name="i-lucide-circle-check" class="size-5 text-success" />
                      Загружен
                    </p>
                  </div>
                </div>
                <UButton type="button" color="neutral" variant="ghost" icon="i-lucide-x" aria-label="Удалить сводную таблицу" @click="xlsxFile = undefined; error = ''" />
              </div>
              <div v-else
                class="mt-5 flex min-h-64 items-center justify-center rounded-xl border-2 border-dashed px-6 py-8 transition-colors"
                :class="xlsxDragActive ? 'border-primary bg-primary/5' : 'border-default hover:border-accented hover:bg-zinc-50'"
                @dragenter.prevent="xlsxDragActive = true"
                @dragover.prevent="xlsxDragActive = true"
                @dragleave.prevent="xlsxDragActive = false"
                @drop.prevent="xlsxDragActive = false; selectXlsx($event.dataTransfer.files)"
              >
                <div class="grid justify-items-center text-center">
                  <span class="flex size-14 items-center justify-center rounded-xl border border-green-200 bg-green-50">
                    <UIcon name="vscode-icons:file-type-excel" class="size-9" />
                  </span>
                  <p class="mt-4 text-xl font-semibold text-highlighted">Перетащите XLSX сюда</p>
                  <UButton type="button" color="neutral" variant="outline" icon="i-lucide-file-spreadsheet" label="Выбрать файл" class="mt-4" @click="xlsxInput?.click()" />
                  <p class="mt-4 text-sm text-muted">XLSX · можно сохранить исходное оформление</p>
                </div>
                <input ref="xlsxInput" type="file" accept=".xlsx" class="sr-only" @change="selectXlsx($event.target.files); $event.target.value = ''">
              </div>
              <UCheckbox v-if="xlsxFile" v-model="original" class="mt-4"
                label="Сохранить оформление Excel"
                :description="original ? 'Сохраняются поля и настройки печати Excel. Номера страниц ставятся по порядку КАЦ. Оставьте место справа внизу. Отдельная копия XLSX не создаётся.' : 'Автооформление для альбомного A3. Подготовленный XLSX можно будет скачать.'" />
              <div v-if="xlsxFile" class="mt-4 grid gap-2 text-sm">
                <label class="grid gap-1">Название проекта внизу каждого листа
                  <UInput v-model="caption" :disabled="!manualCaption" maxlength="255" class="w-full" />
                </label>
                <span class="text-muted">{{ manualCaption ? 'Оставьте поле пустым для автоматической подписи.' : captionHint }}</span>
                <UCheckbox v-model="manualCaption" label="Изменить название" />
              </div>
            </section>

            <section class="border-t border-default pt-7 lg:col-span-2">
              <h2 class="flex items-center gap-3 text-xl font-semibold text-highlighted">
                <span class="flex size-8 shrink-0 items-center justify-center rounded-full bg-elevated text-sm font-semibold ring-1 ring-default">3</span>
                Коммерческие предложения
              </h2>
              <p v-if="!hasSelection" class="ml-11 mt-1 text-sm text-muted">Добавьте общую папку или папки разделов</p>

              <div
                v-if="!hasSelection"
                class="mt-5 grid min-h-64 justify-items-center content-center rounded-xl border-2 border-dashed px-6 py-8 text-center transition-colors"
                :class="dragActive ? 'border-primary bg-primary/5' : 'border-default hover:border-accented hover:bg-zinc-50'"
                @dragenter.prevent="dragActive = true"
                @dragover.prevent="dragActive = true"
                @dragleave.prevent="dragActive = false"
                @drop.prevent="onDrop"
              >
                <span class="flex size-14 items-center justify-center rounded-xl border border-default bg-elevated">
                  <UIcon name="i-lucide-folder-up" class="size-7 text-amber-500" />
                </span>
                <p class="mt-4 text-xl font-semibold text-highlighted">Перетащите папки сюда</p>
                <UButton type="button" color="neutral" variant="outline" icon="i-lucide-folder-open" label="Выбрать папки" class="mt-4" @click="foldersInput?.click()" />
                <p class="mt-4 text-sm text-muted">Папки с PDF-файлами по разделам</p>
              </div>
              <div v-else class="mt-5 flex min-h-28 items-center justify-between gap-4 rounded-xl border border-default px-5 py-4">
                <div>
                  <p class="text-sm text-muted">Найдено разделов: <b class="text-highlighted">{{ analysis.totals.sections }}</b> · PDF: <b class="text-highlighted">{{ analysis.totals.pdfs }}</b></p>
                  <p class="mt-2 flex items-center gap-2 text-sm font-medium text-highlighted"><UIcon name="i-lucide-circle-check" class="size-5 text-success" /> Структура распознана</p>
                </div>
                <UButton type="button" color="neutral" variant="outline" icon="i-lucide-folder-open" label="Изменить папки" @click="foldersInput?.click()" />
              </div>
              <input ref="foldersInput" type="file" webkitdirectory multiple class="sr-only" @change="onFolders">
            </section>
          </div>

          <p v-if="checking" role="status" class="mt-4 text-sm text-muted">Проверяю выбранные файлы перед отправкой…</p>
          <UAlert v-if="fileErrors.length" class="mt-4" role="alert" title="Исправьте файлы до загрузки" color="error" variant="subtle">
            <template #description>
              <p v-for="message in fileErrors" :key="message" class="break-words">{{ message }}</p>
            </template>
          </UAlert>
          <UAlert v-if="analysis.totals.sections > 1" class="mt-5" color="info" variant="subtle"
            title="Полная сборка" description="Проверьте, что выбраны все папки и КП. Старые листы предложений в копии Word заменятся загруженными PDF. Исходный Word останется без изменений." />
          <UAlert v-if="analysis.totals.sections === 1" class="mt-5" color="info" variant="subtle"
            title="Выбран один раздел" description="Старые КП этого раздела заменятся целиком. Загрузите все его КП, даже если изменилось одно. Остальные разделы сохранятся, если они уже есть в Word." />
          <template v-if="hasSelection">
            <USeparator class="my-7" />
            <section>
              <h2 class="text-xl font-semibold text-highlighted">Разделы и документы</h2>
              <div class="mt-4 overflow-hidden rounded-xl border border-default">
                <details v-for="node in analysis.sections" :key="node.number" class="group border-b border-default last:border-b-0">
                  <summary class="flex list-none items-center gap-3 px-5 py-3 hover:bg-elevated">
                    <UIcon name="i-lucide-folder" class="size-5 text-muted" />
                    <span class="min-w-0 flex-1 truncate font-medium text-highlighted">{{ node.folder }}</span>
                    <span class="w-24 text-sm text-muted">{{ node.files.length }} PDF</span>
                    <span class="flex w-32 items-center gap-2 text-sm"><UIcon name="i-lucide-circle-check" class="size-5 text-success" /> Распознан</span>
                    <UIcon name="i-lucide-chevron-down" class="size-5 text-muted transition-transform group-open:rotate-180" />
                  </summary>
                  <ul class="border-t border-default bg-elevated px-12 py-2">
                    <li v-for="file in node.files" :key="file.path" class="flex items-center gap-2 py-1.5 text-sm text-muted">
                      <UIcon name="i-lucide-file-text" class="size-4" /> {{ file.name }} · {{ formatSize(file.size) }}
                    </li>
                  </ul>
                </details>
              </div>
            </section>
          </template>

          <section
            v-if="ignoredTotal || analysis.skipped.length"
            class="mt-6 rounded-xl border border-default bg-elevated p-4"
          >
            <div class="flex items-start gap-3">
              <UIcon name="i-lucide-info" class="mt-0.5 size-4 shrink-0 text-muted" />
              <div class="min-w-0">
                <p class="text-sm font-medium text-highlighted">Не попадёт в сборку · {{ ignoredTotal }} файлов</p>
                <ul class="mt-2 space-y-1 text-sm">
                  <li v-for="path in analysis.letters" :key="path" class="break-all">
                    {{ path }} — информационное письмо
                  </li>
                  <li v-for="group in analysis.ignored" :key="group.folder">
                    <span class="break-all text-default">{{ group.folder }}</span>
                    <span class="text-muted"> — {{ group.count }} PDF в подпапке</span>
                  </li>
                  <li v-for="section in analysis.skipped" :key="section.number">
                    <span class="text-default">{{ section.folder }}</span>{{ ' ' }}
                    <span class="text-muted">— раздел пропущен{{ section.nested.length ? `: PDF только в подпапке «${section.nested.join('», «')}»` : '' }}</span>
                  </li>
                </ul>
                <p class="mt-2 text-xs text-dimmed">
                  PDF читаются только из папки раздела. Подпапки «арх», «архив», «Картинки» не используются.
                </p>
              </div>
            </div>
          </section>

          <UAlert
            v-if="!checking && !fileErrors.length && problems.length && (sourceDocx || xlsxFile || hasSelection || analysis.ignored.length || analysis.unnumbered.length || analysis.issues.length || !available)"
            class="mt-6"
            color="error"
            variant="subtle"
            icon="i-lucide-triangle-alert"
            title="Проверьте входные данные"
          >
            <template #description>
              <ul class="list-disc space-y-1 pl-4">
                <li v-for="problem in problems" :key="problem">{{ problem }}</li>
              </ul>
              <UButton v-if="analysis.unnumbered.length && !excludeUnnumbered && hasSelection"
                type="button" color="neutral" variant="outline" class="mt-3"
                label="Исключить PDF без номера КП" @click="excludeUnnumbered = true" />
            </template>
          </UAlert>
          <UAlert v-if="excludeUnnumbered" class="mt-6" color="warning" variant="subtle"
            title="PDF без номера КП исключены из сборки">
            <template #description>
              <ul class="list-disc space-y-1 break-all pl-4">
                <li v-for="file in analysis.unnumbered" :key="file.path">{{ file.path }}</li>
              </ul>
            </template>
          </UAlert>

          <USeparator class="my-7" />
          <div class="flex flex-wrap items-center justify-between gap-4">
            <div class="flex items-center gap-3">
              <UIcon :name="canSubmit ? 'i-lucide-circle-check' : 'i-lucide-info'" class="size-6" :class="canSubmit ? 'text-success' : 'text-muted'" />
              <div>
                <p class="font-semibold text-highlighted">{{ canSubmit ? 'Готово к сборке' : 'Добавьте документы для начала сборки' }}</p>
                <p v-if="canSubmit" class="text-sm text-muted">{{ analysis.totals.sections }} разделов · {{ analysis.totals.pdfs }} PDF</p>
              </div>
            </div>
            <div class="flex items-center gap-2">
              <UButton v-if="hasSelection || sourceDocx || xlsxFile || analysis.issues.length || analysis.unnumbered.length || analysis.ignored.length" type="button" color="neutral" variant="ghost" label="Очистить" @click="clearSelection" />
              <UButton
                type="submit"
                size="lg"
                trailing-icon="i-lucide-arrow-right"
                label="Собрать КАЦ"
                :disabled="!canSubmit"
                :class="!canSubmit ? 'disabled:bg-zinc-400 disabled:text-white disabled:opacity-100 disabled:ring-0' : ''"
              />
            </div>
          </div>
          <p v-if="!available" class="mt-3 text-sm text-warning">Обработчик КАЦ недоступен.</p>
        </form>
      </template>

      <section v-else-if="phase === 'progress'" class="mt-6 rounded-xl border border-default bg-default px-6 py-10 text-center">
        <div class="mx-auto max-w-3xl text-left">
          <div class="flex items-center gap-6">
            <svg class="kac-book" viewBox="0 0 112 80" fill="none" aria-hidden="true">
              <path fill="#9d3906" d="M2 16Q2 11 7 11H105Q110 11 110 16V67Q110 72 105 72H66Q56 78 46 72H7Q2 72 2 67Z"/>
              <g stroke-linejoin="round" stroke-width="2">
                <path fill="#f3d9bd" stroke="#f3d9bd" d="M8 13H104V66H70Q61 66 56 70Q51 66 42 66H8Z"/>
                <path fill="#fffaf4" stroke="#c86425" d="M10 6H40Q50 6 56 11Q62 6 72 6H102V62H72Q62 62 56 67Q50 62 40 62H10Z"/>
                <path stroke="#e1ba95" d="M56 12V66"/>
              </g>
              <g stroke-linecap="round">
                <path stroke="#bd4709" stroke-width="4" d="M20 19H37M66 19H83"/>
                <path stroke="#bca48c" stroke-width="2" d="M20 30H46M20 37H46M20 44H46M20 51H36"/>
                <path stroke="#e2d3c3" stroke-width="2" d="M66 30H92M66 37H92M66 44H92M66 51H82"/>
                <path class="kac-writing" stroke="#a74917" stroke-width="2" pathLength="100" d="M66 30H92M66 37H92M66 44H92M66 51H82" />
              </g>
            </svg>
            <div class="min-w-0 flex-1">
              <div class="flex items-center justify-between gap-3 text-sm text-muted">
                <span>{{ editing ? 'Редактирование КАЦ' : 'Сборка КАЦ' }}</span>
                <span class="tabular-nums">Прошло {{ elapsed }}</span>
              </div>
              <div class="mt-2 flex items-center justify-between gap-3 text-xl font-semibold text-highlighted">
                <span role="status">{{ stageLabel }}</span><span class="text-primary">{{ progress }}%</span>
              </div>
              <div class="mt-3 h-2 overflow-hidden rounded-full bg-muted">
                <div class="h-full rounded-full bg-primary transition-all duration-500" :style="{ width: progress + '%' }" />
              </div>
            </div>
          </div>
          <ol class="mt-6 grid grid-cols-2 gap-3 sm:flex sm:justify-between">
            <li v-for="(label, index) in steps" :key="label" class="flex items-center gap-1.5 text-sm"
              :class="index === step ? 'font-semibold text-primary' : index < step ? 'text-green-700' : 'text-muted'">
              <UIcon :name="index < step ? 'i-lucide-circle-check' : index === step ? 'i-lucide-loader-circle' : 'i-lucide-circle'" :class="{ 'animate-spin': index === step }" />
              {{ label }}
            </li>
          </ol>
          <div class="mt-6 flex items-center justify-between gap-4 border-t border-default pt-4 text-sm">
            <div class="min-w-0">
              <p v-if="job?.offers_total">Готово КП {{ job.offers_done }} из {{ job.offers_total }} · Разделов {{ job.sections_done }} из {{ job.sections_total }}<span v-if="job.cached"> · Из кэша {{ job.cached }} КП</span></p>
              <p v-if="stage === 'rendering' && job?.offer" class="truncate text-muted" :title="job.offer">Готово · {{ job.offer }}</p>
              <p v-else class="text-muted">{{ active ? 'После обновления вкладки прогресс восстановится.' : 'Не закрывайте вкладку до окончания загрузки.' }}</p>
            </div>
            <UButton v-if="active" type="button" color="neutral" variant="outline" icon="i-lucide-square" :disabled="stopping" @click="stop">Остановить</UButton>
          </div>
        </div>
        <UAlert v-for="group in visibleGroups" :key="group.key" class="mx-auto mt-4 max-w-2xl text-left" role="status"
          :color="group.color" variant="subtle" :icon="group.icon" :title="group.title + ' · ' + group.items.length">
          <template #description>
            <p class="mb-2">{{ group.hint }}</p>
            <ul class="max-h-44 list-disc space-y-2 overflow-auto pl-5">
              <li v-for="(message, index) in group.items" :key="index">{{ message }}</li>
            </ul>
          </template>
        </UAlert>
      </section>

      <section v-else class="mt-6 rounded-xl border border-default bg-default p-6">
        <div class="flex items-center gap-3">
          <span class="flex size-10 shrink-0 items-center justify-center rounded-full" :class="hasWarnings ? 'bg-warning/10 text-warning' : 'bg-success/10 text-success'">
            <UIcon :name="hasWarnings ? 'i-lucide-triangle-alert' : 'i-lucide-circle-check'" class="size-5" />
          </span>
          <div class="min-w-0">
            <h2 class="text-lg font-semibold text-highlighted">{{ hasWarnings ? 'PDF готов, есть предупреждения' : 'Готово' }}</h2>
            <p class="text-sm text-muted">{{ summary }}</p>
          </div>
        </div>

        <UAlert v-for="group in visibleGroups" :key="group.key" class="mt-4 text-left" role="status"
          :color="group.color" variant="subtle" :icon="group.icon" :title="group.title + ' · ' + group.items.length">
          <template #description>
            <p class="mb-2">{{ group.hint }}</p>
            <ul class="max-h-44 list-disc space-y-2 overflow-auto pl-5">
              <li v-for="(message, index) in group.items" :key="index">{{ message }}</li>
            </ul>
          </template>
        </UAlert>
        <ul class="mt-5 divide-y divide-default overflow-hidden rounded-lg border border-default">
          <li class="flex flex-wrap items-center gap-3 p-3">
            <span class="flex size-9 shrink-0 items-center justify-center rounded-lg bg-red-50 text-red-600">
              <UIcon name="i-lucide-file-text" class="size-4" />
            </span>
            <div class="min-w-0 flex-1">
              <p class="truncate text-sm font-medium text-highlighted">КАЦ — готовый комплект.pdf</p>
              <p class="text-xs text-muted">PDF · готов к скачиванию</p>
            </div>
            <div class="flex gap-2">
              <UButton size="sm" color="neutral" variant="outline" label="Открыть" @click="openPdf()" />
              <UButton size="sm" icon="i-lucide-download" label="Скачать" @click="download('pdf')" />
            </div>
          </li>
          <li v-if="result.has_xlsx" class="flex flex-wrap items-center gap-3 p-3">
            <span class="flex size-9 shrink-0 items-center justify-center rounded-lg bg-elevated ring-1 ring-default">
              <UIcon name="vscode-icons:file-type-excel" class="size-5" />
            </span>
            <div class="min-w-0 flex-1">
              <p class="truncate text-sm font-medium text-highlighted">КАЦ — сводная таблица.xlsx</p>
              <p class="text-xs text-muted">XLSX · готов к скачиванию</p>
            </div>
            <UButton size="sm" icon="i-lucide-download" label="Скачать" @click="download('xlsx')" />
          </li>
        </ul>

        <div class="mt-5 flex flex-wrap gap-2">
          <UButton v-if="!editing" color="neutral" variant="outline" icon="i-lucide-files" label="Показать состав" @click="compositionOpen = true" />
          <UButton color="neutral" variant="ghost" :label="editing ? 'Новая правка' : 'Собрать ещё'" @click="reset" />
        </div>
      </section>

      <UModal v-model:open="structureOpen" title="Как собрать КАЦ" description="Подготовьте документы и папки с КП" :ui="{ content: 'sm:max-w-3xl' }">
        <template #body>
          <div class="grid gap-3">
            <div class="flex items-center gap-4 rounded-xl border border-default p-4">
              <span class="flex size-8 shrink-0 items-center justify-center rounded-full ring-1 ring-default">1</span>
              <span class="flex size-12 shrink-0 items-center justify-center rounded-xl border border-default"><UIcon name="i-lucide-file-text" class="size-6" /></span>
              <div><h3 class="font-semibold text-highlighted">Загрузите основной документ</h3><p class="text-sm text-muted">Для первой сборки оставьте титульные листы, оглавление и текст. Пустую страницу в конце не добавляйте. Для повторной сборки загрузите заполненный Word. Вручную удалять старые КП не нужно.</p></div>
            </div>
            <div class="flex items-center gap-4 rounded-xl border border-default p-4">
              <span class="flex size-8 shrink-0 items-center justify-center rounded-full ring-1 ring-default">2</span>
              <span class="flex size-12 shrink-0 items-center justify-center rounded-xl border border-default"><UIcon name="i-lucide-file-spreadsheet" class="size-6" /></span>
              <div><h3 class="font-semibold text-highlighted">Добавьте сводную таблицу, если она нужна</h3><p class="text-sm text-muted">Выберите XLSX отдельно. Программа вставит таблицу перед прайс-листами. По умолчанию она настроит печать на альбомном A3. Для готовой книги включите «Сохранить оформление Excel». Проверьте область печати. Сквозная нумерация КАЦ действует в обоих режимах.</p></div>
            </div>
            <div class="flex items-center gap-4 rounded-xl border border-default p-4">
              <span class="flex size-8 shrink-0 items-center justify-center rounded-full ring-1 ring-default">3</span>
              <span class="flex size-12 shrink-0 items-center justify-center rounded-xl border border-default"><UIcon name="i-lucide-folder-open" class="size-6" /></span>
              <div><h3 class="font-semibold text-highlighted">Добавьте коммерческие предложения</h3><p class="text-sm text-muted">Выберите папку проекта. Разделы и КП идут по возрастанию номера, страницы внутри каждого PDF сохраняют порядок.</p></div>
            </div>
          </div>
          <h3 class="mt-6 text-lg font-semibold text-highlighted">Требуемая структура папок</h3>
          <pre class="overflow-x-auto rounded-lg bg-elevated p-3 text-xs leading-relaxed text-default">Проект/
├─ Основной документ.docx
├─ Сводная таблица.xlsx
├─ Раздел 1 - Контактная сеть/
│  ├─ КП 1.1 Транском.pdf
│  └─ КП 1.2 Арксеть.pdf
└─ Раздел 2 - Наружное освещение/
   └─ КП 2.1 ЭТМ.pdf</pre>
          <ul class="mt-4 list-disc space-y-1 pl-5 text-sm text-muted">
            <li>Папка раздела называется «Раздел N - Название».</li>
            <li>PDF лежат прямо в папке раздела; подпапки «арх» и «Картинки» не учитываются.</li>
            <li>Имя файла начинается с номера КП: «КП 1.1 …». Номера в разделе не повторяются.</li>
            <li>При полной пересборке страницы КП в рабочей копии Word заменяются страницами выбранных PDF.</li>
            <li>Разделы без PDF пропускаются и перечисляются отдельно.</li>
          </ul>
          <h3 class="mt-5 font-semibold">Если в Word уже есть приложения</h3>
          <p class="mt-2 text-sm text-muted">Если разделителей нет и вы собираете документ впервые, программа добавит их сама. В заполненном Word у каждого раздела должен быть заголовок вида «ПРАЙС-ЛИСТЫ К РАЗДЕЛУ КАЦ №1» с разрывом раздела. За ним идут изображения КП или один пустой абзац. Не смешивайте заполненные и пустые блоки. Под заголовком сводной таблицы оставьте пустой абзац с разрывом раздела.</p>
          <h3 class="mt-5 font-semibold">Когда появляются замечания</h3>
          <p class="mt-2 text-sm text-muted">При выборе файлов проверяем названия, формат и пустые файлы. Сразу после загрузки Word сверяем его разделы с папками. До обработки страниц открываем все КП и проверяем печать Excel. Пропуски листов и номера в колонтитулах проверяем в итоговом PDF.</p>
          <h3 class="mt-5 font-semibold">Как проверить нумерацию</h3>
          <p class="mt-2 text-sm text-muted">В Word откройте нижний колонтитул. Вставьте автоматический номер страницы и выберите продолжение нумерации из предыдущего раздела. Если в результате есть замечание, откройте указанную страницу по счётчику PDF и сравните номер с соседними листами.</p>
          <h3 class="mt-5 font-semibold">Что делать, если изменился один файл</h3>
          <p class="mt-2 text-sm text-muted">Для замены раздела в Word загрузите его папку со всеми актуальными КП. Остальные разделы должны уже быть в DOCX. При загрузке нескольких разделов нужны все разделы, которые есть в Word.</p>
          <p class="mt-2 text-sm text-muted">Откройте «Изменить существующий КАЦ» и загрузите заполненный Word или PDF. Откройте предпросмотр. Выберите КП из списка или укажите листы вручную. Чтобы заменить, удалить или добавить листы, выберите действие и нажмите кнопку внизу. Для добавления укажите, после какого листа вставить новый PDF. Проверьте колонтитулы и оглавление в результате.</p>
        </template>
      </UModal>

      <UModal v-model:open="compositionOpen" title="Состав комплекта">
        <template #body>
          <p class="text-sm text-muted">
            Разделов: {{ result?.sections }} · страниц КП: {{ result?.pages }}
          </p>
          <div class="mt-3 rounded-lg border border-default p-2">
            <UTree :items="treeItems" :get-key="item => item.key" />
          </div>
        </template>
      </UModal>
    </main>
</template>

<style scoped>
.kac-book { flex: none; width: clamp(72px, 10vw, 112px); height: auto }
@media (prefers-reduced-motion: no-preference) {
  .kac-writing { stroke-dasharray: 100; animation: kac-write 3s ease-in-out infinite }
}
@keyframes kac-write {
  0% { stroke-dashoffset: 100; opacity: 0 }
  10% { opacity: 1 }
  70%, 82% { stroke-dashoffset: 0; opacity: 1 }
  100% { stroke-dashoffset: 0; opacity: 0 }
}
</style>
