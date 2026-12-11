<script setup>
import { computed, ref } from 'vue'

const file = ref(null)
const busy = ref(false)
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
  if (!file.value || busy.value) return
  const body = new FormData()
  body.append('document', file.value)
  busy.value = true
  page.value = 1
  result.value = null
  error.value = ''
  try {
    const response = await fetch('/pd/api/check', { method: 'POST', body })
    if (response.status === 401 || response.status === 403) throw new Error('Войдите в портал заново.')
    if (response.status === 413) throw new Error('Файл превышает лимит 64 МБ.')
    if (!(response.headers.get('content-type') || '').includes('application/json')) {
      throw new Error('Обработчик недоступен. Повторите позже.')
    }
    const data = await response.json()
    if (!response.ok) throw new Error(data.error)
    result.value = data
  } catch (problem) {
    error.value = problem.message
  } finally {
    busy.value = false
  }
}

function selectFile(selected) {
  if (busy.value) return
  file.value = selected ?? null
  result.value = null
  error.value = ''
}

const checks = [
  ['Стили и текст', 'Стили из шаблона, шрифты, уровни заголовков и интервалы.'],
  ['Обложка и титульный лист', 'Название объекта, размещение на листах и скрытая таблица изменений.'],
  ['Сведения об исполнителе', 'Текст по шаблону и оформление списка исполнителей.'],
  ['Таблицы', 'Подписи, стили ячеек, заливки, номера граф и перенос строк.'],
  ['Рисунки, формулы и ссылки', 'Подписи под рисунками, выравнивание формул и цели ссылок.'],
  ['Оглавление и колонтитулы', 'Номера страниц, разрывы и совпадение названия объекта с титулом.'],
]
</script>

<template>
  <section class="mx-auto w-full max-w-[1440px] px-4 py-6 sm:px-8 sm:py-10">
    <UButton to="/" icon="i-lucide-arrow-left" color="neutral" variant="ghost">Все инструменты</UButton>
    <div class="mt-5 flex flex-wrap items-center gap-3">
      <h1 class="text-[30px] font-bold leading-tight tracking-[-0.035em] sm:text-4xl text-highlighted">Оформление ПД</h1>
      <UBadge color="neutral" variant="subtle">Локальный тест</UBadge>
    </div>
    <p class="mt-3 text-base leading-relaxed text-muted">Проверка и исправление DOCX по шаблону КДФП</p>

    <div class="mt-8 grid items-start gap-6 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
      <UCard>
        <template #header><h2 class="text-[22px] font-semibold text-highlighted">Документ для проверки</h2></template>
        <label @dragover.prevent @drop.prevent="selectFile($event.dataTransfer.files[0])" class="relative flex min-h-48 cursor-pointer flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-accented p-5 text-center hover:border-primary focus-within:ring-2 focus-within:ring-primary">
          <input type="file" accept=".docx" class="absolute inset-0 cursor-pointer opacity-0" aria-label="Выбрать документ DOCX" @change="selectFile($event.target.files?.[0]); $event.target.value = ''">
          <UIcon name="i-lucide-upload" class="size-6 text-primary" />
          <span class="max-w-full break-all font-semibold">{{ file?.name || 'Выбрать файл DOCX' }}</span>
          <span class="text-sm text-muted">{{ file ? 'Нажмите, чтобы выбрать другой файл' : 'или перетащите один файл сюда' }}</span>
        </label>
        <template #footer>
          <div class="flex justify-end">
            <UButton icon="i-lucide-play" size="lg" :disabled="!file" :loading="busy" @click="runCheck">Проверить и исправить</UButton>
          </div>
        </template>
      </UCard>

      <UCard>
        <template #header><h2 class="text-[22px] font-semibold text-highlighted">Что проверяем</h2></template>
        <table class="w-full text-left text-sm">
          <tbody class="divide-y divide-default">
            <tr v-for="[area, details] in checks" :key="area" class="align-top">
              <th scope="row" class="w-2/5 py-2.5 pr-3 font-semibold text-highlighted">{{ area }}</th>
              <td class="py-2.5 text-muted">{{ details }}</td>
            </tr>
          </tbody>
        </table>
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
          <div class="rounded-lg border border-default bg-muted p-2 sm:p-3">
            <img :key="page" class="mx-auto max-h-[58vh] w-auto max-w-full border border-default"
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
