<script setup>
import { computed, onUnmounted, ref } from 'vue'

const mode = ref('batch')
const file = ref(null)
const role = ref('Заместитель Главы города, начальник управления городского развития')
const signatory = ref('Н.Ю. Хаблюк')
const origin = ref('')
const destination = ref('')
const busy = ref(false)
const error = ref('')
const batch = ref(null)
const route = ref(null)
const elapsed = ref(0)
let timer
let poller
let startedAt
let jobId
let disposed = false

const ready = computed(() => mode.value === 'batch'
  ? file.value && role.value.trim() && signatory.value.trim()
  : origin.value.trim() && destination.value.trim())
const progress = computed(() => batch.value?.total ? Math.round(batch.value.done / batch.value.total * 100) : 0)
const duration = computed(() => `${Math.floor(elapsed.value / 60)} мин ${elapsed.value % 60} с`)
const stage = computed(() => mode.value === 'manual' ? 'Построение маршрута'
  : !batch.value ? 'Чтение Excel' : batch.value.done < batch.value.total ? 'Расчёт маршрутов' : 'Формирование Word')
const maps = computed(() => route.value?.combined_legs?.map(leg => ({
  title: leg.mode, address: `${leg.from} → ${leg.to}`, km: `${leg.km} км`, url: `/transport/files/${encodeURIComponent(leg.image.split(/[\\/]/).pop())}`
})) ?? [])

function selectMode(value) {
  if (busy.value) return
  mode.value = value
  error.value = ''
}

function selectFile(selected) {
  if (busy.value || !selected) return
  error.value = ''
  if (!selected.name.toLowerCase().endsWith('.xlsx') || selected.size > 5 * 1024 * 1024) {
    error.value = 'Выберите файл Excel (.xlsx) размером до 5 МБ.'
    return
  }
  file.value = selected
  batch.value = null
}

async function json(response) {
  const data = await response.json().catch(() => null)
  if (!response.ok || !data) {
    throw new Error(typeof data?.detail === 'string' ? data.detail : 'Сервис маршрутов временно недоступен. Повторите попытку.')
  }
  return data
}

function finish() {
  busy.value = false
  clearInterval(timer)
  clearTimeout(poller)
}

async function poll() {
  if (disposed) return
  try {
    const response = await fetch(`/transport/batch/${jobId}`, { headers: { Accept: 'application/json' }, cache: 'no-store' })
    if (response.status === 401 || response.status === 403 || response.status === 404) {
      finish()
      throw new Error('Расчёт недоступен. Войдите в портал и запустите его заново.')
    }
    batch.value = await json(response)
    error.value = ''
    if (batch.value.finished) {
      finish()
      return
    }
  } catch (problem) {
    if (disposed) return
    error.value = problem.message
    // Continue polling after temporary transport/network errors.
    if (!busy.value) return
  }
  if (!disposed) poller = setTimeout(poll, 2000)
}

async function start() {
  if (!ready.value || busy.value) return
  busy.value = true
  error.value = ''
  elapsed.value = 0
  startedAt = Date.now()
  timer = setInterval(() => { elapsed.value = Math.floor((Date.now() - startedAt) / 1000) }, 1000)
  try {
    if (mode.value === 'batch') {
      batch.value = null
      const body = new FormData()
      body.append('workbook', file.value)
      body.append('role', role.value.trim())
      body.append('signatory', signatory.value.trim())
      const data = await json(await fetch('/transport/batch', { method: 'POST', body, headers: { Accept: 'application/json' } }))
      jobId = data.id
      await poll()
    } else {
      route.value = null
      route.value = await json(await fetch('/transport/api/route', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ address_from: origin.value.trim(), address_to: destination.value.trim() })
      }))
      finish()
    }
  } catch (problem) {
    error.value = problem.message
    finish()
  }
}

onUnmounted(() => { disposed = true; finish() })
</script>

<template>
  <section class="mx-auto w-full max-w-[1440px] px-4 py-6 sm:px-8 sm:py-10">
    <UButton to="/" icon="i-lucide-arrow-left" color="neutral" variant="ghost">Все инструменты</UButton>
    <h1 class="mt-5 text-[30px] font-bold leading-tight tracking-[-0.035em] text-highlighted sm:text-4xl">Транспортные схемы КАЦ</h1>
    <p class="mt-3 text-base text-muted">Построение маршрутов доставки материалов и подготовка схем для согласования.</p>

    <div class="mt-6 flex flex-wrap gap-2" role="group" aria-label="Режим расчёта">
      <UButton :color="mode === 'batch' ? 'primary' : 'neutral'" :variant="mode === 'batch' ? 'solid' : 'outline'" icon="i-lucide-file-spreadsheet" :disabled="busy" :aria-pressed="mode === 'batch'" @click="selectMode('batch')">Из Excel</UButton>
      <UButton :color="mode === 'manual' ? 'primary' : 'neutral'" :variant="mode === 'manual' ? 'solid' : 'outline'" icon="i-lucide-route" :disabled="busy" :aria-pressed="mode === 'manual'" @click="selectMode('manual')">По двум адресам</UButton>
    </div>

    <div class="mt-6 grid items-start gap-6 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
      <UCard>
        <template #header><h2 class="text-xl font-semibold text-highlighted">{{ mode === 'batch' ? 'Файл маршрутов' : 'Адреса маршрута' }}</h2></template>
        <form id="transport-form" class="space-y-5" @submit.prevent="start">
          <template v-if="mode === 'batch'">
            <label @dragover.prevent @drop.prevent="selectFile($event.dataTransfer.files[0])" class="relative flex min-h-40 cursor-pointer flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-accented p-5 text-center hover:border-primary focus-within:ring-2 focus-within:ring-primary" :class="busy ? 'opacity-60' : ''">
              <input type="file" accept=".xlsx" :disabled="busy" class="absolute inset-0 cursor-pointer opacity-0" aria-label="Выбрать Excel" @change="selectFile($event.target.files?.[0]); $event.target.value = ''">
              <UIcon :name="file ? 'i-lucide-file-spreadsheet' : 'i-lucide-upload'" class="size-7 text-primary" />
              <span class="max-w-full break-all font-semibold">{{ file?.name || 'Выбрать файл Excel' }}</span>
              <span class="text-sm text-muted">{{ file ? `${(file.size / 1024).toFixed(1)} КБ · нажмите для замены` : 'или перетащите XLSX сюда · до 5 МБ' }}</span>
            </label>
            <div class="border-t border-default pt-4">
              <h3 class="mb-3 font-semibold text-highlighted">Реквизиты согласования</h3>
              <div class="space-y-3">
                <UFormField label="Должность согласующего" required><UInput v-model="role" class="w-full" :disabled="busy" maxlength="200" /></UFormField>
                <UFormField label="ФИО согласующего" required><UInput v-model="signatory" class="w-full" :disabled="busy" maxlength="120" /></UFormField>
              </div>
            </div>
          </template>
          <template v-else>
            <UFormField label="Адрес склада поставщика" required><UInput v-model="origin" class="w-full" :disabled="busy" placeholder="Город, улица, дом" /></UFormField>
            <UFormField label="Адрес объекта строительства" required><UInput v-model="destination" class="w-full" :disabled="busy" placeholder="Город, улица, дом" /></UFormField>
          </template>
        </form>
        <template #footer>
          <div class="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div class="min-w-0 flex-1" role="status">
              <div v-if="busy" class="rounded-lg bg-muted px-3 py-2">
                <div class="flex items-center gap-2 text-sm"><UIcon name="i-lucide-loader-circle" class="size-4 shrink-0 text-primary motion-safe:animate-spin"/><span class="font-medium">{{ stage }}</span><span class="ml-auto shrink-0 tabular-nums text-muted">{{ duration }}</span></div>
                <p v-if="batch && mode === 'batch'" class="mt-1 text-xs text-muted">{{ batch.done }} из {{ batch.total }} маршрутов</p>
                <div class="mt-2 h-1.5 overflow-hidden rounded-full bg-accented"><div class="h-full rounded-full bg-primary transition-all" :class="!batch || mode === 'manual' || progress === 100 ? 'transport-progress' : ''" :style="{ width: !batch || mode === 'manual' || progress === 100 ? '33%' : `${progress}%` }" /></div>
              </div>
            </div>
            <UButton type="submit" form="transport-form" size="lg" :disabled="!ready || busy" class="shrink-0 self-end justify-center sm:self-auto">{{ mode === 'batch' ? 'Рассчитать маршруты' : 'Построить маршрут' }}</UButton>
          </div>
        </template>
      </UCard>
      <UCard>
        <template #header><h2 class="text-xl font-semibold text-highlighted">{{ mode === 'batch' ? 'Требования к Excel' : 'Правила расчёта' }}</h2></template>
        <div v-if="mode === 'batch'" class="space-y-3 text-sm">
          <p>Лист <strong>«Маршруты»</strong>, до 30 строк с адресами.</p>
          <div class="overflow-hidden rounded-lg border border-default"><table class="w-full text-left"><thead class="bg-muted"><tr><th class="p-3">Столбец</th><th class="p-3">Заполнение</th></tr></thead><tbody class="divide-y divide-default"><tr v-for="(column, i) in ['Адрес отправления', 'Адрес объекта', 'Поставщик', 'Материал', 'Примечание']" :key="column"><td class="p-3">{{ column }}</td><td class="p-3 text-muted">{{ i < 2 ? 'Обязательно' : 'По возможности' }}</td></tr></tbody></table></div>
        </div>
        <h3 v-if="mode === 'batch'" class="mt-5 font-semibold">Как выбирается маршрут</h3>
        <div class="mt-2 divide-y divide-default text-sm">
          <div v-for="rule in [['До 200 км', 'Автомобильный'], ['Свыше 200 до 500 км', 'Авто и авто–ЖД–авто'], ['Свыше 500 км', 'Авто–ЖД–авто']]" :key="rule[0]" class="flex items-center justify-between gap-3 py-3"><span class="text-muted">{{ rule[0] }}</span><span class="text-right font-medium">{{ rule[1] }}</span></div>
        </div>
      </UCard>
    </div>

    <UAlert v-if="error" class="mt-6" color="error" :description="error" />
    <UCard v-if="mode === 'batch' && batch" class="mt-6">
      <template #header><div class="flex flex-wrap items-center justify-between gap-3"><div><h2 class="text-xl font-semibold">{{ batch.finished ? 'Результат расчёта' : 'Ход расчёта' }}</h2><p class="mt-1 text-sm text-muted">{{ batch.name }} · {{ batch.done }} из {{ batch.total }} строк</p></div><UButton v-if="batch.download" :to="batch.download" external download icon="i-lucide-download" size="lg">Скачать Word</UButton></div></template>
      <UAlert v-if="batch.error" color="error" :description="batch.error" />
      <UAlert v-else-if="batch.finished" :color="batch.warnings.length ? 'warning' : 'success'" :description="batch.warnings.length ? 'Документ сформирован с замечаниями.' : 'Транспортные схемы сформированы. Word готов к скачиванию.'" />
      <div v-if="batch.warnings.length" class="mt-4"><h3 class="font-semibold">Замечания</h3><ul class="mt-2 list-disc space-y-1 pl-5 text-sm text-muted"><li v-for="warning in batch.warnings" :key="warning">{{ warning }}</li></ul></div>
    </UCard>
    <UCard v-if="mode === 'manual' && route" class="mt-6">
      <template #header><h2 class="text-xl font-semibold">Результат маршрута</h2></template>
      <UAlert v-if="route.mode === 'error'" color="error" :description="route.rail_error || 'Маршрут не рассчитан.'" />
      <template v-else>
        <p class="font-semibold">{{ route.recommended_transport }}</p><p class="mt-2 text-sm text-muted">{{ route.comparison_summary }}</p>
        <UAlert v-if="route.station_note" class="mt-3" color="warning" :description="route.station_note" />
        <div class="mt-5 space-y-6">
          <section v-if="route.image_file" class="space-y-3">
            <h3 class="text-lg font-semibold">{{ route.mode === 'rail_priority' ? 'Прямой автомобильный маршрут (для сравнения)' : 'Прямой автомобильный маршрут' }}</h3>
            <div class="overflow-hidden rounded-lg border border-default"><div class="p-4"><h3 class="font-semibold">Автомобильный маршрут</h3><p class="text-sm text-muted">{{ route.distance }} · {{ route.duration }}</p></div><img :src="route.download_url" alt="Карта автомобильного маршрута" class="w-full" loading="lazy"><div class="flex flex-wrap gap-2 p-3"><UButton :to="route.download_url" external download color="neutral" variant="outline" icon="i-lucide-download">Скачать карту</UButton><UButton v-if="route.yandex_url" :to="route.yandex_url" target="_blank" rel="noopener noreferrer" color="neutral" variant="ghost">Яндекс Карты</UButton></div></div>
          </section>
          <section v-if="maps.length" class="space-y-4">
            <h3 class="text-lg font-semibold">Комбинированный маршрут (авто–ЖД–авто)</h3>
            <div v-for="(map, index) in maps" :key="index" class="overflow-hidden rounded-lg border border-default"><div class="p-4"><h3 class="font-semibold">Участок {{ index + 1 }} · {{ map.title }} · {{ map.km }}</h3><p class="text-sm text-muted">{{ map.address }}</p></div><img :src="map.url" alt="Карта участка" class="w-full" loading="lazy"><div class="p-3"><UButton :to="map.url" external download color="neutral" variant="outline" icon="i-lucide-download">Скачать карту</UButton></div></div>
          </section>
        </div>
      </template>
    </UCard>
  </section>
</template>

<style scoped>
.transport-progress { animation: transport-progress 2s ease-in-out infinite alternate; }
@keyframes transport-progress { from { transform: translateX(0); } to { transform: translateX(200%); } }
@media (prefers-reduced-motion: reduce) { .transport-progress { animation: none; } }
</style>
