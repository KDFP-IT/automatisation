<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'

const file = ref(null)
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
  ['tables', 'Разбивка таблиц', 'Переносы, шапки и номера граф на листах продолжения.'],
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
          <h3 class="font-semibold">Замечания и непроверенные пункты</h3>
          <p v-if="!result.errors.length && !blockers.length" class="mt-2 text-sm text-muted">Замечаний нет.</p>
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
