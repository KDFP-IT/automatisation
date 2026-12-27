<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'

const config = ref(null)
const routeDestination = ref('')
const files = ref([]), status = ref(null), jobId = ref(''), busy = ref(false), error = ref(''), message = ref(''), elapsed = ref(0)
const selectedDocument = ref(null)
const operation = ref(''), pendingMessage = ref(''), dragActive = ref(false), chatError = ref('')
const restoring = ref(true), stopping = ref(false)
let timer, poller, disposed = false
const columns = ['Наименование', 'Единица измерения', 'Стоимость материала', 'НДС', 'ИНН поставщика', 'КПП поставщика', 'Дата выставления КП', 'Примечание']
const ready = computed(() => !!config.value && !restoring.value)
const totalSize = computed(() => files.value.reduce((sum, f) => sum + f.size, 0))
const timeLabel = computed(() => `${Math.floor(elapsed.value / 60)} мин ${elapsed.value % 60} с`)
const documents = computed(() => status.value?.documents || [])
const runningDocuments = computed(() => documents.value.filter(doc => doc.state === 'processing').length)
const waitingDocuments = computed(() => documents.value.filter(doc => doc.state === 'pending').length)
const readyDocuments = computed(() => documents.value.filter(doc => doc.rows.length || doc.draft).length)
const routes = computed(() => documents.value.flatMap(doc => doc.routes || []))
const routeHeaders = computed(() => ['Адрес отправления', 'Адрес объекта', 'Примечание',
  ...(routes.value.some(r => r.length > 3) ? ['ИНН', 'КПП'] : [])])
const previewRows = computed(() => selectedDocument.value === null ? status.value?.rows || [] : documents.value[selectedDocument.value]?.rows || [])

async function request(path, data) {
  const response = await fetch('/kp/api/' + path, data === undefined ? { cache: 'no-store' } : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data), cache: 'no-store' })
  const result = await response.json().catch(() => null)
  if (!response.ok || !result) {
    const problem = new Error(result?.error || 'Сервис обработки КП недоступен. Повторите попытку.')
    problem.status = response.status
    throw problem
  }
  return result
}

onMounted(async () => {
  try {
    config.value = await request('config')
    await restore()
  } catch (problem) { error.value = problem.message }
  finally { restoring.value = false }
})
onUnmounted(() => { disposed = true; clearInterval(timer); clearTimeout(poller) })

function addFiles(selected) {
  if (busy.value) return
  error.value = ''
  const next = [...files.value]
  for (const file of selected || []) {
    if (!file.name.toLowerCase().endsWith('.pdf')) continue
    if (file.size > 15 * 1024 * 1024) { error.value = `${file.name}: размер превышает 15 МБ.`; continue }
    if (!next.some(f => fileName(f) === fileName(file) && f.size === file.size && f.lastModified === file.lastModified)) next.push(file)
  }
  if (next.length > 100 || next.reduce((sum, f) => sum + f.size, 0) > 100 * 1024 * 1024) { error.value = 'До 100 PDF, суммарно до 100 МБ.'; return }
  if (!next.length && selected?.length) error.value = 'В выбранных файлах или папке не найдено PDF.'
  files.value = next
}
const fileName = file => file.webkitRelativePath || file.name
async function useSample() {
  try { const r = await fetch('/kp/api/sample'); if (!r.ok) throw Error('Тестовый PDF недоступен.'); addFiles([new File([await r.blob()], 'Тестовое КП.pdf', { type:'application/pdf' })]) }
  catch (problem) { error.value = problem.message }
}
async function encode(file) {
  const bytes = new Uint8Array(await file.arrayBuffer()); let binary = ''
  for (let i=0; i<bytes.length; i+=32768) binary += String.fromCharCode(...bytes.subarray(i,i+32768))
  return { name: fileName(file), pdf: btoa(binary) }
}
function startTimer(kind, start = Date.now()) {
  if (disposed) return
  operation.value = kind; busy.value = true
  const update = () => { elapsed.value = Math.max(0, Math.floor((Date.now()-start)/1000)) }
  update(); clearInterval(timer); timer = setInterval(update, 1000)
}
function finish() { busy.value = false; operation.value = ''; pendingMessage.value = ''; clearInterval(timer); clearTimeout(poller) }
async function restore() {
  const { job } = await request('jobs/current')
  if (!job || disposed) return false
  jobId.value = job.id; status.value = job; selectedDocument.value = null
  if (job.busy) {
    files.value = []
    pendingMessage.value = job.pending_message || ''
    startTimer(job.operation, job.started_at * 1000)
    clearTimeout(poller); poller = setTimeout(poll, 1500)
  } else {
    finish()
  }
  return true
}
async function stop() {
  if (!jobId.value || stopping.value || status.value?.stop_requested) return
  stopping.value = true
  try {
    status.value = await request(`jobs/${jobId.value}/stop`, {})
  } catch (problem) { error.value = problem.message }
  finally { stopping.value = false }
}
async function poll() {
  if (disposed) return
  try {
    const result = await request('jobs/' + jobId.value)
    if (disposed) return
    status.value = result
    if (!result.busy) {
      if (operation.value === 'chat' && result.error) chatError.value = result.error
      if (operation.value === 'files') files.value = []
      finish(); return
    }
    error.value = ''
  } catch (problem) {
    if (disposed) return
    if (operation.value === 'chat') chatError.value = problem.message; else error.value = problem.message
    if (problem.status === 404) { finish(); return }
  }
  if (!disposed) poller = setTimeout(poll, 1500)
}
async function start() {
  if (!ready.value || !files.value.length || busy.value) return
  error.value = ''; chatError.value = ''; status.value = null; selectedDocument.value = null; startTimer('files')
  try {
    const payload = []
    for (const file of files.value) payload.push(await encode(file))
    const response = await request('jobs', { files:payload, route_destination:routeDestination.value.trim() })
    routeDestination.value = ''; jobId.value = response.id; files.value = []; await poll()
  } catch (problem) {
    error.value = problem.message; finish()
    try { await restore() } catch { /* The original error remains visible. */ }
  }
}
async function refine() {
  if (!message.value.trim() || !status.value?.rows.length || busy.value || !ready.value) return
  error.value = ''; chatError.value = ''; pendingMessage.value = message.value.trim(); startTimer('chat')
  try { await request(`jobs/${jobId.value}/refine`, {message:pendingMessage.value}); message.value = ''; await poll() }
  catch (problem) { chatError.value=problem.message; finish() }
}
</script>

<template>
  <section class="mx-auto w-full max-w-[1440px] px-4 py-6 sm:px-8 sm:py-10">
    <UButton to="/" icon="i-lucide-arrow-left" color="neutral" variant="ghost">Все инструменты</UButton>
    <h1 class="mt-5 text-[30px] font-bold leading-tight tracking-[-0.035em] text-highlighted sm:text-4xl">Обработка КП</h1>
    <p class="mt-3 text-base text-muted">Извлечение материалов из коммерческих предложений и подготовка таблицы для КАЦ.</p>
    <div class="mt-8 grid items-start gap-6 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
      <UCard>
        <template #header><h2 class="text-xl font-semibold text-highlighted">Коммерческие предложения</h2></template>
        <div class="rounded-lg border border-dashed p-5 text-center transition-colors" :class="dragActive ? 'border-primary bg-primary/10' : 'border-accented hover:border-primary/60'" @dragenter.prevent="dragActive = !busy" @dragover.prevent="dragActive = !busy" @dragleave.prevent="dragActive = false" @drop.prevent="dragActive=false; addFiles($event.dataTransfer.files)">
          <div class="flex justify-center"><UIcon name="i-lucide-upload" class="size-7 text-primary transition-transform" :class="dragActive ? '-translate-y-1 scale-110' : ''"/></div><p class="mt-2 font-semibold">{{ dragActive ? 'Отпустите файлы здесь' : 'Перетащите PDF сюда' }}</p><p class="mt-1 text-sm text-muted">До 100 файлов · 15 МБ на файл · 100 МБ суммарно</p>
          <div class="mt-4 flex flex-wrap justify-center gap-2">
            <UButton as="label" color="neutral" variant="outline" icon="i-lucide-file-text" :disabled="busy" class="cursor-pointer">Выбрать PDF<input type="file" accept=".pdf,application/pdf" multiple class="sr-only" :disabled="busy" @change="addFiles($event.target.files); $event.target.value=''" /></UButton>
            <UButton as="label" color="neutral" variant="outline" icon="i-lucide-folder-open" :disabled="busy" class="cursor-pointer">Выбрать папку<input type="file" webkitdirectory multiple class="sr-only" :disabled="busy" @change="addFiles($event.target.files); $event.target.value=''" /></UButton>
          </div>
          <UButton class="mt-3" variant="link" color="neutral" :disabled="busy" @click="useSample">Добавить тестовый КП</UButton>
        </div>
        <div v-if="files.length" class="mt-4 rounded-lg border border-default">
          <div class="flex items-center justify-between gap-2 border-b border-default p-3 text-sm"><span class="font-semibold">{{ files.length }} PDF · {{ (totalSize / 1024 / 1024).toFixed(2) }} МБ</span><UButton size="xs" color="neutral" variant="ghost" :disabled="busy" @click="files=[]">Очистить</UButton></div>
          <ul class="max-h-60 divide-y divide-default overflow-auto"><li v-for="(file,i) in files" :key="i" class="flex items-center gap-3 p-3 text-sm"><UIcon name="i-lucide-file-text" class="size-5 shrink-0 text-muted"/><span class="min-w-0 flex-1 break-all">{{ fileName(file) }}</span><UButton icon="i-lucide-x" color="neutral" variant="ghost" size="xs" :disabled="busy" aria-label="Удалить файл" @click="files.splice(i,1)"/></li></ul>
        </div>
        <UFormField class="mt-4" label="Общий адрес объекта для транспортных схем" description="Необязательно. Заполните, только если все поставки идут в одну точку. Этот адрес заменит адреса доставки в Excel для маршрутов. Исходные данные останутся в примечаниях.">
          <UInput v-model="routeDestination" class="w-full" maxlength="400" :disabled="busy" placeholder="Кемеровская область, г. Кемерово, ул. Автозаводская, 6" />
        </UFormField>
        <template #footer><div class="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between"><div class="min-w-0 flex-1" role="status"><div v-if="operation === 'files'" class="flex items-center gap-3 rounded-lg border border-default bg-muted p-3"><div class="relative grid size-11 shrink-0 place-items-center rounded-full border-2 border-primary/20"><UIcon name="i-lucide-file-text" class="size-5 text-primary"/><span class="absolute inset-[-2px] rounded-full border-2 border-transparent border-t-primary motion-safe:animate-spin"/></div><div class="min-w-0 flex-1"><div class="flex items-center justify-between gap-2 text-sm"><span class="font-semibold">{{ status?.stop_requested ? 'Остановка: завершение текущих операций' : status ? `${status.done} из ${status.total} обработано` : 'Подготовка PDF' }}</span><span class="shrink-0 text-xs tabular-nums text-muted">{{ timeLabel }}</span></div><p v-if="status && !status.stop_requested" class="mt-1 text-xs text-muted">{{ runningDocuments }} в обработке · {{ waitingDocuments }} в очереди</p><div class="mt-2 flex flex-wrap gap-1" aria-hidden="true"><span v-for="i in (status?.total || files.length)" :key="i" class="h-1.5 min-w-2 flex-1 rounded-full" :class="documents[i-1]?.state === 'complete' ? 'bg-success' : documents[i-1]?.state === 'failed' ? 'bg-error' : documents[i-1]?.state === 'processing' ? 'bg-primary motion-safe:animate-pulse' : 'bg-accented'"/></div></div></div></div><UButton v-if="operation === 'files' && status?.busy" size="lg" color="neutral" variant="outline" icon="i-lucide-square" :disabled="stopping || status.stop_requested" @click="stop">{{ status.stop_requested ? 'Останавливается' : 'Остановить' }}</UButton><UButton size="lg" :disabled="!ready || !files.length || busy" @click="start">Считать КП</UButton></div></template>
      </UCard>
      <UCard>
        <template #header><h2 class="text-xl font-semibold text-highlighted">Что формируется</h2></template>
        <UAlert v-if="config && !config.configured" class="mb-4" color="warning" description="Модель не настроена. Доступна выгрузка текста без проверки цен."/>
        <div class="flex items-center gap-2"><UIcon name="i-lucide-file-spreadsheet" class="size-5 text-primary"/><h3 class="font-semibold">Материалы для КАЦ</h3></div>
        <ul class="mt-2 divide-y divide-default text-sm text-muted"><li v-for="column in columns" :key="column" class="py-2">{{ column }}</li></ul>
        <div class="mt-5 border-t border-default pt-4"><div class="flex items-center gap-2"><UIcon name="i-lucide-file-spreadsheet" class="size-5 text-primary"/><h3 class="font-semibold">Адреса для транспортных схем</h3></div><ul class="mt-2 divide-y divide-default text-sm text-muted"><li v-for="column in ['Адрес отправления', 'Адрес объекта', 'Примечание']" :key="column" class="py-2">{{ column }}</li></ul></div>
        <details class="mt-5 border-t border-default pt-4 text-sm">
          <summary class="flex cursor-pointer items-center gap-2 font-semibold"><UIcon name="i-lucide-info" class="size-5 text-primary"/>Как работает обработка</summary>
          <ul class="mt-3 list-disc space-y-2 pl-5 text-muted">
            <li>До {{ config?.file_workers || 4 }} КП одновременно на всех пользователей. Свободные места распределяются равномерно, по мере завершения файлов.</li>
            <li>Можно закрыть или обновить страницу. При возвращении активная сессия восстановится.</li>
            <li>При остановке текущие операции завершаются, готовые результаты доступны для скачивания.</li>
            <li>Читаемые PDF сначала обрабатывает модель. На сканах программа распознаёт текст. Если модель недоступна, можно скачать Excel с текстом по страницам без проверки цен.</li>
            <li>После завершения список загрузки очищается. Последний результат доступен в течение часа.</li>
          </ul>
        </details>
      </UCard>
    </div>
    <UAlert v-if="error" class="mt-6" color="error" :description="error"/>
    <UCard v-if="status" class="mt-6">
      <template #header><div class="flex flex-wrap items-center justify-between gap-3"><div><h2 class="text-xl font-semibold">Результат обработки</h2><p class="mt-1 text-sm text-muted">{{ status.rows.length }} позиций · {{ status.done }} из {{ status.total }} PDF<span v-if="status.revision > 1"> · Версия {{ status.revision }}</span></p></div><div class="flex flex-wrap gap-2"><UButton v-if="status.total > 1 && readyDocuments" :to="`/kp/api/jobs/${jobId}/archive`" external download color="neutral" variant="outline" size="lg"><UIcon name="i-lucide-file-archive" class="size-5"/>Скачать отдельные (ZIP)</UButton><UButton v-if="status.rows.length && status.revision && !status.busy" :to="`/kp/api/jobs/${jobId}/xlsx`" external download icon="i-lucide-download" size="lg">{{ status.total > 1 ? 'Скачать сводный Excel' : 'Скачать Excel' }}</UButton></div></div></template>
      <UAlert v-if="status.stop_requested && status.operation === 'files'" class="mb-4" color="warning" :description="status.busy ? 'Остановка запрошена. Текущие операции завершаются, новые КП не запускаются.' : 'Обработка остановлена. Готовые результаты можно скачать.'"/>
      <UAlert v-if="status.error && !chatError" color="warning" :description="status.error"/>
      <div v-if="status.warnings.length" class="mb-4 rounded-lg border border-warning/30 bg-warning/5 p-3 text-sm"><h3 class="font-semibold">Замечания</h3><ul class="mt-2 list-disc space-y-1 pl-5"><li v-for="warning in status.warnings" :key="warning">{{ warning }}</li></ul></div>
      <div v-if="!status.busy && status.documents?.some(d=>d.sha256)" class="mb-5 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-default p-3"><div><h3 class="font-semibold">Данные для согласования поставщиков</h3><p class="text-sm text-muted">Реквизиты, адрес склада и привязка к исходному PDF.</p></div><UButton :to="{path:'/supplier-approval',query:{package:jobId}}" icon="i-lucide-arrow-right" color="neutral" variant="outline">Перейти к согласованию</UButton></div>
      <div v-if="routes.length && !status.busy" class="mb-5 overflow-hidden rounded-lg border border-default">
        <div class="flex flex-wrap items-center justify-between gap-3 border-b border-default p-3"><div><h3 class="font-semibold">Адреса для транспортных схем</h3><p class="mt-1 text-xs text-muted">{{ routes.length }} строк · {{ routes.filter(r => !r[0] || !r[1]).length }} с неполным адресом</p></div><UButton :to="`/kp/api/jobs/${jobId}/routes`" external download icon="i-lucide-download" color="neutral" variant="outline">Скачать адреса Excel</UButton></div>
        <div class="overflow-auto"><table class="w-full min-w-[560px] text-left text-sm"><thead class="bg-muted"><tr><th v-for="column in routeHeaders" :key="column" class="p-3">{{ column }}</th></tr></thead><tbody class="divide-y divide-default"><tr v-for="(row,i) in routes" :key="i"><td v-for="(column,j) in routeHeaders" :key="column" class="p-3 align-top" :class="!row[j] && j<2 ? 'text-warning' : ''">{{ row[j] || (j<2 ? 'Не указан' : '') }}</td></tr></tbody></table></div>
        <p v-if="routes.some(r => !r[0] || !r[1])" class="border-t border-default p-3 text-xs text-warning">Дополните адреса в Excel или при загрузке в «Транспортные схемы».</p>
      </div>
      <div v-if="status.total > 1 || operation === 'files' || documents.some(d=>d.draft)" class="mb-5 overflow-hidden rounded-lg border border-default">
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-default p-3"><h3 class="font-semibold">Коммерческие предложения</h3><UButton :color="selectedDocument === null ? 'primary' : 'neutral'" :variant="selectedDocument === null ? 'solid' : 'outline'" size="sm" @click="selectedDocument=null"><UIcon name="i-lucide-file-spreadsheet" class="size-4"/>Все позиции</UButton></div>
        <div v-for="(doc,i) in documents" :key="i" class="flex flex-wrap items-center gap-3 border-b border-default p-3 last:border-b-0" :class="selectedDocument === i ? 'bg-muted' : ''">
          <div class="grid size-9 shrink-0 place-items-center rounded-lg" :class="doc.state === 'complete' && !doc.draft ? 'bg-success/10 text-success' : doc.state === 'failed' ? 'bg-error/10 text-error' : doc.state === 'processing' ? 'bg-primary/10 text-primary' : 'bg-muted text-muted'"><UIcon :name="doc.state === 'complete' && !doc.draft ? 'i-lucide-circle-check' : doc.state === 'failed' ? 'i-lucide-circle-alert' : doc.state === 'processing' ? 'i-lucide-loader-circle' : 'i-lucide-file-text'" class="size-5" :class="doc.state === 'processing' ? 'motion-safe:animate-spin' : ''"/></div>
          <div class="min-w-0 flex-1"><p class="break-all text-sm font-medium">{{ doc.name }}</p><p class="mt-1 text-xs text-muted">{{ doc.state === 'complete' && !doc.draft ? `${doc.rows.length} позиций` : doc.stage || 'В очереди' }}</p></div>
          <UButton v-if="doc.draft" :to="`/kp/api/jobs/${jobId}/draft/${i}`" external download icon="i-lucide-download" size="sm">Excel с текстом</UButton>
          <template v-if="doc.rows.length"><UButton :color="selectedDocument === i ? 'primary' : 'neutral'" :variant="selectedDocument === i ? 'solid' : 'outline'" icon="i-lucide-eye" size="sm" @click="selectedDocument=i">Просмотр</UButton><UButton :to="`/kp/api/jobs/${jobId}/documents/${i}`" external download color="neutral" variant="outline" icon="i-lucide-download" size="sm">Excel</UButton></template>
        </div>
        <p v-if="status.revision > 1" class="border-t border-default p-3 text-xs text-muted">Отдельные Excel содержат первичные результаты. Изменения через чат применяются к сводной таблице.</p>
      </div>
      <div v-if="previewRows.length" class="overflow-auto rounded-lg border border-default"><table class="w-full min-w-[1000px] text-left text-sm"><thead class="bg-muted"><tr><th v-for="column in columns" :key="column" class="border-b border-default p-3 font-semibold">{{ column }}</th></tr></thead><tbody class="divide-y divide-default"><tr v-for="(row,i) in previewRows" :key="i"><td v-for="(cell,j) in row" :key="j" class="p-3 align-top break-words" :class="j===0?'min-w-64':''">{{ cell ?? '' }}</td></tr></tbody></table></div>
      <p v-else-if="!busy" class="text-sm text-muted">Модель пока не вернула пригодные строки Excel. Посмотрите замечания и ответ модели.</p>
      <div v-if="status.rows.length" class="mt-6 border-t border-default pt-5">
        <h3 class="text-lg font-semibold">Вопросы и уточнения</h3>
        <p class="mt-1 text-sm text-muted">Задавайте вопросы по КП и просите изменить Excel в одном чате.</p>
        <div v-if="status.history.length" class="mt-4 space-y-4" role="log" aria-label="История чата">
          <div v-for="(item,index) in status.history" :key="index" class="space-y-2">
            <div class="ml-auto max-w-[85%] rounded-lg border border-default bg-muted p-3 text-sm whitespace-pre-wrap break-words"><p class="mb-1 text-xs font-semibold text-muted">Вы</p>{{ item.request }}</div>
            <div class="mr-auto max-w-[95%] rounded-lg border border-default p-3 text-sm whitespace-pre-wrap break-words"><p class="mb-1 text-xs font-semibold text-primary">Помощник</p>{{ item.answer || 'Таблица обновлена.' }}<p v-if="item.changed" class="mt-2 text-xs text-success">Excel обновлён · Версия {{ item.revision }}</p><p v-else class="mt-2 text-xs text-muted">Excel · Версия {{ item.revision }}</p></div>
          </div>
        </div>
        <div v-if="operation === 'chat'" class="mt-4 space-y-3" role="status" aria-live="polite">
          <div class="ml-auto max-w-[85%] rounded-lg border border-default bg-muted p-3 text-sm whitespace-pre-wrap break-words"><p class="mb-1 text-xs font-semibold text-muted">Вы</p>{{ pendingMessage }}</div>
          <div class="flex w-fit max-w-full items-center gap-3 rounded-lg border border-default bg-elevated p-3 text-sm"><div class="flex gap-1" aria-hidden="true"><span v-for="i in 3" :key="i" class="size-2 rounded-full bg-primary motion-safe:animate-bounce" :style="{ animationDelay: `${(i-1)*150}ms` }"/></div><span class="font-medium">Помощник анализирует запрос</span><span class="text-xs tabular-nums text-muted">{{ timeLabel }}</span></div>
        </div>
        <UAlert v-if="chatError" class="mt-3" color="warning" :description="chatError"/>
        <UTextarea v-model="message" placeholder="Задайте вопрос или опишите, что нужно исправить" class="mt-3 w-full" :rows="3" :disabled="busy" maxlength="3000" @keydown.ctrl.enter.prevent="refine"/>
        <div class="mt-3 flex justify-end"><UButton :disabled="busy || !message.trim() || !ready" @click="refine">Отправить</UButton></div>
      </div>
    </UCard>
  </section>
</template>
