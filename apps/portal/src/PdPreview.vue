<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'

const file = ref(null)
const vision = ref(false)
const verdicts = { ok: 'ИИ считает вёрстку допустимой', issue: 'ИИ заметил проблему', uncertain: 'ИИ не уверен' }
const visual = computed(() => result.value?.visual)
const reports = ref([])
const historyError = ref('')
const historyLoading = ref(false)
async function showHistory(event) {
  if (!event.target.open || historyLoading.value) return
  historyLoading.value = true
  historyError.value = ''
  reports.value = []
  try {
    const response = await fetch('/pd/api/vision/history', { cache: 'no-store' })
    if (!response.ok) throw new Error()
    reports.value = (await response.json()).reports
  } catch {
    historyError.value = 'Не удалось получить историю. Закройте и снова откройте список.'
  } finally {
    historyLoading.value = false
  }
}
function tokenLabel(tokens) {
  const labels = { input: 'вход', output: 'выход', reasoning: 'из них на анализ', total: 'всего' }
  const counts = Object.entries(labels).filter(([key]) => tokens[key] != null)
  return counts.length ? 'Токены · ' + counts.map(([key, text]) => text + ' ' + tokens[key]).join(' · ')
    : 'Сервис не вернул расход токенов'
}
const busy = ref(false)
const elapsed = ref(0)
const active = ref(null)
const stopping = ref(false)
const stopped = ref(false)
const occupied = computed(() => busy.value || !!active.value)
let timer
let poller
let polling = false
let seenCompletion

async function refreshCheckStatus() {
  if (polling) return
  polling = true
  try {
    const response = await fetch('/pd/api/check/status', { cache: 'no-store' })
    if (!response.ok) return
    const status = await response.json()
    if (!status.active && stopping.value) {
      stopped.value = true
      stopping.value = false
    }
    active.value = status.active ? status : null
    if (status.completed && status.completed !== seenCompletion && !busy.value) {
      const completed = await fetch('/pd/api/check/latest', { cache: 'no-store' })
      if (completed.ok && !busy.value) {
        const { id, result: report } = await completed.json()
        if (id !== status.completed || busy.value) return
        seenCompletion = id
        if (report.cancelled) stopped.value = true
        else if (report.error) error.value = report.error
        else {
          page.value = 1
          result.value = report
        }
      }
    }
  } catch {
    // A transient connection failure must not clear an active check.
  } finally {
    polling = false
  }
}

async function stopCheck() {
  if (!active.value?.own || stopping.value || active.value.stopping) return
  stopping.value = true
  try {
    const response = await fetch(`/pd/api/check/${active.value.id}/cancel`, { method: 'POST' })
    if (!response.ok) {
      stopping.value = false
      if (response.status !== 404 && response.status !== 409) {
        throw new Error('Не удалось остановить проверку. Повторите попытку.')
      }
    }
  } catch (problem) {
    stopping.value = false
    error.value = problem.message
  } finally {
    await refreshCheckStatus()
  }
}

onMounted(() => {
  refreshCheckStatus()
  poller = setInterval(refreshCheckStatus, 1500)
})
const elapsedLabel = computed(() => {
  const total = active.value?.elapsed ?? elapsed.value
  const minutes = Math.floor(total / 60)
  const seconds = total % 60
  return minutes ? `${minutes} мин ${seconds} с` : `${seconds} с`
})
onUnmounted(() => {
  clearInterval(timer)
  clearInterval(poller)
})
const result = ref(null)
const error = ref('')
const blockers = computed(() => (result.value?.findings ?? []).filter(
  finding => ['нужно решение', 'не проверено', 'можно исправить', 'ошибка'].includes(finding.status),
))
const changes = computed(() => (result.value?.findings ?? []).filter(
  finding => finding.status === 'исправлено',
))

const page = ref(1)
async function runCheck() {
  if (!file.value || occupied.value) return
  const body = new FormData()
  body.append('document', file.value)
  if (vision.value) body.append('vision', '1')
  busy.value = true
  stopped.value = false
  elapsed.value = 0
  const started = Date.now()
  timer = setInterval(() => {
    elapsed.value = Math.floor((Date.now() - started) / 1000)
  }, 1000)
  page.value = 1
  result.value = null
  error.value = ''
  try {
    const response = await fetch('/pd/api/check?background=1', { method: 'POST', body })
    if (response.status === 401 || response.status === 403) throw new Error('Войдите в портал заново.')
    if (response.status === 413) throw new Error('Файл превышает лимит 1 ГиБ.')
    if (!(response.headers.get('content-type') || '').includes('application/json')) {
      throw new Error('Обработчик недоступен. Повторите позже.')
    }
    const data = await response.json()
    if (!response.ok) throw new Error(data.error)
    if (data.accepted) {
      active.value = { id: data.id, own: true, stage: 'Чтение документа', step: 'template', file: file.value.name }
    }
  } catch (problem) {
    error.value = problem.message
  } finally {
    clearInterval(timer)
    busy.value = false
    refreshCheckStatus()
  }
}

function selectFile(selected) {
  if (occupied.value) return
  stopped.value = false
  file.value = selected ?? null
  result.value = null
  error.value = ''
}

const checks = [
  ['template', 'Шаблон и оформление', 'Стили, шрифты, заголовки, списки, заливки таблиц, подписи рисунков и формулы.'],
  ['titles', 'Титулы и служебные страницы', 'Обложка, титульный лист, таблица изменений, сведения и список исполнителей.'],
  ['references', 'Нумерация и ссылки', 'Номера таблиц и цели перекрёстных ссылок.'],
  ['tables', 'Разбивка таблиц', 'Ширина по полям раздела, переносы, шапки и номера граф на листах продолжения.'],
  ['visual', 'Визуальный контроль', 'Заполнение листов, переносы, выход таблиц за поля, наложение текста и обрезка строк.'],
  ['contents', 'Оглавление', 'Сверка номеров страниц с расположением заголовков.'],
  ['release', 'Итоговая проверка', 'Границы страниц, колонтитулы и предпросмотр документа.'],
]
const activeStep = computed(() => checks.findIndex(([id]) => id === active.value?.step))
</script>

<template>
  <section class="mx-auto w-full max-w-[1440px] px-4 py-6 sm:px-8 sm:py-10">
    <UButton to="/" icon="i-lucide-arrow-left" color="neutral" variant="ghost">Все инструменты</UButton>
    <div class="mt-5 flex flex-wrap items-center gap-3">
      <h1 class="text-[30px] font-bold leading-tight tracking-[-0.035em] sm:text-4xl text-highlighted">Оформление ПД</h1>
    </div>
    <p class="mt-3 text-base leading-relaxed text-muted">Проверка и исправление DOCX по шаблону КДФП.</p>

    <div class="mt-8 grid items-start gap-6 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
      <UCard>
        <template #header><h2 class="text-[22px] font-semibold text-highlighted">Документ для проверки</h2></template>
        <label @dragover.prevent @drop.prevent="selectFile($event.dataTransfer.files[0])" class="relative flex min-h-48 cursor-pointer flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-accented p-5 text-center hover:border-primary focus-within:ring-2 focus-within:ring-primary">
          <input type="file" accept=".docx" :disabled="occupied" class="absolute inset-0 cursor-pointer opacity-0" aria-label="Выбрать документ DOCX" @change="selectFile($event.target.files?.[0]); $event.target.value = ''">
          <UIcon name="i-lucide-upload" class="size-6 text-primary" />
          <span class="max-w-full break-all font-semibold">{{ file?.name || 'Выбрать файл DOCX' }}</span>
          <span class="text-sm text-muted">{{ file ? 'Нажмите, чтобы выбрать другой файл' : 'или перетащите один файл сюда' }}</span>
        </label>
        <label class="mt-4 flex items-start gap-3 text-sm">
          <input v-model="vision" type="checkbox" class="mt-1 size-4 accent-primary" :disabled="occupied">
          <span><strong>Уточнить спорные места с ИИ</strong>
            <span class="mt-1 block text-muted">Отправим в корпоративный Open WebUI до трёх спорных или сложных листов с соседними страницами. ИИ также проверит выборочные листы без замечаний. Перенос названия или строки таблицы применим только после повторной проверки вёрстки.</span>
          </span>
        </label>
        <template #footer>
          <div class="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div class="min-w-0 flex-1" role="status">
              <div v-if="occupied" class="max-w-sm rounded-lg bg-muted px-3 py-2">
                <div class="flex items-center gap-2 text-sm">
                  <UIcon name="i-lucide-loader-circle" class="size-4 shrink-0 text-primary motion-safe:animate-spin" />
                  <span class="font-medium text-highlighted">{{ stopping || active?.stopping
                    ? 'Остановка проверки…'
                    : active && !active.own ? 'Обработчик занят' : active?.stage || 'Отправка документа' }}</span>
                  <span class="ml-auto shrink-0 tabular-nums text-muted" aria-hidden="true">{{ elapsedLabel }}</span>
                </div>
                <p v-if="(stopping || active?.stopping) && active?.stage" class="mt-1 text-xs text-muted">
                  Текущий этап: {{ active.stage }}
                </p>
                <p v-if="active?.file" class="mt-1 truncate text-xs text-muted" :title="active.file">{{ active.file }}</p>
                <div class="mt-2 h-1 overflow-hidden rounded-full bg-accented" aria-hidden="true">
                  <div class="pd-progress h-full w-1/3 rounded-full bg-primary"></div>
                </div>
                <div v-if="active?.own && active.notices?.length" role="status"
                  class="mt-3 rounded-lg border border-warning/30 bg-warning/5 p-3 text-sm">
                  <p class="font-semibold text-highlighted">Предварительные замечания</p>
                  <ul class="mt-1 list-disc space-y-1 pl-4 [overflow-wrap:anywhere]">
                    <li v-for="notice in active.notices" :key="notice">{{ notice }}</li>
                  </ul>
                  <p class="mt-2 text-xs text-muted">Обработка продолжается. Исправленные замечания уйдут из итогового списка.</p>
                </div>
              </div>
              <p v-else-if="stopped" class="text-sm text-muted">Проверка остановлена.</p>
            </div>
            <UButton v-if="active?.own" icon="i-lucide-square" color="neutral" variant="outline" size="lg"
              :disabled="stopping || active.stopping" @click="stopCheck">Остановить</UButton>
            <UButton size="lg" class="shrink-0 self-end justify-center sm:self-auto"
              :disabled="!file || occupied" @click="runCheck">Проверить и исправить</UButton>
          </div>
        </template>
      </UCard>

      <UCard>
        <template #header><h2 class="text-[22px] font-semibold text-highlighted">Что проверяем</h2></template>
        <ol class="divide-y divide-default text-sm">
          <li v-for="([id, area, details], index) in checks" :key="id"
            :aria-current="index === activeStep ? 'step' : undefined"
            class="flex items-start gap-3 px-2 py-2.5"
            :class="index === activeStep ? 'rounded-md bg-primary/10' : ''">
            <UIcon v-if="index === activeStep" name="i-lucide-loader-circle"
              class="mt-0.5 size-4 shrink-0 text-primary motion-safe:animate-spin" aria-hidden="true" />
            <UIcon v-else-if="index < activeStep" name="i-lucide-check"
              class="mt-0.5 size-4 shrink-0 text-muted" aria-hidden="true" />
            <span v-else class="w-4 shrink-0 text-center tabular-nums text-muted" aria-hidden="true">{{ index + 1 }}</span>
            <div class="min-w-0">
              <p class="font-semibold" :class="index === activeStep ? 'text-primary' : 'text-highlighted'">{{ area }}</p>
              <p class="mt-0.5 text-muted">{{ details }}</p>
            </div>
          </li>
        </ol>
      </UCard>
    </div>

    <UAlert v-if="error" class="mt-6" color="error" :description="error" />
    <UCard v-if="result" class="mt-6">
      <template #header>
        <div class="flex flex-wrap items-start justify-between gap-4">
          <div class="min-w-0">
            <h2 class="text-xl font-semibold">Результат проверки</h2>
            <p class="mt-1 break-words text-sm text-muted">{{ result.file }} · {{ result.pages }} стр.</p>
          </div>
          <UButton v-if="result.download" :to="result.download" external download icon="i-lucide-download">
            Скачать исправленный DOCX
          </UButton>
        </div>
      </template>
      <UAlert v-if="result.download && result.release_blocked" color="warning" variant="subtle" class="mb-5"
        title="Документ обработан с замечаниями"
        description="Файл доступен для скачивания. Проверьте оставшиеся замечания перед использованием." />
      <UAlert v-if="!result.download" color="warning" variant="subtle" class="mb-5"
        title="Скачивание пока недоступно"
        description="Проверка выявила обязательные замечания. Предпросмотр доступен ниже." />
      <div class="grid items-start gap-6 lg:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
        <section v-if="result.job" class="min-w-0">
          <h3 class="font-semibold">Предпросмотр документа</h3>
          <div class="my-3 flex flex-wrap items-center justify-between gap-2 text-sm">
            <UButton color="neutral" variant="outline" :disabled="page === 1" @click="page--">Назад</UButton>
            <span>Лист {{ page }} из {{ result.pages }}</span>
            <UButton color="neutral" variant="outline" :disabled="page === result.pages" @click="page++">Далее</UButton>
          </div>
          <div class="flex h-[58vh] items-center justify-center overflow-hidden rounded-lg border border-default bg-muted p-2 sm:p-3">
            <img class="block max-h-full max-w-full object-contain"
              :src="'/pd/api/jobs/' + result.job + '/page/' + page" :alt="'Лист ' + page">
          </div>
        </section>
        <section class="min-w-0">
          <div v-if="visual" class="mb-5 rounded-lg border border-default p-4 text-sm">
            <h3 class="flex items-center gap-2 text-base font-semibold"><UIcon name="i-lucide-scan-eye" class="size-5 text-primary" />Визуальный контроль</h3>
            <p class="my-2">Листов {{ result.pages }} · Исправлено {{ visual.fixed.length }} · Проверить {{ visual.issues.length }}</p>
            <div class="rounded-md bg-muted p-3" role="status">
              <strong>ИИ {{ visual.ai.model }} · Запросов {{ visual.ai.attempted }} · Ответов {{ visual.ai.received ?? visual.ai.answered }} · Заключений {{ visual.ai.answered }}</strong>
              <p class="mt-1 text-muted">{{ visual.ai.message }}</p>
              <details :key="result.job" class="mt-2" @toggle="showHistory">
                <summary class="cursor-pointer font-semibold text-primary">Ответы ИИ и расход токенов</summary>
                <p class="mt-2 text-xs text-muted">Ваши недавние проверки с ИИ на этом портале. Доступны до 30 минут.</p>
                <p v-if="historyLoading" class="mt-2">Загружаем отчёты…</p>
                <p v-else-if="historyError" class="mt-2">{{ historyError }}</p>
                <p v-else-if="!reports.length" class="mt-2">Сохранённых отчётов нет.</p>
                <details v-for="(report, index) in reports" :key="report.time" :open="index === 0" class="mt-2 border-t border-default pt-2">
                  <summary class="cursor-pointer break-words font-semibold">{{ new Date(report.time * 1000).toLocaleTimeString('ru-RU') }} · {{ report.file }}</summary>
                  <p class="mt-1 break-words text-xs text-muted">{{ report.ai.model }} · Запросов {{ report.ai.attempted }} · Заключений {{ report.ai.answered }}</p>
                  <p v-if="!report.ai.attempts.length" class="mt-1">{{ report.ai.message }}</p>
                  <div v-for="(attempt, j) in report.ai.attempts" :key="j" class="mt-2 rounded-md bg-default p-3">
                    <strong>Лист {{ attempt.page }} · {{ attempt.attempt === 1 ? 'Первый запрос' : 'Повтор' }}</strong>
                    <p class="my-1 text-xs text-muted">Лимит {{ attempt.limit }} · {{ tokenLabel(attempt.tokens) }}</p>
                    <p class="break-words">{{ attempt.finding }}</p>
                    <p v-if="attempt.error" class="mt-2 font-semibold">{{ attempt.error }}</p>
                    <p v-if="attempt.reason" class="mt-2 break-words">{{ verdicts[attempt.status] }}. {{ attempt.reason }}</p>
                    <details v-if="attempt.answer" class="mt-2">
                      <summary class="cursor-pointer text-primary">Полный ответ модели</summary>
                      <p class="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-words text-sm">{{ attempt.answer }}</p>
                    </details>
                  </div>
                </details>
              </details>
            </div>
            <div v-for="(item, i) in [...visual.fixed, ...visual.issues]" :key="i" class="mt-3 border-t border-default pt-2">
              <strong v-if="!item.page">Исправлено · ширина таблицы</strong>
              <button v-else type="button" class="cursor-pointer font-semibold text-primary underline" @click="page = item.to || item.page">
                {{ item.kind === 'width' ? 'Исправлено · ширина таблицы на листе ' + item.page : item.to ? 'Исправлено · лист ' + item.page + ' → ' + item.to : item.last ? 'Проверить листы ' + item.page + '–' + item.last : 'Проверить лист ' + item.page }}
              </button>
              <p>{{ item.message }} {{ item.to && item.source !== 'verified' ? (item.kind === 'list' ? 'Пункт перенесён целиком.' : 'Заголовок перенесён к данным.') : '' }}</p>
              <p v-if="item.source === 'verified'" class="mt-1 font-semibold">По замечанию ИИ · перенос проверен повторно</p>
              <p v-if="item.verdict" class="mt-1 text-muted">{{ item.last ? 'Лист ' + item.page + '. ' : '' }}{{ verdicts[item.verdict] }}. {{ item.reason }}</p>
              <p v-else-if="item.ai_error" class="mt-1 text-muted">{{ item.ai_error }}</p>
              <p v-if="item.verdict === 'issue' && !item.to" class="mt-1">Правка не применена. Сверьте лист в предпросмотре.</p>
            </div>
            <details v-if="visual.accepted?.length" :key="'ok-' + result.job" class="mt-3 border-t border-default pt-2">
              <summary class="cursor-pointer font-semibold text-primary">Допустимое оформление ({{ visual.accepted.length }})</summary>
              <div v-for="(item, i) in visual.accepted" :key="i" class="mt-2">
                <button type="button" class="cursor-pointer font-semibold text-primary underline" @click="page = item.page">
                  Лист {{ item.page }} · {{ item.source === 'structure' ? 'Структура Word' : item.kind === 'audit' ? 'Независимая проверка ИИ' : 'Проверка замечания с ИИ' }}
                </button>
                <p>{{ item.reason || item.message }}</p>
              </div>
            </details>
            <details v-if="visual.unchecked?.length" :key="'skip-' + result.job" class="mt-3 border-t border-default pt-2">
              <summary class="cursor-pointer font-semibold">Выборочные листы без заключения ИИ ({{ visual.unchecked.length }})</summary>
              <p v-for="item in visual.unchecked" :key="item.page" class="mt-2">
                <button type="button" class="cursor-pointer text-primary underline" @click="page = item.page">Лист {{ item.page }}</button>
                · {{ item.ai_error || visual.ai.message }}
              </p>
            </details>
          </div>
          <h3 class="font-semibold">Замечания и непроверенные пункты</h3>
          <p v-if="!result.errors.length && !blockers.length" class="mt-2 text-sm text-muted">Других замечаний нет.</p>
          <ul v-if="result.errors.length" class="mt-2 list-disc space-y-1 pl-5 text-sm text-error">
            <li v-for="problem in result.errors" :key="problem">{{ problem }}</li>
          </ul>
          <ul v-if="blockers.length" class="mt-2 divide-y divide-default text-sm">
            <li v-for="(finding, index) in blockers" :key="index" class="break-words py-2">
              <strong>{{ finding.rule }} · {{ finding.status }}</strong>
              <p>{{ finding.where }} · {{ finding.before }}</p>
              <p class="text-muted">{{ finding.expected }}</p>
            </li>
          </ul>
          <details v-if="changes.length" class="mt-4 text-sm">
            <summary class="cursor-pointer font-semibold">Выполненные исправления ({{ changes.length }})</summary>
            <ul class="mt-2 divide-y divide-default">
              <li v-for="(finding, index) in changes" :key="index" class="break-words py-2">
                <strong>{{ finding.rule }}</strong>
                <p>{{ finding.where }} · {{ finding.expected }}</p>
              </li>
            </ul>
          </details>
        </section>
      </div>
    </UCard>
  </section>
</template>


<style scoped>
.pd-progress {
  animation: pd-progress 1.8s ease-in-out infinite alternate;
}

@keyframes pd-progress {
  from { transform: translateX(0); }
  to { transform: translateX(200%); }
}

@media (prefers-reduced-motion: reduce) {
  .pd-progress { animation: none; }
}
</style>
